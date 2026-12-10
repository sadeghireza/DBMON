"""SMTP alert channel.

The password is stored as one encrypted secret. It is never returned by the
API and never logged.
"""

from __future__ import annotations

import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage

from sqlmodel import Session

from app.core.domain import DatabaseCredential
from app.core.errors import DbmonError
from app.models import EmailSetting
from app.services.secrets import SecretCipher, load_credential, save_credential

SECRET_NAME = "email"
TIMEOUT_SECONDS = 10


class EmailError(DbmonError):
    code = "email_error"


@dataclass(frozen=True, slots=True)
class EmailConfig:
    """The values needed to send one email."""

    host: str
    port: int
    username: str
    password: str = field(default="", repr=False)
    from_address: str = ""
    to_address: str = ""
    use_tls: bool = True


def setting_row(session: Session) -> EmailSetting:
    """Return the one settings row, creating it on first use."""
    row = session.get(EmailSetting, 1)
    if row is None:
        row = EmailSetting(id=1)
        session.add(row)
        session.commit()
        session.refresh(row)
    return row


def load_config(session: Session) -> EmailConfig | None:
    """Return the saved SMTP settings, or None when they are incomplete."""
    row = session.get(EmailSetting, 1)
    if row is None or not row.host or not row.from_address or not row.to_address:
        return None
    password = ""
    if row.credential_ref is not None:
        try:
            credential = load_credential(
                session, SecretCipher.from_environment(), row.credential_ref
            )
        except DbmonError:
            return None
        password = credential.password
    return EmailConfig(
        host=row.host,
        port=row.port,
        username=row.username,
        password=password,
        from_address=row.from_address,
        to_address=row.to_address,
        use_tls=row.use_tls,
    )


def save_config(
    session: Session,
    *,
    host: str,
    port: int,
    username: str,
    from_address: str,
    to_address: str,
    use_tls: bool,
    enabled: bool,
    password: str | None = None,
) -> EmailSetting:
    """Save SMTP settings and encrypt the password when it is given."""
    row = session.get(EmailSetting, 1) or EmailSetting(id=1)
    row.host = host
    row.port = port
    row.username = username
    row.from_address = from_address
    row.to_address = to_address
    row.use_tls = use_tls
    row.enabled = enabled
    if password:
        stored = save_credential(
            session,
            SecretCipher.from_environment(),
            SECRET_NAME,
            DatabaseCredential(username=username, password=password),
        )
        row.credential_ref = stored.id
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def send_email(
    config: EmailConfig,
    subject: str,
    body: str,
    *,
    timeout: int = TIMEOUT_SECONDS,
    smtp_factory=None,
) -> None:
    """Send one plain-text email with the saved settings."""
    factory = smtp_factory or smtplib.SMTP
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = config.from_address
    message["To"] = config.to_address
    message.set_content(body)
    try:
        with factory(config.host, config.port, timeout=timeout) as client:
            if config.use_tls:
                client.starttls()
            if config.username and config.password:
                client.login(config.username, config.password)
            client.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailError(f"Email send failed: {type(exc).__name__}") from exc


def send_test_email(session: Session, sender=send_email) -> tuple[bool, str]:
    """Send one test email with the saved settings."""
    config = load_config(session)
    if config is None:
        return False, "Email is not configured."
    try:
        sender(
            config,
            "DBMON test email",
            "DBMON test message. Alerts reach this mailbox.",
        )
    except DbmonError as exc:
        return False, str(exc)
    return True, "Test email sent."


__all__ = [
    "EmailConfig",
    "EmailError",
    "load_config",
    "save_config",
    "send_email",
    "send_test_email",
    "setting_row",
]
