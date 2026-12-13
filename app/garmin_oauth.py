"""OAuth 2.0 + PKCE against the Garmin Connect Developer Program.

This module REPLACED the old OAuth 1.0a implementation on 2026-12-10:
the Garmin Developer Portal issued this app a Client ID + Client
Secret (OAuth 2.0), not a Consumer Key + Consumer Secret, and the
OAuth 1.0a flow does not accept those credentials. Garmin's OAuth
1.0a endpoints are deprecated, so there is no fallback — this is the
only Garmin connect flow.

Endpoints (Garmin Connect Developer Program OAuth2.0 PKCE
Specification, developerportal.garmin.com, verified 2026-12-10):
- Authorize:    https://connect.garmin.com/oauth2Confirm
- Token:        https://connectapi.garmin.com/di-oauth2-service/oauth/token

Flow: build the authorize URL with a PKCE code challenge (S256) and
a random state, redirect the user to Garmin to consent, the callback
receives ?code=<code>&state=<state>, then exchange the code for an
access token + refresh token at the token endpoint (form-encoded
POST). Access tokens live ~24h (expires_in 86400); the refresh token
is rotated on every refresh and must be stored alongside.

Credentials come from the environment - GARMIN_CLIENT_ID and
GARMIN_CLIENT_SECRET - read at call time, never hardcoded and never
imported at module load (so tests can set/unset them per test).

PKCE helpers mirror app/coros_oauth.py (same S256 construction).
No new dependency is needed: httpx is only the HTTP transport.
"""

import base64
import hashlib
import os
import secrets
import time
from urllib.parse import urlencode

import httpx

AUTHORIZE_URL = "https://connect.garmin.com/oauth2Confirm"
TOKEN_URL = "https://connectapi.garmin.com/di-oauth2-service/oauth/token"

# Garmin recommends subtracting 600 seconds from the token lifetime
# so a refresh is never attempted against an already-dead token.
EXPIRY_BUFFER_S = 600
DEFAULT_EXPIRES_IN_S = 86400  # Garmin's example token response


class GarminOAuthError(Exception):
    """Anything that goes wrong talking to Garmin's OAuth endpoints."""


class GarminNotConfigured(Exception):
    """GARMIN_CLIENT_ID or GARMIN_CLIENT_SECRET is not set."""


def get_client_credentials():
    """The (client id, client secret) from the environment.

    Returns (None, None) when either is missing - callers turn that
    into a plain-language Settings message, never a crash.
    """
    client_id = os.environ.get("GARMIN_CLIENT_ID") or None
    client_secret = os.environ.get("GARMIN_CLIENT_SECRET") or None
    return client_id, client_secret


def garmin_configured():
    """True when both client credentials are set."""
    client_id, client_secret = get_client_credentials()
    return bool(client_id and client_secret)


def _require_credentials():
    client_id, client_secret = get_client_credentials()
    if not client_id or not client_secret:
        raise GarminNotConfigured(
            "Garmin is not set up yet - set GARMIN_CLIENT_ID and "
            "GARMIN_CLIENT_SECRET on the server first."
        )
    return client_id, client_secret


def new_state():
    """Random CSRF token for the authorize request (checked on callback)."""
    return secrets.token_urlsafe(24)


def new_code_verifier():
    """PKCE verifier: 43-128 chars of unreserved characters."""
    return secrets.token_urlsafe(64)


def code_challenge(verifier):
    """S256 challenge: base64url(sha256(verifier)), no padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorization_url(client_id, redirect_uri, state, challenge):
    """The Garmin consent page the user is sent to.

    Garmin's scope is a default API scope and cannot be modified, so
    no scope parameter is sent - permissions are managed in the app
    creation process and the user picks them at consent time.
    """
    return AUTHORIZE_URL + "?" + urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })


def _post_form(url, data, http_client=None):
    """POST a form to a Garmin OAuth endpoint; returns the decoded JSON."""
    client = http_client or httpx.Client(timeout=30)
    try:
        resp = client.post(
            url,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    finally:
        if http_client is None:
            client.close()
    try:
        payload = resp.json()
    except Exception:
        payload = {}
    if resp.status_code >= 400 or "error" in payload:
        detail = payload.get("error_description") or payload.get("error") or resp.text
        raise GarminOAuthError(
            f"OAuth request to {url} failed ({resp.status_code}): {detail}")
    return payload


def _normalize_tokens(payload):
    """Turn a token-endpoint response into our stored shape.

    expires_at is the unix time the access token stops being usable,
    with Garmin's recommended 600-second buffer subtracted, so a
    refresh is never attempted against an already-dead token.
    """
    access = payload.get("access_token")
    if not access:
        raise GarminOAuthError(f"Token response had no access_token: {payload}")
    expires_in = payload.get("expires_in")
    try:
        expires_in = int(expires_in)
    except (TypeError, ValueError):
        expires_in = DEFAULT_EXPIRES_IN_S
    return {
        "access_token": access,
        "refresh_token": payload.get("refresh_token"),
        "expires_at": int(time.time()) + max(0, expires_in - EXPIRY_BUFFER_S),
        "token_type": payload.get("token_type", "bearer"),
        "scope": payload.get("scope"),
    }


def exchange_code(code, redirect_uri, code_verifier, http_client=None):
    """Step 2: swap the callback's authorization code for tokens.

    Returns {"access_token", "refresh_token", "expires_at",
    "token_type", "scope"}. Raises GarminNotConfigured when the
    credentials are not set.
    """
    client_id, client_secret = _require_credentials()
    payload = _post_form(TOKEN_URL, {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "code_verifier": code_verifier,
        "redirect_uri": redirect_uri,
    }, http_client=http_client)
    return _normalize_tokens(payload)


def refresh_access_token(refresh_token, http_client=None):
    """Swap a refresh token for a new access token.

    Garmin returns a new refresh token every time one is issued; if
    a response ever omits it, the old one is kept (same defensive
    rule as the COROS refresh). Returns the same shape as
    exchange_code.
    """
    client_id, client_secret = _require_credentials()
    payload = _post_form(TOKEN_URL, {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
    }, http_client=http_client)
    tokens = _normalize_tokens(payload)
    if not tokens["refresh_token"]:
        tokens["refresh_token"] = refresh_token
    return tokens


USER_ID_URL = "https://apis.garmin.com/wellness-api/rest/user/id"
REGISTRATION_URL = "https://apis.garmin.com/wellness-api/rest/user/registration"


def fetch_user_id(access_token, http_client=None):
    """The Garmin userId for this token. Activity File pings identify
    the user only by this id, so it is stored at connect time to map
    pings back to a Tsukiyo account."""
    client = http_client or httpx.Client(timeout=30)
    try:
        resp = client.get(USER_ID_URL, headers={
            "Authorization": f"Bearer {access_token}"})
    finally:
        if http_client is None:
            client.close()
    try:
        payload = resp.json()
    except Exception:
        payload = {}
    if resp.status_code >= 400 or not payload.get("userId"):
        raise GarminOAuthError(
            f"Garmin user id lookup failed ({resp.status_code}).")
    return str(payload["userId"])


def delete_registration(access_token, http_client=None):
    """Tell Garmin to deregister this user (disconnect). Best effort:
    returns True on success, False on any failure - the local tokens
    are deleted either way."""
    client = http_client or httpx.Client(timeout=30)
    try:
        resp = client.delete(REGISTRATION_URL, headers={
            "Authorization": f"Bearer {access_token}"})
        return resp.status_code < 400
    except Exception:
        return False
    finally:
        if http_client is None:
            client.close()
