"""Scheduler daemon.

Every tick asks each enabled job whether its cron expression fired in the
job timezone. The daemon runs at most one backup per job at a time, using a
database lock row. A missed occurrence is caught up once when it is younger
than the configured limit; older misses are recorded and skipped.
"""

from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.config import Settings, get_settings
from app.core.domain import (
    BackupJobSpec,
)
from app.core.enums import RunStatus
from app.core.schedule import is_due, latest_occurrence
from app.db import create_db_engine, create_tables, session_factory
from app.models import BackupJob, JobSchedule
from app.services.alerts import notify_run_failure, notify_schedule_missed
from app.services.audit import record_event
from app.services.backup import BackupOutcome, run_backup
from app.services.chains import chain_problem
from app.services.locks import DEFAULT_LEASE_SECONDS, JobLockManager
from app.services.notifier import NotificationEvent, NotifierRegistry, outcome_event
from app.services.retention import apply_retention
from app.services.runs import finish_run, log_path_for, start_run
from app.services.runtime import JobExecution, load_execution

logger = logging.getLogger("dbmon.scheduler")

DEFAULT_INTERVAL_SECONDS = 30
DEFAULT_MAX_MISS_HOURS = 6.0
CATCH_UP_MIN_AGE_SECONDS = 120.0


def _default_owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


@dataclass(frozen=True, slots=True)
class SchedulerOptions:
    """Runtime settings for the daemon."""

    interval_seconds: int = DEFAULT_INTERVAL_SECONDS
    max_miss_hours: float = DEFAULT_MAX_MISS_HOURS
    lock_lease_seconds: int = DEFAULT_LEASE_SECONDS
    owner: str = field(default_factory=_default_owner)


@dataclass(frozen=True, slots=True)
class DueDecision:
    """Result of comparing a job schedule with the current time."""

    kind: str  # "not_due", "run" or "missed"
    occurrence: datetime | None = None
    age_seconds: float = 0.0

    @property
    def should_run(self) -> bool:
        return self.kind == "run"


