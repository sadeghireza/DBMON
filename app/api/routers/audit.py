"""Read-only audit log endpoints with filters and CSV export."""

from __future__ import annotations

import csv
import io
from datetime import date

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import func
from sqlmodel import Session, select

from app.api.deps import enforce_route_permission, get_session
from app.models import AuditLog
from app.schemas import AuditOptions, AuditPage, AuditRead
from app.services.audit import audit_filter

router = APIRouter(
    prefix="/api/audit",
    tags=["audit"],
    dependencies=[Depends(enforce_route_permission)],
)


def _filters(
    username: str | None,
    entity_type: str | None,
    action: str | None,
    entity_id: int | None,
    search: str | None,
    date_from: date | None,
    date_to: date | None,
):
    return audit_filter(
        username=username,
        entity_type=entity_type,
        action=action,
        entity_id=entity_id,
        search=search,
        date_from=date_from,
        date_to=date_to,
    )


def _read(row: AuditLog) -> AuditRead:
    return AuditRead(
        id=row.id or 0,
        occurred_at=row.occurred_at,
        local_time=row.local_time,
        timezone=row.timezone,
        user_id=row.user_id,
        username=row.username,
        client_ip=row.client_ip,
        action=row.action,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        entity_name=row.entity_name,
        field_name=row.field_name,
        old_value=row.old_value,
        new_value=row.new_value,
    )


@router.get("", response_model=AuditPage)
def list_audit(
    username: str | None = Query(default=None, max_length=100),
    entity_type: str | None = Query(default=None, max_length=60),
    action: str | None = Query(default=None, max_length=40),
    entity_id: int | None = None,
    search: str | None = Query(default=None, max_length=200),
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=500),
    session: Session = Depends(get_session),
) -> AuditPage:
    """List audit rows, newest first, one page at a time."""
    statement = _filters(username, entity_type, action, entity_id, search, date_from, date_to)
    total = session.exec(
        select(func.count()).select_from(statement.subquery())
    ).one()
    rows = session.exec(
        statement.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return AuditPage(
        items=[_read(row) for row in rows],
        total=int(total),
        page=page,
        page_size=page_size,
    )


@router.get("/options", response_model=AuditOptions)
def audit_options(session: Session = Depends(get_session)) -> AuditOptions:
    """Return the values that the filter selects can offer."""
    users = session.exec(select(AuditLog.username).distinct().order_by(AuditLog.username)).all()
    actions = session.exec(select(AuditLog.action).distinct().order_by(AuditLog.action)).all()
    entities = session.exec(
        select(AuditLog.entity_type).distinct().order_by(AuditLog.entity_type)
    ).all()
    return AuditOptions(
        users=[value for value in users if value],
        actions=[value for value in actions if value],
        entity_types=[value for value in entities if value],
    )


@router.get("/export.csv")
def export_audit(
    username: str | None = Query(default=None, max_length=100),
    entity_type: str | None = Query(default=None, max_length=60),
    action: str | None = Query(default=None, max_length=40),
    entity_id: int | None = None,
    search: str | None = Query(default=None, max_length=200),
    date_from: date | None = None,
    date_to: date | None = None,
    session: Session = Depends(get_session),
) -> Response:
    """Export the filtered audit rows as CSV. Secret values stay masked."""
    rows = session.exec(
        _filters(username, entity_type, action, entity_id, search, date_from, date_to)
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
    ).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "id",
            "time_utc",
            "local_time",
            "timezone",
            "user_id",
            "username",
            "client_ip",
            "action",
            "entity_type",
            "entity_id",
            "entity_name",
            "field_name",
            "old_value",
            "new_value",
        ]
    )
    for row in rows:
        writer.writerow(
            [
                row.id,
                row.occurred_at.isoformat() if row.occurred_at else "",
                row.local_time.isoformat() if row.local_time else "",
                row.timezone,
                row.user_id or "",
                row.username,
                row.client_ip,
                row.action,
                row.entity_type,
                row.entity_id or "",
                row.entity_name,
                row.field_name,
                row.old_value or "",
                row.new_value or "",
            ]
        )
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=dbmon-audit.csv"},
    )


__all__ = ["router"]
