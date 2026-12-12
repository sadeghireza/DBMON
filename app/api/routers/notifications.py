"""Email, webhook and SMS alert settings. Secrets are write-only."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from app.api.deps import enforce_route_permission, get_app_settings, get_session
from app.api.validation import field_error, field_errors
from app.config import Settings
from app.models import EmailSetting, SmsSetting, WebhookSetting
from app.schemas import (
    EmailRead,
    EmailUpdate,
    SmsRead,
    SmsUpdate,
    TestResult,
    WebhookRead,
    WebhookUpdate,
)
from app.services.audit import actor_from_request, audit_changes, model_values
from app.services.email_alert import (
    load_config as load_email_config,
)
from app.services.email_alert import (
    save_config as save_email_config,
)
from app.services.email_alert import send_test_email
from app.services.sms_alert import SmsError, provider_for
from app.services.sms_alert import (
    load_config as load_sms_config,
)
from app.services.sms_alert import (
    save_config as save_sms_config,
)
from app.services.sms_alert import send_test_message as send_test_sms
from app.services.webhook_alert import (
    load_config as load_webhook_config,
)
from app.services.webhook_alert import (
    save_config as save_webhook_config,
)
from app.services.webhook_alert import send_test_webhook

router = APIRouter(
    prefix="/api/settings",
    tags=["settings"],
    dependencies=[Depends(enforce_route_permission)],
)
EMAIL_FIELDS = ("host", "port", "username", "from_address", "to_address", "use_tls", "enabled")
WEBHOOK_FIELDS = ("url", "enabled")
SMS_FIELDS = ("provider", "enabled")


def email_read(session: Session) -> EmailRead:
    row = session.get(EmailSetting, 1)
    return EmailRead(
        configured=load_email_config(session) is not None,
        enabled=bool(row.enabled) if row else True,
        host=row.host if row else "",
        port=row.port if row else 587,
        username=row.username if row else "",
        from_address=row.from_address if row else "",
        to_address=row.to_address if row else "",
        use_tls=row.use_tls if row else True,
        password_set=bool(row and row.credential_ref is not None),
    )


@router.get("/email", response_model=EmailRead)
def read_email(session: Session = Depends(get_session)) -> EmailRead:
    """Return SMTP settings without the password."""
    return email_read(session)


@router.put("/email", response_model=EmailRead)
def write_email(
    payload: EmailUpdate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Save SMTP settings. An empty password keeps the stored one."""
    errors: dict[str, str] = {}
    host = payload.host.strip()
    from_address = payload.from_address.strip()
    to_address = payload.to_address.strip()
    if not host:
        errors["host"] = "An SMTP host is required."
    if not from_address:
        errors["from_address"] = "A from address is required."
    if not to_address:
        errors["to_address"] = "A to address is required."
    row = session.get(EmailSetting, 1)
    has_password = bool(row and row.credential_ref is not None)
    if payload.username.strip() and not payload.password and not has_password:
        errors["password"] = "A password is required with a user name."
    if errors:
        return field_errors(400, errors)
    before = model_values(row, EMAIL_FIELDS) if row is not None else {}
    save_email_config(
        session,
        host=host,
        port=payload.port,
        username=payload.username.strip(),
        from_address=from_address,
        to_address=to_address,
        use_tls=payload.use_tls,
        enabled=payload.enabled,
        password=(payload.password or None),
    )
    current = session.get(EmailSetting, 1)
    after = model_values(current, EMAIL_FIELDS) if current is not None else {}
    if payload.password:
        before["password"] = "set"
        after["password"] = payload.password
    audit_changes(
        session,
        action="update",
        entity_type="notification channel",
        entity_id=1,
        entity_name="email",
        before=before,
        after=after,
        secret_fields={"password"},
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return email_read(session)


@router.post("/email/test", response_model=TestResult)
def test_email(session: Session = Depends(get_session)) -> TestResult:
    """Send one test email with the saved settings."""
    ok, message = send_test_email(session)
    return TestResult(ok=ok, message=message)


def webhook_read(session: Session) -> WebhookRead:
    row = session.get(WebhookSetting, 1)
    return WebhookRead(
        configured=load_webhook_config(session) is not None,
        enabled=bool(row.enabled) if row else True,
        url=row.url if row else "",
        secret_set=bool(row and row.credential_ref is not None),
    )


@router.get("/webhook", response_model=WebhookRead)
def read_webhook(session: Session = Depends(get_session)) -> WebhookRead:
    """Return the webhook settings without the shared secret."""
    return webhook_read(session)


@router.put("/webhook", response_model=WebhookRead)
def write_webhook(
    payload: WebhookUpdate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Save the URL and a new shared secret when one is given."""
    url = payload.url.strip()
    if url and not url.startswith(("http://", "https://")):
        return field_error(400, "url", "The URL must start with http:// or https://.")
    row = session.get(WebhookSetting, 1)
    before = model_values(row, WEBHOOK_FIELDS) if row is not None else {}
    save_webhook_config(
        session,
        url=url,
        enabled=payload.enabled,
        secret=payload.secret if payload.secret is not None else None,
    )
    current = session.get(WebhookSetting, 1)
    after = model_values(current, WEBHOOK_FIELDS) if current is not None else {}
    if payload.secret is not None:
        before["secret"] = "set"
        after["secret"] = payload.secret
    audit_changes(
        session,
        action="update",
        entity_type="notification channel",
        entity_id=1,
        entity_name="webhook",
        before=before,
        after=after,
        secret_fields={"secret"},
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return webhook_read(session)


@router.post("/webhook/test", response_model=TestResult)
def test_webhook(session: Session = Depends(get_session)) -> TestResult:
    """Post one test event with the saved settings."""
    ok, message = send_test_webhook(session)
    return TestResult(ok=ok, message=message)


def sms_read(session: Session) -> SmsRead:
    row = session.get(SmsSetting, 1)
    driver = row.provider if row else ""
    return SmsRead(
        configured=load_sms_config(session) is not None,
        enabled=bool(row and row.enabled),
        driver=driver,
        provider=driver,
        secret_set=bool(row and row.credential_ref is not None),
    )


@router.get("/sms", response_model=SmsRead)
def read_sms(session: Session = Depends(get_session)) -> SmsRead:
    """Return the SMS driver and status. The JSON blob is never returned."""
    return sms_read(session)


@router.put("/sms", response_model=SmsRead)
def write_sms(
    payload: SmsUpdate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Save the SMS driver and one encrypted JSON credentials object."""
    row = session.get(SmsSetting, 1)
    driver = (payload.driver or payload.provider or "").strip()
    has_secret = bool(row and row.credential_ref is not None)
    if driver and provider_for(driver) is None:
        return field_error(400, "driver", "This SMS driver is not installed.")
    if driver and not has_secret and payload.credentials in (None, ""):
        return field_error(400, "credentials", "The driver credentials are required.")
    before = model_values(row, SMS_FIELDS) if row is not None else {}
    if has_secret:
        before["credentials"] = "set"
    try:
        save_sms_config(
            session,
            driver=driver,
            credentials=payload.credentials,
            enabled=payload.enabled,
        )
    except SmsError as exc:
        return field_error(400, "credentials", str(exc))
    current = session.get(SmsSetting, 1)
    after = model_values(current, SMS_FIELDS) if current is not None else {}
    if payload.credentials not in (None, ""):
        after["credentials"] = "changed"
    audit_changes(
        session,
        action="update",
        entity_type="notification channel",
        entity_id=1,
        entity_name="sms",
        before=before,
        after=after,
        secret_fields={"credentials"},
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return sms_read(session)


@router.post("/sms/test", response_model=TestResult)
def test_sms(session: Session = Depends(get_session)) -> TestResult:
    """Send one test SMS with the saved driver."""
    ok, message = send_test_sms(session)
    return TestResult(ok=ok, message=message)
