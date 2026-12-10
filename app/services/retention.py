"""Apply bucket retention to stored artifacts.

Only files inside the job storage root with a DBMON manifest are deleted.
The manifest is removed first. A missing or foreign manifest always wins
over deletion: the file stays.
"""

from __future__ import annotations

import json
import shutil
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
from app.models import BackupJob, BackupRun, Destination
from app.services.audit import record_event
from app.services.destinations import job_remote_storage
from app.services.notifier import NotificationEvent, NotifierRegistry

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
    finished_at: datetime | None = None
    size_bytes: int | None = None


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


def _chain_protected(
    session: Session, job: BackupJob, snapshots: list[RunSnapshot]
) -> tuple[set[int], dict[int, str]]:
    """Keep the parent full runs that a retained child chain still needs."""
    if job.id is None:
        return set(), {}
    children = session.exec(
        select(BackupJob).where(BackupJob.parent_job_id == job.id)
    ).all()
    if not children:
        return set(), {}
    active = {snapshot.run_id: snapshot for snapshot in snapshots if snapshot.finished_at}
    protected: set[int] = set()
    reasons: dict[int, str] = {}
    ordered = sorted(active.values(), key=lambda item: item.finished_at or datetime.min)
    for child in children:
        child_runs = session.exec(
            select(BackupRun).where(
                BackupRun.job_id == child.id,
                BackupRun.status.in_(ACTIVE_STATUSES),  # type: ignore[attr-defined]
            )
        ).all()
        if not child_runs:
            continue
        newest_child = max(child_runs, key=lambda row: row.started_at)
        needed = [
            item
            for item in ordered
            if item.finished_at is not None
            and item.finished_at <= (newest_child.finished_at or newest_child.started_at)
        ]
        chosen = needed[-1] if needed else ordered[-1]
        if chosen is not None:
            protected.add(chosen.run_id)
            reasons[chosen.run_id] = f"needed by chain job {child.name}"
    return protected, reasons


def _with_size_cap(
    snapshots: list[RunSnapshot],
    expired: list[RunSnapshot],
    job: BackupJob,
    session: Session,
) -> list[RunSnapshot]:
    """Add the oldest extra runs until the job is below its size cap."""
    cap = int(job.size_cap_gb * 1024**3)
    if cap <= 0:
        return expired
    protected, _ = _chain_protected(session, job, snapshots)
    used = sum(snapshot.size_bytes or 0 for snapshot in snapshots)
    chosen = list(expired)
    for snapshot in chosen:
        used -= snapshot.size_bytes or 0
    candidates = sorted(
        (
            item
            for item in snapshots
            if item.finished_at
            and not item.held
            and item.run_id not in {row.run_id for row in chosen}
            and item.run_id not in protected
        ),
        key=lambda item: item.finished_at or datetime.min,
    )
    for candidate in candidates:
        if used <= cap:
            break
        chosen.append(candidate)
        used -= candidate.size_bytes or 0
    return chosen


def _remote_candidates(
    session: Session,
    job: BackupJob,
    snapshots: list[RunSnapshot],
    now: datetime | None,
) -> list[RunSnapshot]:
    """Use the second destination's own retention rules."""
    remote_defaults = (30, 7, 7, 4, 12, 4)
    remote_values = (
        job.remote_retention_days,
        job.remote_retention_copies,
        job.remote_keep_daily,
        job.remote_keep_weekly,
        job.remote_keep_monthly,
        job.remote_keep_yearly,
    )
    local_defaults = (0, 1, 7, 4, 12, 4)
    local_values = (
        job.retention_days,
        job.retention_copies,
        job.keep_daily,
        job.keep_weekly,
        job.keep_monthly,
        job.keep_yearly,
    )
    if remote_values == remote_defaults and local_values != local_defaults:
        # A job made before remote retention existed copies the local policy.
        remote_policy = BucketRetentionPolicy(
            keep_daily=job.keep_daily,
            keep_weekly=job.keep_weekly,
            keep_monthly=job.keep_monthly,
            keep_yearly=job.keep_yearly,
            keep_days=job.retention_days,
            keep_copies=job.retention_copies,
            timezone=job.timezone,
        )
    else:
        remote_policy = BucketRetentionPolicy(
            keep_daily=job.remote_keep_daily,
            keep_weekly=job.remote_keep_weekly,
            keep_monthly=job.remote_keep_monthly,
            keep_yearly=job.remote_keep_yearly,
            keep_days=job.remote_retention_days,
            keep_copies=job.remote_retention_copies,
            timezone=job.timezone,
        )
    protected, _ = _chain_protected(session, job, snapshots)
    return [
        item
        for item in select_for_bucket_deletion(snapshots, remote_policy, now)
        if item.run_id not in protected
    ]


