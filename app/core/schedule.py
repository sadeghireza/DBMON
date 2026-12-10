"""A small five-field cron parser.

The parser supports ``*``, lists (``1,2``), ranges (``1-5``), steps
(``*/15``, ``1-5/2``) and names-free numeric fields. It does not support
seconds, years or macros. Times are evaluated in UTC by the caller.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.core.errors import DbmonError

MINUTE = range(0, 60)
HOUR = range(0, 24)
DAY_OF_MONTH = range(1, 32)
MONTH = range(1, 13)
DAY_OF_WEEK = range(0, 7)  # 0 and 7 are Sunday


class InvalidCron(DbmonError):
    code = "invalid_cron"


def _parse_field(
    text: str, low: int, high: int, name: str, *, allow_7: bool = False
) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise InvalidCron(f"Empty value in cron field '{name}'.")
        step = 1
        if "/" in part:
            base, step_text = part.split("/", 1)
            if not step_text.isdigit() or int(step_text) < 1:
                raise InvalidCron(f"Bad step in cron field '{name}': {part!r}.")
            step = int(step_text)
            part = base
        if part == "*":
            start, end = low, high
        elif "-" in part:
            start_text, end_text = part.split("-", 1)
            if not start_text.isdigit() or not end_text.isdigit():
                raise InvalidCron(f"Bad range in cron field '{name}': {part!r}.")
            start, end = int(start_text), int(end_text)
        elif part.isdigit():
            start = end = int(part)
        else:
            raise InvalidCron(f"Bad value in cron field '{name}': {part!r}.")
        upper = high + 1 if allow_7 else high
        if start < low or end > upper or start > end:
            raise InvalidCron(f"Value out of range in cron field '{name}': {part!r}.")
        values.update(range(start, end + 1, step))
    if allow_7 and 7 in values:
        values.discard(7)
        values.add(0)
    return frozenset(values)


@dataclass(frozen=True, slots=True)
class CronExpression:
    minute: frozenset[int]
    hour: frozenset[int]
    day_of_month: frozenset[int]
    month: frozenset[int]
    day_of_week: frozenset[int]
    source: str

    @classmethod
    def parse(cls, expression: str) -> CronExpression:
        fields = expression.split()
        if len(fields) != 5:
            raise InvalidCron("A cron expression must have exactly five fields.")
        return cls(
            minute=_parse_field(fields[0], 0, 59, "minute"),
            hour=_parse_field(fields[1], 0, 23, "hour"),
            day_of_month=_parse_field(fields[2], 1, 31, "day_of_month"),
            month=_parse_field(fields[3], 1, 12, "month"),
            day_of_week=_parse_field(fields[4], 0, 6, "day_of_week", allow_7=True),
            source=expression,
        )

    def _day_matches(self, day: date) -> bool:
        if day.month not in self.month:
            return False
        dom_ok = day.day in self.day_of_month
        dow_ok = (day.isoweekday() % 7) in self.day_of_week
        dom_restricted = self.day_of_month != frozenset(DAY_OF_MONTH)
        dow_restricted = self.day_of_week != frozenset(DAY_OF_WEEK)
        if dom_restricted and dow_restricted:
            return dom_ok or dow_ok
        return dom_ok and dow_ok

    def matches(self, moment: datetime) -> bool:
        if moment.minute not in self.minute or moment.hour not in self.hour:
            return False
        return self._day_matches(moment.date())

    def latest_at_or_before(self, moment: datetime) -> datetime:
        """Return the latest fire time at or before ``moment``.

        ``moment`` must be timezone-aware. The search walks back day by day,
        so it stays cheap for daily, weekly and monthly schedules.
        """
        if moment.tzinfo is None:
            raise ValueError("moment must be timezone-aware")
        local = moment.replace(second=0, microsecond=0)
        hours = sorted(self.hour, reverse=True)
        minutes = sorted(self.minute, reverse=True)
        for offset in range(0, 366 * 8):
            day = local.date() - timedelta(days=offset)
            if not self._day_matches(day):
                continue
            if offset == 0:
                for hour in hours:
                    if hour > local.hour:
                        continue
                    for minute in minutes:
                        candidate = local.replace(hour=hour, minute=minute)
                        if candidate <= local:
                            return candidate
                continue
            return datetime(
                day.year,
                day.month,
                day.day,
                hours[0],
                minutes[0],
                tzinfo=moment.tzinfo,
            )
        raise InvalidCron(f"Cron expression never fires: {self.source!r}")

    def next_after(self, moment: datetime) -> datetime:
        """Return the first matching minute strictly after ``moment``.

        The search covers four years. A valid cron expression always has a
        match in that window (29 February is the longest gap).
        """
        candidate = moment.replace(second=0, microsecond=0) + timedelta(minutes=1)
        deadline = candidate + timedelta(days=366 * 4)
        while candidate < deadline:
            if self.matches(candidate):
                return candidate
            candidate += timedelta(minutes=1)
        raise InvalidCron(f"Cron expression never fires: {self.source!r}")


def next_run_after(expression: str, moment: datetime) -> datetime:
    """Parse ``expression`` and return its next fire time."""
    return CronExpression.parse(expression).next_after(moment)


def latest_occurrence(expression: str, moment: datetime) -> datetime:
    """Parse ``expression`` and return its latest fire time at or before ``moment``."""
    return CronExpression.parse(expression).latest_at_or_before(moment)


def next_runs(expression: str, moment: datetime, count: int = 3) -> list[datetime]:
    """Return the next ``count`` fire times after ``moment``."""
    cron = CronExpression.parse(expression)
    runs: list[datetime] = []
    cursor = moment
    for _ in range(count):
        cursor = cron.next_after(cursor)
        runs.append(cursor)
    return runs


def is_due(expression: str, last_run_at: datetime | None, now: datetime) -> bool:
    """Return true when a job should run now.

    A job with no previous run is due when its next fire time is at or before
    ``now``; for a new job, schedule from one minute before now.
    """
    reference = last_run_at if last_run_at is not None else now - timedelta(minutes=1)
    return next_run_after(expression, reference) <= now
