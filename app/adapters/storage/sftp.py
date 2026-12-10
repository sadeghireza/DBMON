"""SFTP storage over paramiko.

The adapter uses one short-lived SFTP session per operation. Credentials come
from settings and stay in memory; they never enter a reference, a manifest or
a log line.

Host keys are checked against the system known_hosts file. Add the backup
server's key to known_hosts before you enable this destination.
"""

from __future__ import annotations

import base64
import hashlib
import posixpath
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from app.adapters.base import StorageAdapter
from app.adapters.hashing import sha256_file
from app.core.artifact_manifest import manifest_name
from app.core.domain import StorageStat, StoredArtifact
from app.core.errors import ArtifactNotFound, StorageError


class SftpClient(Protocol):
    """The part of ``paramiko.SFTPClient`` that this adapter uses."""

    def put(self, localpath: str, remotepath: str) -> object: ...

    def get(self, remotepath: str, localpath: str) -> object: ...

    def stat(self, path: str) -> object: ...

    def listdir_attr(self, path: str) -> list[object]: ...

    def remove(self, path: str) -> None: ...

    def mkdir(self, path: str) -> None: ...

    def close(self) -> None: ...


ClientFactory = Callable[[], SftpClient]


class ParamikoSftpClient:
    """Own one SSH connection and its SFTP channel."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str | None,
        password: str | None,
        key_filename: str | None,
        host_key_fingerprint: str | None = None,
    ) -> None:
        import paramiko

        self._client = paramiko.SSHClient()
        self._client.load_system_host_keys()
        self._client.set_missing_host_key_policy(paramiko.RejectPolicy())
        self._client.connect(
            host,
            port=port,
            username=username or None,
            password=password or None,
            key_filename=key_filename or None,
            timeout=30,
            look_for_keys=False,
            allow_agent=False,
        )
        fingerprint = _fingerprint(self._client.get_transport().get_remote_server_key())
        expected = _normalise_fingerprint(host_key_fingerprint)
        if expected and fingerprint != expected:
            self._client.close()
            raise StorageError(
                f"SFTP host key fingerprint is {fingerprint}, expected {expected}."
            )
        self._sftp = self._client.open_sftp()

    def put(self, localpath: str, remotepath: str) -> object:
        return self._sftp.put(localpath, remotepath)

    def get(self, remotepath: str, localpath: str) -> object:
        return self._sftp.get(remotepath, localpath)

    def stat(self, path: str) -> object:
        return self._sftp.stat(path)

    def listdir_attr(self, path: str) -> list[object]:
        return self._sftp.listdir_attr(path)

    def remove(self, path: str) -> None:
        self._sftp.remove(path)

    def close(self) -> None:
        try:
            self._sftp.close()
        finally:
            self._client.close()


def _fingerprint(key: object) -> str:
    """Return the SHA256 fingerprint of a paramiko public key."""
    digest = hashlib.sha256(key.asbytes()).digest()  # type: ignore[attr-defined]
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def _normalise_fingerprint(value: str | None) -> str:
    if not value:
        return ""
    text = value.strip()
    if text.startswith("SHA256:"):
        text = text[len("SHA256:") :]
    return text.rstrip("=")


class SftpStorageAdapter(StorageAdapter):
    """Keep artifacts in one directory on an SFTP server."""

    def __init__(
        self,
        host: str,
        remote_path: str = ".",
        port: int = 22,
        *,
        username: str | None = None,
        password: str | None = None,
        key_filename: str | None = None,
        host_key_fingerprint: str | None = None,
        client_factory: ClientFactory | None = None,
        min_size_bytes: int = 1024,
    ) -> None:
        self._host = host
        self._remote_path = remote_path or "."
        self._port = port
        self._username = username
        self._password = password
        self._key_filename = key_filename
        self._host_key_fingerprint = host_key_fingerprint
        self._client_factory = client_factory
        self.min_size_bytes = min_size_bytes
        user = f"{username}@" if username else ""
        self.target = f"sftp://{user}{host}:{port}{self._remote_path}"

    def __repr__(self) -> str:
        return f"SftpStorageAdapter(target={self.target!r})"

    def _open(self) -> SftpClient:
        if self._client_factory is not None:
            return self._client_factory()
        return ParamikoSftpClient(
            self._host,
            self._port,
            self._username,
            self._password,
            self._key_filename,
            self._host_key_fingerprint,
        )

    @contextmanager
    def _session(self) -> Iterator[SftpClient]:
        client = self._open()
        try:
            yield client
        finally:
            client.close()

    def _remote(self, name: str) -> str:
        if not name or "/" in name or "\\" in name or name in {".", ".."}:
            raise StorageError(f"Artifact name must be a plain file name: {name!r}")
        return posixpath.join(self._remote_path, name)

    def _reference(self, name: str) -> str:
        return f"sftp://{self._host}:{self._port}{self._remote(name)}"

    def put(self, source: Path, name: str, *, overwrite: bool = False) -> StoredArtifact:
        remote = self._remote(name)
        size_bytes = source.stat().st_size
        sha256 = sha256_file(source)
        with self._session() as client:
            try:
                self._makedirs(client, self._remote_path)
                if not overwrite and self._is_file(client, remote):
                    raise StorageError(f"Artifact already exists: {name}")
                client.put(str(source), remote)
                stored = self._size(client, remote)
            except OSError as exc:
                raise StorageError(f"SFTP copy failed for {name}: {exc}") from exc
        if stored != size_bytes:
            raise StorageError(f"SFTP copy of {name} has {stored} bytes, expected {size_bytes}.")
        return StoredArtifact(
            target=self.target,
            artifact_path=self._reference(name),
            manifest_path=self._reference(manifest_name(name)),
            size_bytes=size_bytes,
            sha256=sha256,
        )

    def get(self, name: str, destination: Path) -> Path:
        remote = self._remote(name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self._session() as client:
            if not self._is_file(client, remote):
                raise ArtifactNotFound(f"Artifact not found: {name}")
            try:
                client.get(remote, str(destination))
            except OSError as exc:
                raise StorageError(f"SFTP read failed for {name}: {exc}") from exc
        return destination

    def exists(self, name: str) -> bool:
        with self._session() as client:
            return self._is_file(client, self._remote(name))

    def stat(self, name: str) -> StorageStat:
        remote = self._remote(name)
        with self._session() as client:
            attr = self._stat(client, remote)
            if attr is None:
                raise ArtifactNotFound(f"Artifact not found: {name}")
        return StorageStat(
            size_bytes=int(attr.st_size),
            modified_at=datetime.fromtimestamp(int(attr.st_mtime), UTC),
        )

    def list(self) -> list[str]:
        with self._session() as client:
            try:
                entries = client.listdir_attr(self._remote_path)
            except OSError:
                return []
        names: list[str] = []
        for entry in entries:
            filename = str(entry.filename)
            if filename.endswith(".dbmon.json") or filename.startswith("."):
                continue
            names.append(filename)
        return sorted(names)

    def delete(self, name: str) -> None:
        with self._session() as client:
            for target in (self._remote(name), self._remote(manifest_name(name))):
                try:
                    client.remove(target)
                except OSError:
                    continue

    @staticmethod
    def _stat(client: SftpClient, path: str) -> object | None:
        try:
            return client.stat(path)
        except OSError:
            return None

    def _is_file(self, client: SftpClient, path: str) -> bool:
        return self._stat(client, path) is not None

    def _size(self, client: SftpClient, path: str) -> int:
        attr = self._stat(client, path)
        if attr is None:
            raise ArtifactNotFound(f"Artifact not found: {path}")
        return int(attr.st_size)

    @staticmethod
    def _makedirs(client: SftpClient, path: str) -> None:
        if path in {"", ".", "/"}:
            return
        current = "/" if path.startswith("/") else ""
        for part in [item for item in path.split("/") if item]:
            current = posixpath.join(current, part)
            attr = SftpStorageAdapter._stat(client, current)
            if attr is not None:
                continue
            try:
                client.mkdir(current)
            except OSError as exc:
                raise StorageError(f"Cannot create SFTP directory {current}: {exc}") from exc


__all__ = ["ParamikoSftpClient", "SftpStorageAdapter"]