def _check_free_space(session: Session, job: BackupJob, *, actor: str) -> None:
    """Record and send one alert when a local destination is too full."""
    root = local_storage_root(job.storage_target)
    if root is None:
        return
    destination = session.exec(
        select(Destination).where(Destination.path == str(root))
    ).first()
    threshold = destination.min_free_percent if destination else 0
    if threshold <= 0 or not root.exists():
        return
    usage = shutil.disk_usage(root)
    free_percent = usage.free / usage.total * 100 if usage.total else 100
    if free_percent >= threshold:
        return
    message = (
        f"Storage {root} has {free_percent:.1f}% free, below the {threshold}% threshold."
    )
    record_event(
        session,
        kind="storage_threshold",
        actor=actor,
        message=message,
        job_id=job.id,
        details={"free_percent": round(free_percent, 1), "threshold": threshold},
    )
    NotifierRegistry().notify(
        NotificationEvent(
            kind="storage_threshold",
            subject=f"Storage low for {job.name}",
            body=message,
            severity="error",
        )
    )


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
        keep_yearly=job.keep_yearly,
        keep_days=job.retention_days,
        keep_copies=job.retention_copies,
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
            held=row.held,
        )
        for row in rows
    ]
    expired = _with_size_cap(
        snapshots, select_for_bucket_deletion(snapshots, policy, now), job, session
    )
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
        expired=_remote_candidates(session, job, snapshots, now),
        by_id=by_id,
        remote=remote,
        dry_run=dry_run,
    )
    _check_free_space(session, job, actor=actor)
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
    protected, chain_reasons = _chain_protected(session, job, snapshots)
    for snapshot in expired:
        row = by_id.get(snapshot.run_id)
        if row is None:
            continue
        if row.held:
            skipped.append(f"run {row.id}: legal hold")
            continue
        if (row.id or 0) in protected:
            skipped.append(
                f"run {row.id}: {chain_reasons.get(row.id or 0, 'needed by a child chain')}"
            )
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
                finished_at=row.finished_at,
                size_bytes=row.size_bytes,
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


def agent_cleanup_plan(
    session: Session, job: BackupJob, *, now: datetime | None = None
) -> list[tuple[int, str]]:
    """Return (run id, file name) pairs the agent host should delete."""
    if job.id is None:
        return []
    policy = BucketRetentionPolicy(
        keep_daily=job.keep_daily,
        keep_weekly=job.keep_weekly,
        keep_monthly=job.keep_monthly,
        keep_yearly=job.keep_yearly,
        keep_days=job.retention_days,
        keep_copies=job.retention_copies,
        timezone=job.timezone,
    )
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
            held=row.held,
        )
        for row in rows
    ]
    expired = _with_size_cap(
        snapshots, select_for_bucket_deletion(snapshots, policy, now), job, session
    )
    protected, _ = _chain_protected(session, job, snapshots)
    by_id = {row.id: row for row in rows}
    plan: list[tuple[int, str]] = []
    for snapshot in expired:
        row = by_id.get(snapshot.run_id)
        if row is None or row.held or snapshot.run_id in protected or not row.artifact_path:
            continue
        plan.append((snapshot.run_id, Path(row.artifact_path).name))
    return plan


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
    "agent_cleanup_plan",
    "apply_retention",
    "local_storage_root",
]
