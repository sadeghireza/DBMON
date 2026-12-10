"""Apply bucket retention to stored artifacts.

Only files inside the job storage root with a DBMON manifest are deleted.
The manifest is removed first. A missing or foreign manifest always wins
over deletion: the file stays.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.adapters.base import StorageAdapter
from app.config import Settings
from app.core.artifact_manifest import MANIFEST_SUFFIX
from app.core.domain import BucketRetentionPolicy, RunSnapshot
from app.core.enums import RunStatus
from app.core.errors import DbmonError
from app.core.retention import select_for_bucket_deletion
from app.models import BackupJob, BackupRun
from app.services.audit import record_event
from app.services.destinations import job_remote_storage

ACTIVE_STATUSES = (
    RunStatus.SUCCEEDED.value,
    RunStatus.VERIFIED.value,
    RunStatus.VERIFIED_REMOTE.value,
)


@dataclass(frozen=True, slots=True)
class RetentionAction:
    """One artifact that retention plans to remove."""

    run_id: int
    artifact_path: str
    manifest_path: str


@dataclass(frozen=True, slots=True)
class RetentionReport:
    """What retention planned, removed and skipped."""

    dry_run: bool
    planned: tuple[RetentionAction, ...] = ()
    deleted: tuple[RetentionAction, ...] = ()
    skipped: tuple[str, ...] = field(default_factory=tuple)
    remote_planned: tuple[str, ...] = ()
    remote_deleted: tuple[str, ...] = ()


def local_storage_root(storage_target: str) -> Path | None:
    """Return the local root of a storage target, or None for remote targets."""
    if storage_target.startswith(("sftp://", "sftp:", "s3://")):
        return None
    return Path(storage_target.removeprefix("local:")).resolve()


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return False
    return True


def _owned_paths(run: BackupRun, root: Path) -> tuple[Path, Path] | str:
    """Return the artifact and manifest paths when DBMON owns them."""
    if not run.artifact_path:
        return "run has no artifact path"
    artifact = Path(run.artifact_path)
    if not _is_inside(artifact, root):
        return "artifact is outside the storage root"
    if not artifact.is_file():
        return "artifact file is missing"
    manifest = Path(run.manifest_path) if run.manifest_path else artifact.with_name(
        artifact.name + MANIFEST_SUFFIX
    )
    if not _is_inside(manifest, root):
        return "manifest is outside the storage root"
    if not manifest.is_file():
        return "manifest is missing, so the file is not deleted"
    try:
        data: Any = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "manifest cannot be read"
    if not isinstance(data, dict):
        return "manifest is not a JSON object"
    if data.get("artifact_name") != artifact.name:
        return "manifest names a different artifact"
    if not isinstance(data.get("sha256"), str):
        return "manifest has no SHA-256 value"
    if run.sha256 and data.get("sha256") != run.sha256:
        return "manifest checksum does not match the run"
    return artifact, manifest


def _delete_paths(action: RetentionAction) -> None:
    """Delete the manifest first, then the artifact."""
    manifest = Path(action.manifest_path)
    artifact = Path(action.artifact_path)
    manifest.unlink(missing_ok=True)
    artifact.unlink(missing_ok=True)


def apply_retention(
    session: Session,
    job: BackupJob,
    *,
    actor: str = "scheduler",
    dry_run: bool = False,
    now: datetime | None = None,
    settings: Settings | None = None,
    remote: StorageAdapter | None = None,
) -> RetentionReport:
    """Delete old artifacts for one job according to its bucket policy."""
    if job.id is None:
        raise ValueError("The job has no database id.")
    policy = BucketRetentionPolicy(
        keep_daily=job.keep_daily,
        keep_weekly=job.keep_weekly,
        keep_monthly=job.keep_monthly,
        timezone=job.timezone,
    )
    root = local_storage_root(job.storage_target)
    rows = list(
        session.exec(
            select(BackupRun).where(
                BackupRun.job_id == job.id,
                BackupRun.status.in_(ACTIVE_STATUSES),  # type: ignore[attr-defined]
                BackupRun.finished_at.is_not(None),  # type: ignore[union-attr]
            )
        ).all()
    )
    snapshots = [
        RunSnapshot(
            run_id=row.id or 0,
            job_id=row.job_id,
            status=RunStatus(row.status),
            finished_at=row.finished_at,
            size_bytes=row.size_bytes,
        )
        for row in rows
    ]
    expired = select_for_bucket_deletion(snapshots, policy)
    if remote is None and settings is not None:
        try:
            remote = job_remote_storage(session, job, settings)
        except DbmonError as exc:
            remote = None
            skipped_remote: tuple[str, ...] = (f"remote destination: {exc}",)
        else:
            skipped_remote = ()
    else:
        skipped_remote = ()

    by_id = {row.id: row for row in rows}
    remote_planned, remote_deleted, remote_skipped = _prune_remote(
        expired=expired,
        by_id=by_id,
        remote=remote,
        dry_run=dry_run,
    )
    if root is None:
        report = RetentionReport(
            dry_run=dry_run,
            skipped=("job storage target is not local; no files were deleted",)
            + tuple(remote_skipped)
            + skipped_remote,
            remote_planned=tuple(remote_planned),
            remote_deleted=tuple(remote_deleted),
        )
        _record(session, job, report, actor)
        return report

    planned: list[RetentionAction] = []
    skipped: list[str] = [*remote_skipped, *skipped_remote]
    for snapshot in expired:
        row = by_id.get(snapshot.run_id)
        if row is None:
            continue
        owned = _owned_paths(row, root)
        if isinstance(owned, str):
            skipped.append(f"run {row.id}: {owned}")
            continue
        artifact, manifest = owned
        planned.append(
            RetentionAction(
                run_id=row.id or 0,
                artifact_path=str(artifact),
                manifest_path=str(manifest),
            )
        )

    deleted: list[RetentionAction] = []
    if not dry_run:
        for action in planned:
            try:
                _delete_paths(action)
            except OSError as exc:
                skipped.append(f"run {action.run_id}: {exc}")
                continue
            row = by_id.get(action.run_id)
            if row is not None:
                row.status = RunStatus.EXPIRED.value
                session.add(row)
            deleted.append(action)
        session.commit()

    report = RetentionReport(
        dry_run=dry_run,
        planned=tuple(planned),
        deleted=tuple(deleted),
        skipped=tuple(skipped),
        remote_planned=tuple(remote_planned),
        remote_deleted=tuple(remote_deleted),
    )
    _record(session, job, report, actor)
    return report


def _remote_name(run: BackupRun) -> str | None:
    """Return the artifact name on the remote destination."""
    reference = run.remote_artifact_path or run.artifact_path
    if not reference:
        return None
    name = Path(reference).name
    return name or None


def _prune_remote(
    *,
    expired: list[RunSnapshot],
    by_id: dict[int | None, BackupRun],
    remote: StorageAdapter | None,
    dry_run: bool,
) -> tuple[list[str], list[str], list[str]]:
    """Delete expired remote copies, or list them in a dry run."""
    if remote is None:
        return [], [], []
    names: list[str] = []
    for snapshot in expired:
        row = by_id.get(snapshot.run_id)
        name = _remote_name(row) if row is not None else None
        if name and name not in names:
            names.append(name)
    planned = [f"run:{name}" for name in names]
    if dry_run:
        return planned, [], []
    deleted: list[str] = []
    skipped: list[str] = []
    for name in names:
        try:
            remote.delete(name)
        except (DbmonError, OSError) as exc:
            skipped.append(f"remote {name}: {exc}")
            continue
        deleted.append(f"run:{name}")
    return planned, deleted, skipped


def _record(session: Session, job: BackupJob, report: RetentionReport, actor: str) -> None:
    kind = "retention_dry_run" if report.dry_run else "retention_applied"
    record_event(
        session,
        kind=kind,
        actor=actor,
        message=(
            f"Retention job={job.name} planned={len(report.planned)} "
            f"deleted={len(report.deleted)} skipped={len(report.skipped)}"
        ),
        job_id=job.id,
        details={
            "planned": [action.run_id for action in report.planned],
            "deleted": [action.run_id for action in report.deleted],
            "skipped": list(report.skipped),
            "remote_planned": list(report.remote_planned),
            "remote_deleted": list(report.remote_deleted),
            "dry_run": report.dry_run,
        },
    )


__all__ = [
    "MANIFEST_SUFFIX",
    "RetentionAction",
    "RetentionReport",
    "apply_retention",
    "local_storage_root",
]
