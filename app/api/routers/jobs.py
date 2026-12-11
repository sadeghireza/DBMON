"""Backup job settings: list, create, edit, delete, run now and preview."""

from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

from app.adapters.base import NO_LOCATION_MESSAGE
from app.adapters.mongo_location import normalize_folder as normalize_mongo_folder
from app.adapters.mysql_location import normalize_folder as normalize_mysql_folder
from app.adapters.sqlserver_location import normalize_folder
from app.adapters.storage.factory import build_storage
from app.api.deps import enforce_route_permission, get_app_settings, get_session
from app.api.validation import field_error, field_errors
from app.config import Settings
from app.core.enums import Engine
from app.core.errors import DbmonError
from app.core.schedule import CronExpression, InvalidCron, next_runs
from app.models import Agent, AuditEvent, BackupJob, BackupRun, Destination, Server
from app.schemas import (
    BackupKindRead,
    JobCreate,
    JobRead,
    JobRemoteUpdate,
    JobUpdate,
    JobValidationRead,
    LocationCheckRead,
    LocationCheckRequest,
    RetentionCleanupRead,
    RetentionCleanupResult,
    RetentionFileRead,
    RetentionPlanRead,
    RetentionPreviewRead,
    RunRead,
    SchedulePreview,
    ValidationCheck,
)
from app.services.audit import actor_from_request, audit_changes, model_values, record_audit
from app.services.backup_kinds import kind_for, kinds_for_engine
from app.services.chains import chain_problem, parent_for
from app.services.manual_run import JobAlreadyRunning, run_job_now
from app.services.records import server_to_domain
from app.services.retention import apply_retention
from app.services.runtime import build_adapter
from app.services.secrets import SecretCipher, load_credential

router = APIRouter(
    prefix="/api/jobs",
    tags=["jobs"],
    dependencies=[Depends(enforce_route_permission)],
)
JOB_FIELDS = (
    "name", "server_id", "agent_id", "backup_kind", "parent_job_id",
    "schema_only", "dump_format", "parallel_jobs", "schedule_cron", "timezone",
    "storage_target", "remote_destination_id", "retention_days",
    "retention_copies", "keep_daily", "keep_weekly", "keep_monthly",
    "keep_yearly", "size_cap_gb", "remote_retention_days",
    "remote_retention_copies", "remote_keep_daily", "remote_keep_weekly",
    "remote_keep_monthly", "remote_keep_yearly", "oracle_remap_schema",
    "oracle_remap_tablespace", "oracle_directory", "oracle_file_prefix",
    "agent_delivery", "enabled",
)
ORACLE_DIRECTORY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}$")
ORACLE_PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{0,64}$")


def to_read(session: Session, row: BackupJob) -> JobRead:
    """Convert a row and its server names for the panel."""
    server = session.get(Server, row.server_id)
    agent = session.get(Agent, row.agent_id) if row.agent_id else None
    kind = kind_for(server.engine, row.backup_kind) if server else None
    parent = parent_for(session, row)
    problem = chain_problem(session, row) or ""
    return JobRead(
        id=row.id or 0,
        name=row.name,
        server_id=row.server_id,
        server_name=server.name if server else "",
        server_database=server.database if server else "",
        backup_kind=row.backup_kind,
        kind_label=kind.label if kind else row.backup_kind,
        parent_job_id=row.parent_job_id,
        parent_name=parent.name if parent else "",
        runnable=not problem,
        chain_reason=problem,
        schema_only=row.schema_only,
        dump_format=row.dump_format,
        parallel_jobs=row.parallel_jobs,
        agent_id=row.agent_id,
        agent_name=agent.name if agent else "",
        schedule_cron=row.schedule_cron,
        timezone=row.timezone,
        storage_target=row.storage_target,
        remote_destination_id=row.remote_destination_id,
        retention_days=row.retention_days,
        retention_copies=row.retention_copies,
        keep_daily=row.keep_daily,
        keep_weekly=row.keep_weekly,
        keep_monthly=row.keep_monthly,
        keep_yearly=row.keep_yearly,
        size_cap_gb=row.size_cap_gb,
        remote_retention_days=row.remote_retention_days,
        remote_retention_copies=row.remote_retention_copies,
        remote_keep_daily=row.remote_keep_daily,
        remote_keep_weekly=row.remote_keep_weekly,
        remote_keep_monthly=row.remote_keep_monthly,
        remote_keep_yearly=row.remote_keep_yearly,
        oracle_remap_schema=row.oracle_remap_schema,
        oracle_remap_tablespace=row.oracle_remap_tablespace,
        oracle_directory=row.oracle_directory,
        oracle_file_prefix=row.oracle_file_prefix,
        agent_delivery=row.agent_delivery,
        retention_summary=retention_summary(row),
        enabled=row.enabled,
        created_at=row.created_at,
    )


