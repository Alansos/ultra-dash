"""Token encryption at rest (Fernet, symmetric).

COROS and Garmin OAuth tokens used to sit plaintext in SQLite. They
are now encrypted with Fernet (AES-128-CBC + HMAC-SHA256, from the
`cryptography` package) before they are stored, and decrypted on
read. The key comes from the TOKEN_ENCRYPTION_KEY environment
variable, read at call time - never hardcoded, never logged, never
in the repo. Generate one with:

    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

and set it on Fly with:

    flyctl secrets set TOKEN_ENCRYPTION_KEY=<the key>

Zero-downtime migration: a stored value that is not a Fernet token
(Fernet tokens start with "gAAAAA") is treated as a plaintext legacy
value on read and re-encrypted on the next save, so tokens saved
before this slice keep working with no manual migration.
"""

import os

from cryptography.fernet import Fernet, InvalidToken


class TokenCryptoError(Exception):
    """Token encryption is not set up, or a stored token is unreadable."""


def _fernet():
    """A Fernet instance from the environment key, or a plain error."""
    key = os.environ.get("TOKEN_ENCRYPTION_KEY")
    if not key:
        raise TokenCryptoError(
            "TOKEN_ENCRYPTION_KEY is not set - generate one with "
            "Fernet.generate_key() and set it on the server.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise TokenCryptoError(
            "TOKEN_ENCRYPTION_KEY is not a valid Fernet key - "
            "generate a fresh one with Fernet.generate_key().") from exc


def encrypt_token(plaintext):
    """Encrypt one token for storage. None stays None (no token)."""
    if plaintext is None:
        return None
    return _fernet().encrypt(str(plaintext).encode("utf-8")).decode("ascii")


def decrypt_token(stored):
    """Decrypt a stored token. A value that is not a Fernet token is
    a plaintext legacy value and comes back unchanged, so tokens
    saved before encryption keep working. None stays None. A Fernet
    token with no (or a wrong) key raises TokenCryptoError - a plain
    error, never a crash: callers turn it into "not connected"."""
    if stored is None:
        return None
    if not str(stored).startswith("gAAAAA"):
        return stored
    try:
        return _fernet().decrypt(str(stored).encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise TokenCryptoError(
            "A stored token could not be decrypted - it may have been "
            "encrypted with a different TOKEN_ENCRYPTION_KEY.") from exc
