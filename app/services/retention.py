"""Apply the retention policy of one job to its stored artifacts.

Only files inside the job storage root with a DBMON manifest are deleted.
The manifest is removed first. A missing or foreign manifest always wins
over deletion: the file stays. A preview (dry run) writes no audit row and
sends no alert; it only reads.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.adapters.base import StorageAdapter
from app.config import Settings
from app.core.artifact_manifest import MANIFEST_SUFFIX
from app.core.domain import BucketRetentionPolicy, RunSnapshot
from app.core.enums import RunStatus
from app.core.errors import DbmonError
from app.core.retention import retained_ids, select_for_bucket_deletion
from app.models import BackupJob, BackupRun, Destination
from app.services.audit import record_event
from app.services.destinations import job_remote_storage
from app.services.notifier import NotificationEvent, NotifierRegistry

ACTIVE_STATUSES = (
    RunStatus.SUCCEEDED.value,
    RunStatus.VERIFIED.value,
    RunStatus.VERIFIED_REMOTE.value,
)

POLICY_REASON = "outside the keep window and not kept by a daily, weekly, monthly or yearly rule"


@dataclass(frozen=True, slots=True)
class RetentionAction:
    """One artifact that retention plans to remove or keep."""

    run_id: int
    artifact_path: str
    manifest_path: str
    finished_at: datetime | None = None
    size_bytes: int | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class RetentionReport:
    """What retention planned, removed, kept and skipped."""

    dry_run: bool
    planned: tuple[RetentionAction, ...] = ()
    deleted: tuple[RetentionAction, ...] = ()
    kept: tuple[RetentionAction, ...] = ()
    agent_pending: tuple[int, ...] = ()
    skipped: tuple[str, ...] = field(default_factory=tuple)
    remote_planned: tuple[str, ...] = ()
    remote_deleted: tuple[str, ...] = ()
    policy: dict[str, object] = field(default_factory=dict)

    @property
    def bytes_freed(self) -> int:
        removed = self.deleted if self.deleted else self.planned
        return sum(action.size_bytes or 0 for action in removed)

    @property
    def bytes_kept(self) -> int:
        return sum(action.size_bytes or 0 for action in self.kept)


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


def policy_of(job: BackupJob) -> BucketRetentionPolicy:
    """Read the stored policy of one job."""
    return BucketRetentionPolicy(
        keep_daily=job.keep_daily,
        keep_weekly=job.keep_weekly,
        keep_monthly=job.keep_monthly,
        keep_yearly=job.keep_yearly,
        keep_days=job.retention_days,
        keep_copies=job.retention_copies,
        timezone=job.timezone,
    )


def policy_values(job: BackupJob) -> dict[str, object]:
    """Return the policy as a small dictionary for the audit record."""
    return {
        "keep_days": job.retention_days,
        "keep_copies": job.retention_copies,
        "keep_daily": job.keep_daily,
        "keep_weekly": job.keep_weekly,
        "keep_monthly": job.keep_monthly,
        "keep_yearly": job.keep_yearly,
        "size_cap_gb": job.size_cap_gb,
        "timezone": job.timezone,
    }


def _snapshots(rows: list[BackupRun]) -> list[RunSnapshot]:
    return [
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


def _chain_protected(
    session: Session,
    job: BackupJob,
    snapshots: list[RunSnapshot],
    now: datetime | None = None,
) -> tuple[set[int], dict[int, str]]:
    """Keep a parent full run while a retained child run still needs it."""
    if job.id is None:
        return set(), {}
    children = session.exec(
        select(BackupJob).where(BackupJob.parent_job_id == job.id)
    ).all()
    if not children:
        return set(), {}
    parents = sorted(
        (snapshot for snapshot in snapshots if snapshot.finished_at),
        key=lambda item: item.finished_at or datetime.min,
    )
    if not parents:
        return set(), {}
    protected: set[int] = set()
    reasons: dict[int, str] = {}
    for child in children:
        child_rows = list(
            session.exec(
                select(BackupRun).where(
                    BackupRun.job_id == child.id,
                    BackupRun.status.in_(ACTIVE_STATUSES),  # type: ignore[attr-defined]
                    BackupRun.finished_at.is_not(None),  # type: ignore[union-attr]
                )
            ).all()
        )
        child_snapshots = _snapshots(child_rows)
        if not child_snapshots:
            continue
        kept_children = retained_ids(child_snapshots, policy_of(child), now)
        for child_run in sorted(
            child_snapshots, key=lambda item: item.finished_at or datetime.min
        ):
            if child_run.run_id not in kept_children or child_run.finished_at is None:
                continue
            needed = [
                parent
                for parent in parents
                if parent.finished_at is not None
                and parent.finished_at <= child_run.finished_at
            ]
            chosen = needed[-1] if needed else parents[0]
            protected.add(chosen.run_id)
            reasons[chosen.run_id] = (
                f"needed by retained run {child_run.run_id} of chain job {child.name}"
            )
    return protected, reasons


def _with_size_cap(
    snapshots: list[RunSnapshot],
    expired: list[RunSnapshot],
    job: BackupJob,
    session: Session,
    now: datetime | None = None,
) -> tuple[list[RunSnapshot], set[int]]:
    """Add the oldest extra runs until the job is below its size cap."""
    cap = int(job.size_cap_gb * 1024**3)
    if cap <= 0:
        return expired, set()
    protected, _ = _chain_protected(session, job, snapshots, now)
    used = sum(snapshot.size_bytes or 0 for snapshot in snapshots)
    chosen = list(expired)
    chosen_ids = {snapshot.run_id for snapshot in chosen}
    for snapshot in chosen:
        used -= snapshot.size_bytes or 0
    candidates = sorted(
        (
            item
            for item in snapshots
            if item.finished_at
            and not item.held
            and item.run_id not in chosen_ids
            and item.run_id not in protected
        ),
        key=lambda item: item.finished_at or datetime.min,
    )
    cap_ids: set[int] = set()
    for candidate in candidates:
        if used <= cap:
            break
        chosen.append(candidate)
        cap_ids.add(candidate.run_id)
        used -= candidate.size_bytes or 0
    return chosen, cap_ids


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
    protected, _ = _chain_protected(session, job, snapshots, now)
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


def _reason(job: BackupJob, run_id: int, cap_ids: set[int]) -> str:
    if run_id in cap_ids:
        return f"total size is over the {job.size_cap_gb:g} GB cap"
    return POLICY_REASON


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
    moment = now or datetime.now(UTC)
    policy = policy_of(job)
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
    snapshots = _snapshots(rows)
    expired, cap_ids = _with_size_cap(
        snapshots, select_for_bucket_deletion(snapshots, policy, moment), job, session, moment
    )
    protected, chain_reasons = _chain_protected(session, job, snapshots, moment)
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
        expired=_remote_candidates(session, job, snapshots, moment),
        by_id=by_id,
        remote=remote,
        dry_run=dry_run,
    )
    if not dry_run:
        _check_free_space(session, job, actor=actor)

    planned: list[RetentionAction] = []
    kept: list[RetentionAction] = []
    agent_pending: list[int] = []
    skipped: list[str] = [*remote_skipped, *skipped_remote]
    if root is None:
        skipped.append("job storage target is not local; no files were deleted")

    planned_ids: set[int] = set()
    if root is not None:
        for snapshot in expired:
            row = by_id.get(snapshot.run_id)
            if row is None:
                continue
            if row.held:
                skipped.append(f"run {row.id}: legal hold")
                continue
            if (row.id or 0) in protected:
                reason = chain_reasons.get(row.id or 0, "needed by a chain")
                skipped.append(f"run {row.id}: {reason}")
                continue
            owned = _owned_paths(row, root)
            if isinstance(owned, str):
                skipped.append(f"run {row.id}: {owned}")
                continue
            if job.agent_id is not None:
                agent_pending.append(row.id or 0)
                continue
            artifact, manifest = owned
            planned.append(
                RetentionAction(
                    run_id=row.id or 0,
                    artifact_path=str(artifact),
                    manifest_path=str(manifest),
                    finished_at=row.finished_at,
                    size_bytes=row.size_bytes,
                    reason=_reason(job, row.id or 0, cap_ids),
                )
            )
            planned_ids.add(row.id or 0)

    kept_ids = {row.id or 0 for row in rows} - planned_ids - set(agent_pending)
    for run_id in kept_ids:
        row = by_id.get(run_id)
        if row is None:
            continue
        if row.held:
            reason = "legal hold"
        elif run_id in protected:
            reason = chain_reasons.get(run_id, "needed by a chain job")
        else:
            reason = "kept by the policy"
        kept.append(
            RetentionAction(
                run_id=run_id,
                artifact_path=row.artifact_path or "",
                manifest_path=row.manifest_path or "",
                finished_at=row.finished_at,
                size_bytes=row.size_bytes,
                reason=reason,
            )
        )

    deleted: list[RetentionAction] = []
    if not dry_run:
        pending_ids: list[int] = []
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
        for run_id in agent_pending:
            row = by_id.get(run_id)
            if row is not None:
                row.agent_cleanup = "pending"
                session.add(row)
                pending_ids.append(run_id)
        session.commit()
        agent_pending = pending_ids

    report = RetentionReport(
        dry_run=dry_run,
        planned=tuple(planned),
        deleted=tuple(deleted),
        kept=tuple(kept),
        agent_pending=tuple(agent_pending),
        skipped=tuple(skipped),
        remote_planned=tuple(remote_planned),
        remote_deleted=tuple(remote_deleted),
        policy=policy_values(job),
    )
    if not dry_run:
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
    policy = policy_of(job)
    rows = list(
        session.exec(
            select(BackupRun).where(
                BackupRun.job_id == job.id,
                BackupRun.status.in_(ACTIVE_STATUSES),  # type: ignore[attr-defined]
                BackupRun.finished_at.is_not(None),  # type: ignore[union-attr]
            )
        ).all()
    )
    snapshots = _snapshots(rows)
    expired, _cap_ids = _with_size_cap(
        snapshots, select_for_bucket_deletion(snapshots, policy, now), job, session, now
    )
    protected, _ = _chain_protected(session, job, snapshots, now)
    by_id = {row.id: row for row in rows}
    plan: list[tuple[int, str]] = []
    for snapshot in expired:
        row = by_id.get(snapshot.run_id)
        if row is None or row.held or snapshot.run_id in protected or not row.artifact_path:
            continue
        plan.append((snapshot.run_id, Path(row.artifact_path).name))
    return plan


def _record(session: Session, job: BackupJob, report: RetentionReport, actor: str) -> None:
    policy_after = dict(report.policy)
    policy_after["runs_kept"] = len(report.kept)
    policy_after["bytes_kept"] = report.bytes_kept
    record_event(
        session,
        kind="retention_applied",
        actor=actor,
        message=(
            f"Retention job={job.name} removed={len(report.deleted)} "
            f"freed={report.bytes_freed} bytes kept={len(report.kept)}"
        ),
        job_id=job.id,
        details={
            "policy_before": report.policy,
            "policy_after": policy_after,
            "removed_run_ids": [action.run_id for action in report.deleted],
            "planned_run_ids": [action.run_id for action in report.planned],
            "bytes_freed": report.bytes_freed,
            "agent_pending": list(report.agent_pending),
            "skipped": list(report.skipped),
            "remote_planned": list(report.remote_planned),
            "remote_deleted": list(report.remote_deleted),
        },
    )


__all__ = [
    "MANIFEST_SUFFIX",
    "RetentionAction",
    "RetentionReport",
    "agent_cleanup_plan",
    "apply_retention",
    "local_storage_root",
    "policy_of",
    "policy_values",
]