def retention_summary(row: BackupJob) -> str:
    """Return the one-line retention summary shown next to a job."""
    cap = f"max {row.size_cap_gb:g} GB" if row.size_cap_gb > 0 else "no size cap"
    return (
        f"daily {row.retention_days} days, weekly {row.keep_weekly}, "
        f"monthly {row.keep_monthly}, yearly {row.keep_yearly}, "
        f"at least {row.retention_copies} copies, {cap}"
    )


def _name_taken(session: Session, name: str, *, exclude_id: int | None = None) -> bool:
    row = session.exec(select(BackupJob).where(BackupJob.name == name)).first()
    return row is not None and row.id != exclude_id


def _schedule_overlap(
    session: Session,
    payload: JobCreate | JobUpdate,
    *,
    exclude_id: int | None = None,
) -> str | None:
    """Return the name of another job that writes at the same time and target."""
    try:
        zone = ZoneInfo(payload.timezone)
        mine = set(next_runs(payload.schedule_cron, datetime.now(zone), count=5))
    except (InvalidCron, KeyError, ValueError):
        return None
    others = session.exec(
        select(BackupJob).where(
            BackupJob.enabled == True,  # noqa: E712
            BackupJob.storage_target == payload.storage_target.strip(),
        )
    ).all()
    for other in others:
        if other.id == exclude_id or other.server_id != payload.server_id:
            continue
        try:
            theirs = set(
                next_runs(
                    other.schedule_cron, datetime.now(ZoneInfo(other.timezone)), count=5
                )
            )
        except (InvalidCron, KeyError, ValueError):
            continue
        if mine & theirs:
            return other.name
    return None


