"""Read-only dashboard aggregate for the panel."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.api.deps import enforce_route_permission, get_session
from app.core.schedule import InvalidCron, next_runs
from app.models import Agent, BackupJob, BackupRun, Server
from app.schemas import (
    DashboardDayRuns,
    DashboardDaySize,
    DashboardJob,
    DashboardKpis,
    DashboardRead,
    DashboardRecentRun,
    DashboardServer,
)

router = APIRouter(
    prefix="/api/stats",
    tags=["stats"],
    dependencies=[Depends(enforce_route_permission)],
)

SUCCESS = {"succeeded", "verified", "verified_remote"}
FAILED = {"failed", "timed_out"}


def _utc(moment: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes. Treat every stored time as UTC."""
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _latest_by_job(
    runs: list[BackupRun], statuses: set[str]
) -> dict[int, BackupRun]:
    """Return the newest run per job that has one of the given statuses."""
    found: dict[int, BackupRun] = {}
    for run in runs:
        if run.status in statuses:
            found[run.job_id] = run
    return found


def _size_at_day_end(
    successes: dict[int, list[BackupRun]], moment: datetime, job_ids: set[int]
) -> int:
    """Sum the newest successful copy per job at the end of one day."""
    total = 0
    for job_id in job_ids:
        chosen = None
        for run in successes.get(job_id, []):
            started = _utc(run.started_at)
            if started is not None and started <= moment:
                chosen = run
        if chosen is not None and chosen.size_bytes:
            total += chosen.size_bytes
    return total


@router.get("/dashboard", response_model=DashboardRead)
def dashboard(session: Session = Depends(get_session)) -> DashboardRead:
    """Build every dashboard number from the stored runs. No cache."""
    now = datetime.now(UTC)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    runs = session.exec(select(BackupRun).order_by(BackupRun.started_at)).all()
    jobs = session.exec(select(BackupJob).order_by(BackupJob.name)).all()
    servers = session.exec(select(Server).order_by(Server.name)).all()
    agents = {row.id: row for row in session.exec(select(Agent)).all()}
    job_names = {row.id: row.name for row in jobs}

    runs_today = 0
    window_start = now - timedelta(days=7)
    attempted = 0
    succeeded = 0
    last_failure: BackupRun | None = None
    for run in runs:
        started = _utc(run.started_at)
        if started is None:
            continue
        if started >= today:
            runs_today += 1
        if started >= window_start:
            if run.status in SUCCESS:
                attempted += 1
                succeeded += 1
            elif run.status in FAILED:
                attempted += 1
        if run.status in FAILED and (
            last_failure is None or started > (_utc(last_failure.started_at) or started)
        ):
            last_failure = run

    latest_success = _latest_by_job(runs, SUCCESS)
    total_size = sum(
        run.size_bytes or 0 for run in latest_success.values()
    )
    archived_size = sum(
        run.size_bytes or 0
        for run in runs
        if run.status in SUCCESS or run.status == "expired"
    )
    held_size = sum(run.size_bytes or 0 for run in runs if run.held)

    # 14 days of run counts, oldest first.
    run_days: list[DashboardDayRuns] = []
    for offset in range(13, -1, -1):
        day = (today - timedelta(days=offset)).date()
        end = datetime.combine(day, time.max, tzinfo=UTC)
        begin = datetime.combine(day, time.min, tzinfo=UTC)
        ok = 0
        bad = 0
        for run in runs:
            started = _utc(run.started_at)
            if started is None or not (begin <= started <= end):
                continue
            if run.status in SUCCESS:
                ok += 1
            elif run.status in FAILED:
                bad += 1
        run_days.append(DashboardDayRuns(date=day.isoformat(), succeeded=ok, failed=bad))

    # 30 days of current backup-set size: newest successful copy per job per day.
    successes: dict[int, list[BackupRun]] = {}
    for run in runs:
        if run.status in SUCCESS:
            successes.setdefault(run.job_id, []).append(run)
    all_job_ids = set(successes)
    size_days: list[DashboardDaySize] = []
    for offset in range(29, -1, -1):
        day = (today - timedelta(days=offset)).date()
        end = datetime.combine(day, time.max, tzinfo=UTC)
        size_days.append(
            DashboardDaySize(
                date=day.isoformat(),
                size_bytes=_size_at_day_end(successes, end, all_job_ids),
            )
        )

    # One board row per server, with each job's last run and next scheduled run.
    last_runs: dict[int, BackupRun] = {}
    for run in runs:
        last_runs[run.job_id] = run
    board: list[DashboardServer] = []
    for server in servers:
        rows: list[DashboardJob] = []
        for job in jobs:
            if job.server_id != server.id:
                continue
            last = last_runs.get(job.id or 0)
            started = _utc(last.started_at) if last else None
            finished = _utc(last.finished_at) if last else None
            duration = None
            if started and finished:
                duration = max(0, int((finished - started).total_seconds()))
            upcoming = None
            if job.enabled:
                try:
                    zone = ZoneInfo(job.timezone)
                    upcoming = next_runs(
                        job.schedule_cron, now.astimezone(zone), count=1
                    )[0]
                except (InvalidCron, KeyError, ValueError):
                    upcoming = None
            agent = agents.get(job.agent_id) if job.agent_id else None
            rows.append(
                DashboardJob(
                    id=job.id or 0,
                    name=job.name,
                    enabled=job.enabled,
                    agent_name=agent.name if agent else "",
                    schedule_cron=job.schedule_cron,
                    timezone=job.timezone,
                    last_status=last.status if last else "",
                    last_run_at=started,
                    last_size_bytes=last.size_bytes if last else None,
                    last_duration_seconds=duration,
                    next_run_at=upcoming,
                )
            )
        board.append(
            DashboardServer(
                id=server.id or 0,
                name=server.name,
                engine=server.engine,
                version=server.version,
                host=server.host,
                port=server.port,
                database=server.database,
                enabled=server.enabled,
                jobs=rows,
            )
        )

    recent = [
        DashboardRecentRun(
            id=run.id or 0,
            job_name=job_names.get(run.job_id, ""),
            status=run.status,
            started_at=_utc(run.started_at) or now,
            size_bytes=run.size_bytes,
            duration_seconds=(
                max(
                    0,
                    int(
                        (
                            (_utc(run.finished_at) or now)
                            - (_utc(run.started_at) or now)
                        ).total_seconds()
                    ),
                )
                if run.finished_at
                else None
            ),
        )
        for run in reversed(runs[-8:])
    ]

    rate = round(succeeded / attempted * 100, 1) if attempted else None
    return DashboardRead(
        generated_at=now,
        kpis=DashboardKpis(
            runs_today=runs_today,
            success_rate_7d=rate,
            total_size_bytes=total_size,
            archived_size_bytes=archived_size,
            held_size_bytes=held_size,
            last_failure_at=_utc(last_failure.started_at) if last_failure else None,
            last_failure_job=(
                job_names.get(last_failure.job_id, "") if last_failure else ""
            ),
        ),
        runs_series=run_days,
        size_series=size_days,
        servers=board,
        recent_runs=recent,
    )
