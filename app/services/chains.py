"""Backup chain checks shared by the panel, scheduler and agent API."""

from __future__ import annotations

from sqlmodel import Session, select

from app.models import BackupJob, BackupRun, Server
from app.services.backup_kinds import kind_for

SUCCESS = ("succeeded", "verified", "verified_remote")


def chain_problem(session: Session, job: BackupJob) -> str | None:
    """Return why a chain job cannot run, or None when it is ready."""
    server = session.get(Server, job.server_id)
    engine = server.engine if server else ""
    spec = kind_for(engine, job.backup_kind)
    if spec is not None and not spec.implemented:
        return spec.refused_reason or f"{spec.label} is declared but not available yet."
    if spec is None:
        return "This backup kind is not supported by the server engine."
    if not spec.requires_full:
        return None
    if job.parent_job_id is None:
        return "This kind needs a parent full backup."
    parent = session.get(BackupJob, job.parent_job_id)
    if parent is None:
        return "The parent full job was not found."
    if parent.id == job.id:
        return "A job cannot be its own parent."
    run = session.exec(
        select(BackupRun)
        .where(BackupRun.job_id == parent.id, BackupRun.status.in_(SUCCESS))
        .order_by(BackupRun.started_at.desc())
    ).first()
    if run is None:
        return f"Parent full job {parent.name} has no successful run yet."
    if engine == "sqlserver" and job.backup_kind == "transaction_log":
        return _log_chain_problem(session, job)
    return None


def _log_chain_problem(session: Session, job: BackupJob) -> str | None:
    """A SQL Server log chain breaks when the last log backup failed."""
    latest = session.exec(
        select(BackupRun)
        .where(BackupRun.job_id == job.id)
        .order_by(BackupRun.started_at.desc())
    ).first()
    if latest is None or latest.status in SUCCESS:
        return None
    return (
        f"The log chain is broken: the last log backup of {job.name} is "
        f"{latest.status}. Run a full backup first."
    )


def parent_for(session: Session, job: BackupJob) -> BackupJob | None:
    return session.get(BackupJob, job.parent_job_id) if job.parent_job_id else None


__all__ = ["chain_problem", "parent_for"]
