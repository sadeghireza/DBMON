"""Backup job settings: list jobs and choose their remote destination."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.api.deps import get_session
from app.api.validation import field_error
from app.models import BackupJob, Destination
from app.schemas import JobRead, JobRemoteUpdate

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("", response_model=list[JobRead])
def list_jobs(session: Session = Depends(get_session)) -> list[BackupJob]:
    """List jobs with the saved remote destination they use."""
    return list(session.exec(select(BackupJob).order_by(BackupJob.name)).all())


@router.put("/{job_id}/remote", response_model=JobRead)
def set_remote_destination(
    job_id: int,
    payload: JobRemoteUpdate,
    session: Session = Depends(get_session),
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
    session.add(job)
    session.commit()
    session.refresh(job)
    return job
