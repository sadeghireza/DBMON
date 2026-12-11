"""Create and finish backup run rows."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session

from app.core.enums import RunStatus
from app.models import BackupJob, BackupRun
from app.services.backup import BackupOutcome


def log_path_for(log_dir: Path, job_name: str, started_at: datetime) -> Path:
    """Return the log file path for one run."""
    return log_dir / f"{job_name}-{started_at:%Y%m%dT%H%M%SZ}.log"


def start_run(
    session: Session,
    job: BackupJob,
    *,
    log_path: Path,
    started_at: datetime | None = None,
) -> BackupRun:
    """Insert a running run row and commit it."""
    if job.id is None:
        raise ValueError("The job has no database id.")
    moment = started_at or datetime.now(UTC)
    run = BackupRun(
        job_id=job.id,
        status=RunStatus.RUNNING.value,
        started_at=moment,
        log_path=str(log_path),
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def finish_run(session: Session, run: BackupRun, outcome: BackupOutcome) -> BackupRun:
    """Copy a terminal outcome onto the run row."""
    run.status = outcome.status.value
    run.finished_at = outcome.finished_at
    run.size_bytes = outcome.size_bytes
    run.sha256 = outcome.sha256
    run.artifact_path = outcome.artifact_path
    run.manifest_path = outcome.manifest_path
    run.remote_target = outcome.remote_target
    run.remote_artifact_path = outcome.remote_artifact_path
    run.remote_manifest_path = outcome.remote_manifest_path
    run.remote_status = outcome.remote_status
    run.error = outcome.error
    run.details = outcome.details
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


__all__ = ["finish_run", "log_path_for", "start_run"]
