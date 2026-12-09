"""Retention selection tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.domain import RetentionPolicy, RunSnapshot
from app.core.enums import RunStatus

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def run(run_id: int, days_ago: float, status: RunStatus = RunStatus.VERIFIED) -> RunSnapshot:
    return RunSnapshot(
        run_id=run_id,
        job_id=1,
        status=status,
        finished_at=NOW - timedelta(days=days_ago),
        size_bytes=2048,
    )


def test_newest_copies_are_kept_even_when_older_than_the_window() -> None:
    runs = [run(1, 1), run(2, 2), run(3, 400)]
    expired = select_expired(runs, RetentionPolicy(keep_days=30, keep_copies=3))
    assert expired == []


def test_old_runs_beyond_days_and_copies_are_deleted() -> None:
    runs = [run(1, 1), run(2, 2), run(3, 40), run(4, 50)]
    expired = select_expired(runs, RetentionPolicy(keep_days=30, keep_copies=2))
    assert [item.run_id for item in expired] == [4, 3]


def test_the_latest_successful_run_is_never_deleted() -> None:
    runs = [run(1, 500), run(2, 600)]
    expired = select_expired(runs, RetentionPolicy(keep_days=1, keep_copies=1))
    assert [item.run_id for item in expired] == [2]


def test_failed_runs_expire_with_the_same_window() -> None:
    runs = [run(1, 2), run(2, 60, RunStatus.FAILED)]
    expired = select_expired(runs, RetentionPolicy(keep_days=30, keep_copies=1))
    assert [item.run_id for item in expired] == [2]


def test_running_runs_are_never_selected() -> None:
    unfinished = RunSnapshot(
        run_id=9,
        job_id=1,
        status=RunStatus.RUNNING,
        finished_at=None,
    )
    expired = select_expired([unfinished], RetentionPolicy(keep_days=0, keep_copies=1))
    assert expired == []


def test_result_is_ordered_oldest_first() -> None:
    runs = [run(1, 90), run(2, 40), run(3, 1)]
    expired = select_expired(runs, RetentionPolicy(keep_days=30, keep_copies=1))
    assert [item.run_id for item in expired] == [1, 2]


def select_expired(runs, policy):
    from app.core.retention import select_for_deletion

    return select_for_deletion(runs, policy, NOW)
