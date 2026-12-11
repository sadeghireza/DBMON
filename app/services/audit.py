"""Append-only audit records.

The operational ``audit_events`` table stays for the scheduler. The admin
audit log is field-level: one row for each changed field. No update or delete
function exists for either table.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.models import AuditEvent, AuditLog, utcnow
from app.services.secrets import MASK

SECRET_HINTS = ("password", "secret", "token", "credential", "api_key", "totp")


@dataclass(frozen=True, slots=True)
class AuditActor:
    user_id: int | None = None
    username: str = ""
    client_ip: str = ""


def mask_audit_value(field_name: str, value: object) -> str | None:
    """Return a safe string for one audit value."""
    if value is None:
        return None
    text = str(value)
    lowered = field_name.lower()
    if any(hint in lowered for hint in SECRET_HINTS):
        return MASK if text else ""
    return text


def actor_from_request(request) -> AuditActor:
    """Read the authenticated actor that the security middleware set."""
    return AuditActor(
        user_id=getattr(request.state, "user_id", None)
        or getattr(request.state, "admin_id", None),
        username=getattr(request.state, "admin", ""),
        client_ip=getattr(request.state, "client_ip", ""),
    )


def _local(moment: datetime, timezone: str) -> tuple[datetime, str]:
    zone = ZoneInfo(timezone)
    utc_moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    return utc_moment.astimezone(zone), timezone


def record_audit(
    session: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: int | None = None,
    entity_name: str = "",
    field_name: str = "",
    old_value: str | None = None,
    new_value: str | None = None,
    actor: AuditActor | None = None,
    timezone: str = "Asia/Tehran",
    commit: bool = True,
) -> AuditLog:
    """Write one field-level audit row."""
    who = actor or AuditActor()
    moment = utcnow()
    local, zone = _local(moment, timezone)
    row = AuditLog(
        occurred_at=moment,
        local_time=local,
        timezone=zone,
        user_id=who.user_id,
        username=who.username,
        client_ip=who.client_ip,
        action=action[:40],
        entity_type=entity_type[:40],
        entity_id=entity_id,
        entity_name=entity_name[:200],
        field_name=field_name[:100],
        old_value=old_value,
        new_value=new_value,
    )
    session.add(row)
    if commit:
        session.commit()
        session.refresh(row)
    return row


def model_values(row: object, fields: Iterable[str]) -> dict[str, Any]:
    """Return a small field snapshot for an audit comparison."""
    return {field: getattr(row, field, None) for field in fields}


def audit_changes(
    session: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: int | None,
    entity_name: str,
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    secret_fields: Iterable[str] = (),
    actor: AuditActor | None = None,
    timezone: str = "Asia/Tehran",
    commit: bool = True,
) -> list[AuditLog]:
    """Write one row for each field whose value changed."""
    old_values = before or {}
    new_values = after or {}
    secrets = set(secret_fields)
    rows: list[AuditLog] = []
    for field in sorted(set(old_values) | set(new_values)):
        old = old_values.get(field)
        new = new_values.get(field)
        if old == new:
            continue
        if field in secrets:
            old_text = MASK if old not in (None, "") else ""
            new_text = MASK if new not in (None, "") else ""
        else:
            old_text = mask_audit_value(field, old)
            new_text = mask_audit_value(field, new)
        rows.append(
            record_audit(
                session,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                entity_name=entity_name,
                field_name=field,
                old_value=old_text,
                new_value=new_text,
                actor=actor,
                timezone=timezone,
                commit=False,
            )
        )
    if commit:
        session.commit()
        for row in rows:
            session.refresh(row)
    return rows


def audit_filter(
    *,
    username: str | None = None,
    entity_type: str | None = None,
    action: str | None = None,
    entity_id: int | None = None,
    search: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
):
    """Build the common filter for the read and CSV endpoints."""
    from sqlmodel import col

    statement = select(AuditLog)
    if username:
        statement = statement.where(AuditLog.username == username)
    if entity_type:
        statement = statement.where(AuditLog.entity_type == entity_type)
    if action:
        statement = statement.where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    if search:
        statement = statement.where(col(AuditLog.entity_name).contains(search))
    if date_from:
        start = datetime.combine(date_from, time.min, tzinfo=UTC)
        statement = statement.where(AuditLog.occurred_at >= start)
    if date_to:
        end = datetime.combine(date_to, time.max, tzinfo=UTC)
        statement = statement.where(AuditLog.occurred_at <= end)
    return statement


def record_event(
    session: Session,
    *,
    kind: str,
    actor: str,
    message: str,
    job_id: int | None = None,
    run_id: int | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    """Write one operational audit row and commit it."""
    event = AuditEvent(
        kind=kind,
        actor=actor,
        message=message,
        job_id=job_id,
        run_id=run_id,
        details=json.dumps(details, sort_keys=True) if details else None,
        created_at=utcnow(),
    )
    session.add(event)
    session.commit()
    session.refresh(event)
    return event


__all__ = [
    "AuditActor",
    "actor_from_request",
    "audit_changes",
    "audit_filter",
    "mask_audit_value",
    "model_values",
    "record_audit",
    "record_event",
]
