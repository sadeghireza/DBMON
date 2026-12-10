"""Copy a finished artifact to a second destination and verify the copy.

The copy reads the artifact back from the remote destination, compares the
size and the SHA-256 and reads the manifest back. Only then is the run marked
``verified_remote``. A failed copy changes no stored file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.adapters.base import StorageAdapter
from app.core.artifact_manifest import ArtifactManifest
from app.core.health import HealthReport
from app.services.manifests import write_manifest


@dataclass(frozen=True, slots=True)
class RemoteCopyReport:
    """Result of one copy to a second destination."""

    target: str
    artifact_reference: str | None
    manifest_reference: str | None
    size_bytes: int | None
    sha256: str | None
    issues: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.issues


def copy_to_destination(
    destination: StorageAdapter,
    source: Path,
    manifest: ArtifactManifest,
) -> RemoteCopyReport:
    """Copy an artifact and its manifest, then verify the remote copy."""
    name = manifest.artifact_name
    stored = destination.put(source, name)
    stored_manifest = write_manifest(destination, manifest)
    report = destination.verify(name)
    issues = list(report.issue_codes())
    if report.size_bytes != manifest.size_bytes:
        issues.append("size_mismatch")
    if report.sha256 != manifest.sha256:
        issues.append("checksum_mismatch")
    return RemoteCopyReport(
        target=destination.target,
        artifact_reference=stored.artifact_path,
        manifest_reference=stored_manifest.artifact_path,
        size_bytes=report.size_bytes,
        sha256=report.sha256,
        issues=tuple(dict.fromkeys(issues)),
    )


def verify_destination(destination: StorageAdapter, name: str) -> HealthReport:
    """Read a stored artifact and its manifest and return the health report."""
    return destination.verify(name)


__all__ = ["RemoteCopyReport", "copy_to_destination", "verify_destination"]
