"""Telegram alert channel.

The bot token and the group chat id are stored together as one encrypted
secret. They are never returned by the API and never logged. Sending uses
plain HTTPS and the standard library. A 429 or 5xx reply is retried with
backoff; the proxy environment variables are honoured by ``urlopen``.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlmodel import Session

from app.core.domain import DatabaseCredential
from app.core.errors import DbmonError
from app.models import TelegramSetting
from app.services.secrets import SecretCipher, load_credential, save_credential

logger = logging.getLogger("dbmon.alerts")
TELEGRAM_API = "https://api.telegram.org"
SECRET_NAME = "telegram"
TIMEOUT_SECONDS = 10
MAX_ATTEMPTS = 3


class TelegramError(DbmonError):
    code = "telegram_error"


@dataclass(frozen=True, slots=True)
class TelegramConfig:
    """The values needed to send one message."""

    token: str = field(repr=False)
    chat_id: str


def setting_row(session: Session) -> TelegramSetting:
    """Return the one settings row, creating it on first use."""
    row = session.get(TelegramSetting, 1)
    if row is None:
        row = TelegramSetting(id=1, enabled=False)
        session.add(row)
        session.commit()
        session.refresh(row)
    return row


def load_config(session: Session) -> TelegramConfig | None:
    """Return the decrypted Telegram settings, or None when not configured."""
    row = session.get(TelegramSetting, 1)
    if row is None or row.credential_ref is None:
        return None
    try:
        credential = load_credential(session, SecretCipher.from_environment(), row.credential_ref)
    except DbmonError:
        return None
    if not credential.username or not credential.password:
        return None
    return TelegramConfig(token=credential.password, chat_id=credential.username)


def save_config(
    session: Session,
    *,
    token: str | None,
    chat_id: str | None,
    enabled: bool = True,
) -> TelegramSetting:
    """Encrypt and store the bot token and the group chat id.

    An empty value keeps the stored one, so the operator can change only the
    chat id or only the enable toggle.
    """
    row = session.get(TelegramSetting, 1) or TelegramSetting(id=1, enabled=False)
    current: TelegramConfig | None = None
    if row.credential_ref is not None:
        try:
            credential = load_credential(
                session, SecretCipher.from_environment(), row.credential_ref
            )
            current = TelegramConfig(credential.password, credential.username)
        except DbmonError:
            current = None
    new_token = (token or "").strip() or (current.token if current else "")
    new_chat = (chat_id or "").strip() or (current.chat_id if current else "")
    if not new_token or not new_chat:
        raise TelegramError("A bot token and a group chat id are required.")
    stored = save_credential(
        session,
        SecretCipher.from_environment(),
        SECRET_NAME,
        DatabaseCredential(username=new_chat, password=new_token),
    )
    row.credential_ref = stored.id
    row.enabled = enabled
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _retry_delay(exc: urllib.error.HTTPError, attempt: int) -> float:
    """Return the wait before the next try: Retry-After, then 1, 2 seconds."""
    header = ""
    headers = getattr(exc, "headers", None)
    if headers is not None:
        header = headers.get("Retry-After", "") or ""
    raw = ""
    try:
        raw = exc.read().decode("utf-8", "replace")
        body = json.loads(raw)
        retry_after = body.get("parameters", {}).get("retry_after")
    except (OSError, ValueError, AttributeError):
        retry_after = None
    for value in (header, retry_after):
        try:
            if value is not None and float(value) >= 0:
                return min(float(value), 30.0)
        except (TypeError, ValueError):
            continue
    return float(2**attempt)


def send_message(
    token: str,
    chat_id: str,
    text: str,
    *,
    timeout: int = TIMEOUT_SECONDS,
    opener: Callable[..., Any] = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
    attempts: int = MAX_ATTEMPTS,
) -> None:
    """Send one message through the Telegram bot API with bounded retries."""
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    payload = json.dumps(
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    ).encode("utf-8")
    for attempt in range(max(1, attempts)):
        request = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with opener(request, timeout=timeout) as response:
                response.read()
            return
        except urllib.error.HTTPError as exc:
            retryable = exc.code == 429 or 500 <= exc.code < 600
            if retryable and attempt + 1 < attempts:
                sleep(_retry_delay(exc, attempt))
                continue
            raise TelegramError(f"Telegram send failed: HTTP {exc.code}") from exc
        except OSError as exc:
            raise TelegramError(f"Telegram send failed: {type(exc).__name__}") from exc


def send_test_message(session: Session, sender=send_message) -> tuple[bool, str]:
    """Send one test message with the saved settings."""
    config = load_config(session)
    if config is None:
        return False, "Telegram is not configured or disabled."
    try:
        sender(config.token, config.chat_id, "DBMON test message. Alerts reach this chat.")
    except DbmonError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - keep the panel response short
        return False, f"{type(exc).__name__}: {exc}"
    return True, "Test message sent."


__all__ = [
    "TelegramConfig",
    "TelegramError",
    "load_config",
    "save_config",
    "send_message",
    "send_test_message",
    "setting_row",
]
