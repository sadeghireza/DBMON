"""SMS alerts with a driver registry and one generic HTTP driver.

The driver name is stored in ``sms_settings.provider``. All driver options,
including the API key and the sender number, are one encrypted JSON object in
the ``secrets`` table. The shipped ``generic_http`` driver covers panels that
send one HTTP request with a URL template, parameters and a success check.
SMS is off by default.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlmodel import Session

from app.core.domain import DatabaseCredential
from app.core.errors import DbmonError
from app.models import SmsSetting
from app.services.secrets import SecretCipher, load_credential, save_credential

SECRET_NAME = "sms"
GENERIC_HTTP = "generic_http"
TIMEOUT_SECONDS = 10


class SmsError(DbmonError):
    code = "sms_error"


class SmsNotConfigured(SmsError):
    code = "sms_not_configured"


@dataclass(frozen=True, slots=True)
class SmsConfig:
    """The saved driver and its decrypted options."""

    driver: str
    options: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def provider(self) -> str:
        return self.driver


class SmsDriver(ABC):
    """The interface every SMS driver implements."""

    name: str

    @abstractmethod
    def send(self, config: SmsConfig, message: str) -> None:
        """Send one text message. Raise ``SmsError`` on failure."""


class UnconfiguredSmsProvider(SmsDriver):
    """Kept for callers from the earlier placeholder API."""

    name = "unconfigured"

    def send(self, config: SmsConfig, message: str) -> None:
        raise SmsNotConfigured("SMS is not configured. No driver is installed.")


def _render(value: object, context: dict[str, str]) -> str:
    text = str(value)
    try:
        return text.format_map(context)
    except (KeyError, ValueError, IndexError) as exc:
        raise SmsError(f"The SMS template cannot use this value: {text}") from exc


def _lookup(data: object, path: str) -> object:
    current = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            raise KeyError(part)
        current = current[part]
    return current


class GenericHttpSmsDriver(SmsDriver):
    """One configurable HTTP request, for any panel with a simple API."""

    name = GENERIC_HTTP

    def __init__(
        self,
        *,
        opener: Callable[..., Any] = urllib.request.urlopen,
        timeout: int = TIMEOUT_SECONDS,
    ) -> None:
        self._opener = opener
        self._timeout = timeout

    def send(self, config: SmsConfig, message: str) -> None:
        options = config.options
        url_template = str(options.get("url", "")).strip()
        if not url_template:
            raise SmsError("The SMS driver has no URL template.")
        method = str(options.get("method", "POST")).upper()
        if method not in {"GET", "POST"}:
            raise SmsError("The SMS method must be GET or POST.")
        context = {"message": message}
        for key, value in options.items():
            if isinstance(value, (str, int, float, bool)):
                context.setdefault(key, str(value))
        url = _render(url_template, context)
        params = options.get("params", {})
        if not isinstance(params, dict):
            raise SmsError("The SMS parameters must be a JSON object.")
        rendered = {str(key): _render(value, context) for key, value in params.items()}
        headers = {"User-Agent": "DBMON/1"}
        raw_headers = options.get("headers", {})
        if isinstance(raw_headers, dict):
            headers.update(
                {str(key): _render(value, context) for key, value in raw_headers.items()}
            )
        body_format = str(options.get("body_format", "form")).lower()
        data: bytes | None = None
        if method == "GET":
            if rendered:
                url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(rendered)}"
        elif body_format == "json":
            data = json.dumps(rendered).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        else:
            data = urllib.parse.urlencode(rendered).encode("utf-8")
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            timeout = int(options.get("timeout", self._timeout))
        except (TypeError, ValueError) as exc:
            raise SmsError("The SMS timeout must be a number.") from exc
        try:
            with self._opener(request, timeout=timeout) as response:
                status = int(getattr(response, "status", 200))
                raw = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raise SmsError(f"HTTP {exc.code} from the SMS panel.") from exc
        except OSError as exc:
            raise SmsError(f"SMS send failed: {type(exc).__name__}") from exc
        expected = options.get("success_status")
        if expected is not None:
            try:
                expected_status = int(expected)
            except (TypeError, ValueError) as exc:
                raise SmsError("The SMS success status must be a number.") from exc
            if expected_status != status:
                raise SmsError(f"HTTP {status} from the SMS panel.")
        if not 200 <= status < 300:
            raise SmsError(f"HTTP {status} from the SMS panel.")
        path = str(options.get("success_json_path", "")).strip()
        if path:
            try:
                payload = json.loads(raw)
                actual = _lookup(payload, path)
            except (ValueError, KeyError) as exc:
                raise SmsError("The SMS panel returned an unexpected success body.") from exc
            wanted = options.get("success_value")
            if wanted is not None and str(actual) != str(wanted):
                raise SmsError("The SMS panel reported a failed send.")
        contains = str(options.get("success_contains", "")).strip()
        if contains and contains not in raw:
            raise SmsError("The SMS panel reported a failed send.")


_DRIVERS: dict[str, SmsDriver] = {GENERIC_HTTP: GenericHttpSmsDriver()}


def provider_for(name: str) -> SmsDriver | None:
    """Return the driver for a saved name, or None when it is unknown."""
    return _DRIVERS.get(name.strip())


def _options_from_secret(session: Session, secret_id: int) -> dict[str, Any] | None:
    try:
        credential = load_credential(
            session, SecretCipher.from_environment(), secret_id
        )
        data = json.loads(credential.password)
    except (DbmonError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def load_config(session: Session) -> SmsConfig | None:
    """Return the saved SMS values, or None when SMS is off or unknown."""
    row = session.get(SmsSetting, 1)
    if row is None or provider_for(row.provider) is None:
        return None
    if row.credential_ref is None:
        return None
    options = _options_from_secret(session, row.credential_ref)
    if not options:
        return None
    return SmsConfig(driver=row.provider, options=options)


def save_config(
    session: Session,
    *,
    driver: str,
    credentials: dict[str, Any] | str | None,
    enabled: bool,
) -> SmsSetting:
    """Save the driver, one encrypted JSON options object and the toggle.

    An empty ``credentials`` keeps the stored object. Set a driver with no
    options to clear it.
    """
    row = session.get(SmsSetting, 1) or SmsSetting(id=1)
    name = driver.strip()
    options: dict[str, Any] | None = None
    if credentials not in (None, ""):
        if isinstance(credentials, str):
            try:
                parsed = json.loads(credentials)
            except ValueError as exc:
                raise SmsError("The SMS credentials must be valid JSON.") from exc
        else:
            parsed = credentials
        if not isinstance(parsed, dict):
            raise SmsError("The SMS credentials must be a JSON object.")
        options = parsed
    row.provider = name
    row.enabled = bool(enabled)
    row.account_id = ""
    row.from_number = ""
    if options is not None:
        stored = save_credential(
            session,
            SecretCipher.from_environment(),
            SECRET_NAME,
            DatabaseCredential(
                username=name,
                password=json.dumps(options, sort_keys=True, separators=(",", ":")),
            ),
        )
        row.credential_ref = stored.id
    if not name:
        row.credential_ref = None
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def send_test_message(session: Session, sender: SmsDriver | None = None) -> tuple[bool, str]:
    """Send one test SMS through the saved driver."""
    config = load_config(session)
    if config is None:
        return False, "SMS is not configured or disabled."
    driver = sender or provider_for(config.driver)
    if driver is None:
        return False, "The SMS driver is not installed."
    try:
        driver.send(config, "DBMON test message. SMS alerts are on.")
    except SmsError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - the panel must show a short reason
        return False, f"{type(exc).__name__}: {exc}"
    return True, "Test SMS sent."


__all__ = [
    "GENERIC_HTTP",
    "GenericHttpSmsDriver",
    "SmsConfig",
    "SmsDriver",
    "SmsError",
    "SmsNotConfigured",
    "UnconfiguredSmsProvider",
    "load_config",
    "provider_for",
    "save_config",
    "send_test_message",
]
