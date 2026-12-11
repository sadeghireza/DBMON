"""SQL Server engine adapter: backup, restore, restore test and fingerprint.

The adapter uses ``sqlcmd`` for everything:

- the connect test, the version, the folder check and the fingerprint are
  read-only queries;
- a backup is ``BACKUP DATABASE`` or ``BACKUP LOG`` to a ``DISK`` path, then
  ``RESTORE VERIFYONLY``. The result of the verify step goes into the run
  record;
- the backup file stays on the SQL Server. DBMON reads it back only when the
  folder is also a path on the DBMON host (a mounted share, or a Windows
  host), or when ``DBMON_MSSQL_LOCAL_ROOT`` names a local folder that holds
  the same files.

The password goes into the ``SQLCMDPASSWORD`` environment variable, never
into ``argv``.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.base import (
    Capabilities,
    EngineAdapter,
    LocationReport,
    ProgressCallback,
    RestoreOutcome,
)
from app.adapters.hashing import sha256_file
from app.adapters.process import CommandResult, CommandRunner
from app.adapters.sqlserver_compat import SqlServerFamily, family_for_banner, family_for_version
from app.adapters.sqlserver_location import (
    MIN_FREE_BYTES,
    check_sql,
    file_path,
    folder_report,
    local_candidate,
    normalize_folder,
    parse_check,
    quote,
)
from app.core.domain import (
    BackupArtifact,
    BackupOptions,
    DatabaseCredential,
    DatabaseServer,
    HealthRules,
    Toolchain,
)
from app.core.enums import Engine
from app.core.errors import (
    BackupTimeout,
    DbmonError,
    RestoreError,
    SqlcmdMissing,
    SqlServerFailed,
)
from app.core.fingerprint import ObjectFingerprint, SourceFingerprint, TableFingerprint
from app.core.health import HealthReport, check_size, evaluate_artifact

DEFAULT_COMMAND_TIMEOUT_SECONDS = 3600
DEFAULT_MIN_ARTIFACT_BYTES = 1024
SQLCMD_SETTING = "DBMON_MSSQL_SQLCMD_PATH"
SAFE_NAME = re.compile(r"[^A-Za-z0-9_]+")
STATS = re.compile(r"(\d+) percent processed", re.IGNORECASE)
SCRATCH_PREFIX = "dbmon_verify_"
BACKUP_KINDS = {"full": "DATABASE", "differential": "DATABASE", "transaction_log": "LOG"}


def _safe_name(value: str, limit: int = 32) -> str:
    cleaned = SAFE_NAME.sub("_", value).strip("_") or "dbmon"
    return cleaned[:limit]


def _redact(text: str, password: str) -> str:
    if not password:
        return text
    return text.replace(password, "••••")


def _sqlcmd_path(environ: Mapping[str, str]) -> str:
    """Return the sqlcmd path from the setting or PATH, or an empty string."""
    value = environ.get(SQLCMD_SETTING, "").strip()
    if value:
        return value
    return shutil.which("sqlcmd", path=environ.get("PATH", os.environ.get("PATH", ""))) or ""


def compression_allowed(major: int, edition: str) -> bool:
    """Return true when this edition supports compressed backups."""
    lowered = edition.lower()
    if any(word in lowered for word in ("azure", "managed instance", "sql database")):
        return True
    if any(word in lowered for word in ("express", "web", "compact", "localdb")):
        return False
    if "standard" in lowered:
        return major >= 13
    return any(
        word in lowered
        for word in ("enterprise", "developer", "evaluation", "business intelligence")
    )


def backup_sql(
    server: DatabaseServer,
    *,
    kind: str,
    path: str,
    compression: bool,
    label: str,
) -> str:
    """Build one BACKUP statement for the requested kind."""
    if kind not in BACKUP_KINDS:
        raise DbmonError(f"SQL Server does not support the backup kind {kind}.")
    options = ["CHECKSUM", "STATS = 10", "INIT", f"NAME = N'{quote(label)}'"]
    if compression:
        options.append("COMPRESSION")
    if kind == "differential":
        options.append("DIFFERENTIAL")
    target = "LOG" if kind == "transaction_log" else "DATABASE"
    database = server.database.replace("]", "]]")
    return (
        f"BACKUP {target} [{database}] TO DISK = N'{quote(path)}' "
        f"WITH {', '.join(options)};"
    )


def verify_sql(path: str) -> str:
    """Build the RESTORE VERIFYONLY statement for one backup file."""
    return f"RESTORE VERIFYONLY FROM DISK = N'{quote(path)}' WITH CHECKSUM;"


def move_clauses(file_list: list[list[str]], database: str, folder: str) -> str:
    """Build one MOVE clause for every data and log file."""
    clauses: list[str] = []
    for index, row in enumerate(file_list):
        if len(row) < 3:
            continue
        logical = row[0].strip()
        kind = row[2].strip().upper()
        if not logical or kind not in ("D", "L"):
            continue
        suffix = "ldf" if kind == "L" else ("mdf" if index == 0 else "ndf")
        name = f"{_safe_name(database, 40)}_{_safe_name(logical, 30)}_{index}.{suffix}"
        clauses.append(f"MOVE N'{quote(logical)}' TO N'{quote(file_path(folder, name))}'")
    return ", ".join(clauses)


def parse_rows(text: str) -> list[list[str]]:
    """Return the pipe-separated rows of a sqlcmd result, without noise."""
    rows: list[list[str]] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or "|" not in line:
            continue
        rows.append([item.strip() for item in line.split("|")])
    return rows


class SqlServerAdapter(EngineAdapter):
    """SQL Server adapter bound to one configured version."""

    engine = Engine.SQLSERVER.value

    def __init__(
        self,
        runner: CommandRunner,
        sqlcmd: str = "",
        *,
        version: str = "",
        command_timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
        min_artifact_bytes: int = DEFAULT_MIN_ARTIFACT_BYTES,
        local_root: str = "",
        min_free_bytes: int = MIN_FREE_BYTES,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._runner = runner
        self._version = version
        self._sqlcmd = sqlcmd
        self._timeout = command_timeout_seconds
        self._min_artifact_bytes = min_artifact_bytes
        self._local_root = local_root
        self._min_free_bytes = min_free_bytes
        self._environ = dict(os.environ if environ is None else environ)
        self._detected = ""
        self._family: SqlServerFamily | None = None
        self.restore_folder = ""
        self.default_folder = ""
        self.compression_allowed: bool | None = None

    @classmethod
    def for_version(
        cls,
        runner: CommandRunner,
        version: str,
        *,
        environ: Mapping[str, str] | None = None,
        **kwargs: object,
    ) -> SqlServerAdapter:
        env = os.environ if environ is None else environ
        return cls(
            runner,
            _sqlcmd_path(env),
            version=version,
            environ=env,
            **kwargs,  # type: ignore[arg-type]
        )

    # -- discovery ---------------------------------------------------------

    def discover_tools(self) -> Toolchain:
        tools = {"sqlcmd": self._sqlcmd} if self._sqlcmd else {}
        return Toolchain(engine=Engine.SQLSERVER, version=self._version, tools=tools)

    @property
    def family(self) -> SqlServerFamily:
        return self._family or family_for_version(self._version)

    @property
    def detected_version(self) -> str:
        return self._detected

    def detect_version(self) -> str:
        return self._detected or self._version

    def capabilities(self) -> Capabilities:
        family = self.family
        return Capabilities(
            engine=self.engine,
            output_format="bak",
            supports_streaming=False,
            supports_parallel_restore=False,
            supports_point_in_time=family.write_support,
            notes=(
                f"{family.label}: BACKUP DATABASE and BACKUP LOG with CHECKSUM, "
                "verified with RESTORE VERIFYONLY. sqlcmd keeps the password out "
                "of argv."
            ),
        )

    # -- sqlcmd ------------------------------------------------------------

    def _require_sqlcmd(self) -> str:
        if not self._sqlcmd:
            raise SqlcmdMissing()
        return self._sqlcmd

    def _sqlcmd_run(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        sql: str,
        *,
        database: str = "master",
        timeout_seconds: int = 180,
    ) -> CommandResult:
        client = self._require_sqlcmd()
        argv = [
            client,
            "-S",
            f"{server.host},{server.port}",
            "-U",
            credential.username,
            "-d",
            database,
            "-b",
            "-r1",
            "-W",
            "-h",
            "-1",
            "-s",
            "|",
            "-Q",
            sql,
        ]
        result = self._runner.run(
            argv,
            timeout_seconds=timeout_seconds,
            env={"SQLCMDPASSWORD": credential.password, "SQLCMDINI": ""},
        )
        if result.exit_code != 0:
            detail = _redact((result.stderr or result.stdout or "").strip(), credential.password)
            raise SqlServerFailed(result.exit_code, " ".join(detail.split())[:500])
        return result

    def _query(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        sql: str,
        *,
        database: str = "master",
        timeout_seconds: int = 180,
    ) -> list[list[str]]:
        result = self._sqlcmd_run(
            server, credential, sql, database=database, timeout_seconds=timeout_seconds
        )
        return parse_rows(_redact(result.stdout, credential.password))

    def _single(self, text: str) -> str:
        """Return one value from sqlcmd output that has no pipe separator."""
        rows = parse_rows(text)
        if rows:
            return " ".join(rows[0]).strip()
        for line in text.splitlines():
            if line.strip():
                return line.strip()
        return ""

    def _learn(self, banner: str, version: str = "") -> SqlServerFamily:
        self._detected = version or self._detected
        family = family_for_banner(banner) if banner else family_for_version(version)
        self._family = family
        return family

    def connect_test(self, server: DatabaseServer, credential: DatabaseCredential) -> str:
        result = self._sqlcmd_run(server, credential, "SELECT @@VERSION;")
        banner = " ".join(_redact(result.stdout, credential.password).split())
        family = self._learn(banner)
        result = self._sqlcmd_run(
            server,
            credential,
            "SELECT CONVERT(varchar(20), SERVERPROPERTY('ProductVersion'));",
        )
        version = self._single(_redact(result.stdout, credential.password))
        self._learn(banner, version)
        detail = version or "unknown version"
        return f"{banner} ({detail}) · family {family.family} · {family.support}"

    # -- backup location ---------------------------------------------------

    def check_location(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        directory: str = "",
    ) -> LocationReport:
        """Check the folder, the write access and the free space on the server."""
        folder, problem = normalize_folder(directory)
        if problem:
            return LocationReport(ok=False, message=problem)
        try:
            result = self._sqlcmd_run(server, credential, check_sql(folder))
        except SqlcmdMissing as exc:
            return LocationReport(ok=False, path=folder, message=str(exc))
        except (DbmonError, OSError) as exc:
            detail = " ".join(str(exc).split())[:200]
            return LocationReport(
                ok=False,
                path=folder,
                message=(
                    f"DBMON could not check the folder {folder} on the SQL Server, so "
                    f"check the account and try again: {detail}"
                ),
            )
        state = parse_check(_redact(result.stdout, credential.password))
        return folder_report(folder, state, min_free_bytes=self._min_free_bytes)

    def _edition(self, server: DatabaseServer, credential: DatabaseCredential) -> tuple[int, str]:
        rows = self._query(
            server,
            credential,
            "SELECT CONVERT(varchar(10), SERVERPROPERTY('ProductMajorVersion')), "
            "CONVERT(varchar(200), SERVERPROPERTY('Edition'));",
        )
        if not rows or len(rows[0]) < 2:
            return 0, ""
        try:
            major = int(rows[0][0])
        except ValueError:
            major = 0
        return major, rows[0][1]

    def _folder_or_raise(self, options: BackupOptions) -> str:
        folder, problem = normalize_folder(options.target_directory or self.default_folder)
        if problem:
            raise DbmonError(problem)
        return folder

    def _local_file(self, folder: str, name: str) -> Path:
        """Return the backup file as a path on the DBMON host."""
        server_path = file_path(folder, name)
        candidates: list[Path] = []
        if os.path.isabs(folder):
            candidates.append(local_candidate(folder) / name)
        if self._local_root:
            candidates.append(Path(self._local_root) / name)
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        raise DbmonError(
            f"The backup file {server_path} is on the SQL Server, but DBMON cannot "
            "read it here, so mount the backup folder on the DBMON host or set "
            "DBMON_MSSQL_LOCAL_ROOT to a local folder that holds the same files."
        )

    # -- backup ------------------------------------------------------------

    def backup(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        progress: ProgressCallback | None = None,
    ) -> BackupArtifact:
        return self.backup_with_options(
            server, credential, workdir, options=BackupOptions(), progress=progress
        )

    def backup_with_options(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        *,
        options: BackupOptions,
        progress: ProgressCallback | None = None,
    ) -> BackupArtifact:
        family = self.family
        if not family.write_support:
            raise DbmonError(
                f"{family.label} is read-only in DBMON. The compatibility table lists "
                f"what is not supported: {'; '.join(family.not_supported)}."
            )
        kind = options.backup_kind or "full"
        if kind not in BACKUP_KINDS:
            raise DbmonError(f"SQL Server does not support the backup kind {kind}.")
        folder = self._folder_or_raise(options)
        self._require_sqlcmd()
        workdir.mkdir(parents=True, exist_ok=True)
        major, edition = self._edition(server, credential)
        compression = compression_allowed(major, edition)
        self.compression_allowed = compression
        started = datetime.now(UTC)
        stamp = started.strftime("%Y%m%dT%H%M%S")
        base = _safe_name(options.target_prefix or "full", 32)
        suffix = "trn" if kind == "transaction_log" else "bak"
        name = f"dbmon_{base}_{stamp}.{suffix}"
        server_path = file_path(folder, name)
        statement = backup_sql(
            server,
            kind=kind,
            path=server_path,
            compression=compression,
            label=f"DBMON {kind} {server.database}",
        )
        result = self._sqlcmd_run(
            server,
            credential,
            statement,
            timeout_seconds=self._timeout,
        )
        output = _redact((result.stdout or "") + (result.stderr or ""), credential.password)
        percent = [int(match.group(1)) for match in STATS.finditer(output)]
        the_run = datetime.now(UTC)
        verify = "ok"
        try:
            self._sqlcmd_run(
                server,
                credential,
                verify_sql(server_path),
                timeout_seconds=self._timeout,
            )
        except (SqlServerFailed, BackupTimeout, OSError) as exc:
            verify = "failed"
            raise DbmonError(
                f"RESTORE VERIFYONLY failed for {server_path}, so the backup file is "
                f"not readable: {' '.join(str(exc).split())[:300]}"
            ) from exc
        local = self._local_file(folder, name)
        if not local.is_file():
            raise DbmonError(
                f"The backup finished, but {server_path} is not readable on the DBMON "
                "host."
            )
        artifact_path = workdir / name
        if local.resolve() != artifact_path.resolve():
            shutil.copyfile(local, artifact_path)
        size_bytes = artifact_path.stat().st_size
        if size_bytes < self._min_artifact_bytes:
            artifact_path.unlink(missing_ok=True)
            raise DbmonError(
                f"The backup file {name} has {size_bytes} bytes, which is too small "
                "for a real backup, so check the SQL Server log."
            )
        if progress:
            progress(size_bytes)
        duration = (datetime.now(UTC) - started).total_seconds()
        details: dict[str, object] = {
            "client": Path(self._sqlcmd).name,
            "family": family.family,
            "kind": kind,
            "folder": folder,
            "server_file": server_path,
            "compression": compression,
            "edition": edition,
            "verify": verify,
            "exit_code": result.exit_code,
            "stats_percent": percent[-1] if percent else 0,
            "local_copy": self._local_root or "same path",
            "duration_seconds": round(duration, 3),
        }
        return BackupArtifact(
            path=artifact_path,
            size_bytes=size_bytes,
            sha256=sha256_file(artifact_path),
            engine=Engine.SQLSERVER,
            database=server.database,
            created_at=the_run,
            duration_seconds=duration,
            details=details,
        )

    # -- verify ------------------------------------------------------------

    def verify(self, artifact: Path, rules: HealthRules) -> HealthReport:
        size_bytes = artifact.stat().st_size
        issues = check_size(size_bytes, rules)
        report = evaluate_artifact(
            size_bytes=size_bytes,
            sha256=sha256_file(artifact),
            expected_size_bytes=None,
            expected_sha256=None,
            rules=rules,
        )
        return HealthReport(
            size_bytes=size_bytes,
            sha256=report.sha256,
            issues=tuple(issues) + report.issues,
        )

    # -- fingerprint -------------------------------------------------------

    def fingerprint(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        *,
        database: str | None = None,
    ) -> SourceFingerprint:
        """Read table counts and a sample checksum. Read-only."""
        target = database or server.database
        objects = [
            ObjectFingerprint(row[0], row[1], int(row[2]))
            for row in self._query(
                server,
                credential,
                "SELECT s.name, o.type_desc, CONVERT(varchar(11), COUNT(*)) "
                "FROM sys.objects o JOIN sys.schemas s ON s.schema_id = o.schema_id "
                "WHERE o.is_ms_shipped = 0 GROUP BY s.name, o.type_desc ORDER BY 1;",
                database=target,
            )
            if len(row) >= 3 and row[2].isdigit()
        ]
        tables = [
            f"{row[0]}.{row[1]}"
            for row in self._query(
                server,
                credential,
                "SELECT s.name, t.name FROM sys.tables t "
                "JOIN sys.schemas s ON s.schema_id = t.schema_id "
                "WHERE t.is_ms_shipped = 0 ORDER BY s.name, t.name;",
                database=target,
            )
            if len(row) >= 2 and row[0] and row[1]
        ]
        samples: list[TableFingerprint] = []
        for name in tables:
            schema, table = name.split(".", 1)
            qualified = f"[{schema.replace(']', ']]')}].[{table.replace(']', ']]')}]"
            try:
                rows = self._query(
                    server,
                    credential,
                    f"SELECT CONVERT(varchar(11), COUNT_BIG(*)), "
                    f"ISNULL(CONVERT(varchar(20), CHECKSUM_AGG(BINARY_CHECKSUM(*))), '') "
                    f"FROM (SELECT TOP 50 * FROM {qualified}) AS q;",
                    database=target,
                )
            except (SqlServerFailed, OSError):
                continue
            if not rows or not rows[0] or not rows[0][0].isdigit():
                continue
            checksum = rows[0][1] if len(rows[0]) > 1 else ""
            samples.append(TableFingerprint(name, int(rows[0][0]), checksum))
        return SourceFingerprint(tables=tuple(samples), objects=tuple(objects))

    # -- restore -----------------------------------------------------------

    def _file_list(
        self, server: DatabaseServer, credential: DatabaseCredential, file: str
    ) -> list[list[str]]:
        return self._query(
            server,
            credential,
            f"RESTORE FILELISTONLY FROM DISK = N'{quote(file)}';",
            timeout_seconds=self._timeout,
        )

    def restore(
        self,
        artifact: Path,
        target: DatabaseServer,
        credential: DatabaseCredential,
    ) -> RestoreOutcome:
        """Restore one artifact into a scratch database on the same server."""
        if not target.is_scratch:
            raise RestoreError("A restore is allowed only onto a registered scratch server.")
        if not target.database.lower().startswith(SCRATCH_PREFIX):
            raise RestoreError(
                f"A SQL Server restore test needs a scratch database name that starts "
                f"with {SCRATCH_PREFIX}."
            )
        folder, problem = normalize_folder(self.restore_folder or self.default_folder)
        if problem:
            raise RestoreError(
                "The job has no backup folder for the restore test, so set the "
                "backup folder on the job first."
            )
        self._require_sqlcmd()
        server_file = file_path(folder, artifact.name)
        destination = (
            Path(self._local_root) / artifact.name
            if self._local_root
            else local_candidate(folder) / artifact.name
        )
        try:
            if not destination.is_file():
                if not destination.parent.is_dir():
                    raise OSError(f"{destination.parent} is not a folder on this host")
                shutil.copyfile(artifact, destination)
        except OSError as exc:
            raise RestoreError(
                f"DBMON cannot copy the backup file to {folder} for the restore test, "
                f"so mount the folder on the DBMON host: {exc}"
            ) from exc
        started = datetime.now(UTC)
        file_list = self._file_list(target, credential, server_file)
        moves = move_clauses(file_list, target.database, folder)
        if not moves:
            raise RestoreError(
                f"RESTORE FILELISTONLY returned no data or log file for {server_file}."
            )
        database = target.database.replace("]", "]]")
        statement = (
            f"RESTORE DATABASE [{database}] FROM DISK = N'{quote(server_file)}' "
            f"WITH REPLACE, STATS = 10, {moves};"
        )
        self._sqlcmd_run(target, credential, statement, timeout_seconds=self._timeout)
        return RestoreOutcome(
            target_server_id=-1,
            database=target.database,
            duration_seconds=(datetime.now(UTC) - started).total_seconds(),
        )

    def drop_scratch_database(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        name: str,
    ) -> tuple[bool, str]:
        """Drop one scratch database. Return ``(ok, message)`` and never raise."""
        if not name.lower().startswith(SCRATCH_PREFIX):
            return False, "The name does not start with dbmon_verify_."
        database = name.replace("]", "]]")
        sql = (
            f"IF DB_ID(N'{quote(name)}') IS NOT NULL\n"
            "BEGIN\n"
            f"  ALTER DATABASE [{database}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE;\n"
            f"  DROP DATABASE [{database}];\n"
            "END"
        )
        try:
            self._sqlcmd_run(server, credential, sql, timeout_seconds=600)
        except (DbmonError, OSError) as exc:
            return False, " ".join(str(exc).split())[:300]
        return True, ""


def create_temp_workdir(prefix: str = "dbmon-mssql-") -> Path:
    """Create a private temporary directory for one backup."""
    import tempfile

    return Path(tempfile.mkdtemp(prefix=prefix))


__all__ = [
    "BACKUP_KINDS",
    "SQLCMD_SETTING",
    "SqlServerAdapter",
    "backup_sql",
    "compression_allowed",
    "create_temp_workdir",
    "move_clauses",
    "parse_rows",
    "verify_sql",
]
