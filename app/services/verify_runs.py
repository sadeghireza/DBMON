"""Check one saved run on every destination it was copied to."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.adapters.base import StorageAdapter
from app.core.errors import DbmonError
from app.models import BackupJob, BackupRun


@dataclass(frozen=True, slots=True)
class DestinationCheck:
    """Health of one artifact on one destination."""

    destination: str
    size_bytes: int | None
    sha256: str | None
    health: str

    @property
    def ok(self) -> bool:
        return self.health == "ok"


def artifact_name_for(run: BackupRun) -> str | None:
    """Return the artifact file name stored on a run."""
    if not run.artifact_path:
        return None
    return Path(run.artifact_path).name


def destinations_for(run: BackupRun, job: BackupJob) -> list[str]:
    """Return every destination a run was written to, primary first."""
    targets = [job.storage_target]
    remote = run.remote_target or job.remote_target
    if remote:
        targets.append(remote)
    return targets


def check_run(
    run: BackupRun,
    job: BackupJob,
    storages: list[StorageAdapter],
) -> list[DestinationCheck]:
    """Verify the run artifact on each built destination."""
    name = artifact_name_for(run)
    checks: list[DestinationCheck] = []
    for storage in storages:
        if name is None:
            checks.append(DestinationCheck(storage.target, None, None, "no artifact"))
            continue
        try:
            report = storage.verify(name)
        except (DbmonError, OSError) as exc:
            checks.append(DestinationCheck(storage.target, None, None, f"error: {exc}"))
            continue
        health = "ok" if report.ok else "bad: " + ",".join(report.issue_codes())
        checks.append(
            DestinationCheck(
                destination=storage.target,
                size_bytes=report.size_bytes,
                sha256=report.sha256,
                health=health,
            )
        )
    return checks


__all__ = ["DestinationCheck", "artifact_name_for", "check_run", "destinations_for"]
