"""OAuth 1.0a against the Garmin Connect API (RFC 5849).

Garmin Connect uses OAuth 1.0a - NOT OAuth 2.0 - so none of the COROS
PKCE flow applies here: every request is signed with HMAC-SHA1 over a
signature base string built from the method, URL, and sorted OAuth
parameters, and the token exchange is a POST to a different endpoint
than the request-token one.

Endpoints (Garmin Connect API docs, verified 2026-12-05):
- Request token: https://connectapi.garmin.com/oauth-service/oauth/request_token
- Authorize:     https://connect.garmin.com/oauthConfirm
- Access token:  https://connectapi.garmin.com/oauth-service/oauth/access_token

Flow: request_token (signed, oauth_callback set) -> redirect the user
to oauthConfirm with the request token -> callback receives
oauth_token + oauth_verifier -> exchange_access_token (signed with
the request token secret + oauth_verifier) -> store the access token
+ secret per user (see app/db.py).

Credentials come from the environment - GARMIN_CONSUMER_KEY and
GARMIN_CONSUMER_SECRET - read at call time, never hardcoded and never
imported at module load (so tests can set/unset them per test).

Signing uses only the standard library (hmac, hashlib, urllib);
httpx is only the HTTP transport, same as app/coros_oauth.py.
No new dependency is needed.
"""

import base64
import hashlib
import hmac
import os
import secrets
import time
from urllib.parse import parse_qs, quote, urlencode, urlparse

import httpx

REQUEST_TOKEN_URL = "https://connectapi.garmin.com/oauth-service/oauth/request_token"
AUTHORIZE_URL = "https://connect.garmin.com/oauthConfirm"
ACCESS_TOKEN_URL = "https://connectapi.garmin.com/oauth-service/oauth/access_token"

SIGNATURE_METHOD = "HMAC-SHA1"
OAUTH_VERSION = "1.0"


class GarminOAuthError(Exception):
    """Anything that goes wrong talking to Garmin's OAuth endpoints."""


class GarminNotConfigured(Exception):
    """GARMIN_CONSUMER_KEY or GARMIN_CONSUMER_SECRET is not set."""


def get_consumer_credentials():
    """The (consumer key, consumer secret) from the environment.

    Returns (None, None) when either is missing - callers turn that
    into a plain-language Settings message, never a crash.
    """
    key = os.environ.get("GARMIN_CONSUMER_KEY") or None
    secret = os.environ.get("GARMIN_CONSUMER_SECRET") or None
    return key, secret


def garmin_configured():
    """True when both consumer credentials are set."""
    key, secret = get_consumer_credentials()
    return bool(key and secret)


def _require_credentials():
    key, secret = get_consumer_credentials()
    if not key or not secret:
        raise GarminNotConfigured(
            "Garmin is not set up yet - set GARMIN_CONSUMER_KEY and "
            "GARMIN_CONSUMER_SECRET on the server first."
        )
    return key, secret


def new_nonce():
    """Random nonce for one signed request."""
    return secrets.token_urlsafe(24)


def _percent_encode(value):
    """RFC 5849 percent-encoding: encode everything except the
    unreserved characters A-Z a-z 0-9 - . _ ~ ."""
    return quote(str(value), safe="~")


def _normalize_url(url):
    """The signature base string uses scheme + host + path only, no
    query string, with scheme and host lowercased."""
    parts = urlparse(url)
    return parts.scheme.lower() + "://" + parts.netloc.lower() + parts.path


def _signature_base_string(method, url, params):
    """METHOD & percent-encoded URL & percent-encoded sorted params."""
    sorted_params = sorted(
        (_percent_encode(k), _percent_encode(v)) for k, v in params.items()
    )
    normalized = "&".join(k + "=" + v for k, v in sorted_params)
    return (
        method.upper()
        + "&"
        + _percent_encode(_normalize_url(url))
        + "&"
        + _percent_encode(normalized)
    )


