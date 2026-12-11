"""Interfaces that every engine and storage adapter implements.

The services layer depends only on these interfaces. Adding a database
engine or a storage target means adding one module, not changing services.

Storage adapters move bytes only. The manifest is written and read by the
storage service, so every destination follows the same rules.
"""

from __future__ import annotations

import tempfile
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.adapters.hashing import sha256_file
from app.core.artifact_manifest import (
    ArtifactManifest,
    check_manifest,
    manifest_name,
)
from app.core.domain import (
    BackupArtifact,
    DatabaseCredential,
    DatabaseServer,
    HealthRules,
    StorageStat,
    StoredArtifact,
    Toolchain,
)
from app.core.errors import ArtifactNotFound, ArtifactTooSmall, DbmonError
from app.core.health import HealthIssue, HealthReport, check_size
from app.services.backup_kinds import BackupKind, kinds_for_engine

ProgressCallback = Callable[[int], None]
NO_LOCATION_MESSAGE = (
    "This engine streams the dump to DBMON storage, so no path on the database "
    "server is needed."
)


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What one engine adapter can do."""

    engine: str
    output_format: str
    supports_streaming: bool
    supports_parallel_restore: bool
    supports_point_in_time: bool
    notes: str = ""


@dataclass(frozen=True, slots=True)
class RestoreOutcome:
    """Result of one restore command."""

    target_server_id: int
    database: str
    duration_seconds: float


@dataclass(frozen=True, slots=True)
class LocationReport:
    """Result of one backup location check on the target server.

    ``message`` is one plain English sentence. It never holds a password or a
    class name, so it can go straight into a run record or the panel.
    """

    ok: bool
    message: str
    path: str = ""
    free_bytes: int | None = None


class EngineAdapter(ABC):
    """One database engine, bound to one tool version."""

    engine: str

    @abstractmethod
    def discover_tools(self) -> Toolchain:
        """Return the resolved tool paths for this engine version."""

    def check_location(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        directory: str = "",
    ) -> LocationReport:
        """Check where a dump will be written on the target server.

        The default says that this engine streams the dump to DBMON storage,
        so no path on the database server is needed.
        """
        return LocationReport(ok=True, message=NO_LOCATION_MESSAGE)

    @abstractmethod
    def detect_version(self) -> str:
        """Read the client tool version, for example ``"16.3"``."""

    @abstractmethod
    def capabilities(self) -> Capabilities:
        """Describe the supported backup features."""

    def backup_kinds(self) -> tuple[BackupKind, ...]:
        """Return the backup kinds this engine declares."""
        return kinds_for_engine(self.engine)

    @abstractmethod
    def backup(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        progress: ProgressCallback | None = None,
    ) -> BackupArtifact:
        """Dump the database to a file inside ``workdir``."""

    @abstractmethod
    def verify(self, artifact: Path, rules: HealthRules) -> HealthReport:
        """Check a dump artifact for size and checksum problems."""

    @abstractmethod
    def restore(
        self,
        artifact: Path,
        target: DatabaseServer,
        credential: DatabaseCredential,
    ) -> RestoreOutcome:
        """Restore an artifact onto a scratch database server."""


class StorageAdapter(ABC):
    """One place where finished artifacts and manifests are kept.

    Subclasses move one object at a time. A manifest is a normal object with
    the name ``<artifact>.dbmon.json``.
    """

    target: str
    min_size_bytes: int = 1024

    @abstractmethod
    def put(self, source: Path, name: str, *, overwrite: bool = False) -> StoredArtifact:
        """Stream a local file into this destination and return its reference."""

    @abstractmethod
    def get(self, name: str, destination: Path) -> Path:
        """Copy one stored object to a local path and return that path."""

    @abstractmethod
    def exists(self, name: str) -> bool:
        """Return true when the object exists in this destination."""

    @abstractmethod
    def stat(self, name: str) -> StorageStat:
        """Return the size and modified time of one stored object."""

    @abstractmethod
    def list(self) -> list[str]:
        """List artifact names. Manifests are not included."""

    @abstractmethod
    def delete(self, name: str) -> None:
        """Delete one artifact and its manifest."""

    def store(self, artifact: BackupArtifact, name: str) -> StoredArtifact:
        """Check the minimum size, then put an artifact."""
        if artifact.size_bytes < self.min_size_bytes:
            raise ArtifactTooSmall(artifact.size_bytes, self.min_size_bytes)
        return self.put(artifact.path, name)

    def verify(self, name: str) -> HealthReport:
        """Read the artifact and its manifest back and check both."""
        if not self.exists(name):
            raise ArtifactNotFound(f"Artifact not found: {name}")
        size_bytes = self.stat(name).size_bytes
        rules = HealthRules(minimum_size_bytes=self.min_size_bytes)
        issues: list[HealthIssue] = list(check_size(size_bytes, rules))
        with tempfile.TemporaryDirectory(prefix="dbmon-verify-") as raw:
            folder = Path(raw)
            local = self.get(name, folder / "artifact")
            actual_sha = sha256_file(local)
            manifest, problem = self._read_manifest(name, folder)
        if problem is not None:
            issues.append(problem)
        else:
            assert manifest is not None
            issues.extend(
                check_manifest(
                    manifest,
                    artifact_name=name,
                    size_bytes=size_bytes,
                    sha256=actual_sha,
                    rules=rules,
                )
            )
        return HealthReport(size_bytes=size_bytes, sha256=actual_sha, issues=tuple(issues))

    def read_manifest(self, name: str) -> ArtifactManifest:
        """Return the parsed manifest for one artifact."""
        with tempfile.TemporaryDirectory(prefix="dbmon-manifest-") as raw:
            manifest, problem = self._read_manifest(name, Path(raw))
        if problem is not None or manifest is None:
            raise DbmonError(problem.message if problem else "Manifest is not readable.")
        return manifest

    def _read_manifest(
        self, name: str, folder: Path
    ) -> tuple[ArtifactManifest | None, HealthIssue | None]:
        try:
            local = self.get(manifest_name(name), folder / "manifest.json")
        except ArtifactNotFound:
            return None, HealthIssue(
                code="manifest_missing",
                message=f"Manifest {manifest_name(name)} is missing.",
            )
        except (DbmonError, OSError):
            return None, HealthIssue(
                code="manifest_unreadable",
                message=f"Manifest {manifest_name(name)} cannot be read.",
            )
        try:
            return ArtifactManifest.from_json(local.read_text(encoding="utf-8")), None
        except (DbmonError, OSError, ValueError):
            return None, HealthIssue(
                code="manifest_unreadable",
                message=f"Manifest {manifest_name(name)} is not valid.",
            )


__all__ = [
    "BackupKind",
    "Capabilities",
    "EngineAdapter",
    "LocationReport",
    "NO_LOCATION_MESSAGE",
    "ProgressCallback",
    "RestoreOutcome",
    "StorageAdapter",
]
