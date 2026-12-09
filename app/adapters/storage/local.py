"""Local directory storage with a SHA-256 manifest beside each artifact."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.base import StorageAdapter
from app.adapters.hashing import sha256_file
from app.core.domain import BackupArtifact, HealthRules, StoredArtifact
from app.core.errors import (
    ArtifactNotFound,
    ArtifactTooSmall,
    ChecksumMismatch,
    StorageError,
)
from app.core.health import HealthReport, evaluate_artifact

MANIFEST_SUFFIX = ".sha256.json"


def manifest_name(artifact_name: str) -> str:
    return f"{artifact_name}{MANIFEST_SUFFIX}"


class LocalStorageAdapter(StorageAdapter):
    """Copy artifacts into one local directory.

    The manifest is written after the copy and contains the artifact name,
    byte size, SHA-256, engine, database and creation time.
    """

    def __init__(self, root: Path, min_size_bytes: int = 1024) -> None:
        self._root = Path(root)
        self._min_size_bytes = min_size_bytes
        self.target = f"local:{self._root}"

    @property
    def root(self) -> Path:
        return self._root

    def _artifact(self, name: str) -> Path:
        if not name or Path(name).name != name:
            raise StorageError(f"Artifact name must be a plain file name: {name!r}")
        return self._root / name

    def _manifest(self, name: str) -> Path:
        return self._root / manifest_name(name)

    def store(self, artifact: BackupArtifact, name: str) -> StoredArtifact:
        if artifact.size_bytes < self._min_size_bytes:
            raise ArtifactTooSmall(artifact.size_bytes, self._min_size_bytes)
        self._root.mkdir(parents=True, exist_ok=True)
        destination = self._artifact(name)
        if destination.exists():
            raise StorageError(f"Artifact already exists: {name}")
        partial = destination.with_name(destination.name + ".partial")
        source = artifact.path
        try:
            shutil.copyfile(source, partial)
            size_bytes = partial.stat().st_size
            sha256 = sha256_file(partial)
            if size_bytes != artifact.size_bytes or sha256 != artifact.sha256:
                raise ChecksumMismatch(artifact.sha256, sha256)
            if size_bytes < self._min_size_bytes:
                raise ArtifactTooSmall(size_bytes, self._min_size_bytes)
            partial.replace(destination)
        except Exception:
            partial.unlink(missing_ok=True)
            raise
        manifest = {
            "artifact": name,
            "size_bytes": size_bytes,
            "sha256": sha256,
            "engine": artifact.engine.value,
            "database": artifact.database,
            "created_at": artifact.created_at.astimezone(UTC).isoformat(),
            "stored_at": datetime.now(UTC).isoformat(),
            "source": str(source),
        }
        manifest_path = self._manifest(name)
        fd, temp_name = tempfile.mkstemp(dir=self._root, prefix=".manifest-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(manifest, handle, indent=2, sort_keys=True)
                handle.write("\n")
            Path(temp_name).replace(manifest_path)
        except Exception:
            Path(temp_name).unlink(missing_ok=True)
            raise
        return StoredArtifact(
            target=self.target,
            artifact_path=str(destination),
            manifest_path=str(manifest_path),
            size_bytes=size_bytes,
            sha256=sha256,
        )

    def read_manifest(self, name: str) -> dict[str, object]:
        path = self._manifest(name)
        if not path.is_file():
            raise ArtifactNotFound(f"Manifest not found for {name}")
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise StorageError(f"Manifest for {name} is not a JSON object.")
        return data

    def verify(self, name: str) -> HealthReport:
        artifact_path = self._artifact(name)
        if not artifact_path.is_file():
            raise ArtifactNotFound(f"Artifact not found: {name}")
        manifest = self.read_manifest(name)
        expected_sha = manifest.get("sha256")
        expected_size = manifest.get("size_bytes")
        size_bytes = artifact_path.stat().st_size
        return evaluate_artifact(
            size_bytes=size_bytes,
            sha256=sha256_file(artifact_path),
            expected_size_bytes=expected_size if isinstance(expected_size, int) else None,
            expected_sha256=expected_sha if isinstance(expected_sha, str) else None,
            rules=HealthRules(minimum_size_bytes=self._min_size_bytes),
        )

    def exists(self, name: str) -> bool:
        try:
            return self._artifact(name).is_file() and self._manifest(name).is_file()
        except StorageError:
            return False

    def delete(self, name: str) -> None:
        self._artifact(name).unlink(missing_ok=True)
        self._manifest(name).unlink(missing_ok=True)