def _sign(base_string, consumer_secret, token_secret=""):
    """HMAC-SHA1 over the base string; signing key is
    consumer_secret + "&" + token_secret, base64-encoded."""
    key = _percent_encode(consumer_secret) + "&" + _percent_encode(token_secret or "")
    digest = hmac.new(
        key.encode("ascii"), base_string.encode("ascii"), hashlib.sha1
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def signed_params(method, url, consumer_key, consumer_secret, token=None,
                  token_secret="", extra=None, nonce=None, timestamp=None):
    """The full OAuth parameter set for one signed request, including
    oauth_signature. Pure function (nonce/timestamp injectable) so
    tests can recompute the signature independently."""
    params = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": nonce or new_nonce(),
        "oauth_signature_method": SIGNATURE_METHOD,
        "oauth_timestamp": str(timestamp if timestamp is not None else int(time.time())),
        "oauth_version": OAUTH_VERSION,
    }
    if token:
        params["oauth_token"] = token
    if extra:
        params.update(extra)
    base_string = _signature_base_string(method, url, params)
    params["oauth_signature"] = _sign(base_string, consumer_secret, token_secret)
    return params


def _authorization_header(params):
    """OAuth header: OAuth k="v", ... with values percent-encoded."""
    parts = [
        _percent_encode(k) + '="' + _percent_encode(v) + '"'
        for k, v in sorted(params.items())
    ]
    return "OAuth " + ", ".join(parts)


def _post_signed(url, consumer_key, consumer_secret, token=None,
                 token_secret="", extra=None, http_client=None):
    """POST one OAuth-signed request; returns the parsed form-encoded
    response body as {name: value}. Raises GarminOAuthError on any
    non-2xx response or a body with no usable fields."""
    params = signed_params(
        "POST", url, consumer_key, consumer_secret,
        token=token, token_secret=token_secret, extra=extra,
    )
    client = http_client or httpx.Client(timeout=30)
    try:
        resp = client.post(
            url,
            headers={"Authorization": _authorization_header(params)},
        )
    finally:
        if http_client is None:
            client.close()
    body = resp.text or ""
    if resp.status_code >= 400:
        raise GarminOAuthError(
            f"OAuth request to {url} failed ({resp.status_code}): {body[:200]}"
        )
    parsed = {k: v[0] for k, v in parse_qs(body).items() if v}
    if not parsed:
        raise GarminOAuthError(
            f"OAuth request to {url} returned an unusable response: {body[:200]}"
        )
    return parsed


def request_token(callback_url, http_client=None):
    """Step 1: get an unauthorized request token + secret.

    Returns {"oauth_token": ..., "oauth_token_secret": ...}.
    Raises GarminNotConfigured when the credentials are not set.
    """
    consumer_key, consumer_secret = _require_credentials()
    parsed = _post_signed(
        REQUEST_TOKEN_URL, consumer_key, consumer_secret,
        extra={"oauth_callback": callback_url},
        http_client=http_client,
    )
    token = parsed.get("oauth_token")
    secret = parsed.get("oauth_token_secret")
    if not token or not secret:
        raise GarminOAuthError(
            f"Request-token response had no oauth_token: {parsed}"
        )
    return {"oauth_token": token, "oauth_token_secret": secret}


def authorization_url(request_token_value, callback_url=None):
    """Step 2: the Garmin page the user is sent to to authorize the
    request token. The callback URL rides along so Garmin knows where
    to send the user back."""
    params = {"oauth_token": request_token_value}
    if callback_url:
        params["oauth_callback"] = callback_url
    return AUTHORIZE_URL + "?" + urlencode(params)


def exchange_access_token(request_token_value, request_token_secret,
                          verifier, http_client=None):
    """Step 3: swap the authorized request token (+ verifier from the
    callback) for a user access token + secret.

    Returns {"access_token": ..., "access_token_secret": ...}.
    """
    consumer_key, consumer_secret = _require_credentials()
    parsed = _post_signed(
        ACCESS_TOKEN_URL, consumer_key, consumer_secret,
        token=request_token_value, token_secret=request_token_secret,
        extra={"oauth_verifier": verifier},
        http_client=http_client,
    )
    token = parsed.get("oauth_token")
    secret = parsed.get("oauth_token_secret")
    if not token or not secret:
        raise GarminOAuthError(
            f"Access-token response had no oauth_token: {parsed}"
        )
    return {"access_token": token, "access_token_secret": secret}
