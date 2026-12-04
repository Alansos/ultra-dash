"""Web Push notifications (VAPID) for Tsukiyo.

How it works: a user turns notifications on in Settings. The browser
asks the service worker for a push subscription (that needs the VAPID
public key from /push/vapid-public-key), and the subscription - an
endpoint URL plus the browser's p256dh/auth keys - is stored per user
in the push_subscriptions table. The server then POSTs an encrypted
message to that endpoint with pywebpush whenever something worth a
nudge happens: a welcome ping right after subscribing, a test ping
from Settings, and "your run synced" after a COROS sync imports new
runs.

VAPID keys are NOT in the repo and are never generated here. Alan
generates one pair (scripts/generate_vapid_keys.py) and stores them
as Fly secrets:

    flyctl secrets set VAPID_PRIVATE_KEY=<raw base64url private key>
    flyctl secrets set VAPID_PUBLIC_KEY=<raw base64url public key>
    flyctl secrets set VAPID_SUBJECT=mailto:alan@tsukiyo.app

Without keys the subscribe button still stores the subscription, but
nothing can be sent - vapid_configured() is False and every send is
a no-op, never an exception. Sending also never breaks the caller:
notify_user catches everything and returns how many notifications
actually went out. A 404/410 from the push service means the
subscription is dead (browser uninstalled, permission revoked), so
that row is deleted and the user simply re-subscribes next time.
"""

import json
import os

from app import db

VAPID_PRIVATE_KEY_ENV = "VAPID_PRIVATE_KEY"
VAPID_PUBLIC_KEY_ENV = "VAPID_PUBLIC_KEY"
VAPID_SUBJECT_ENV = "VAPID_SUBJECT"
DEFAULT_VAPID_SUBJECT = "mailto:hello@tsukiyo.app"

# How long a push send may take before giving up. A sync must never
# hang on a slow push service.
SEND_TIMEOUT_S = 10


class PushNotConfigured(Exception):
    """Raised when a send is attempted with no VAPID keys set."""


def vapid_public_key():
    """The VAPID public key (base64url), or None when not configured."""
    return os.environ.get(VAPID_PUBLIC_KEY_ENV) or None


def vapid_configured():
    """True when both VAPID keys are set - the only state in which a
    notification can actually be sent."""
    return bool(os.environ.get(VAPID_PRIVATE_KEY_ENV)
                and os.environ.get(VAPID_PUBLIC_KEY_ENV))


def _vapid_claims():
    return {"sub": os.environ.get(VAPID_SUBJECT_ENV)
            or DEFAULT_VAPID_SUBJECT}


def _subscription_dict(row):
    """A db row in the shape pywebpush expects."""
    return {"endpoint": row["endpoint"],
            "keys": {"p256dh": row["p256dh"], "auth": row["auth"]}}


def send_to_subscription(subscription, payload):
    """Send one push notification. Returns "sent", "gone" (the push
    service answered 404/410 - the subscription is dead), or
    "failed" (anything else: network error, bad keys, a 5xx). Raises
    PushNotConfigured when no VAPID keys are set."""
    if not vapid_configured():
        raise PushNotConfigured(
            "Set VAPID_PRIVATE_KEY and VAPID_PUBLIC_KEY "
            "(see scripts/generate_vapid_keys.py).")
    # Imported here, not at the top: pywebpush is a heavy optional
    # dependency (aiohttp, cryptography), and importing it at module
    # load would slow every process that only needs the db helpers.
    from pywebpush import WebPushException, webpush

    try:
        webpush(subscription, data=json.dumps(payload),
                vapid_private_key=os.environ[VAPID_PRIVATE_KEY_ENV],
                vapid_claims=_vapid_claims(),
                timeout=SEND_TIMEOUT_S)
        return "sent"
    except WebPushException as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        if status in (404, 410):
            return "gone"
        return "failed"
    except Exception:
        # A network error (DNS, proxy, timeout) is not a
        # WebPushException - it still just means "not sent".
        return "failed"


def notify_user(user_id, payload):
    """Send a notification to every subscription of one user. Dead
    subscriptions are pruned. Never raises - a notification must
    never break a sync or an upload. Returns how many were sent."""
    try:
        subscriptions = db.get_push_subscriptions(user_id)
    except Exception:
        return 0
    sent = 0
    for row in subscriptions:
        try:
            result = send_to_subscription(_subscription_dict(row), payload)
        except PushNotConfigured:
            return 0
        except Exception:
            continue
        if result == "sent":
            sent += 1
        elif result == "gone":
            try:
                db.delete_push_subscription(user_id, row["endpoint"])
            except Exception:
                pass
    return sent


def welcome_payload():
    """The ping sent right after a device subscribes - it proves the
    whole path works, end to end."""
    return {"title": "Tsukiyo notifications are on",
            "body": "You will get a nudge here when a run syncs from COROS.",
            "url": "/"}


def test_payload():
    """The ping sent by the "Send a test notification" button."""
    return {"title": "Tsukiyo test notification",
            "body": "Push notifications are working.",
            "url": "/settings"}


def sync_payload(imported):
    """The post-sync ping. Only ever built when runs were imported -
    a sync with nothing new stays silent."""
    noun = "run" if imported == 1 else "runs"
    return {"title": "Your run synced",
            "body": f"{imported} new {noun} from COROS "
                    "are on your dashboard.",
            "url": "/"}


def notify_sync_imported(user_id, imported):
    """Send the post-sync notification when a sync imported runs.
    Returns how many were sent (0 when nothing was imported, when
    push is not configured, or when the user has no subscriptions).
    Never raises."""
    if not imported:
        return 0
    return notify_user(user_id, sync_payload(imported))
