"""Retention selection.

The function here is pure: it takes run snapshots and returns the runs that
may be deleted. The calling service deletes the files and rows.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from app.core.domain import RetentionPolicy, RunSnapshot
from app.core.enums import RunStatus

KEEP_STATUSES = frozenset({RunStatus.SUCCEEDED, RunStatus.VERIFIED})


def _newest_successful_ids(
    runs: Sequence[RunSnapshot], keep_copies: int
) -> set[int]:
    successful = [
        run
        for run in runs
        if run.status in KEEP_STATUSES and run.finished_at is not None
    ]
    successful.sort(key=lambda run: run.finished_at or datetime.min, reverse=True)
    return {run.run_id for run in successful[:keep_copies]}


def select_for_deletion(
    runs: Sequence[RunSnapshot],
    policy: RetentionPolicy,
    now: datetime,
) -> list[RunSnapshot]:
    """Return terminal runs that fall outside the retention policy.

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
