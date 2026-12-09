"""Run one backup: dump, health check, checksum, storage copy.

The function catches expected failures and returns a status instead of
raising, so the caller can always save a run row. Passwords never enter the
log file.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.base import EngineAdapter, ProgressCallback, StorageAdapter
from app.core.domain import BackupArtifact, BackupJobSpec, DatabaseCredential, DatabaseServer
from app.core.enums import RunStatus
from app.core.errors import BackupTimeout, DbmonError


@dataclass(frozen=True, slots=True)
class BackupOutcome:
    status: RunStatus
    started_at: datetime
    finished_at: datetime
    size_bytes: int | None = None
    sha256: str | None = None
    artifact_path: str | None = None
    manifest_path: str | None = None
    error: str | None = None
    duration_seconds: float = 0.0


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


def run_backup(
    job: BackupJobSpec,
    server: DatabaseServer,
    credential: DatabaseCredential,
    adapter: EngineAdapter,
    storage: StorageAdapter,
    workdir: Path,
    log_path: Path,
    progress: ProgressCallback | None = None,
) -> BackupOutcome:
    """Execute one backup and return a terminal status.

    Steps: dump, verify size, store the artifact, verify the stored manifest.
    """
    started = datetime.now(UTC)
    log_line(log_path, f"start job={job.name} engine={server.engine.value} server={server.name}")
    recorder = ProgressRecorder(log_path)
    callback = progress or recorder
    try:
        artifact = adapter.backup(server, credential, workdir, progress=callback)
        log_line(log_path, f"dump finished bytes={artifact.size_bytes}")
        stored = storage.store(artifact, f"{job.name}-{artifact.path.name}")
        log_line(log_path, f"stored artifact={stored.artifact_path}")
        report = storage.verify(Path(stored.artifact_path).name)
        if not report.ok:
            codes = ",".join(report.issue_codes())
            log_line(log_path, f"health check failed codes={codes}")
            return BackupOutcome(
                status=RunStatus.FAILED,
                started_at=started,
                finished_at=datetime.now(UTC),
                size_bytes=report.size_bytes,
                sha256=report.sha256,
                artifact_path=stored.artifact_path,
                manifest_path=stored.manifest_path,
                error=f"Health check failed: {codes}",
            )
        log_line(log_path, f"verified sha256={report.sha256}")
        return BackupOutcome(
            status=RunStatus.VERIFIED,
            started_at=started,
            finished_at=datetime.now(UTC),
            size_bytes=report.size_bytes,
            sha256=report.sha256,
            artifact_path=stored.artifact_path,
            manifest_path=stored.manifest_path,
            duration_seconds=artifact.duration_seconds,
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
        return BackupOutcome(
            status=RunStatus.FAILED,
            started_at=started,
            finished_at=datetime.now(UTC),
            error=str(exc),
        )


def artifact_name(outcome: BackupOutcome) -> str | None:
    """Return the stored file name from a successful outcome."""
    if outcome.artifact_path is None:
        return None
    return Path(outcome.artifact_path).name


__all__ = ["BackupOutcome", "BackupArtifact", "ProgressRecorder", "log_line", "run_backup"]
