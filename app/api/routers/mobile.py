"""Read-only API for the phone app at ``/m/``.

Every route here is a GET except the two push-subscription calls, which only
touch the phone's own row. The security middleware refuses every other write
from a session that was started by the mobile app, and writes an audit row.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.api.deps import enforce_route_permission, get_session
from app.models import AlertDelivery, BackupJob, BackupRun, Destination, Server
from app.services.alerts import TITLES
from app.services.audit import actor_from_request, record_audit
from app.services.push import (
    active_subscriptions,
    get_runtime_push,
    subscribe,
    unsubscribe,
)

router = APIRouter(
    prefix="/m/api",
    tags=["mobile"],
    dependencies=[Depends(enforce_route_permission)],
)

SUCCESS = {"succeeded", "verified", "verified_remote"}
FAILED = {"failed", "timed_out"}
POLL_SECONDS = 1.0


def _utc(moment: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes. Treat every stored time as UTC."""
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _duration(run: BackupRun) -> int | None:
    started = _utc(run.started_at)
    finished = _utc(run.finished_at)
    if started is None or finished is None:
        return None
    return max(0, int((finished - started).total_seconds()))


class MobileRun(BaseModel):
    id: int
    started_at: datetime
    finished_at: datetime | None
    duration_seconds: int | None
    size_bytes: int | None
    status: str
    error: str | None


class MobileJob(BaseModel):
    id: int
    name: str
    server_name: str
    enabled: bool
    schedule_cron: str
    last_status: str
    last_run_at: datetime | None
    last_size_bytes: int | None
    failed_24h: int


class MobileDestination(BaseModel):
    id: int
    name: str
    kind: str
    enabled: bool
    last_remote_status: str
    jobs: int


class MobileOverview(BaseModel):
    generated_at: datetime
    total_size_bytes: int
    failed_24h: int
    jobs: list[MobileJob]
    destinations: list[MobileDestination]


class MobileJobDetail(BaseModel):
    job: MobileJob
    runs: list[MobileRun]


class MobileAlert(BaseModel):
    id: int
    kind: str
    job_name: str
    occurred_at: datetime
    text: str


class PushKeys(BaseModel):
    configured: bool
    public_key: str


class PushSubscribe(BaseModel):
    endpoint: str = Field(min_length=8, max_length=2000)
    p256dh: str = Field(min_length=8, max_length=200)
    auth: str = Field(min_length=8, max_length=100)
    device: str = Field(default="", max_length=120)


class PushUnsubscribe(BaseModel):
    endpoint: str = Field(min_length=8, max_length=2000)


def _job_rows(session: Session) -> list[MobileJob]:
    """Build one read-only row per job."""
    now = datetime.now(UTC)
    day_ago = now - timedelta(hours=24)
    jobs = session.exec(select(BackupJob).order_by(BackupJob.name)).all()
    servers = {row.id: row.name for row in session.exec(select(Server)).all()}
    runs = session.exec(select(BackupRun).order_by(BackupRun.started_at)).all()
    last: dict[int, BackupRun] = {}
    failed: dict[int, int] = {}
    for run in runs:
        last[run.job_id] = run
        started = _utc(run.started_at)
        if run.status in FAILED and started is not None and started >= day_ago:
            failed[run.job_id] = failed.get(run.job_id, 0) + 1
    rows: list[MobileJob] = []
    for job in jobs:
        newest = last.get(job.id or 0)
        rows.append(
            MobileJob(
                id=job.id or 0,
                name=job.name,
                server_name=servers.get(job.server_id, ""),
                enabled=job.enabled,
                schedule_cron=job.schedule_cron,
                last_status=newest.status if newest else "",
                last_run_at=_utc(newest.started_at) if newest else None,
                last_size_bytes=newest.size_bytes if newest else None,
                failed_24h=failed.get(job.id or 0, 0),
            )
        )
    return rows


