"""Database locks that stop two backup runs of the same job.

The ``job_locks`` table has one row per job id. An insert succeeds only when
no other process holds the lock. A stale lock is removed when its lease has
expired, which recovers from a crashed scheduler without a manual step.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.models import JobLock

DEFAULT_LEASE_SECONDS = 4200


def _aware_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _is_expired(lock: JobLock, now: datetime) -> bool:
    return _aware_utc(lock.expires_at) < _aware_utc(now)


class JobLockManager:
    """Acquire and release the lock for one job."""

    def __init__(self, session: Session, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> None:
        self._session = session
        self._lease_seconds = lease_seconds

    def acquire(self, job_id: int, owner: str, now: datetime | None = None) -> bool:
        """Try to take the lock. Return false when another owner holds it."""
        moment = now or datetime.now(UTC)
        existing = self._session.get(JobLock, job_id)
        if existing is not None:
            if not _is_expired(existing, moment):
                return False
            self._session.delete(existing)
            self._session.commit()
        lock = JobLock(
            job_id=job_id,
            owner=owner,
            acquired_at=_aware_utc(moment),
            expires_at=_aware_utc(moment) + timedelta(seconds=self._lease_seconds),
        )
        self._session.add(lock)
        try:
            self._session.commit()
        except IntegrityError:
            self._session.rollback()
            return False
        return True

    def release(self, job_id: int, owner: str) -> bool:
        """Release the lock only when this owner still holds it."""
        lock = self._session.get(JobLock, job_id)
        if lock is None or lock.owner != owner:
            return False
        self._session.delete(lock)
        self._session.commit()
        return True


__all__ = ["DEFAULT_LEASE_SECONDS", "JobLockManager"]
