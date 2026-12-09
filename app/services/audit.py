"""Append-only audit records."""

from __future__ import annotations

import json
from typing import Any

from sqlmodel import Session

from app.models import AuditEvent, utcnow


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
    """Write one audit row and commit it.

    A commit per event keeps the audit trail even when a later step fails.
    """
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


__all__ = ["record_event"]
