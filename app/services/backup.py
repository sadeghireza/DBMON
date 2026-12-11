"""Run one backup: dump, store, manifest, verify, remote copy.

The function catches expected failures and returns a status instead of
raising, so the caller can always save a run row. Passwords never enter the
log file, the manifest or an error message.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.base import EngineAdapter, ProgressCallback, StorageAdapter
from app.core.artifact_manifest import ArtifactManifest
from app.core.domain import (
    BackupArtifact,
    BackupJobSpec,
    BackupOptions,
    DatabaseCredential,
    DatabaseServer,
)
from app.core.enums import RunStatus
from app.core.errors import BackupTimeout, DbmonError
from app.core.fingerprint import SourceFingerprint
from app.services.manifests import build_manifest, write_manifest
from app.services.replication import RemoteCopyReport, copy_to_destination


@dataclass(frozen=True, slots=True)
class BackupOutcome:
    """The terminal result of one backup run."""

    status: RunStatus
    started_at: datetime
    finished_at: datetime
    size_bytes: int | None = None
    sha256: str | None = None
    artifact_path: str | None = None
    manifest_path: str | None = None
    remote_target: str | None = None
    remote_artifact_path: str | None = None
    remote_manifest_path: str | None = None
    remote_status: str = "not_set"
    error: str | None = None
    duration_seconds: float = 0.0
    details: str | None = None


def log_line(log_path: Path, message: str) -> None:
    """Append one UTC-stamped line to the run log."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(f"{stamp} {message}\n")


class ProgressRecorder:
    """Record real byte progress without logging every chunk."""

    def __init__(self, log_path: Path) -> None:
        self._log_path = log_path
        self._last_report = -1
        self.bytes_written = 0

    def __call__(self, bytes_written: int) -> None:
        self.bytes_written = bytes_written
        megabyte = 1024 * 1024
        step = bytes_written // megabyte
        if step > self._last_report:
            self._last_report = step
            log_line(self._log_path, f"progress bytes_written={bytes_written}")


def source_fingerprint(
    adapter: EngineAdapter,
    server: DatabaseServer,
    credential: DatabaseCredential,
    log_path: Path,
) -> SourceFingerprint | None:
    """Read the table fingerprint. A failure never fails the backup."""
    method = getattr(adapter, "fingerprint", None)
    if not callable(method):
        return None
    try:
        return method(server, credential)
    except (DbmonError, NotImplementedError, OSError, ValueError) as exc:
        detail = " ".join(str(exc).split())[:500]
        log_line(log_path, f"fingerprint skipped {type(exc).__name__}: {detail}")
        return None


def resolve_tool_version(adapter: EngineAdapter, fallback: str) -> str:
    """Read the tool version, or use the configured engine version."""
    try:
        return adapter.detect_version()
    except (DbmonError, NotImplementedError, OSError, ValueError):
        return fallback


def _failed(started: datetime, error: str, **fields: object) -> BackupOutcome:
    return BackupOutcome(
        status=RunStatus.FAILED,
        started_at=started,
        finished_at=datetime.now(UTC),
        error=error,
        **fields,  # type: ignore[arg-type]
    )