def _validate(
    session: Session,
    payload: JobCreate | JobUpdate,
    *,
    exclude_id: int | None = None,
) -> dict[str, str]:
    """Return one message per invalid field."""
    errors: dict[str, str] = {}
    name = payload.name.strip()
    if not name:
        errors["name"] = "A job name is required."
    elif _name_taken(session, name, exclude_id=exclude_id):
        errors["name"] = "A job with this name already exists."
    server = session.get(Server, payload.server_id)
    if server is None:
        errors["server_id"] = "Choose a registered server."
    try:
        CronExpression.parse(payload.schedule_cron)
    except InvalidCron as exc:
        errors["schedule_cron"] = f"Invalid cron expression: {exc}"
    try:
        ZoneInfo(payload.timezone)
    except (KeyError, ValueError):
        errors["timezone"] = f"Unknown timezone: {payload.timezone}."
    if not payload.storage_target.strip():
        errors["storage_target"] = "Choose a storage destination."
    if payload.agent_id is not None:
        agent = session.get(Agent, payload.agent_id)
        if agent is None or agent.revoked:
            errors["agent_id"] = "Choose a live agent."
    if payload.remote_destination_id is not None:
        destination = session.get(Destination, payload.remote_destination_id)
        if destination is None:
            errors["remote_destination_id"] = "That destination does not exist."
    if (
        payload.keep_daily == 0
        and payload.keep_weekly == 0
        and payload.keep_monthly == 0
        and payload.keep_yearly == 0
    ):
        errors["keep_daily"] = "Keep at least one retention bucket."
    directory = (payload.oracle_directory or "").strip()
    prefix = (payload.oracle_file_prefix or "").strip()
    if server is not None and server.engine == "oracle":
        if not directory:
            errors["oracle_directory"] = (
                "An Oracle job needs the DIRECTORY object name of its backup location."
            )
        elif not ORACLE_DIRECTORY_PATTERN.match(directory):
            errors["oracle_directory"] = (
                "Use letters, digits, underscores, dollar signs and hash signs only."
            )
    elif server is not None and server.engine == "sqlserver":
        if not directory:
            errors["oracle_directory"] = (
                "A SQL Server job needs the backup folder on the server, for example "
                "D:\\Backups\\DBMON."
            )
        else:
            _, problem = normalize_folder(directory)
            if problem:
                errors["oracle_directory"] = problem
    elif server is not None and server.engine in ("mysql", "mariadb"):
        if not directory:
            errors["oracle_directory"] = (
                "A MySQL job needs the folder for its dump files, for example "
                "/var/backups/dbmon."
            )
        else:
            _, problem = normalize_mysql_folder(directory)
            if problem:
                errors["oracle_directory"] = problem
    elif server is not None and server.engine == "mongodb":
        if not directory:
            errors["oracle_directory"] = (
                "A MongoDB job needs the folder for its dump files, for example "
                "/var/backups/dbmon."
            )
        else:
            _, problem = normalize_mongo_folder(directory)
            if problem:
                errors["oracle_directory"] = problem
    elif directory and server is not None:
        errors["oracle_directory"] = (
            "Only an Oracle, SQL Server, MySQL or MongoDB job has a backup folder."
        )
    if prefix and not ORACLE_PREFIX_PATTERN.match(prefix):
        errors["oracle_file_prefix"] = (
            "Use letters, digits, dot, dash and underscore only, up to 64 characters."
        )
    if server is not None:
        kind = kind_for(server.engine, payload.backup_kind)
        if kind is None:
            errors["backup_kind"] = "This server engine does not support that backup kind."
        elif not kind.implemented:
            errors["backup_kind"] = kind.refused_reason or (
                f"{kind.label} is declared but not available yet."
            )
        elif kind.requires_full:
            if payload.parent_job_id is None:
                errors["parent_job_id"] = "This kind needs a parent full job."
            else:
                parent = session.get(BackupJob, payload.parent_job_id)
                if parent is None or parent.server_id != payload.server_id:
                    errors["parent_job_id"] = "Choose a full job on the same server."
                elif parent.id == exclude_id:
                    errors["parent_job_id"] = "A job cannot depend on itself."
                elif payload.retention_days > parent.retention_days:
                    errors["retention_days"] = (
                        f"Keep the parent {parent.name} at least as long as this chain piece."
                    )
    return errors


def _apply(row: BackupJob, payload: JobCreate | JobUpdate) -> None:
    row.name = payload.name.strip()
    row.server_id = payload.server_id
    row.agent_id = payload.agent_id
    row.backup_kind = payload.backup_kind
    row.parent_job_id = payload.parent_job_id
    row.schema_only = payload.schema_only
    row.dump_format = payload.dump_format
    row.parallel_jobs = payload.parallel_jobs
    row.schedule_cron = payload.schedule_cron.strip()
    row.timezone = payload.timezone
    row.storage_target = payload.storage_target.strip()
    row.remote_destination_id = payload.remote_destination_id
    row.retention_days = payload.retention_days
    row.retention_copies = payload.retention_copies
    row.keep_daily = payload.keep_daily
    row.keep_weekly = payload.keep_weekly
    row.keep_monthly = payload.keep_monthly
    row.keep_yearly = payload.keep_yearly
    row.size_cap_gb = payload.size_cap_gb
    row.remote_retention_days = payload.remote_retention_days
    row.remote_retention_copies = payload.remote_retention_copies
    row.remote_keep_daily = payload.remote_keep_daily
    row.remote_keep_weekly = payload.remote_keep_weekly
    row.remote_keep_monthly = payload.remote_keep_monthly
    row.remote_keep_yearly = payload.remote_keep_yearly
    row.oracle_remap_schema = (payload.oracle_remap_schema or "").strip() or None
    row.oracle_remap_tablespace = (payload.oracle_remap_tablespace or "").strip() or None
    row.oracle_directory = (payload.oracle_directory or "").strip() or None
    row.oracle_file_prefix = (payload.oracle_file_prefix or "").strip() or None
    row.agent_delivery = payload.agent_delivery
    row.enabled = payload.enabled


