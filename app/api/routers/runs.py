"""Read-only backup run endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, select

from app.adapters.storage.factory import build_storage
from app.api.deps import get_app_settings, get_session
from app.config import Settings
from app.core.errors import DbmonError
from app.models import BackupJob, BackupRun
from app.schemas import RunHealthRead, RunRead
from app.services.destinations import job_remote_storage
from app.services.run_health import run_health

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


@router.get("/{run_id}/checks", response_model=RunHealthRead)
def check_run(
    run_id: int,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Check the local copy, the manifest and the remote copy of one run."""
    run = session.get(BackupRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    job = session.get(BackupJob, run.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    local = build_storage(job.storage_target, settings)
    try:
        remote = job_remote_storage(session, job, settings)
    except DbmonError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    local_state, remote_state, manifest, detail = run_health(run, local, remote)
    return RunHealthRead(
        run_id=run.id or 0,
        local=local_state,
        remote=remote_state,
        manifest=manifest,
        detail=detail,
    )
