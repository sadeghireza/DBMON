"""Telegram alert settings. The token and chat id are write-only."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from app.api.deps import enforce_route_permission, get_app_settings, get_session
from app.api.validation import field_error
from app.config import Settings
from app.models import TelegramSetting
from app.schemas import TelegramRead, TelegramUpdate, TestResult
from app.services.audit import actor_from_request, audit_changes, model_values
from app.services.telegram import load_config, save_config, send_test_message

router = APIRouter(
    prefix="/api/settings/telegram",
    tags=["settings"],
    dependencies=[Depends(enforce_route_permission)],
)


@router.get("", response_model=TelegramRead)
def read_telegram(session: Session = Depends(get_session)) -> TelegramRead:
    """Say whether alerts are configured. Never return the values."""
    row = session.get(TelegramSetting, 1)
    configured = load_config(session) is not None
    return TelegramRead(configured=configured, enabled=bool(row and row.enabled))


@router.put("", response_model=TelegramRead)
def write_telegram(
    payload: TelegramUpdate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Save the bot token and chat id as one encrypted secret."""
    token = (payload.bot_token or "").strip()
    chat_id = (payload.chat_id or "").strip()
    row = session.get(TelegramSetting, 1)
    if not token and not (row and row.credential_ref is not None):
        return field_error(400, "bot_token", "A bot token is required.")
    if not chat_id and not (row and row.credential_ref is not None):
        return field_error(400, "chat_id", "A chat id is required.")
    if token and not chat_id:
        return field_error(400, "chat_id", "A chat id is required with a new token.")
    before = model_values(row, ("enabled",)) if row is not None else {}
    if token:
        row = save_config(session, token=token, chat_id=chat_id, enabled=payload.enabled)
    elif row is not None:
        row.enabled = payload.enabled
        session.add(row)
        session.commit()
    after = model_values(row, ("enabled",)) if row is not None else {}
    if token:
        before.update({"bot_token": "set", "chat_id": "set"})
        after.update({"bot_token": token, "chat_id": chat_id})
    audit_changes(
        session,
        action="update",
        entity_type="notification channel",
        entity_id=1,
        entity_name="telegram",
        before=before,
        after=after,
        secret_fields={"bot_token", "chat_id"},
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return TelegramRead(
        configured=load_config(session) is not None,
        enabled=bool(row and row.enabled),
    )


@router.post("/test", response_model=TestResult)
def test_telegram(session: Session = Depends(get_session)) -> TestResult:
    """Send one test message to the saved chat."""
    ok, message = send_test_message(session)
    return TestResult(ok=ok, message=message)
