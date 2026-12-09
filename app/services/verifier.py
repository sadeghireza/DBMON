"""Verify stored artifacts and map the result to a run status."""

from __future__ import annotations

from pathlib import Path

from sqlmodel import Session

from app.adapters.base import StorageAdapter
from app.core.enums import RunStatus
from app.core.health import HealthReport
from app.models import BackupRun, utcnow


def verify_artifact(storage: StorageAdapter, artifact_path: str | Path) -> HealthReport:
    """Check the stored file against its SHA-256 manifest."""
    return storage.verify(Path(artifact_path).name)


def status_for(report: HealthReport) -> RunStatus:
    return RunStatus.VERIFIED if report.ok else RunStatus.FAILED


def record_verification(session: Session, run: BackupRun, report: HealthReport) -> BackupRun:
    """Save the verification result on an existing run row."""
    run.status = status_for(report).value
    run.size_bytes = report.size_bytes
    if report.sha256:
        run.sha256 = report.sha256
    if not report.ok:
        run.error = "Health check failed: " + ",".join(report.issue_codes())
    run.finished_at = run.finished_at or utcnow()
    session.add(run)
    session.commit()
    session.refresh(run)
    return run
