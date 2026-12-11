"""Web Push delivery with VAPID, using only the existing ``cryptography`` package.

The message body follows RFC 8291 (``aes128gcm``). The request token follows
RFC 8292. No extra service, daemon or cloud account is involved: the API
process signs and encrypts each push and posts it to the browser vendor's
push endpoint.

Keys come from the environment (``DBMON_VAPID_PUBLIC_KEY`` and
``DBMON_VAPID_PRIVATE_KEY``). They are never written in the code.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlmodel import Session, col, select

from app.config import Settings
from app.models import AlertDelivery, PushSubscription, utcnow

logger = logging.getLogger("dbmon.push")

MAX_FAILURES = 3
TTL_SECONDS = 86400
RECORD_SIZE = 4096
PUSH_CHANNEL = "push"


class PushError(RuntimeError):
    """A push could not be built or sent."""


class PushGone(PushError):
    """The push endpoint is gone. The subscription must not be used again."""


@dataclass(frozen=True, slots=True)
class PushConfig:
    """The VAPID identity of this installation."""

    public_key: str
    private_key: str
    subject: str = "mailto:admin@localhost"

    @property
    def private(self) -> ec.EllipticCurvePrivateKey:
        raw = b64u_decode(self.private_key)
        if len(raw) != 32:
            raise PushError("DBMON_VAPID_PRIVATE_KEY is not a 32-byte P-256 key.")
        return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


_runtime: PushConfig | None = None


def set_runtime_push(config: PushConfig | None) -> None:
    """Bind the VAPID keys for the running process."""
    global _runtime
    _runtime = config


def get_runtime_push() -> PushConfig | None:
    """Return the VAPID keys.

    The API binds them at startup. The scheduler process has no lifespan, so
    it reads the same environment variables on first use.
    """
    global _runtime
    if _runtime is None:
        from app.config import get_settings

        _runtime = push_config_from_settings(get_settings())
    return _runtime


def push_config_from_settings(settings: Settings) -> PushConfig | None:
    """Build the VAPID config from settings, or None when a key is missing."""
    public = settings.vapid_public_key.strip()
    private = settings.vapid_private_key.get_secret_value().strip()
    if not public or not private:
        return None
    return PushConfig(public_key=public, private_key=private, subject=settings.vapid_subject)


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise PushError("A push key is not valid base64url.") from exc


def generate_vapid_keys() -> tuple[str, str]:
    """Return one new (public, private) VAPID pair, both base64url."""
    private = ec.generate_private_key(ec.SECP256R1())
    numbers = private.private_numbers()
    public = private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return b64u_encode(public), b64u_encode(numbers.private_value.to_bytes(32, "big"))


def encrypt_payload(p256dh: str, auth: str, payload: bytes) -> bytes:
    """Encrypt one payload for one subscription, per RFC 8291."""
    user_public = b64u_decode(p256dh)
    auth_secret = b64u_decode(auth)
    if len(user_public) != 65 or user_public[0] != 4:
        raise PushError("The subscription key is not an uncompressed P-256 point.")
    if len(auth_secret) != 16:
        raise PushError("The subscription auth secret is not 16 bytes.")
    user_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), user_public)
    ephemeral = ec.generate_private_key(ec.SECP256R1())
    ephemeral_public = ephemeral.public_key().public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint
    )
    shared = ephemeral.exchange(ec.ECDH(), user_key)
    key_info = b"WebPush: info\x00" + user_public + ephemeral_public
    ikm = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=auth_secret, info=key_info
    ).derive(shared)
    salt = os.urandom(16)
    content_key = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)
    ciphertext = AESGCM(content_key).encrypt(nonce, payload + b"\x02", None)
    return (
        salt
        + RECORD_SIZE.to_bytes(4, "big")
        + bytes([len(ephemeral_public)])
        + ephemeral_public
        + ciphertext
    )


def vapid_token(config: PushConfig, endpoint: str) -> str:
    """Return the signed VAPID token for one push endpoint."""
    parts = urlsplit(endpoint)
    audience = f"{parts.scheme}://{parts.netloc}"
    header = b64u_encode(json.dumps({"typ": "JWT", "alg": "ES256"}).encode("utf-8"))
    claims = b64u_encode(
        json.dumps(
            {
                "aud": audience,
                "exp": int(time.time()) + 12 * 3600,
                "sub": config.subject,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{claims}".encode("ascii")
    der = config.private.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header}.{claims}.{b64u_encode(signature)}"


def push_headers(config: PushConfig, endpoint: str) -> dict[str, str]:
    """Return the request headers for one push."""
    return {
        "Authorization": f"vapid t={vapid_token(config, endpoint)},k={config.public_key}",
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(TTL_SECONDS),
        "Urgency": "high",
    }


def post_push(endpoint: str, body: bytes, headers: dict[str, str], timeout: int = 10) -> int:
    """POST one encrypted push. Raise PushGone for 404 and 410."""
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return int(response.status)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            raise PushGone(f"HTTP {exc.code}") from exc
        raise PushError(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise PushError(f"{type(exc).__name__}: {exc}") from exc


def send_push(
    subscription: PushSubscription,
    payload: bytes,
    config: PushConfig,
    sender=post_push,
) -> int:
    """Encrypt and send one payload to one subscription."""
    body = encrypt_payload(subscription.p256dh, subscription.auth, payload)
    return sender(subscription.endpoint, body, push_headers(config, subscription.endpoint))


def push_payload(event) -> bytes:
    """Return the JSON body a phone shows for one alert."""
    body = {
        "kind": event.kind,
        "job": event.job_name,
        "time": event.occurred_at.astimezone(UTC).isoformat(timespec="seconds"),
        "text": f"{event.title}: {event.job_name} — {event.detail}",
        "run_id": event.run_id,
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def active_subscriptions(session: Session, kind: str = "") -> list[PushSubscription]:
    """Return the enabled subscriptions that want this alert kind."""
    statement = select(PushSubscription).where(col(PushSubscription.disabled).is_(False))
    rows = session.exec(statement).all()
    if not kind:
        return list(rows)
    return [row for row in rows if not row.kinds or kind in row.kinds.split(",")]


def subscribe(
    session: Session,
    *,
    user_id: int,
    device: str,
    endpoint: str,
    p256dh: str,
    auth: str,
    kinds: str = "",
) -> PushSubscription:
    """Store one phone, or refresh the keys of a known endpoint."""
    row = session.exec(
        select(PushSubscription).where(PushSubscription.endpoint == endpoint)
    ).first()
    if row is None:
        row = PushSubscription(
            user_id=user_id,
            device=device[:120],
            endpoint=endpoint,
            p256dh=p256dh,
            auth=auth,
            kinds=kinds[:200],
        )
    else:
        row.user_id = user_id
        row.device = device[:120]
        row.p256dh = p256dh
        row.auth = auth
        row.kinds = kinds[:200]
        row.disabled = False
        row.failures = 0
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def unsubscribe(session: Session, endpoint: str) -> bool:
    """Remove one subscription by endpoint."""
    row = session.exec(
        select(PushSubscription).where(PushSubscription.endpoint == endpoint)
    ).first()
    if row is None:
        return False
    session.delete(row)
    session.commit()
    return True


def record_success(session: Session, row: PushSubscription) -> None:
    """Reset the failure count after a delivered push."""
    row.failures = 0
    row.last_success_at = utcnow()
    session.add(row)
    session.commit()


def record_failure(session: Session, row: PushSubscription) -> bool:
    """Count one failure. Return true when the subscription is now disabled."""
    row.failures += 1
    if row.failures >= MAX_FAILURES:
        row.disabled = True
    session.add(row)
    session.commit()
    return row.disabled


def disable(session: Session, row: PushSubscription) -> None:
    """Disable one subscription at once, for a gone endpoint."""
    row.disabled = True
    row.failures = max(row.failures, MAX_FAILURES)
    session.add(row)
    session.commit()


def deliver_push(session: Session, event, sender=post_push) -> int:
    """Push one alert to every subscription that wants it. Return the count sent."""
    config = get_runtime_push()
    if config is None:
        return 0
    if event.run_id and session.exec(
        select(AlertDelivery).where(
            AlertDelivery.channel == PUSH_CHANNEL,
            AlertDelivery.kind == event.kind,
            AlertDelivery.run_id == event.run_id,
            AlertDelivery.status == "sent",
        )
    ).first():
        return 0
    subscriptions = active_subscriptions(session, event.kind)
    if not subscriptions:
        return 0
    payload = push_payload(event)
    sent = 0
    for subscription in subscriptions:
        status = "sent"
        error = ""
        try:
            send_push(subscription, payload, config, sender=sender)
        except PushGone as exc:
            disable(session, subscription)
            status, error = "failed", str(exc)[:300]
        except Exception as exc:  # noqa: BLE001 - one phone must not stop the others
            record_failure(session, subscription)
            status, error = "failed", f"{type(exc).__name__}: {exc}"[:300]
            logger.warning(
                "push failed device=%s error=%s", subscription.device, type(exc).__name__
            )
        else:
            record_success(session, subscription)
            sent += 1
        session.add(
            AlertDelivery(
                channel=PUSH_CHANNEL,
                kind=event.kind,
                run_id=event.run_id,
                detail=event.detail[:300],
                status=status,
                error=error,
            )
        )
        session.commit()
    return sent


def send_test_push(session: Session, sender=post_push) -> tuple[bool, str]:
    """Send one test notification to every active subscription."""
    config = get_runtime_push()
    if config is None:
        return (
            False,
            "Web Push is not configured. Set DBMON_VAPID_PUBLIC_KEY and DBMON_VAPID_PRIVATE_KEY.",
        )
    subscriptions = active_subscriptions(session)
    if not subscriptions:
        return False, "No phone is subscribed yet. Open /m/ on the phone and allow notifications."
    payload = json.dumps(
        {
            "kind": "test",
            "job": "DBMON",
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "text": "DBMON test notification. Push is working.",
        },
        ensure_ascii=False,
    ).encode("utf-8")
    sent = 0
    for subscription in subscriptions:
        try:
            send_push(subscription, payload, config, sender=sender)
        except PushGone:
            disable(session, subscription)
        except Exception as exc:  # noqa: BLE001
            record_failure(session, subscription)
            logger.warning("test push failed device=%s error=%s", subscription.device, exc)
        else:
            record_success(session, subscription)
            sent += 1
    if sent == 0:
        return False, "The test notification could not be delivered."
    return True, f"Test notification sent to {sent} device(s)."


__all__ = [
    "MAX_FAILURES",
    "PUSH_CHANNEL",
    "PushConfig",
    "PushError",
    "PushGone",
    "active_subscriptions",
    "b64u_decode",
    "b64u_encode",
    "deliver_push",
    "disable",
    "encrypt_payload",
    "generate_vapid_keys",
    "get_runtime_push",
    "post_push",
    "push_config_from_settings",
    "push_headers",
    "push_payload",
    "record_failure",
    "record_success",
    "send_push",
    "send_test_push",
    "set_runtime_push",
    "subscribe",
    "unsubscribe",
    "vapid_token",
]
