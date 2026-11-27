"""OAuth 2.0 against COROS's self-serve MCP authorization server.

Verified live 2026-11-25 against COROS's own metadata:
- Protected-resource doc: https://mcp.coros.com/.well-known/oauth-protected-resource/mcp
  -> resource https://mcpus.coros.com/mcp, scopes openid / mcp.tools / offline_access
- Authorization-server metadata: https://mcpus.coros.com/.well-known/oauth-authorization-server
  -> authorize https://mcpus.coros.com/oauth2/authorize
  -> token     https://mcpus.coros.com/oauth2/token
  -> revoke    https://mcpus.coros.com/oauth2/revoke
  -> register  https://mcpus.coros.com/connect/register (dynamic client registration, RFC 7591)
  -> PKCE code_challenge_methods_supported: ["S256"], response_types: ["code"]

Regional hosts (COROS Setup Guide): mcpus (US), mcpeu (Europe), mcpcn (Mainland China).
Alan is in the US, so the default is mcpus; override with COROS_MCP_BASE.

Token lifetimes (COROS MCP README FAQ): access tokens 30 days, refresh
tokens 180 days, rotated on each refresh.

No COROS credentials are ever handled here — the user signs in on COROS's
own page and Ultra Dash only ever sees the authorization code.
"""

import base64
import hashlib
import os
import secrets
import time

import httpx

MCP_BASE = os.environ.get("COROS_MCP_BASE", "https://mcpus.coros.com").rstrip("/")
MCP_URL = MCP_BASE + "/mcp"
SCOPES = "openid mcp.tools offline_access"

AUTHORIZE_URL = MCP_BASE + "/oauth2/authorize"
TOKEN_URL = MCP_BASE + "/oauth2/token"
REVOKE_URL = MCP_BASE + "/oauth2/revoke"
REGISTER_URL = MCP_BASE + "/connect/register"


class CorosOAuthError(Exception):
    """Anything that goes wrong talking to COROS's OAuth endpoints."""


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


def _post_form(url, data, http_client=None):
    """POST a form to a COROS OAuth endpoint; returns the decoded JSON."""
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
        raise CorosOAuthError(f"OAuth request to {url} failed ({resp.status_code}): {detail}")
    return payload


def _post_json(url, payload, http_client=None):
    """POST a JSON body to a COROS endpoint; returns the decoded JSON.

    Dynamic client registration (RFC 7591) is a JSON API — the /connect/
    register endpoint rejects form-encoded bodies with a JSON parse error.
    (Verified live 2026-11-26: JSON registration returns 201 + client_id.)
    """
    import json as _json

    client = http_client or httpx.Client(timeout=30)
    try:
        resp = client.post(
            url,
            content=_json.dumps(payload),
            headers={"Content-Type": "application/json"},
        )
    finally:
        if http_client is None:
            client.close()
    try:
        data = resp.json()
    except Exception:
        data = {}
    if resp.status_code >= 400 or "error" in data:
        detail = data.get("error_description") or data.get("error") or resp.text
        raise CorosOAuthError(f"OAuth request to {url} failed ({resp.status_code}): {detail}")
    return data


def register_client(redirect_uri, http_client=None):
    """Dynamic client registration (RFC 7591). Returns the client_id.

    COROS issues a public client (no client secret): the token endpoint
    accepts auth method "none" with PKCE, per its published metadata.
    Registration is bound to the redirect URI, so callers must re-register
    when the app's public URL changes (local vs live site).
    """
    payload = _post_json(REGISTER_URL, {
        "redirect_uris": [redirect_uri],
        "client_name": "Ultra Dash",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": SCOPES,
    }, http_client=http_client)
    client_id = payload.get("client_id")
    if not client_id:
        raise CorosOAuthError(f"Client registration returned no client_id: {payload}")
    return client_id


def authorization_url(client_id, redirect_uri, state, challenge):
    """The COROS sign-in URL the user is redirected to.

    The `resource` parameter (RFC 8707) binds the token to the MCP server
    URL, as the MCP authorization spec recommends.
    """
    from urllib.parse import urlencode

    return AUTHORIZE_URL + "?" + urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": MCP_URL,
    })


def _normalize_tokens(payload):
    """Turn a token-endpoint response into our stored shape."""
    access = payload.get("access_token")
    if not access:
        raise CorosOAuthError(f"Token response had no access_token: {payload}")
    expires_in = payload.get("expires_in")
    try:
        expires_in = int(expires_in)
    except (TypeError, ValueError):
        expires_in = 30 * 24 * 3600  # COROS default: 30 days
    return {
        "access_token": access,
        "refresh_token": payload.get("refresh_token"),
        "expires_at": int(time.time()) + expires_in,
        "token_type": payload.get("token_type", "Bearer"),
        "scope": payload.get("scope", SCOPES),
    }


def exchange_code(client_id, code, redirect_uri, code_verifier, http_client=None):
    """Swap the callback's authorization code for tokens."""
    payload = _post_form(TOKEN_URL, {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": code_verifier,
    }, http_client=http_client)
    return _normalize_tokens(payload)


def refresh_tokens(client_id, refresh_token, http_client=None):
    """Use a refresh token to get a new access token (and a rotated
    refresh token — COROS rotates it on every refresh)."""
    payload = _post_form(TOKEN_URL, {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }, http_client=http_client)
    tokens = _normalize_tokens(payload)
    # COROS rotates the refresh token; if the response omits it, keep the old one.
    if not tokens["refresh_token"]:
        tokens["refresh_token"] = refresh_token
    return tokens


def revoke_token(client_id, token, http_client=None):
    """Best-effort revoke (e.g. on disconnect). Returns False instead of
    raising — a failed revoke must never block disconnecting locally."""
    try:
        _post_form(REVOKE_URL, {
            "token": token,
            "client_id": client_id,
        }, http_client=http_client)
        return True
    except CorosOAuthError:
        return False


def token_expired(tokens, leeway_s=300):
    """True when the access token is expired or expires within leeway_s."""
    expires_at = tokens.get("expires_at") or 0
    return int(time.time()) >= int(expires_at) - leeway_s