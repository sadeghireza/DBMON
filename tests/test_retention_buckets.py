"""Daily, weekly and monthly bucket retention tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.core.domain import BucketRetentionPolicy, RunSnapshot
from app.core.enums import RunStatus
from app.core.retention import select_for_bucket_deletion


def run(run_id: int, moment: datetime, status: RunStatus = RunStatus.VERIFIED) -> RunSnapshot:
    return RunSnapshot(run_id=run_id, job_id=1, status=status, finished_at=moment)


def ids(runs: list[RunSnapshot]) -> list[int]:
    return [item.run_id for item in runs]


def test_daily_bucket_keeps_the_newest_run_per_day() -> None:
    runs = [run(day, datetime(2026, 1, day, 12, 0, tzinfo=UTC)) for day in range(1, 11)]
    expired = select_for_bucket_deletion(
        runs,
        BucketRetentionPolicy(keep_daily=3, keep_weekly=0, keep_monthly=0, timezone="UTC"),
    )
    assert ids(expired) == list(range(1, 8))


def test_weekly_bucket_keeps_the_newest_run_per_iso_week() -> None:
    runs = [
        run(1, datetime(2026, 1, 5, 12, 0, tzinfo=UTC)),
        run(2, datetime(2026, 1, 12, 12, 0, tzinfo=UTC)),
        run(3, datetime(2026, 1, 19, 12, 0, tzinfo=UTC)),
        run(4, datetime(2026, 1, 26, 12, 0, tzinfo=UTC)),
    ]
    expired = select_for_bucket_deletion(
        runs,
        BucketRetentionPolicy(keep_daily=0, keep_weekly=2, keep_monthly=0, timezone="UTC"),
    )
    assert ids(expired) == [1, 2]


def test_monthly_bucket_keeps_the_newest_run_per_month() -> None:
    runs = [
        run(1, datetime(2026, 1, 15, 12, 0, tzinfo=UTC)),
        run(2, datetime(2026, 2, 15, 12, 0, tzinfo=UTC)),
        run(3, datetime(2026, 3, 15, 12, 0, tzinfo=UTC)),
        run(4, datetime(2026, 4, 15, 12, 0, tzinfo=UTC)),
    ]
    expired = select_for_bucket_deletion(
        runs,
        BucketRetentionPolicy(keep_daily=0, keep_weekly=0, keep_monthly=2, timezone="UTC"),
    )
    assert ids(expired) == [1, 2]


def test_only_one_run_is_kept_in_a_bucket() -> None:
    runs = [
        run(1, datetime(2026, 1, 1, 8, 0, tzinfo=UTC)),
        run(2, datetime(2026, 1, 1, 12, 0, tzinfo=UTC)),
        run(3, datetime(2026, 1, 1, 16, 0, tzinfo=UTC)),
    ]
    expired = select_for_bucket_deletion(
        runs,
        BucketRetentionPolicy(keep_daily=1, keep_weekly=0, keep_monthly=0, timezone="UTC"),
    )
    assert ids(expired) == [1, 2]


def test_bucket_edges_use_the_job_timezone() -> None:
    early = run(1, datetime(2025, 12, 31, 21, 0, tzinfo=UTC))  # 1 Jan 00:30 in Tehran
    later = run(2, datetime(2026, 1, 1, 10, 0, tzinfo=UTC))  # 1 Jan 13:30 in Tehran
    expired = select_for_bucket_deletion(
        [early, later],
        BucketRetentionPolicy(keep_daily=1, keep_weekly=0, keep_monthly=0, timezone="Asia/Tehran"),
    )
    assert ids(expired) == [1]


def test_failed_runs_are_not_retention_candidates() -> None:
    runs = [
        run(1, datetime(2026, 1, 1, 12, 0, tzinfo=UTC), RunStatus.FAILED),
        run(2, datetime(2026, 1, 2, 12, 0, tzinfo=UTC)),
        run(3, datetime(2026, 1, 3, 12, 0, tzinfo=UTC)),
    ]
    expired = select_for_bucket_deletion(
        runs,
        BucketRetentionPolicy(keep_daily=1, keep_weekly=0, keep_monthly=0, timezone="UTC"),
    )
    assert ids(expired) == [2]


def test_a_policy_with_no_buckets_is_rejected() -> None:
    with pytest.raises(ValueError):
        BucketRetentionPolicy(keep_daily=0, keep_weekly=0, keep_monthly=0)
