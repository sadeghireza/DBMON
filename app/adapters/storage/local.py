"""Local directory storage.

Artifacts are copied with a streamed write into a ``.partial`` file, then
renamed. The manifest is a normal file in the same directory.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.base import StorageAdapter
from app.adapters.hashing import copy_and_hash, sha256_file
from app.core.artifact_manifest import manifest_name
from app.core.domain import StorageStat, StoredArtifact
from app.core.errors import ArtifactNotFound, StorageError


class LocalStorageAdapter(StorageAdapter):
    """Keep artifacts in one local directory."""

    def __init__(self, root: Path, min_size_bytes: int = 1024) -> None:
        self._root = Path(root)
        self.min_size_bytes = min_size_bytes
        self.target = f"local:{self._root}"

    @property
    def root(self) -> Path:
        return self._root

    def _artifact(self, name: str) -> Path:
        if not name or Path(name).name != name:
            raise StorageError(f"Artifact name must be a plain file name: {name!r}")
        return self._root / name

    def put(self, source: Path, name: str, *, overwrite: bool = False) -> StoredArtifact:
        destination = self._artifact(name)
        self._root.mkdir(parents=True, exist_ok=True)
        if destination.exists() and not overwrite:
            raise StorageError(f"Artifact already exists: {name}")
        partial = destination.with_name(destination.name + ".partial")
        try:
            size_bytes, sha256 = copy_and_hash(source, partial)
            partial.replace(destination)
        except Exception:
            partial.unlink(missing_ok=True)
            raise
        return StoredArtifact(
            target=self.target,
            artifact_path=str(destination),
            manifest_path=str(self._artifact(manifest_name(name))),
            size_bytes=size_bytes,
            sha256=sha256,
        )

    def get(self, name: str, destination: Path) -> Path:
        source = self._artifact(name)
        if not source.is_file():
            raise ArtifactNotFound(f"Artifact not found: {name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        return destination

    def exists(self, name: str) -> bool:
        try:
            return self._artifact(name).is_file()
        except StorageError:
            return False

    def stat(self, name: str) -> StorageStat:
        path = self._artifact(name)
        if not path.is_file():
            raise ArtifactNotFound(f"Artifact not found: {name}")
        info = path.stat()
        return StorageStat(
            size_bytes=info.st_size,
            modified_at=datetime.fromtimestamp(info.st_mtime, UTC),
        )

    def list(self) -> list[str]:
        if not self._root.is_dir():
            return []
        return sorted(
            path.name
            for path in self._root.iterdir()
            if path.is_file()
            and not path.name.endswith(".dbmon.json")
            and not path.name.endswith(".partial")
            and not path.name.startswith(".manifest-")
        )

    def delete(self, name: str) -> None:
        self._artifact(name).unlink(missing_ok=True)
        self._artifact(manifest_name(name)).unlink(missing_ok=True)

    def local_sha256(self, name: str) -> str:
        """Return the hash of a local artifact without a copy."""
        return sha256_file(self._artifact(name))


__all__ = ["LocalStorageAdapter"]
