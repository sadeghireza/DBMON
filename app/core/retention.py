"""Retention selection.

The functions here are pure: they take run snapshots and return the runs
that may be deleted. The service layer checks file ownership and deletes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.domain import BucketRetentionPolicy, RetentionPolicy, RunSnapshot
from app.core.enums import RunStatus

KEEP_STATUSES = frozenset(
    {RunStatus.SUCCEEDED, RunStatus.VERIFIED, RunStatus.VERIFIED_REMOTE}
)
BucketKey = tuple[object, ...]


def _newest_successful_ids(runs: Sequence[RunSnapshot], keep_copies: int) -> set[int]:
    successful = [
        run for run in runs if run.status in KEEP_STATUSES and run.finished_at is not None
    ]
    successful.sort(key=lambda run: run.finished_at or datetime.min, reverse=True)
    return {run.run_id for run in successful[:keep_copies]}


def select_for_deletion(
    runs: Sequence[RunSnapshot],
    policy: RetentionPolicy,
    now: datetime,
) -> list[RunSnapshot]:
    """Return terminal runs that fall outside the piece 1 retention policy.

    Rules:
    - The newest ``keep_copies`` successful runs are always kept.
    - Any terminal run that finished within ``keep_days`` is kept.
    - Runs without a finish time (queued or running) are never selected.
    - A run that is already deleted must not be passed in again.

    The result is ordered oldest first so that callers delete in a stable
    order.
    """
    protected = _newest_successful_ids(runs, policy.keep_copies)
    cutoff = now - timedelta(days=policy.keep_days)
    expired: list[RunSnapshot] = []
    for run in runs:
        if run.run_id in protected:
            continue
        if run.finished_at is None:
            continue
        if run.finished_at >= cutoff:
            continue
        expired.append(run)
    expired.sort(key=lambda run: run.finished_at or datetime.min)
    return expired


def _local_finish(run: RunSnapshot, zone: ZoneInfo) -> datetime:
    """Return the finish time in the job timezone. A naive value is UTC."""
    assert run.finished_at is not None
    moment = run.finished_at
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(zone)


def _daily_key(run: RunSnapshot, zone: ZoneInfo) -> BucketKey:
    return (_local_finish(run, zone).date(),)


def _weekly_key(run: RunSnapshot, zone: ZoneInfo) -> BucketKey:
    iso = _local_finish(run, zone).isocalendar()
    return (iso.year, iso.week)


def _monthly_key(run: RunSnapshot, zone: ZoneInfo) -> BucketKey:
    local = _local_finish(run, zone)
    return (local.year, local.month)


def _yearly_key(run: RunSnapshot, zone: ZoneInfo) -> BucketKey:
    return (_local_finish(run, zone).year,)


def _keep_newest_per_bucket(
    successful: Sequence[RunSnapshot],
    key: Callable[[RunSnapshot, ZoneInfo], BucketKey],
    count: int,
    zone: ZoneInfo,
) -> set[int]:
    """Keep the newest run in each of the newest ``count`` buckets."""
    if count == 0:
        return set()
    newest_per_bucket: dict[BucketKey, RunSnapshot] = {}
    for run in successful:
        bucket = key(run, zone)
        newest_per_bucket.setdefault(bucket, run)
    kept: set[int] = set()
    for bucket in list(newest_per_bucket)[:count]:
        kept.add(newest_per_bucket[bucket].run_id)
    return kept


def select_for_bucket_deletion(
    runs: Sequence[RunSnapshot],
    policy: BucketRetentionPolicy,
    now: datetime | None = None,
) -> list[RunSnapshot]:
    """Return successful runs that no retention rule keeps.

    The newest run in each daily, weekly, monthly and yearly bucket is kept.
    The newest ``keep_copies`` runs and every run younger than ``keep_days``
    are always kept. Held runs are never candidates.
    """
    zone = ZoneInfo(policy.timezone)
    successful = [
        run
        for run in runs
        if run.status in KEEP_STATUSES and run.finished_at is not None and not run.held
    ]
    successful.sort(
        key=lambda run: _local_finish(run, zone),
        reverse=True,
    )
    protected: set[int] = set()
    protected |= _keep_newest_per_bucket(successful, _daily_key, policy.keep_daily, zone)
    protected |= _keep_newest_per_bucket(successful, _weekly_key, policy.keep_weekly, zone)
    protected |= _keep_newest_per_bucket(successful, _monthly_key, policy.keep_monthly, zone)
    protected |= _keep_newest_per_bucket(successful, _yearly_key, policy.keep_yearly, zone)
    if policy.keep_copies:
        protected |= {run.run_id for run in successful[: policy.keep_copies]}
    if policy.keep_days:
        cutoff = (now or datetime.now(UTC)) - timedelta(days=policy.keep_days)
        for run in successful:
            moment = run.finished_at
            if moment is not None:
                moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment
                if moment >= cutoff:
                    protected.add(run.run_id)
    expired = [run for run in successful if run.run_id not in protected]
    expired.sort(key=lambda run: _local_finish(run, zone))
    return expired


def retained_ids(
    runs: Sequence[RunSnapshot],
    policy: BucketRetentionPolicy,
    now: datetime | None = None,
) -> set[int]:
    """Return the successful runs that the policy keeps, held runs included."""
    expired = {
        run.run_id for run in select_for_bucket_deletion(runs, policy, now)
    }
    return {
        run.run_id
        for run in runs
        if run.status in KEEP_STATUSES
        and run.finished_at is not None
        and (run.held or run.run_id not in expired)
    }


__all__ = [
    "BucketRetentionPolicy",
    "KEEP_STATUSES",
    "retained_ids",
    "select_for_bucket_deletion",
    "select_for_deletion",
]
