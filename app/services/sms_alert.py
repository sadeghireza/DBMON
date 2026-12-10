"""SMS alert channel and provider interface.

No provider account is configured. A site adds a concrete provider later by
implementing ``SmsProvider`` and returning it from ``provider_for``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from sqlmodel import Session

from app.core.domain import DatabaseCredential
from app.core.errors import DbmonError
from app.models import SmsSetting
from app.services.secrets import SecretCipher, load_credential, save_credential

SECRET_NAME = "sms"


class SmsError(DbmonError):
    code = "sms_error"


class SmsNotConfigured(SmsError):
    code = "sms_not_configured"


@dataclass(frozen=True, slots=True)
class SmsConfig:
    """The values a provider needs to send one message."""

    provider: str
    account_id: str = ""
    from_number: str = ""
    password: str = field(default="", repr=False)


class SmsProvider(ABC):
    """The interface every SMS provider must implement."""

    name: str

    @abstractmethod
    def send(self, config: SmsConfig, message: str) -> None:
        """Send one text message. Raise ``SmsError`` on failure."""


class UnconfiguredSmsProvider(SmsProvider):
    """The shipped provider. It always reports that SMS is not configured."""

    name = "unconfigured"

    def send(self, config: SmsConfig, message: str) -> None:
        raise SmsNotConfigured("SMS is not configured. No provider is installed.")


def provider_for(name: str) -> SmsProvider | None:
    """Return the provider for a saved name, or None when it is unknown."""
    if name == UnconfiguredSmsProvider.name:
        return None
    return None


def load_config(session: Session) -> SmsConfig | None:
    """Return the saved SMS values, or None when no provider is installed."""
    row = session.get(SmsSetting, 1)
    if row is None or provider_for(row.provider) is None:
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
    return SmsConfig(
        provider=row.provider,
        account_id=row.account_id,
        from_number=row.from_number,
        password=password,
    )


def save_config(
    session: Session,
    *,
    provider: str,
    account_id: str,
    from_number: str,
    enabled: bool,
    password: str | None = None,
) -> SmsSetting:
    """Save SMS fields. The channel stays unconfigured without a provider."""
    row = session.get(SmsSetting, 1) or SmsSetting(id=1)
    row.provider = provider
    row.account_id = account_id
    row.from_number = from_number
    row.enabled = enabled
    if password:
        stored = save_credential(
            session,
            SecretCipher.from_environment(),
            SECRET_NAME,
            DatabaseCredential(username=account_id, password=password),
        )
        row.credential_ref = stored.id
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


__all__ = [
    "SmsConfig",
    "SmsError",
    "SmsNotConfigured",
    "SmsProvider",
    "UnconfiguredSmsProvider",
    "load_config",
    "provider_for",
    "save_config",
]
