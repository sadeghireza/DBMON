"""SFTP storage adapter stub.

The interface is fixed now so the off-host copy service can target SFTP in a
later piece. Every operation raises ``NotImplementedError`` with the reason.
"""

from __future__ import annotations

from app.adapters.base import StorageAdapter
from app.core.domain import BackupArtifact, StoredArtifact
from app.core.errors import NotConfiguredError
from app.core.health import HealthReport

MESSAGE = "SFTP storage arrives in piece 2."


class SftpStorageAdapter(StorageAdapter):
    """Placeholder for an SFTP target."""

    def __init__(self, host: str, remote_path: str, port: int = 22) -> None:
        self.host = host
        self.remote_path = remote_path
        self.port = port
        self.target = f"sftp:{host}:{remote_path}"

    def store(self, artifact: BackupArtifact, name: str) -> StoredArtifact:
        raise NotImplementedError(MESSAGE)

    def verify(self, name: str) -> HealthReport:
        raise NotImplementedError(MESSAGE)

    def exists(self, name: str) -> bool:
        raise NotImplementedError(MESSAGE)

    def delete(self, name: str) -> None:
        raise NotImplementedError(MESSAGE)

    def connect(self) -> None:
        raise NotConfiguredError(MESSAGE)
