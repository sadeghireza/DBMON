"""S3-compatible storage adapter stub for a later piece."""

from __future__ import annotations

from app.adapters.base import StorageAdapter
from app.core.domain import BackupArtifact, StoredArtifact
from app.core.health import HealthReport

MESSAGE = "S3 storage arrives in piece 2."


class S3StorageAdapter(StorageAdapter):
    """Placeholder for an S3 or S3-compatible bucket."""

    def __init__(self, bucket: str, prefix: str = "dbmon", endpoint_url: str | None = None) -> None:
        self.bucket = bucket
        self.prefix = prefix
        self.endpoint_url = endpoint_url
        self.target = f"s3:{bucket}/{prefix}"

    def store(self, artifact: BackupArtifact, name: str) -> StoredArtifact:
        raise NotImplementedError(MESSAGE)

    def verify(self, name: str) -> HealthReport:
        raise NotImplementedError(MESSAGE)

    def exists(self, name: str) -> bool:
        raise NotImplementedError(MESSAGE)

    def delete(self, name: str) -> None:
        raise NotImplementedError(MESSAGE)
