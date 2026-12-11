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


class SqlcmdMissing(DbmonError):
    """The sqlcmd client is not on this host."""

    code = "sqlcmd_missing"

    def __init__(self) -> None:
        super().__init__(
            "The SQL Server client 'sqlcmd' was not found. DBMON looked for the "
            "binary named 'sqlcmd' on PATH. Install the SQL Server command-line "
            "tools and set DBMON_MSSQL_SQLCMD_PATH to the exact path of 'sqlcmd'."
        )


class SqlServerFailed(DbmonError):
    """sqlcmd or a T-SQL statement failed. The message is redacted."""

    code = "sqlserver_failed"

    def __init__(self, exit_code: int, detail: str) -> None:
        self.exit_code = exit_code
        self.detail = detail
        super().__init__(
            f"sqlcmd failed with exit code {exit_code}: {detail}" if detail
            else f"sqlcmd failed with exit code {exit_code}."
        )


class MongoToolMissing(DbmonError):
    """A MongoDB tool binary is not on this host."""

    code = "mongo_tool_missing"

    def __init__(self, binary: str, setting: str) -> None:
        self.binary = binary
        self.setting = setting
        super().__init__(
            f"The MongoDB tool '{binary}' was not found. DBMON looked for the "
            f"binary named '{binary}' on PATH. Install the MongoDB command-line "
            f"tools and set {setting} to the exact path of '{binary}'."
        )


class MongoFailed(DbmonError):
    """mongodump, mongorestore or the shell failed. The message is redacted."""

    code = "mongo_failed"

    def __init__(self, tool: str, exit_code: int, detail: str) -> None:
        self.tool = tool
        self.exit_code = exit_code
        self.detail = detail
        super().__init__(
            f"{tool} failed with exit code {exit_code}: {detail}" if detail
            else f"{tool} failed with exit code {exit_code}."
        )


class MysqlClientMissing(DbmonError):
    """A MySQL client binary is not on this host."""

    code = "mysql_client_missing"

    def __init__(self, binary: str, setting: str) -> None:
        self.binary = binary
        self.setting = setting
        super().__init__(
            f"The MySQL client '{binary}' was not found. DBMON looked for the "
            f"binary named '{binary}' on PATH. Install the MySQL or MariaDB "
            f"client tools and set {setting} to the exact path of '{binary}'."
        )


class MysqlFailed(DbmonError):
    """The mysql client or a statement failed. The message is redacted."""

    code = "mysql_failed"

    def __init__(self, exit_code: int, detail: str) -> None:
        self.exit_code = exit_code
        self.detail = detail
        super().__init__(
            f"The MySQL client failed with exit code {exit_code}: {detail}" if detail
            else f"The MySQL client failed with exit code {exit_code}."
        )


class OracleClientMissing(DbmonError):
    """An Oracle client binary or driver is not on this host."""

    code = "oracle_client_missing"

    def __init__(self, binary: str, setting: str, version: str = "") -> None:
        self.binary = binary
        self.setting = setting
        target = f" for Oracle {version}" if version else ""
        super().__init__(
            f"Oracle Data Pump client '{binary}'{target} was not found. "
            f"DBMON looked for the binary named '{binary}' on PATH and under ORACLE_HOME. "
            f"Set {setting} to the exact path of '{binary}', or set "
            f"DBMON_ORACLE_HOME to the directory that holds the Oracle binaries."
        )


class OracleNotSupported(DbmonError):
    """The Oracle family is in the table but does not allow this operation."""

    code = "oracle_not_supported"


class OracleSysdbaRefused(DbmonError):
    """The account is SYSDBA and the job did not ask for it."""

    code = "oracle_sysdba_refused"

    def __init__(self) -> None:
        super().__init__(
            "The Oracle account connects as SYSDBA. DBMON refuses a backup with "
            "SYSDBA unless the job asks for it. Put DBMON_ORACLE_ALLOW_SYSDBA=1 in "
            "the environment, or register a least-privilege account instead."
        )


class OracleDumpFailed(DbmonError):
    """expdp or impdp failed. The message holds the redacted ORA- lines."""

    code = "oracle_dump_failed"

    def __init__(self, client: str, exit_code: int, detail: str) -> None:
        self.client = client
        self.exit_code = exit_code
        self.detail = detail
        super().__init__(
            f"{client} failed with exit code {exit_code}: {detail}" if detail
            else f"{client} failed with exit code {exit_code}."
        )
