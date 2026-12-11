"""Read-only backup run endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlmodel import Session, select

from app.adapters.storage.factory import build_storage
from app.api.deps import enforce_route_permission, get_app_settings, get_session
from app.config import Settings
from app.core.errors import DbmonError
from app.models import BackupJob, BackupRun
from app.schemas import (
    ManifestSummary,
    RestoreTestRead,
    RunDetailRead,
    RunHealthRead,
    RunRead,
)
from app.services.audit import actor_from_request, record_audit
from app.services.destinations import job_remote_storage
from app.services.restore_test import run_restore_test
from app.services.run_health import run_health
from app.services.runtime import load_execution

router = APIRouter(
    prefix="/api/runs",
    tags=["runs"],
    dependencies=[Depends(enforce_route_permission)],
)


@router.get("", response_model=list[RunRead])
def list_runs(
    job_id: int | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    session: Session = Depends(get_session),
) -> list[RunRead]:
    """List recent runs, newest first, with the job name."""
    statement = select(BackupRun).order_by(BackupRun.started_at.desc()).limit(limit)
    if job_id is not None:
        statement = statement.where(BackupRun.job_id == job_id)
    if status is not None:
        statement = statement.where(BackupRun.status == status)
    names = {row.id: row.name for row in session.exec(select(BackupJob)).all()}
    return [to_read(run, names.get(run.job_id, "")) for run in session.exec(statement).all()]


@router.get("/{run_id}", response_model=RunDetailRead)
def get_run(
    run_id: int,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> RunDetailRead:
    """Return one run and the summary of its stored manifest."""
    run = session.get(BackupRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    job = session.get(BackupJob, run.job_id)
    detail = RunDetailRead(**to_read(run, job.name if job else "").model_dump())
    if job is None:
        detail.manifest_error = "The job for this run was not found."
        return detail
    try:
        storage = build_storage(job.storage_target, settings)
        if not run.artifact_path:
            raise DbmonError("The run has no artifact path.")
        manifest = storage.read_manifest(Path(run.artifact_path).name)
    except (DbmonError, OSError) as exc:
        detail.manifest_error = str(exc)
        return detail
    detail.manifest = ManifestSummary(
        artifact_name=manifest.artifact_name,
        engine=manifest.engine,
        engine_version=manifest.engine_version,
        tool_version=manifest.tool_version,
        size_bytes=manifest.size_bytes,
        sha256=manifest.sha256,
        destination=manifest.destination,
        started_at=manifest.started_at,
        finished_at=manifest.finished_at,
        fingerprint_tables=(
            len(manifest.fingerprint.tables) if manifest.fingerprint else None
        ),
        restore_test_status=(
            str(manifest.restore_test.get("status"))
            if manifest.restore_test and manifest.restore_test.get("status") is not None
            else None
        ),
    )
    return detail


def to_read(run: BackupRun, job_name: str) -> RunRead:
    """Convert a run row for the list and detail screens."""
    return RunRead(
        id=run.id or 0,
        job_id=run.job_id,
        job_name=job_name,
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
        held=run.held,
        held_by=run.held_by,
        held_at=run.held_at,
        agent_cleanup=run.agent_cleanup,
    )


@router.get("/{run_id}/checks", response_model=RunHealthRead)
def check_run(
    run_id: int,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Check the local copy, the manifest and the remote copy of one run."""
    run = session.get(BackupRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    job = session.get(BackupJob, run.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    local = build_storage(job.storage_target, settings)
    try:
        remote = job_remote_storage(session, job, settings)
    except DbmonError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    local_state, remote_state, manifest, detail = run_health(run, local, remote)
    return RunHealthRead(
        run_id=run.id or 0,
        local=local_state,
        remote=remote_state,
        manifest=manifest,
        detail=detail,
    )


@router.post("/{run_id}/restore-test", response_model=RestoreTestRead)
def restore_test(
    run_id: int,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Restore one run into a scratch database and compare fingerprints."""
    run = session.get(BackupRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    job = session.get(BackupJob, run.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    try:
        execution = load_execution(session, job, settings)
    except DbmonError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    result = run_restore_test(
        session=session,
        run=run,
        job=job,
        execution=execution,
        settings=settings,
        remote=execution.remote,
    )
    record_audit(
        session,
        action="restore",
        entity_type="job",
        entity_id=job.id,
        entity_name=job.name,
        field_name="restore_test",
        new_value=result.status,
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return RestoreTestRead(
        status=result.status,
        detail=result.detail,
        tables_checked=result.tables_checked,
        problems=list(result.problems),
    )
