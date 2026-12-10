"""Cron parsing, next-run and scheduler selection tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.core.domain import BackupJobSpec
from app.core.schedule import (
    CronExpression,
    InvalidCron,
    is_due,
    latest_occurrence,
    next_run_after,
    next_runs,
)
from app.services.scheduler import select_due_jobs


def test_parse_accepts_standard_fields() -> None:
    cron = CronExpression.parse("*/15 2 * * 1-5")
    assert 0 in cron.minute and 15 in cron.minute and 45 in cron.minute
    assert cron.hour == frozenset({2})
    assert cron.day_of_week == frozenset({1, 2, 3, 4, 5})


def test_parse_rejects_wrong_field_count() -> None:
    with pytest.raises(InvalidCron):
        CronExpression.parse("0 2 * *")


def test_parse_rejects_out_of_range_value() -> None:
    with pytest.raises(InvalidCron):
        CronExpression.parse("60 * * * *")


def test_parse_maps_sunday_seven_to_zero() -> None:
    cron = CronExpression.parse("0 3 * * 7")
    assert cron.day_of_week == frozenset({0})


def test_next_run_after_crosses_a_day() -> None:
    moment = datetime(2026, 1, 1, 23, 30, tzinfo=UTC)
    assert next_run_after("0 2 * * *", moment) == datetime(
        2026, 1, 2, 2, 0, tzinfo=UTC
    )


def test_latest_occurrence_returns_the_previous_day_before_the_time() -> None:
    moment = datetime(2026, 1, 1, 1, 30, tzinfo=UTC)
    assert latest_occurrence("0 2 * * *", moment) == datetime(
        2025, 12, 31, 2, 0, tzinfo=UTC
    )


def test_latest_occurrence_returns_the_same_day_after_the_time() -> None:
    moment = datetime(2026, 1, 1, 2, 0, 30, tzinfo=UTC)
    assert latest_occurrence("0 2 * * *", moment) == datetime(
        2026, 1, 1, 2, 0, tzinfo=UTC
    )


def test_latest_occurrence_handles_a_weekly_schedule() -> None:
    moment = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)  # Thursday
    occurrence = latest_occurrence("30 1 * * 1", moment)
    assert occurrence == datetime(2025, 12, 29, 1, 30, tzinfo=UTC)


def test_is_due_without_previous_run_uses_the_current_minute() -> None:
    moment = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
    assert is_due("0 2 * * *", None, moment) is True
    assert is_due("5 2 * * *", None, moment) is False


def test_next_runs_returns_three_sorted_times() -> None:
    moment = datetime(2026, 1, 1, 23, 30, tzinfo=UTC)
    runs = next_runs("0 2 * * *", moment, count=3)
    assert runs == [
        datetime(2026, 1, 2, 2, 0, tzinfo=UTC),
        datetime(2026, 1, 3, 2, 0, tzinfo=UTC),
        datetime(2026, 1, 4, 2, 0, tzinfo=UTC),
    ]


def test_scheduler_selection_skips_disabled_and_not_due_jobs() -> None:
    moment = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)

    def job(name: str, cron: str, enabled: bool = True) -> BackupJobSpec:
        return BackupJobSpec(
            name=name,
            server_id=1,
            schedule_cron=cron,
            storage_target="./backups",
            enabled=enabled,
        )

    jobs = [job("due", "0 2 * * *"), job("later", "30 2 * * *"), job("off", "0 2 * * *", False)]
    last = {"due": datetime(2025, 12, 31, 2, 0, tzinfo=UTC)}
    due = select_due_jobs(jobs, last, moment)
    assert [item.name for item in due] == ["due"]