def run_backup(
    job: BackupJobSpec,
    server: DatabaseServer,
    credential: DatabaseCredential,
    adapter: EngineAdapter,
    storage: StorageAdapter,
    workdir: Path,
    log_path: Path,
    progress: ProgressCallback | None = None,
    *,
    run_id: int = 0,
    job_id: int = 0,
    remote: StorageAdapter | None = None,
    tool_version: str | None = None,
) -> BackupOutcome:
    """Execute one backup and return a terminal status.

    Steps: dump, store the artifact, write the manifest, verify the stored
    copy, then copy to the remote destination and verify the copy.
    """
    started = datetime.now(UTC)
    log_line(log_path, f"start job={job.name} engine={server.engine.value} server={server.name}")
    recorder = ProgressRecorder(log_path)
    callback = progress or recorder
    try:
        options = BackupOptions(
            backup_kind=job.backup_kind,
            schema_only=job.schema_only,
            dump_format=job.dump_format,
            parallel_jobs=job.parallel_jobs,
            target_directory=job.oracle_directory or "",
            target_prefix=job.oracle_file_prefix or "",
        )
        try:
            location = adapter.check_location(
                server, credential, options.target_directory
            )
        except (DbmonError, OSError, NotImplementedError) as exc:
            return _failed(started, " ".join(str(exc).split())[:500])
        if not location.ok:
            log_line(log_path, f"location check failed: {location.message}")
            return _failed(started, location.message)
        log_line(
            log_path,
            f"location ok path={location.path or '-'} free_bytes={location.free_bytes or 0}",
        )
        custom = getattr(adapter, "backup_with_options", None)
        if callable(custom) and (
            options.backup_kind != "full"
            or options.schema_only
            or options.dump_format != "custom"
            or options.parallel_jobs > 1
            or options.target_directory
            or options.target_prefix
        ):
            artifact = custom(
                server, credential, workdir, options=options, progress=callback
            )
        else:
            artifact = adapter.backup(server, credential, workdir, progress=callback)
        log_line(log_path, f"dump finished bytes={artifact.size_bytes}")
        details = json.dumps(artifact.details) if artifact.details else None
        if artifact.details:
            log_line(log_path, "dump details " + details)
        fingerprint = source_fingerprint(adapter, server, credential, log_path)
        if fingerprint is not None:
            log_line(log_path, f"fingerprint tables={len(fingerprint.tables)}")
        stored = storage.store(artifact, f"{job.name}-{artifact.path.name}")
        if stored.sha256 != artifact.sha256:
            return _failed(
                started,
                "Stored artifact hash does not match the dump hash.",
                artifact_path=stored.artifact_path,
            )
        log_line(log_path, f"stored artifact={stored.artifact_path}")
        manifest = build_manifest(
            artifact_name=Path(stored.artifact_path).name,
            engine=server.engine.value,
            engine_version=server.version,
            server_id=job.server_id,
            job_id=job_id,
            run_id=run_id,
            started_at=started,
            finished_at=artifact.created_at,
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            destination=storage.target,
            tool_version=tool_version or resolve_tool_version(adapter, server.version),
            fingerprint=fingerprint,
        )
        write_manifest(storage, manifest)
        log_line(log_path, f"manifest written destination={storage.target}")
        report = storage.verify(Path(stored.artifact_path).name)
        if not report.ok:
            codes = ",".join(report.issue_codes())
            log_line(log_path, f"health check failed codes={codes}")
            return _failed(
                started,
                f"Health check failed: {codes}",
                size_bytes=report.size_bytes,
                sha256=report.sha256,
                artifact_path=stored.artifact_path,
                manifest_path=stored.manifest_path,
            )
        log_line(log_path, f"verified sha256={report.sha256}")
        if remote is None:
            return _verified(
                started, artifact, stored, report.size_bytes, report.sha256, details=details
            )
        copy = _copy_remote(remote, artifact, manifest, log_path)
        if not copy.ok or copy.artifact_reference is None:
            return _failed(
                started,
                "Remote copy failed: " + ",".join(copy.issues),
                size_bytes=report.size_bytes,
                sha256=report.sha256,
                artifact_path=stored.artifact_path,
                manifest_path=stored.manifest_path,
                remote_target=remote.target,
                remote_status="failed",
            )
        log_line(log_path, f"remote copy verified target={remote.target}")
        return _verified(
            started,
            artifact,
            stored,
            report.size_bytes,
            report.sha256,
            status=RunStatus.VERIFIED_REMOTE,
            remote_target=remote.target,
            remote_artifact_path=copy.artifact_reference,
            remote_manifest_path=copy.manifest_reference,
            remote_status="ok",
            details=details,
        )
    except BackupTimeout as exc:
        log_line(log_path, f"timeout {exc}")
        return BackupOutcome(
            status=RunStatus.TIMED_OUT,
            started_at=started,
            finished_at=datetime.now(UTC),
            error=str(exc),
        )
    except (DbmonError, NotImplementedError, OSError) as exc:
        log_line(log_path, f"failed {type(exc).__name__}: {exc}")
        return _failed(started, str(exc))


def _copy_remote(
    remote: StorageAdapter,
    artifact: BackupArtifact,
    manifest: ArtifactManifest,
    log_path: Path,
) -> RemoteCopyReport:
    try:
        return copy_to_destination(remote, artifact.path, manifest)
    except (DbmonError, OSError) as exc:
        log_line(log_path, f"remote copy failed {type(exc).__name__}: {exc}")
        return RemoteCopyReport(
            target=remote.target,
            artifact_reference=None,
            manifest_reference=None,
            size_bytes=None,
            sha256=None,
            issues=(type(exc).__name__,),
        )


def _verified(
    started: datetime,
    artifact: BackupArtifact,
    stored,
    size_bytes: int,
    sha256: str,
    *,
    status: RunStatus = RunStatus.VERIFIED,
    remote_target: str | None = None,
    remote_artifact_path: str | None = None,
    remote_manifest_path: str | None = None,
    remote_status: str = "not_set",
    details: str | None = None,
) -> BackupOutcome:
    return BackupOutcome(
        status=status,
        started_at=started,
        finished_at=datetime.now(UTC),
        size_bytes=size_bytes,
        sha256=sha256,
        artifact_path=stored.artifact_path,
        manifest_path=stored.manifest_path,
        remote_target=remote_target,
        remote_artifact_path=remote_artifact_path,
        remote_manifest_path=remote_manifest_path,
        remote_status=remote_status,
        duration_seconds=artifact.duration_seconds,
        details=details,
    )


def artifact_name(outcome: BackupOutcome) -> str | None:
    """Return the stored file name from a successful outcome."""
    if outcome.artifact_path is None:
        return None
    return Path(outcome.artifact_path).name


__all__ = [
    "BackupOutcome",
    "BackupArtifact",
    "ProgressRecorder",
    "artifact_name",
    "log_line",
    "resolve_tool_version",
    "run_backup",
    "source_fingerprint",
]