@router.get("", response_model=list[JobRead])
def list_jobs(session: Session = Depends(get_session)) -> list[JobRead]:
    """List jobs with their server names."""
    rows = session.exec(select(BackupJob).order_by(BackupJob.name)).all()
    return [to_read(session, row) for row in rows]


@router.get("/kinds", response_model=list[BackupKindRead])
def list_kinds(engine: str = "postgresql") -> list[BackupKindRead]:
    """Return the backup kinds that one engine declares."""
    return [
        BackupKindRead(
            key=item.key,
            label=item.label,
            description=item.description,
            requires_full=item.requires_full,
            implemented=item.implemented,
            refused_reason=item.refused_reason,
        )
        for item in kinds_for_engine(engine)
    ]


@router.post("/validate", response_model=JobValidationRead)
def validate_job(
    payload: JobCreate,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> JobValidationRead:
    """Check a job before it is saved. It writes no row."""
    errors = _validate(session, payload)
    overlap = _schedule_overlap(session, payload)
    if overlap:
        errors["schedule_cron"] = f"This target and time overlaps job {overlap}."
    checks: list[ValidationCheck] = []
    server = session.get(Server, payload.server_id)
    if server is not None:
        checks.append(ValidationCheck(name="Server enabled", ok=server.enabled))
        if server.credential_ref is not None:
            try:
                credential = load_credential(
                    session, SecretCipher.from_environment(), server.credential_ref
                )
                adapter = build_adapter(server, settings)
                version = adapter.detect_version()
                checks.append(
                    ValidationCheck(name="Tool works", ok=True, detail=version)
                )
                run_sql = getattr(adapter, "psql_run", None)
                if callable(run_sql):
                    run_sql(server_to_domain(server), credential, "SELECT 1")
                    checks.append(ValidationCheck(name="Credential works", ok=True))
            except (DbmonError, OSError, ValueError) as exc:
                checks.append(
                    ValidationCheck(name="Credential works", ok=False, detail=str(exc))
                )
        else:
            checks.append(
                ValidationCheck(name="Credential works", ok=False, detail="No password is stored.")
            )
    try:
        if payload.storage_target.strip().startswith(("sftp", "s3:")):
            build_storage(payload.storage_target, settings).list()
        else:
            root = Path(payload.storage_target.removeprefix("local:"))
            root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=root, prefix="dbmon-write-", delete=True):
                pass
        checks.append(ValidationCheck(name="Storage writable", ok=True))
    except (DbmonError, OSError) as exc:
        checks.append(
            ValidationCheck(name="Storage writable", ok=False, detail=str(exc))
        )
    chain = None
    if payload.backup_kind and server is not None:
        kind = kind_for(server.engine, payload.backup_kind)
        if kind and kind.requires_full:
            parent = session.get(BackupJob, payload.parent_job_id or 0)
            chain = f"Needs {parent.name}." if parent else "A parent full job is needed."
    checks.append(
        ValidationCheck(
            name="Chain ready",
            ok="parent_job_id" not in errors,
            detail=chain or "This job starts its own chain.",
        )
    )
    checks.append(
        ValidationCheck(
            name="No schedule overlap",
            ok=not overlap,
            detail=f"Overlaps {overlap}." if overlap else "No other job writes at this time.",
        )
    )
    return JobValidationRead(ok=not errors, errors=errors, checks=checks)


