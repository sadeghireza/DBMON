"""Scheduler: decide which jobs are due and record the decision.

Persisting and launching runs belongs to the process runner in a later
piece. The selection logic here is pure and tested.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Protocol

from app.core.domain import BackupJobSpec
from app.core.schedule import is_due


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
    """One scheduler tick."""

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
