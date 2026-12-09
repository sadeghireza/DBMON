"""Interfaces that every engine and storage adapter implements.

The services layer depends only on these interfaces. Adding a database
engine or a storage target means adding one module, not changing services.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.core.domain import (
    BackupArtifact,
    DatabaseCredential,
    DatabaseServer,
    HealthRules,
    StoredArtifact,
    Toolchain,
)
from app.core.health import HealthReport

ProgressCallback = Callable[[int], None]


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


class EngineAdapter(ABC):
    """One database engine, bound to one tool version."""

    engine: str

    @abstractmethod
    def discover_tools(self) -> Toolchain:
        """Return the resolved tool paths for this engine version."""

    @abstractmethod
    def detect_version(self) -> str:
        """Read the client tool version, for example ``"16.3"``."""

    @abstractmethod
    def capabilities(self) -> Capabilities:
        """Describe the supported backup features."""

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
    """One place where finished artifacts and manifests are kept."""

    target: str

    @abstractmethod
    def store(self, artifact: BackupArtifact, name: str) -> StoredArtifact:
        """Copy an artifact and write its manifest."""

    @abstractmethod
    def verify(self, name: str) -> HealthReport:
        """Recompute the checksum and compare it with the manifest."""

    @abstractmethod
    def exists(self, name: str) -> bool:
        """Return true when the artifact and its manifest exist."""

    @abstractmethod
    def delete(self, name: str) -> None:
        """Delete an artifact and its manifest."""