def _newest_success_size(session: Session) -> int:
    """Sum the newest successful copy of each job."""
    runs = session.exec(select(BackupRun).order_by(BackupRun.started_at)).all()
    newest: dict[int, BackupRun] = {}
    for run in runs:
        if run.status in SUCCESS:
            newest[run.job_id] = run
    return sum(run.size_bytes or 0 for run in newest.values())


def _destination_rows(session: Session) -> list[MobileDestination]:
    """Return each destination with the newest remote copy status."""
    destinations = session.exec(select(Destination).order_by(Destination.name)).all()
    jobs = session.exec(select(BackupJob)).all()
    runs = session.exec(select(BackupRun).order_by(BackupRun.started_at)).all()
    newest: dict[int, BackupRun] = {}
    for run in runs:
        newest[run.job_id] = run
    rows: list[MobileDestination] = []
    for destination in destinations:
        linked = [job for job in jobs if job.remote_destination_id == destination.id]
        status = ""
        for job in linked:
            run = newest.get(job.id or 0)
            if run is not None and run.remote_status:
                status = run.remote_status
        rows.append(
            MobileDestination(
                id=destination.id or 0,
                name=destination.name,
                kind=destination.kind,
                enabled=destination.enabled,
                last_remote_status=status,
                jobs=len(linked),
            )
        )
    return rows


@router.get("/overview", response_model=MobileOverview)
def overview(session: Session = Depends(get_session)) -> MobileOverview:
    """Return the phone dashboard: jobs, failures and destination status."""
    jobs = _job_rows(session)
    return MobileOverview(
        generated_at=datetime.now(UTC),
        total_size_bytes=_newest_success_size(session),
        failed_24h=sum(row.failed_24h for row in jobs),
        jobs=jobs,
        destinations=_destination_rows(session),
    )


@router.get("/jobs", response_model=list[MobileJob])
def jobs(session: Session = Depends(get_session)) -> list[MobileJob]:
    """Return every job as one read-only row."""
    return _job_rows(session)