def _aware_utc(moment: datetime) -> datetime:
    """Treat a naive database value as UTC."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def decide_job_run(
    *,
    cron: str,
    timezone_name: str,
    last_due_at: datetime | None,
    created_at: datetime,
    now: datetime,
    max_miss_hours: float = DEFAULT_MAX_MISS_HOURS,
) -> DueDecision:
    """Decide whether a job should run today.

    Only the latest missed occurrence is considered, so a long outage never
    starts a backlog of backups.
    """
    zone = ZoneInfo(timezone_name)
    moment = _aware_utc(now)
    occurrence = latest_occurrence(cron, moment.astimezone(zone)).astimezone(UTC)
    reference = _aware_utc(last_due_at or created_at)
    if occurrence <= reference:
        return DueDecision(kind="not_due")
    age = (moment - occurrence).total_seconds()
    if age > max_miss_hours * 3600:
        return DueDecision(kind="missed", occurrence=occurrence, age_seconds=age)
    return DueDecision(kind="run", occurrence=occurrence, age_seconds=age)


def select_due_jobs(
    jobs: Iterable[BackupJobSpec],
    last_runs: Mapping[str, datetime],
    now: datetime,
) -> list[BackupJobSpec]:
    """Return enabled jobs whose cron expression has fired since their last run."""
    due: list[BackupJobSpec] = []
    for job in jobs:
        if not job.enabled:
            continue
        if is_due(job.schedule_cron, last_runs.get(job.name), now):
            due.append(job)
    return due


class JobSource(Protocol):
    def list_jobs(self) -> list[BackupJobSpec]: ...

    def last_run_at(self, job_name: str) -> datetime | None: ...


class SchedulerService:
    """Select due jobs from a read-only source. Kept for the piece 1 API."""

    def __init__(self, source: JobSource) -> None:
        self._source = source

    def tick(self, now: datetime | None = None) -> list[BackupJobSpec]:
        moment = now or datetime.now(UTC)
        jobs = self._source.list_jobs()
        last_runs = {
            job.name: value
            for job in jobs
            if (value := self._source.last_run_at(job.name)) is not None
        }
        return select_due_jobs(jobs, last_runs, moment)


@dataclass
class TickReport:
    """Summary of one scheduler tick."""

    runs: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    locked: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


ExecutionFactory = Callable[[Session, BackupJob, Settings], JobExecution]
BackupRunner = Callable[..., BackupOutcome]


class SchedulerDaemon:
    """Run due backups in a loop. One instance per systemd service."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        settings: Settings,
        *,
        options: SchedulerOptions | None = None,
        notifier: NotifierRegistry | None = None,
        execution_factory: ExecutionFactory = load_execution,
        backup_runner: BackupRunner = run_backup,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._options = options or SchedulerOptions()
        self._notifier = notifier or NotifierRegistry()
        self._execution_factory = execution_factory
        self._backup_runner = backup_runner
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep

    @property
    def options(self) -> SchedulerOptions:
        return self._options

    def tick(self, now: datetime | None = None) -> TickReport:
        """Handle every enabled job once."""
        moment = _aware_utc(now or self._clock())
        report = TickReport()
        with self._session_factory() as session:
            jobs = session.exec(
                select(BackupJob)
                .where(BackupJob.enabled == True, BackupJob.agent_id.is_(None))  # noqa: E712
                .order_by(BackupJob.id)
            ).all()
            for job in jobs:
                try:
                    self._handle_job(session, job, moment, report)
                except Exception:
                    logger.exception("Scheduler failed for job %s", job.name)
                    session.rollback()
                    report.errors.append(job.name)
                    try:
                        record_event(
                            session,
                            kind="scheduler_error",
                            actor=self._options.owner,
                            message=f"Scheduler error for job {job.name}",
                            job_id=job.id,
                        )
                    except Exception:
                        logger.exception("Could not write scheduler error audit row")
        return report

    def serve(self, max_ticks: int | None = None) -> None:
        """Wake every interval seconds and run a tick."""
        ticks = 0
        while max_ticks is None or ticks < max_ticks:
            report = self.tick()
            logger.info(
                "scheduler tick runs=%d missed=%d locked=%d errors=%d",
                len(report.runs),
                len(report.missed),
                len(report.locked),
                len(report.errors),
            )
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            self._sleep(self._options.interval_seconds)

    def _handle_job(
        self,
        session: Session,
        job: BackupJob,
        now: datetime,
        report: TickReport,
    ) -> None:
        if job.id is None:
            return
        problem = chain_problem(session, job)
        if problem:
            record_event(
                session,
                kind="chain_waiting",
                actor=self._options.owner,
                message=f"Job {job.name} did not run: {problem}",
                job_id=job.id,
            )
            return
        state = session.get(JobSchedule, job.id)
        decision = decide_job_run(
            cron=job.schedule_cron,
            timezone_name=job.timezone,
            last_due_at=state.last_due_at if state else None,
            created_at=job.created_at,
            now=now,
            max_miss_hours=self._options.max_miss_hours,
        )
        if decision.kind == "not_due" or decision.occurrence is None:
            return
        if decision.kind == "missed":
            record_event(
                session,
                kind="missed_run",
                actor=self._options.owner,
                message=f"Job {job.name} missed its window and was not run",
                job_id=job.id,
                details={
                    "occurrence": decision.occurrence.isoformat(),
                    "age_seconds": decision.age_seconds,
                },
            )
            self._notifier.notify(
                NotificationEvent(
                    kind="backup_missed",
                    subject=f"Backup missed: {job.name}",
                    body=f"The scheduled time was {decision.occurrence.isoformat()}.",
                    severity="error",
                )
            )
            notify_schedule_missed(
                session, job=job, occurred_at=decision.occurrence
            )
            self._save_state(session, job.id, decision.occurrence)
            report.missed.append(job.name)
            return

        catch_up_threshold = max(CATCH_UP_MIN_AGE_SECONDS, self._options.interval_seconds * 2)
        if decision.age_seconds > catch_up_threshold:
            record_event(
                session,
                kind="catch_up",
                actor=self._options.owner,
                message=f"Job {job.name} is late and runs once",
                job_id=job.id,
                details={
                    "occurrence": decision.occurrence.isoformat(),
                    "age_seconds": decision.age_seconds,
                },
            )

        lock = JobLockManager(session, self._options.lock_lease_seconds)
        if not lock.acquire(job.id, self._options.owner, now):
            report.locked.append(job.name)
            logger.info("Job %s is locked by another process", job.name)
            return
        try:
            self._run_job(session, job, decision.occurrence, now, report)
        finally:
            lock.release(job.id, self._options.owner)

    def _run_job(
        self,
        session: Session,
        job: BackupJob,
        occurrence: datetime,
        now: datetime,
        report: TickReport,
    ) -> None:
        log_path = log_path_for(Path(self._settings.log_dir), job.name, now)
        run = start_run(session, job, log_path=log_path, started_at=now)
        try:
            execution = self._execution_factory(session, job, self._settings)
            outcome = self._backup_runner(
                job=execution.job,
                server=execution.server,
                credential=execution.credential,
                adapter=execution.adapter,
                storage=execution.storage,
                workdir=Path(self._settings.workdir) / job.name,
                log_path=log_path,
                run_id=run.id or 0,
                job_id=job.id or 0,
                remote=execution.remote,
            )
        except Exception as exc:
            outcome = BackupOutcome(
                status=RunStatus.FAILED,
                started_at=now,
                finished_at=datetime.now(UTC),
                error=f"{type(exc).__name__}: {exc}",
            )
        finish_run(session, run, outcome)
        self._save_state(session, job.id if job.id is not None else 0, occurrence)
        record_event(
            session,
            kind=f"backup_{outcome.status.value}",
            actor=self._options.owner,
            message=f"Job {job.name} finished with status {outcome.status.value}",
            job_id=job.id,
            run_id=run.id,
            details={
                "size_bytes": outcome.size_bytes,
                "sha256": outcome.sha256,
                "error": outcome.error,
            },
        )
        self._notifier.notify(
            outcome_event(
                job.name,
                outcome.status.value,
                error=outcome.error,
                size_bytes=outcome.size_bytes,
            )
        )
        notify_run_failure(
            session,
            run=run,
            job=job,
            remote_failed=outcome.remote_status == "failed",
        )
        report.runs.append(job.name)
        if outcome.status in {RunStatus.VERIFIED, RunStatus.VERIFIED_REMOTE}:
            try:
                apply_retention(
                    session, job, actor=self._options.owner, settings=self._settings
                )
            except Exception:
                logger.exception("Retention failed for job %s", job.name)
                record_event(
                    session,
                    kind="retention_error",
                    actor=self._options.owner,
                    message=f"Retention failed for job {job.name}",
                    job_id=job.id,
                    run_id=run.id,
                )

    @staticmethod
    def _save_state(session: Session, job_id: int, occurrence: datetime) -> None:
        if not job_id:
            return
        state = session.get(JobSchedule, job_id)
        if state is None:
            state = JobSchedule(job_id=job_id, last_due_at=occurrence)
        else:
            state.last_due_at = occurrence
            state.updated_at = datetime.now(UTC)
        session.add(state)
        session.commit()


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="dbmon-scheduler",
        description="Run due DBMON backup jobs.",
    )
    parser.add_argument("--once", action="store_true", help="Run one tick and exit")
    parser.add_argument("--interval", type=int, help="Seconds between ticks")
    parser.add_argument("--owner", help="Lock owner label")
    parser.add_argument("--database-url")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the dbmon-scheduler service."""
    args = _parse_args(argv)
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    options = SchedulerOptions(
        interval_seconds=args.interval or settings.scheduler_interval_seconds,
        max_miss_hours=settings.missed_run_max_hours,
        lock_lease_seconds=settings.command_timeout_seconds + 600,
        owner=args.owner or _default_owner(),
    )
    daemon = SchedulerDaemon(session_factory(engine), settings, options=options)
    if args.once:
        report = daemon.tick()
        print(
            f"tick runs={len(report.runs)} missed={len(report.missed)} "
            f"locked={len(report.locked)} errors={len(report.errors)}"
        )
        return 0 if not report.errors else 1
    daemon.serve()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())


__all__ = [
    "DueDecision",
    "SchedulerDaemon",
    "SchedulerOptions",
    "SchedulerService",
    "TickReport",
    "decide_job_run",
    "main",
    "select_due_jobs",
]
