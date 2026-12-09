"""Storage adapters."""

from app.adapters.storage.local import LocalStorageAdapter
from app.adapters.storage.s3 import S3StorageAdapter
from app.adapters.storage.sftp import SftpStorageAdapter

__all__ = ["LocalStorageAdapter", "S3StorageAdapter", "SftpStorageAdapter"]
