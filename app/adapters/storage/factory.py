"""Build a storage adapter from a destination string.

Supported forms::

    local:./backups
    /var/lib/dbmon/backups
    sftp://backup@backup.example.com:22/var/backups/dbmon
    s3://dbmon-backups/nightly

SFTP and S3 credentials come from settings (environment variables), never
from the destination string.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from app.adapters.base import StorageAdapter
from app.adapters.storage.local import LocalStorageAdapter
from app.adapters.storage.s3 import S3StorageAdapter
from app.adapters.storage.sftp import SftpStorageAdapter
from app.config import Settings
from app.core.errors import DbmonError

SFTP_SCHEMES = ("sftp://", "sftp:")


def build_storage(
    target: str,
    settings: Settings,
    *,
    min_size_bytes: int | None = None,
) -> StorageAdapter:
    """Return the adapter for one destination string."""
    value = (target or "").strip()
    if not value:
        raise DbmonError("A storage destination is required.")
    minimum = settings.min_artifact_bytes if min_size_bytes is None else min_size_bytes
    if value.startswith("s3://"):
        return _build_s3(value, settings, minimum)
    if value.startswith(SFTP_SCHEMES):
        return _build_sftp(value, settings, minimum)
    return LocalStorageAdapter(
        _local_path(value),
        min_size_bytes=minimum,
    )


def _local_path(value: str) -> str:
    return value.removeprefix("local:")


def _build_s3(value: str, settings: Settings, minimum: int) -> S3StorageAdapter:
    parts = urlsplit(value)
    bucket = parts.netloc
    if not bucket:
        raise DbmonError("An S3 destination needs a bucket: s3://bucket/prefix")
    return S3StorageAdapter(
        bucket=bucket,
        prefix=parts.path.strip("/"),
        endpoint_url=settings.s3_endpoint_url or None,
        region=settings.s3_region or None,
        access_key_id=settings.s3_access_key_id.get_secret_value() or None,
        secret_access_key=settings.s3_secret_access_key.get_secret_value() or None,
        min_size_bytes=minimum,
    )


def _build_sftp(value: str, settings: Settings, minimum: int) -> SftpStorageAdapter:
    rest = value[len("sftp:") :].lstrip("/")
    parts = urlsplit(f"sftp://{rest}")
    if not parts.hostname:
        raise DbmonError("An SFTP destination needs a host: sftp://host/path")
    return SftpStorageAdapter(
        host=parts.hostname,
        port=parts.port or settings.sftp_port,
        remote_path=parts.path or ".",
        username=parts.username or settings.sftp_username or None,
        password=settings.sftp_password.get_secret_value() or None,
        key_filename=settings.sftp_key_file or None,
        min_size_bytes=minimum,
    )


__all__ = ["build_storage"]
