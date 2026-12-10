"""Domain errors.

Every error carries a stable machine-readable ``code``. The API and the CLI
map these codes to messages. Error messages must never contain a password or
a secret value.
"""

from __future__ import annotations


class DbmonError(Exception):
    """Base class for all DBMON errors."""

    code = "dbmon_error"


class ToolNotFoundError(DbmonError):
    code = "tool_not_found"

    def __init__(self, tool: str, version: str | None = None) -> None:
        self.tool = tool
        self.version = version
        target = f" for version {version}" if version else ""
        super().__init__(f"Tool '{tool}'{target} was not found. Set its path in the environment.")


class BackupError(DbmonError):
    code = "backup_error"


class BackupFailed(BackupError):
    code = "backup_failed"

    def __init__(self, exit_code: int, stderr: str) -> None:
        self.exit_code = exit_code
        self.stderr = stderr.strip()
        super().__init__(f"Backup command failed with exit code {exit_code}: {self.stderr}")


class BackupTimeout(BackupError):
    code = "backup_timeout"

    def __init__(self, timeout_seconds: int) -> None:
        self.timeout_seconds = timeout_seconds
        super().__init__(f"Backup command exceeded the timeout of {timeout_seconds} seconds.")


class ArtifactTooSmall(BackupError):
    code = "artifact_too_small"

    def __init__(self, size_bytes: int, minimum_bytes: int) -> None:
        self.size_bytes = size_bytes
        self.minimum_bytes = minimum_bytes
        super().__init__(
            f"Artifact has {size_bytes} bytes and is smaller than the minimum of "
            f"{minimum_bytes} bytes."
        )


class StorageError(DbmonError):
    code = "storage_error"


class ArtifactNotFound(StorageError):
    code = "artifact_not_found"


class ChecksumMismatch(StorageError):
    code = "checksum_mismatch"

    def __init__(self, expected: str, actual: str) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(f"Checksum mismatch: expected {expected}, got {actual}.")


class ManifestError(StorageError):
    code = "manifest_error"


class RemoteCopyError(StorageError):
    code = "remote_copy_error"


class RestoreError(DbmonError):
    code = "restore_error"


class RestoreNotAllowed(RestoreError):
    code = "restore_not_allowed"


class NotConfiguredError(DbmonError):
    code = "not_configured"
