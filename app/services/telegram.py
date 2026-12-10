"""Telegram alert channel.

The bot token and the chat id are stored together as one encrypted secret.
They are never returned by the API and never logged.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from dataclasses import dataclass, field

from sqlmodel import Session

from app.core.domain import DatabaseCredential
from app.core.errors import DbmonError
from app.models import TelegramSetting
from app.services.secrets import SecretCipher, load_credential, save_credential

logger = logging.getLogger("dbmon.alerts")
TELEGRAM_API = "https://api.telegram.org"
SECRET_NAME = "telegram"
TIMEOUT_SECONDS = 10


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
        row = TelegramSetting(id=1, enabled=True)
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
    if not credential.username:
        return None
    return TelegramConfig(token=credential.password, chat_id=credential.username)


def save_config(
    session: Session,
    *,
    token: str,
    chat_id: str,
    enabled: bool = True,
) -> TelegramSetting:
    """Encrypt and store the bot token and the chat id."""
    cipher = SecretCipher.from_environment()
    stored = save_credential(
        session,
        cipher,
        SECRET_NAME,
        DatabaseCredential(username=chat_id, password=token),
    )
    row = session.get(TelegramSetting, 1) or TelegramSetting(id=1)
    row.credential_ref = stored.id
    row.enabled = enabled
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def send_message(
    token: str,
    chat_id: str,
    text: str,
    *,
    timeout: int = TIMEOUT_SECONDS,
) -> None:
    """Send one message through the Telegram bot API."""
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read()
    except OSError as exc:
        raise TelegramError(f"Telegram send failed: {type(exc).__name__}") from exc


def send_test_message(session: Session, sender=send_message) -> tuple[bool, str]:
    """Send one test message with the saved settings."""
    config = load_config(session)
    if config is None:
        return False, "Telegram is not configured."
    try:
        sender(config.token, config.chat_id, "DBMON test message. Alerts reach this chat.")
    except DbmonError as exc:
        return False, str(exc)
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
