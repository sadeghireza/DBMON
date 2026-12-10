"""Webhook alert channel.

The URL and an optional shared secret are saved in settings. The secret is
stored encrypted. A request is retried once, then the channel fails.
"""

from __future__ import annotations

import hashlib
import hmac
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from sqlmodel import Session

from app.core.domain import DatabaseCredential
from app.core.errors import DbmonError
from app.models import WebhookSetting
from app.services.secrets import SecretCipher, load_credential, save_credential

SECRET_NAME = "webhook"
TIMEOUT_SECONDS = 10
SIGNATURE_HEADER = "X-DBMON-Signature"


class WebhookError(DbmonError):
    code = "webhook_error"


@dataclass(frozen=True, slots=True)
class WebhookConfig:
    """The values needed to post one event."""

    url: str
    secret: str = field(default="", repr=False)


def load_config(session: Session) -> WebhookConfig | None:
    """Return the saved webhook, or None when no URL is set."""
    row = session.get(WebhookSetting, 1)
    if row is None or not row.url:
        return None
    secret = ""
    if row.credential_ref is not None:
        try:
            credential = load_credential(
                session, SecretCipher.from_environment(), row.credential_ref
            )
        except DbmonError:
            return None
        secret = credential.password
    return WebhookConfig(url=row.url, secret=secret)


def save_config(
    session: Session,
    *,
    url: str,
    enabled: bool,
    secret: str | None = None,
) -> WebhookSetting:
    """Save the URL and encrypt a new shared secret when given."""
    row = session.get(WebhookSetting, 1) or WebhookSetting(id=1)
    row.url = url
    row.enabled = enabled
    if secret is not None:
        if secret:
            stored = save_credential(
                session,
                SecretCipher.from_environment(),
                SECRET_NAME,
                DatabaseCredential(username="", password=secret),
            )
            row.credential_ref = stored.id
        else:
            row.credential_ref = None
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def signature_for(secret: str, payload: bytes) -> str:
    """Return the HMAC-SHA256 header value for one body."""
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def post_webhook(
    url: str,
    payload: bytes,
    secret: str = "",
    *,
    timeout: int = TIMEOUT_SECONDS,
    opener=urllib.request.urlopen,
) -> None:
    """POST one JSON body with one retry on a network error."""
    headers = {"Content-Type": "application/json", "User-Agent": "DBMON"}
    if secret:
        headers[SIGNATURE_HEADER] = signature_for(secret, payload)
    last_error: Exception | None = None
    for _attempt in range(2):
        request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            with opener(request, timeout=timeout) as response:
                response.read()
            return
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
    raise WebhookError(f"Webhook send failed: {type(last_error).__name__}")


def send_test_webhook(session: Session, sender=None) -> tuple[bool, str]:
    """Post one test event with the saved settings."""
    config = load_config(session)
    if config is None:
        return False, "Webhook is not configured."
    payload = (
        b'{"detail":"test message","event":"test","job_name":"test",'
        b'"run_id":0,"status":"ok","time":"2026-01-01T00:00:00+00:00"}'
    )
    try:
        (sender or post_webhook)(config.url, payload, config.secret)
    except DbmonError as exc:
        return False, str(exc)
    return True, "Test webhook sent."


__all__ = [
    "SIGNATURE_HEADER",
    "WebhookConfig",
    "WebhookError",
    "load_config",
    "post_webhook",
    "save_config",
    "send_test_webhook",
    "signature_for",
]