@router.get("/jobs/{job_id}", response_model=MobileJobDetail)
def job_detail(job_id: int, session: Session = Depends(get_session)) -> MobileJobDetail:
    """Return one job with its recent runs."""
    row = next((item for item in _job_rows(session) if item.id == job_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    runs = session.exec(
        select(BackupRun)
        .where(BackupRun.job_id == job_id)
        .order_by(BackupRun.started_at.desc())
        .limit(20)
    ).all()
    return MobileJobDetail(
        job=row,
        runs=[
            MobileRun(
                id=run.id or 0,
                started_at=_utc(run.started_at) or datetime.now(UTC),
                finished_at=_utc(run.finished_at),
                duration_seconds=_duration(run),
                size_bytes=run.size_bytes,
                status=run.status,
                error=run.error,
            )
            for run in runs
        ],
    )


def _alert_rows(session: Session, limit: int = 50) -> list[MobileAlert]:
    """Return the newest alerts, one row per event, not per channel."""
    rows = session.exec(
        select(AlertDelivery).order_by(AlertDelivery.id.desc()).limit(limit * 4)
    ).all()
    job_names = {row.id: row.name for row in session.exec(select(BackupJob)).all()}
    run_jobs = {row.id: row.job_id for row in session.exec(select(BackupRun)).all()}
    seen: set[tuple[str, int]] = set()
    alerts: list[MobileAlert] = []
    for row in rows:
        key = (row.kind, row.run_id)
        if key in seen:
            continue
        seen.add(key)
        job_id = run_jobs.get(row.run_id)
        alerts.append(
            MobileAlert(
                id=row.id or 0,
                kind=row.kind,
                job_name=job_names.get(job_id, "") if job_id else "",
                occurred_at=_utc(row.sent_at) or datetime.now(UTC),
                text=f"{TITLES.get(row.kind, 'DBMON alert')}: {row.detail}",
            )
        )
        if len(alerts) >= limit:
            break
    return alerts


@router.get("/alerts", response_model=list[MobileAlert])
def alerts(session: Session = Depends(get_session)) -> list[MobileAlert]:
    """Return the newest alerts, newest first."""
    return _alert_rows(session)


def _new_alert_rows(engine, cursor: int) -> list[dict[str, Any]]:
    """Read alert rows newer than the cursor, one row per event."""
    with Session(engine) as session:
        rows = session.exec(
            select(AlertDelivery)
            .where(AlertDelivery.id > cursor)
            .order_by(AlertDelivery.id)
            .limit(50)
        ).all()
        if not rows:
            return []
        job_names = {row.id: row.name for row in session.exec(select(BackupJob)).all()}
        run_jobs = {row.id: row.job_id for row in session.exec(select(BackupRun)).all()}
        seen: set[tuple[str, int]] = set()
        events: list[dict[str, Any]] = []
        for row in rows:
            key = (row.kind, row.run_id)
            if key in seen:
                continue
            seen.add(key)
            job_id = run_jobs.get(row.run_id)
            events.append(
                {
                    "id": row.id or 0,
                    "kind": row.kind,
                    "job": job_names.get(job_id, "") if job_id else "",
                    "time": (_utc(row.sent_at) or datetime.now(UTC)).isoformat(
                        timespec="seconds"
                    ),
                    "text": f"{TITLES.get(row.kind, 'DBMON alert')}: {row.detail}",
                }
            )
        return events


def _max_alert_id(engine) -> int:
    with Session(engine) as session:
        row = session.exec(select(AlertDelivery).order_by(AlertDelivery.id.desc())).first()
        return (row.id or 0) if row is not None else 0


@router.get("/events")
async def events(request: Request) -> StreamingResponse:
    """Stream each new alert over Server-Sent Events."""
    engine = request.app.state.engine
    start = _max_alert_id(engine)

    async def stream():
        cursor = start
        idle = 0
        yield "retry: 3000\n\n"
        while True:
            if await request.is_disconnected():
                break
            try:
                events = await asyncio.to_thread(_new_alert_rows, engine, cursor)
            except Exception:  # noqa: BLE001 - a bad read must not end the stream
                events = []
            for event in events:
                cursor = max(cursor, int(event["id"]))
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                idle = 0
            idle += 1
            if idle >= 15:
                yield ": keepalive\n\n"
                idle = 0
            await asyncio.sleep(POLL_SECONDS)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/push/key", response_model=PushKeys)
def push_key() -> PushKeys:
    """Return the public VAPID key that the phone needs to subscribe."""
    config = get_runtime_push()
    return PushKeys(configured=config is not None, public_key=config.public_key if config else "")


@router.post("/push/subscribe")
def push_subscribe(
    payload: PushSubscribe,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Store this phone's push subscription."""
    if not payload.endpoint.startswith("https://"):
        raise HTTPException(status_code=400, detail="The push endpoint must use https.")
    row = subscribe(
        session,
        user_id=getattr(request.state, "admin_id", None) or 0,
        device=payload.device,
        endpoint=payload.endpoint,
        p256dh=payload.p256dh,
        auth=payload.auth,
    )
    record_audit(
        session,
        action="update",
        entity_type="push subscription",
        entity_id=row.id,
        entity_name=payload.device or "phone",
        field_name="endpoint",
        new_value="set",
        actor=actor_from_request(request),
    )
    return {"ok": True, "id": row.id, "active": not row.disabled}


@router.post("/push/unsubscribe")
def push_unsubscribe(
    payload: PushUnsubscribe,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Remove this phone's push subscription."""
    return {"ok": unsubscribe(session, payload.endpoint)}


@router.get("/push/status")
def push_status(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Say whether push is configured and how many phones are active."""
    config = get_runtime_push()
    return {
        "configured": config is not None,
        "subscriptions": len(active_subscriptions(session)),
    }


__all__ = ["router"]
