"""Artifact inventory, download links and legal hold."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlmodel import Session, select

from app.api.deps import enforce_route_permission, get_app_settings, get_session
from app.config import Settings
from app.models import BackupJob, BackupRun, utcnow
from app.schemas import ArtifactRead, HoldUpdate
from app.services.audit import actor_from_request, record_audit
from app.services.retention import local_storage_root

router = APIRouter(
    prefix="/api/artifacts",
    tags=["artifacts"],
    dependencies=[Depends(enforce_route_permission)],
)


def _state(run: BackupRun) -> str:
    if run.held:
        return "held"
    if run.status == "expired":
        return "expired"
    if run.status in {"succeeded", "verified", "verified_remote"}:
        return "verified"
    if run.status in {"failed", "timed_out"}:
        return "unverified"
    return "pending"


def to_read(session: Session, run: BackupRun) -> ArtifactRead:
    job = session.get(BackupJob, run.job_id)
    parent = session.get(BackupJob, job.parent_job_id) if job and job.parent_job_id else None
    return ArtifactRead(
        run_id=run.id or 0,
        job_id=run.job_id,
        job_name=job.name if job else "",
        chain_job=parent.name if parent else "",
        backup_kind=job.backup_kind if job else "full",
        created_at=run.started_at,
        size_bytes=run.size_bytes,
        sha256=run.sha256,
        state=_state(run),
        held=run.held,
        held_by=run.held_by,
        held_at=run.held_at,
        artifact_path=run.artifact_path,
    )


@router.get("", response_model=list[ArtifactRead])
def list_artifacts(
    job_id: int | None = None,
    session: Session = Depends(get_session),
) -> list[ArtifactRead]:
    """List every stored artifact, newest first."""
    statement = select(BackupRun).order_by(BackupRun.started_at.desc())
    if job_id is not None:
        statement = statement.where(BackupRun.job_id == job_id)
    return [to_read(session, run) for run in session.exec(statement).all()]


@router.post("/{run_id}/hold", response_model=ArtifactRead)
def set_hold(
    run_id: int,
    payload: HoldUpdate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> ArtifactRead:
    """Pin or unpin one artifact. Retention skips every held artifact."""
    run = session.get(BackupRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    if run.status == "expired" and payload.held:
        raise HTTPException(status_code=409, detail="An expired run has no file to hold.")
    was_held = run.held
    run.held = payload.held
    if payload.held:
        run.held_by = getattr(request.state, "admin", "") or "panel"
        run.held_at = utcnow()
    else:
        run.held_by = ""
        run.held_at = None
    session.add(run)
    session.commit()
    session.refresh(run)
    if was_held != run.held:
        record_audit(
            session,
            action="update",
            entity_type="job",
            entity_id=run.job_id,
            entity_name=f"run:{run.id}",
            field_name="held",
            old_value=str(was_held).lower(),
            new_value=str(run.held).lower(),
            actor=actor_from_request(request),
            timezone=settings.local_timezone,
        )
    return to_read(session, run)


@router.get("/{run_id}/download")
def download_artifact(run_id: int, session: Session = Depends(get_session)):
    """Download the local artifact for one run.

    The stored path may come from an agent report, so it is only served when
    it resolves inside the job's own local storage folder. No other file on
    the host can be read through this route.
    """
    run = session.get(BackupRun, run_id)
    if run is None or not run.artifact_path:
        raise HTTPException(status_code=404, detail="Artifact not found.")
    job = session.get(BackupJob, run.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Artifact not found.")
    root = local_storage_root(job.storage_target)
    if root is None:
        raise HTTPException(
            status_code=404, detail="Only a local artifact can be downloaded."
        )
    path = Path(run.artifact_path)
    try:
        resolved = path.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail="Artifact not found.") from None
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="The artifact is not on this server.")
    return FileResponse(resolved, filename=resolved.name)


__all__ = ["router", "to_read"]
