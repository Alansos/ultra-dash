"""Generate a VAPID key pair for Tsukiyo push notifications.

Run once, on your own machine, after installing the requirements:

    venv\\Scripts\\python.exe -m pip install -r requirements.txt
    venv\\Scripts\\python.exe scripts\\generate_vapid_keys.py

It prints two values and stores NOTHING. Copy them into Fly secrets
(the private key goes to the server only - never paste it anywhere
else, never commit it):

    flyctl secrets set VAPID_PRIVATE_KEY=<the private value>
    flyctl secrets set VAPID_PUBLIC_KEY=<the public value>
    flyctl secrets set VAPID_SUBJECT=mailto:alan@tsukiyo.app

Then redeploy (a secrets change restarts the app on its own).
The public key is also what the browser needs to subscribe - the
server hands it out at /push/vapid-public-key.

Why this script instead of `vapid --gen`: that command writes PEM
files and re-running it makes a NEW pair, so it is easy to end up
with a public key that does not match the private key. This prints
one matching pair, in the raw base64url form pywebpush expects.
"""

import base64

from cryptography.hazmat.primitives.serialization import (
    Encoding, PublicFormat)
from py_vapid import Vapid


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def main():
    vapid = Vapid()
    vapid.generate_keys()
    private = vapid.private_key.private_numbers().private_value.to_bytes(
        32, "big")
    public = vapid.public_key.public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint)
    print("VAPID_PRIVATE_KEY=" + _b64url(private))
    print("VAPID_PUBLIC_KEY=" + _b64url(public))
    print()
    print("Store them with:")
    print("  flyctl secrets set VAPID_PRIVATE_KEY=<private value>")
    print("  flyctl secrets set VAPID_PUBLIC_KEY=<public value>")
    print("  flyctl secrets set VAPID_SUBJECT=mailto:alan@tsukiyo.app")


if __name__ == "__main__":
    main()
