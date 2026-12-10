"""Backup job settings: list, create, edit, delete, run now and preview."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.api.deps import get_app_settings, get_session
from app.api.validation import field_error, field_errors
from app.config import Settings
from app.core.schedule import CronExpression, InvalidCron, next_runs
from app.models import Agent, BackupJob, BackupRun, Destination, Server
from app.schemas import (
    JobCreate,
    JobRead,
    JobRemoteUpdate,
    JobUpdate,
    RunRead,
    SchedulePreview,
)
from app.services.manual_run import JobAlreadyRunning, run_job_now

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def to_read(session: Session, row: BackupJob) -> JobRead:
    """Convert a row and its server names for the panel."""
    server = session.get(Server, row.server_id)
    agent = session.get(Agent, row.agent_id) if row.agent_id else None
    return JobRead(
        id=row.id or 0,
        name=row.name,
        server_id=row.server_id,
        server_name=server.name if server else "",
        server_database=server.database if server else "",
        agent_id=row.agent_id,
        agent_name=agent.name if agent else "",
        schedule_cron=row.schedule_cron,
        timezone=row.timezone,
        storage_target=row.storage_target,
        remote_destination_id=row.remote_destination_id,
        retention_days=row.retention_days,
        retention_copies=row.retention_copies,
        keep_daily=row.keep_daily,
        keep_weekly=row.keep_weekly,
        keep_monthly=row.keep_monthly,
        enabled=row.enabled,
        created_at=row.created_at,
    )


def _name_taken(session: Session, name: str, *, exclude_id: int | None = None) -> bool:
    row = session.exec(select(BackupJob).where(BackupJob.name == name)).first()
    return row is not None and row.id != exclude_id


def _validate(
    session: Session,
    payload: JobCreate | JobUpdate,
    *,
    exclude_id: int | None = None,
) -> dict[str, str]:
    """Return one message per invalid field."""
    errors: dict[str, str] = {}
    name = payload.name.strip()
    if not name:
        errors["name"] = "A job name is required."
    elif _name_taken(session, name, exclude_id=exclude_id):
        errors["name"] = "A job with this name already exists."
    if session.get(Server, payload.server_id) is None:
        errors["server_id"] = "Choose a registered server."
    try:
        CronExpression.parse(payload.schedule_cron)
    except InvalidCron as exc:
        errors["schedule_cron"] = f"Invalid cron expression: {exc}"
    try:
        ZoneInfo(payload.timezone)
    except (KeyError, ValueError):
        errors["timezone"] = f"Unknown timezone: {payload.timezone}."
    if not payload.storage_target.strip():
        errors["storage_target"] = "Choose a storage destination."
    if payload.agent_id is not None:
        agent = session.get(Agent, payload.agent_id)
        if agent is None or agent.revoked:
            errors["agent_id"] = "Choose a live agent."
    if payload.remote_destination_id is not None:
        destination = session.get(Destination, payload.remote_destination_id)
        if destination is None:
            errors["remote_destination_id"] = "That destination does not exist."
    if payload.keep_daily == 0 and payload.keep_weekly == 0 and payload.keep_monthly == 0:
        errors["keep_daily"] = "Keep at least one retention bucket."
    return errors


def _apply(row: BackupJob, payload: JobCreate | JobUpdate) -> None:
    row.name = payload.name.strip()
    row.server_id = payload.server_id
    row.agent_id = payload.agent_id
    row.schedule_cron = payload.schedule_cron.strip()
    row.timezone = payload.timezone
    row.storage_target = payload.storage_target.strip()
    row.remote_destination_id = payload.remote_destination_id
    row.retention_days = payload.retention_days
    row.retention_copies = payload.retention_copies
    row.keep_daily = payload.keep_daily
    row.keep_weekly = payload.keep_weekly
    row.keep_monthly = payload.keep_monthly
    row.enabled = payload.enabled


@router.get("", response_model=list[JobRead])
def list_jobs(session: Session = Depends(get_session)) -> list[JobRead]:
    """List jobs with their server names."""
    rows = session.exec(select(BackupJob).order_by(BackupJob.name)).all()
    return [to_read(session, row) for row in rows]


@router.get("/preview", response_model=SchedulePreview)
def preview_schedule(
    cron: str,
    timezone: str = "Asia/Tehran",
) -> SchedulePreview:
    """Return the next three run times for a cron expression."""
    try:
        zone = ZoneInfo(timezone)
    except (KeyError, ValueError):
        raise HTTPException(status_code=400, detail=f"Unknown timezone: {timezone}.") from None
    try:
        runs = next_runs(cron, datetime.now(zone), count=3)
    except InvalidCron as exc:
        raise HTTPException(status_code=400, detail=f"Invalid cron expression: {exc}") from exc
    return SchedulePreview(next_runs=runs, timezone=timezone)


@router.post("", response_model=JobRead, status_code=201)
def create_job(
    payload: JobCreate,
    session: Session = Depends(get_session),
):
    """Create one scheduled backup job."""
    errors = _validate(session, payload)
    if errors:
        return field_errors(400, errors)
    row = BackupJob(
        name=payload.name.strip(),
        server_id=payload.server_id,
        schedule_cron=payload.schedule_cron.strip(),
        storage_target=payload.storage_target.strip(),
    )
    _apply(row, payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    return to_read(session, row)


@router.put("/{job_id}", response_model=JobRead)
def update_job(
    job_id: int,
    payload: JobUpdate,
    session: Session = Depends(get_session),
):
    """Edit a job. A bad cron is refused and nothing is saved."""
    row = session.get(BackupJob, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    errors = _validate(session, payload, exclude_id=job_id)
    if errors:
        return field_errors(400, errors)
    _apply(row, payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    return to_read(session, row)


@router.delete("/{job_id}", status_code=204)
def delete_job(job_id: int, session: Session = Depends(get_session)):
    """Delete a job that has no runs. Keep the history of a used job."""
    row = session.get(BackupJob, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    run = session.exec(select(BackupRun).where(BackupRun.job_id == job_id)).first()
    if run is not None:
        return field_error(
            409,
            "job",
            f"Job '{row.name}' has runs. Disable it instead to keep the history.",
        )
    session.delete(row)
    session.commit()
    return None


@router.post("/{job_id}/run", response_model=RunRead)
def run_now(
    job_id: int,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Run a job now, with the same lock the scheduler uses."""
    job = session.get(BackupJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.agent_id is not None:
        return field_error(409, "job", "This job runs on its agent. Use the agent poll.")
    try:
        return to_run_read(session, *run_job_now(session, job, settings, actor="panel"))
    except JobAlreadyRunning as exc:
        return field_error(409, "job", str(exc))


def to_run_read(session: Session, run: BackupRun, outcome=None) -> RunRead:
    """Convert one run row and add the job name."""
    job = session.get(BackupJob, run.job_id)
    return RunRead(
        id=run.id or 0,
        job_id=run.job_id,
        job_name=job.name if job else "",
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
        size_bytes=run.size_bytes,
        sha256=run.sha256,
        artifact_path=run.artifact_path,
        remote_status=run.remote_status,
        restore_test_status=run.restore_test_status,
        restore_tested_at=run.restore_tested_at,
        log_path=run.log_path,
        error=run.error,
    )


@router.put("/{job_id}/remote", response_model=JobRead)
def set_remote_destination(
    job_id: int,
    payload: JobRemoteUpdate,
    session: Session = Depends(get_session),
):
    """Pick one saved destination for a job, or clear it."""
    job = session.get(BackupJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if payload.remote_destination_id is not None:
        destination = session.get(Destination, payload.remote_destination_id)
        if destination is None:
            return field_error(
                400, "remote_destination_id", "That destination does not exist."
            )
        job.remote_destination_id = destination.id
        job.remote_target = None
    else:
        job.remote_destination_id = None
    session.add(job)
    session.commit()
    session.refresh(job)
    return to_read(session, job)
