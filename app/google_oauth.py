"""Google OAuth 2.0 sign-in (authorization code flow).

The user signs in on Google's own page; Tsukiyo never sees their
Google password. We ask for the smallest scope that identifies the
account: "openid email" - just the Google subject id (a stable id
for that Google account) and the email address, which Google has
already verified. The subject id is stored on the users row
(users.google_id) so a Google sign-in can find the account.

Credentials come from the environment at call time:
  GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET
Set them on Fly with `flyctl secrets set` (never paste them in chat).

httpx is only the HTTP transport, same as app/garmin_oauth.py.
"""

import os
from urllib.parse import urlencode

import httpx

AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SCOPE = "openid email"


class GoogleOAuthError(Exception):
    """Google said no, or answered in a way we cannot use."""


class GoogleNotConfigured(Exception):
    """GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not set."""


def get_google_credentials():
    """(client_id, client_secret), each None when unset."""
    return (os.environ.get("GOOGLE_CLIENT_ID") or None,
            os.environ.get("GOOGLE_CLIENT_SECRET") or None)


def google_configured():
    """True when both credentials are set."""
    client_id, client_secret = get_google_credentials()
    return bool(client_id and client_secret)


def authorization_url(client_id, redirect_uri, state):
    """The Google sign-in page URL for this login attempt."""
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "state": state,
    }
    return AUTHORIZATION_URL + "?" + urlencode(params)


def exchange_code(client_id, client_secret, code, redirect_uri,
                  http_client=None):
    """Swap the authorization code for the Google profile.

    Returns {"sub": ..., "email": ..., "email_verified": bool}.
    Raises GoogleOAuthError on any failure. `http_client` is only for
    tests; when None a real httpx client is opened and closed here.
    """
    client = http_client or httpx.Client(timeout=30)
    try:
        resp = client.post(TOKEN_URL, data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
        })
    finally:
        if http_client is None:
            client.close()
    if resp.status_code >= 400:
        raise GoogleOAuthError(
            f"Google refused the sign-in code (HTTP {resp.status_code}).")
    tokens = resp.json() or {}
    access_token = tokens.get("access_token")
    if not access_token:
        raise GoogleOAuthError("Google answered without an access token.")
    client = http_client or httpx.Client(timeout=30)
    try:
        info_resp = client.get(
            USERINFO_URL,
            headers={"Authorization": "Bearer " + access_token})
    finally:
        if http_client is None:
            client.close()
    if info_resp.status_code >= 400:
        raise GoogleOAuthError(
            f"Google refused the profile request "
            f"(HTTP {info_resp.status_code}).")
    info = info_resp.json() or {}
    sub = info.get("sub")
    email = (info.get("email") or "").strip().lower()
    if not sub or not email:
        raise GoogleOAuthError(
            "Google answered without an account id or email.")
    return {"sub": str(sub), "email": email,
            "email_verified": bool(info.get("email_verified"))}
