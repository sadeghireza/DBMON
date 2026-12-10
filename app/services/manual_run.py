"""Run one backup job from the panel, guarded by the same job lock."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session

from app.config import Settings
from app.core.enums import RunStatus
from app.core.errors import DbmonError
from app.models import BackupJob, BackupRun
from app.services.alerts import notify_run_failure
from app.services.backup import BackupOutcome, run_backup
from app.services.chains import chain_problem
from app.services.locks import JobLockManager
from app.services.retention import apply_retention
from app.services.runs import finish_run, log_path_for, start_run
from app.services.runtime import load_execution

LOCK_GRACE_SECONDS = 600


class JobAlreadyRunning(DbmonError):
    """Another process holds the lock for this job."""


def run_job_now(
    session: Session,
    job: BackupJob,
    settings: Settings,
    *,
    actor: str = "panel",
) -> tuple[BackupRun, BackupOutcome]:
    """Run one job synchronously and return its saved row and outcome."""
    if job.id is None:
        raise ValueError("The job has no database id.")
    problem = chain_problem(session, job)
    if problem:
        raise JobAlreadyRunning(problem)
    started = datetime.now(UTC)
    lock = JobLockManager(session, settings.command_timeout_seconds + LOCK_GRACE_SECONDS)
    if not lock.acquire(job.id, actor, started):
        raise JobAlreadyRunning(f"Job '{job.name}' is already running.")
    try:
        log_path = log_path_for(Path(settings.log_dir), job.name, started)
        run = start_run(session, job, log_path=log_path, started_at=started)
        try:
            execution = load_execution(session, job, settings)
            outcome = run_backup(
                job=execution.job,
                server=execution.server,
                credential=execution.credential,
                adapter=execution.adapter,
                storage=execution.storage,
                workdir=Path(settings.workdir) / job.name,
                log_path=log_path,
                run_id=run.id or 0,
                job_id=job.id,
                remote=execution.remote,
            )
        except Exception as exc:
            outcome = BackupOutcome(
                status=RunStatus.FAILED,
                started_at=started,
                finished_at=datetime.now(UTC),
                error=f"{type(exc).__name__}: {exc}",
            )
        finish_run(session, run, outcome)
        notify_run_failure(
            session,
            run=run,
            job=job,
            remote_failed=outcome.remote_status == "failed",
        )
        if outcome.status in {RunStatus.VERIFIED, RunStatus.VERIFIED_REMOTE}:
            with contextlib.suppress(Exception):
                apply_retention(session, job, actor=actor, settings=settings)
        return run, outcome
    finally:
        lock.release(job.id, actor)


__all__ = ["JobAlreadyRunning", "run_job_now"]
