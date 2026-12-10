"""S3 and S3-compatible object storage through boto3.

Works with Amazon S3 and with MinIO or another compatible server: set the
endpoint URL, the region and the keys from the environment.

Credentials never enter a reference, a manifest or a log line. The reference
string is ``s3://<bucket>/<key>`` only.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from app.adapters.base import StorageAdapter
from app.adapters.hashing import sha256_file
from app.core.artifact_manifest import manifest_name
from app.core.domain import StorageStat, StoredArtifact
from app.core.errors import ArtifactNotFound, StorageError


class S3Client(Protocol):
    """The part of a boto3 S3 client that this adapter uses."""

    def upload_file(self, filename: str, bucket: str, key: str) -> object: ...

    def download_file(self, bucket: str, key: str, filename: str) -> object: ...

    def head_object(self, Bucket: str, Key: str) -> dict: ...  # noqa: N803

    def list_objects_v2(self, **kwargs: object) -> dict: ...

    def delete_object(self, Bucket: str, Key: str) -> object: ...  # noqa: N803


ClientFactory = Callable[[], S3Client]


def build_boto3_client(
    *,
    endpoint_url: str | None,
    region: str | None,
    access_key_id: str | None,
    secret_access_key: str | None,
    path_style: bool = False,
) -> S3Client:
    """Create a boto3 S3 client from explicit values."""
    import boto3
    from botocore.config import Config

    session = boto3.session.Session(
        aws_access_key_id=access_key_id or None,
        aws_secret_access_key=secret_access_key or None,
        region_name=region or None,
    )
    config = Config(s3={"addressing_style": "path"}) if path_style else None
    return session.client("s3", endpoint_url=endpoint_url or None, config=config)


class S3StorageAdapter(StorageAdapter):
    """Keep artifacts under one prefix in an S3-compatible bucket."""

    def __init__(
        self,
        bucket: str,
        prefix: str = "dbmon",
        *,
        endpoint_url: str | None = None,
        region: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        path_style: bool = False,
        client_factory: ClientFactory | None = None,
        min_size_bytes: int = 1024,
    ) -> None:
        self._bucket = bucket
        self._prefix = prefix.strip("/")
        self._client_factory = client_factory or (
            lambda: build_boto3_client(
                endpoint_url=endpoint_url,
                region=region,
                access_key_id=access_key_id,
                secret_access_key=secret_access_key,
                path_style=path_style,
            )
        )
        self.min_size_bytes = min_size_bytes
        self.target = f"s3://{bucket}/{self._prefix}"

    def __repr__(self) -> str:
        return f"S3StorageAdapter(target={self.target!r})"

    def _key(self, name: str) -> str:
        if not name or "/" in name or "\\" in name or name in {".", ".."}:
            raise StorageError(f"Artifact name must be a plain file name: {name!r}")
        return f"{self._prefix}/{name}" if self._prefix else name

    def _reference(self, name: str) -> str:
        return f"s3://{self._bucket}/{self._key(name)}"

    def put(self, source: Path, name: str, *, overwrite: bool = False) -> StoredArtifact:
        client = self._client_factory()
        key = self._key(name)
        size_bytes = source.stat().st_size
        sha256 = sha256_file(source)
        try:
            if not overwrite and self._exists(client, key):
                raise StorageError(f"Artifact already exists: {name}")
            client.upload_file(str(source), self._bucket, key)
            head = client.head_object(Bucket=self._bucket, Key=key)
        except Exception as exc:  # botocore raises many client error types
            raise StorageError(f"S3 copy failed for {name}: {exc}") from exc
        stored = int(head.get("ContentLength", -1))
        if stored != size_bytes:
            raise StorageError(f"S3 copy of {name} has {stored} bytes, expected {size_bytes}.")
        return StoredArtifact(
            target=self.target,
            artifact_path=self._reference(name),
            manifest_path=self._reference(manifest_name(name)),
            size_bytes=size_bytes,
            sha256=sha256,
        )

    def get(self, name: str, destination: Path) -> Path:
        client = self._client_factory()
        key = self._key(name)
        if not self._exists(client, key):
            raise ArtifactNotFound(f"Artifact not found: {name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            client.download_file(self._bucket, key, str(destination))
        except Exception as exc:
            raise StorageError(f"S3 read failed for {name}: {exc}") from exc
        return destination

    def exists(self, name: str) -> bool:
        return self._exists(self._client_factory(), self._key(name))

    def stat(self, name: str) -> StorageStat:
        head = self._head(self._client_factory(), self._key(name))
        if head is None:
            raise ArtifactNotFound(f"Artifact not found: {name}")
        modified = head.get("LastModified")
        if not isinstance(modified, datetime):
            modified = datetime.now(UTC)
        elif modified.tzinfo is None:
            modified = modified.replace(tzinfo=UTC)
        return StorageStat(size_bytes=int(head.get("ContentLength", 0)), modified_at=modified)

    def list(self) -> list[str]:
        client = self._client_factory()
        prefix = f"{self._prefix}/" if self._prefix else ""
        names: list[str] = []
        token: str | None = None
        while True:
            params: dict[str, object] = {"Bucket": self._bucket, "Prefix": prefix}
            if token:
                params["ContinuationToken"] = token
            response = client.list_objects_v2(**params)
            for item in response.get("Contents", []) or []:
                key = str(item.get("Key", ""))
                name = key[len(prefix) :] if key.startswith(prefix) else key
                if not name or name.endswith(".dbmon.json") or "/" in name:
                    continue
                names.append(name)
            if not response.get("IsTruncated"):
                break
            token = response.get("NextContinuationToken")
            if not token:
                break
        return sorted(names)

    def delete(self, name: str) -> None:
        client = self._client_factory()
        for key in (self._key(name), self._key(manifest_name(name))):
            try:
                client.delete_object(Bucket=self._bucket, Key=key)
            except Exception as exc:
                raise StorageError(f"S3 delete failed for {name}: {exc}") from exc

    @staticmethod
    def _missing(exc: Exception) -> bool:
        if isinstance(exc, FileNotFoundError):
            return True
        response = getattr(exc, "response", None)
        if isinstance(response, dict):
            code = str(response.get("Error", {}).get("Code", ""))
            return code in {"404", "NoSuchKey", "NotFound"}
        return False

    def _head(self, client: S3Client, key: str) -> dict | None:
        try:
            return client.head_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            if self._missing(exc):
                return None
            raise StorageError(f"S3 head failed for {key}: {exc}") from exc

    def _exists(self, client: S3Client, key: str) -> bool:
        return self._head(client, key) is not None


__all__ = ["S3StorageAdapter", "build_boto3_client"]