@router.post("/location/check", response_model=LocationCheckRead)
def check_location(
    payload: LocationCheckRequest,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> LocationCheckRead:
    """Check a job backup location before anything runs. It writes no row."""
    server = session.get(Server, payload.server_id)
    if server is None:
        return LocationCheckRead(
            ok=False, message="Choose a registered server, so the check has a target."
        )
    if server.engine == Engine.POSTGRESQL.value:
        return LocationCheckRead(ok=True, message=NO_LOCATION_MESSAGE)
    if server.credential_ref is None:
        return LocationCheckRead(
            ok=False,
            message="This server has no stored password, so add one before the check.",
        )
    try:
        credential = load_credential(
            session, SecretCipher.from_environment(), server.credential_ref
        )
        adapter = build_adapter(server, settings)
        report = adapter.check_location(
            server_to_domain(server), credential, payload.directory
        )
    except (DbmonError, OSError, ValueError) as exc:
        message = " ".join(str(exc).split())[:400]
        return LocationCheckRead(ok=False, message=message)
    return LocationCheckRead(
        ok=report.ok,
        message=report.message,
        path=report.path,
        free_bytes=report.free_bytes,
    )


@router.get("/{job_id}/retention-plan", response_model=RetentionPlanRead)
def retention_plan(
    job_id: int, session: Session = Depends(get_session)
) -> RetentionPlanRead:
    """Show what the current policy keeps and what it would remove."""
    job = session.get(BackupJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    report = apply_retention(session, job, dry_run=True)
    runs = session.exec(
        select(BackupRun).where(
            BackupRun.job_id == job_id,
            BackupRun.status.in_(("succeeded", "verified", "verified_remote")),
        )
    ).all()
    kept = [run for run in runs if (run.id or 0) not in {a.run_id for a in report.planned}]
    return RetentionPlanRead(
        files_kept=len(kept),
        files_to_delete=len(report.planned),
        bytes_kept=sum(run.size_bytes or 0 for run in kept),
        bytes_to_delete=sum(action.size_bytes or 0 for action in report.planned),
    )


@router.post("/{job_id}/retention-preview", response_model=RetentionPreviewRead)
def retention_preview(
    job_id: int, session: Session = Depends(get_session)
) -> RetentionPreviewRead:
    """List the files a cleanup would remove, without deleting them."""
    job = session.get(BackupJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    report = apply_retention(session, job, dry_run=True)
    return RetentionPreviewRead(
        policy=retention_summary(job),
        files=[
            RetentionFileRead(
                run_id=action.run_id,
                finished_at=action.finished_at,
                size_bytes=action.size_bytes,
                artifact_path=action.artifact_path,
                reason=action.reason,
            )
            for action in report.planned
        ],
        kept=[
            RetentionFileRead(
                run_id=action.run_id,
                finished_at=action.finished_at,
                size_bytes=action.size_bytes,
                artifact_path=action.artifact_path,
                reason=action.reason,
            )
            for action in report.kept
        ],
        bytes_freed=report.bytes_freed,
        bytes_kept=report.bytes_kept,
        agent_pending=list(report.agent_pending),
        skipped=list(report.skipped),
    )


@router.post("/{job_id}/cleanup", response_model=RetentionCleanupResult)
def apply_cleanup(
    job_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> RetentionCleanupResult:
    """Apply the cleanup for one job. It deletes only files inside the job folder."""
    job = session.get(BackupJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    actor = getattr(request.state, "admin", "") or "panel"
    report = apply_retention(session, job, actor=actor, dry_run=False)
    return RetentionCleanupResult(
        removed_run_ids=[action.run_id for action in report.deleted],
        bytes_freed=report.bytes_freed,
        agent_pending=list(report.agent_pending),
        skipped=list(report.skipped),
    )


@router.get("/{job_id}/cleanups", response_model=list[RetentionCleanupRead])
def list_cleanups(
    job_id: int, session: Session = Depends(get_session)
) -> list[RetentionCleanupRead]:
    """List the recorded cleanups of one job, newest first."""
    if session.get(BackupJob, job_id) is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    events = session.exec(
        select(AuditEvent)
        .where(AuditEvent.kind == "retention_applied", AuditEvent.job_id == job_id)
        .order_by(AuditEvent.created_at.desc())  # type: ignore[union-attr]
        .limit(50)
    ).all()
    rows: list[RetentionCleanupRead] = []
    for event in events:
        try:
            details = json.loads(event.details) if event.details else {}
        except ValueError:
            details = {}
        if not isinstance(details, dict):
            details = {}
        rows.append(
            RetentionCleanupRead(
                id=event.id or 0,
                occurred_at=event.created_at,
                actor=event.actor,
                message=event.message,
                policy_before=details.get("policy_before") or {},
                policy_after=details.get("policy_after") or {},
                removed_run_ids=[
                    int(value) for value in details.get("removed_run_ids") or []
                ],
                bytes_freed=int(details.get("bytes_freed") or 0),
                skipped=[str(value) for value in details.get("skipped") or []],
            )
        )
    return rows


@router.post("/{job_id}/duplicate", response_model=JobRead, status_code=201)
def duplicate_job(
    job_id: int,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> JobRead:
    """Copy a job as a disabled draft with a new name."""
    row = session.get(BackupJob, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    base = f"{row.name}-copy"
    name = base
    index = 2
    while _name_taken(session, name):
        name = f"{base}-{index}"
        index += 1
    data = row.model_dump(exclude={"id", "name", "created_at", "enabled"})
    copy = BackupJob(**data, name=name, enabled=False)
    session.add(copy)
    session.commit()
    session.refresh(copy)
    audit_changes(
        session,
        action="create",
        entity_type="job",
        entity_id=copy.id,
        entity_name=copy.name,
        after=model_values(copy, JOB_FIELDS),
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    audit_changes(
        session,
        action="create",
        entity_type="schedule",
        entity_id=copy.id,
        entity_name=copy.name,
        after=model_values(copy, ("schedule_cron", "timezone")),
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return to_read(session, copy)


@router.get("/preview", response_model=SchedulePreview)
def preview_schedule(
    cron: str,
    timezone: str = "Asia/Tehran",
    count: int = 3,
) -> SchedulePreview:
    """Return the next three run times for a cron expression."""
    try:
        zone = ZoneInfo(timezone)
    except (KeyError, ValueError):
        raise HTTPException(status_code=400, detail=f"Unknown timezone: {timezone}.") from None
    try:
        if not 1 <= count <= 10:
            raise HTTPException(status_code=400, detail="count must be between 1 and 10.")
        runs = next_runs(cron, datetime.now(zone), count=count)
    except InvalidCron as exc:
        raise HTTPException(status_code=400, detail=f"Invalid cron expression: {exc}") from exc
    return SchedulePreview(next_runs=runs, timezone=timezone)


@router.post("", response_model=JobRead, status_code=201)
def create_job(
    payload: JobCreate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Create one scheduled backup job."""
    errors = _validate(session, payload)
    if errors:
        return field_errors(400, errors)
    row = BackupJob(
        name=payload.name.strip(),
        server_id=payload.server_id,
        schedule_cron=payload.schedule_cron.strip(),
        storage_target=payload.storage_target.strip(),
    )
    _apply(row, payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    audit_changes(
        session,
        action="create",
        entity_type="job",
        entity_id=row.id,
        entity_name=row.name,
        after=model_values(row, JOB_FIELDS),
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    audit_changes(
        session,
        action="create",
        entity_type="schedule",
        entity_id=row.id,
        entity_name=row.name,
        after=model_values(row, ("schedule_cron", "timezone")),
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return to_read(session, row)


@router.put("/{job_id}", response_model=JobRead)
def update_job(
    job_id: int,
    payload: JobUpdate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Edit a job. A bad cron is refused and nothing is saved."""
    row = session.get(BackupJob, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    errors = _validate(session, payload, exclude_id=job_id)
    if errors:
        return field_errors(400, errors)
    before = model_values(row, JOB_FIELDS)
    _apply(row, payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    audit_changes(
        session,
        action="update",
        entity_type="job",
        entity_id=row.id,
        entity_name=row.name,
        before=before,
        after=model_values(row, JOB_FIELDS),
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    if before.get("agent_id") != row.agent_id:
        record_audit(
            session,
            action="update",
            entity_type="agent",
            entity_id=row.agent_id,
            entity_name=f"job:{row.name}",
            field_name="agent_id",
            old_value=str(before.get("agent_id")),
            new_value=str(row.agent_id),
            actor=actor_from_request(request),
            timezone=settings.local_timezone,
        )
    if before.get("schedule_cron") != row.schedule_cron or before.get("timezone") != row.timezone:
        audit_changes(
            session,
            action="update",
            entity_type="schedule",
            entity_id=row.id,
            entity_name=row.name,
            before={key: before.get(key) for key in ("schedule_cron", "timezone")},
            after=model_values(row, ("schedule_cron", "timezone")),
            actor=actor_from_request(request),
            timezone=settings.local_timezone,
        )
    return to_read(session, row)


@router.delete("/{job_id}", status_code=204)
def delete_job(
    job_id: int,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Delete a job that has no runs. Keep the history of a used job."""
    row = session.get(BackupJob, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    run = session.exec(select(BackupRun).where(BackupRun.job_id == job_id)).first()
    if run is not None:
        return field_error(
            409,
            "job",
            f"Job '{row.name}' has runs. Disable it instead to keep the history.",
        )
    before = model_values(row, JOB_FIELDS)
    name = row.name
    session.delete(row)
    session.commit()
    audit_changes(
        session,
        action="delete",
        entity_type="job",
        entity_id=job_id,
        entity_name=name,
        before=before,
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return None


@router.post("/{job_id}/run", response_model=RunRead)
def run_now(
    job_id: int,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Run a job now, with the same lock the scheduler uses."""
    job = session.get(BackupJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.agent_id is not None:
        return field_error(409, "job", "This job runs on its agent. Use the agent poll.")
    try:
        run, outcome = run_job_now(session, job, settings, actor="panel")
        record_audit(
            session,
            action="run",
            entity_type="job",
            entity_id=job.id,
            entity_name=job.name,
            field_name="run",
            new_value=f"run {run.id}: {run.status}",
            actor=actor_from_request(request),
            timezone=settings.local_timezone,
        )
        return to_run_read(session, run, outcome)
    except JobAlreadyRunning as exc:
        return field_error(409, "job", str(exc))


def to_run_read(session: Session, run: BackupRun, outcome=None) -> RunRead:
    """Convert one run row and add the job name."""
    job = session.get(BackupJob, run.job_id)
    return RunRead(
        id=run.id or 0,
        job_id=run.job_id,
        job_name=job.name if job else "",
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
        size_bytes=run.size_bytes,
        sha256=run.sha256,
        artifact_path=run.artifact_path,
        remote_status=run.remote_status,
        restore_test_status=run.restore_test_status,
        restore_tested_at=run.restore_tested_at,
        log_path=run.log_path,
        error=run.error,
        details=run.details,
    )


@router.put("/{job_id}/remote", response_model=JobRead)
def set_remote_destination(
    job_id: int,
    payload: JobRemoteUpdate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Pick one saved destination for a job, or clear it."""
    job = session.get(BackupJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if payload.remote_destination_id is not None:
        destination = session.get(Destination, payload.remote_destination_id)
        if destination is None:
            return field_error(
                400, "remote_destination_id", "That destination does not exist."
            )
        job.remote_destination_id = destination.id
        job.remote_target = None
    else:
        job.remote_destination_id = None
    before = model_values(job, ("remote_destination_id",))
    session.add(job)
    session.commit()
    session.refresh(job)
    audit_changes(
        session,
        action="update",
        entity_type="job",
        entity_id=job.id,
        entity_name=job.name,
        before=before,
        after=model_values(job, ("remote_destination_id",)),
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return to_read(session, job)
