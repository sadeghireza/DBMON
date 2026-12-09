"""Read-only backup run endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session, select

from app.api.deps import get_session
from app.models import BackupRun
from app.schemas import RunRead

router = APIRouter(prefix="/api/runs", tags=["runs"])


@router.get("", response_model=list[RunRead])
def list_runs(
    job_id: int | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    session: Session = Depends(get_session),
) -> list[BackupRun]:
    """List recent runs, newest first."""
    statement = select(BackupRun).order_by(BackupRun.started_at.desc()).limit(limit)
    if job_id is not None:
        statement = statement.where(BackupRun.job_id == job_id)
    if status is not None:
        statement = statement.where(BackupRun.status == status)
    return list(session.exec(statement).all())
