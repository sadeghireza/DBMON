"""MySQL and MariaDB engine adapter: dump, binary log copy, restore, fingerprint.

The adapter uses the MySQL client tools on the DBMON host:

- ``mysql`` runs the connect test, the version, the binary log statements and
  the fingerprint;
- ``mysqldump`` writes a full logical dump into the job folder;
- ``mysqlbinlog`` copies the newest binary log files from the server into the
  job folder, so a restore can replay them on top of the last full dump.

The password goes into ``MYSQL_PWD``, never into ``argv``, a log line, an
artifact or an error message.
"""

from __future__ import annotations

import os
import re
import shutil
import tarfile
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
from app.adapters.mysql_compat import MysqlFamily, family_for_banner, family_for_version
from app.adapters.mysql_location import MIN_FREE_BYTES, folder_report, normalize_folder
from app.adapters.process import CommandResult, CommandRunner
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
    DbmonError,
    MysqlClientMissing,
    MysqlFailed,
    RestoreError,
)
from app.core.fingerprint import ObjectFingerprint, SourceFingerprint, TableFingerprint
from app.core.health import HealthReport, check_size, evaluate_artifact

DEFAULT_COMMAND_TIMEOUT_SECONDS = 3600
DEFAULT_MIN_ARTIFACT_BYTES = 1024
CLIENT_SETTING = "DBMON_MYSQL_CLIENT_PATH"
DUMP_SETTING = "DBMON_MYSQL_DUMP_PATH"
BINLOG_SETTING = "DBMON_MYSQL_BINLOG_PATH"
SCRATCH_PREFIX = "dbmon_verify_"
SAFE_NAME = re.compile(r"[^A-Za-z0-9_]+")
DIFFERENTIAL_REFUSAL = (
    "MySQL and MariaDB have no differential backup, so DBMON refuses this kind. "
    "Use a full dump plus the binary log kind for point-in-time recovery."
)
BINLOG_OFF = (
    "Binary logging is off on this server, so DBMON cannot make a point-in-time "
    "backup. Set log_bin=ON in the MySQL configuration and restart the server, or "
    "use a full dump."
)


def _safe_name(value: str, limit: int = 32) -> str:
    cleaned = SAFE_NAME.sub("_", value).strip("_") or "dbmon"
    return cleaned[:limit]


def _redact(text: str, password: str) -> str:
    if not password:
        return text
    return text.replace(password, "••••")


def _binary(environ: Mapping[str, str], setting: str, name: str) -> str:
    value = environ.get(setting, "").strip()
    if value:
        return value
    path = environ.get("PATH", os.environ.get("PATH", ""))
    return shutil.which(name, path=path) or ""


def _quote_ident(value: str) -> str:
    return "`" + value.replace("`", "``") + "`"


def _quote_literal(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def parse_rows(text: str) -> list[list[str]]:
    """Return the tab-separated rows of a mysql batch result."""
    rows: list[list[str]] = []
    for raw in text.splitlines():
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        rows.append(line.split("\t"))
    return rows


class MysqlAdapter(EngineAdapter):
    """MySQL or MariaDB adapter bound to one configured version."""

    def __init__(
        self,
        runner: CommandRunner,
        client: str = "",
        *,
        dump: str = "",
        binlog: str = "",
        engine: str = Engine.MYSQL.value,
        version: str = "",
        command_timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
        min_artifact_bytes: int = DEFAULT_MIN_ARTIFACT_BYTES,
        min_free_bytes: int = MIN_FREE_BYTES,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._runner = runner
        self._client = client
        self._dump = dump
        self._binlog = binlog
        self.engine = engine
        self._version = version
        self._timeout = command_timeout_seconds
        self._min_artifact_bytes = min_artifact_bytes
        self._min_free_bytes = min_free_bytes
        self._environ = dict(os.environ if environ is None else environ)
        self._detected = ""
        self._family: MysqlFamily | None = None
        self.default_folder = ""

    @classmethod
    def for_version(
        cls,
        runner: CommandRunner,
        version: str,
        *,
        engine: str = Engine.MYSQL.value,
        environ: Mapping[str, str] | None = None,
        **kwargs: object,
    ) -> MysqlAdapter:
        env = os.environ if environ is None else environ
        return cls(
            runner,
            _binary(env, CLIENT_SETTING, "mysql"),
            dump=_binary(env, DUMP_SETTING, "mysqldump"),
            binlog=_binary(env, BINLOG_SETTING, "mysqlbinlog"),
            engine=engine,
            version=version,
            environ=env,
            **kwargs,  # type: ignore[arg-type]
        )

    # -- discovery ---------------------------------------------------------

    def discover_tools(self) -> Toolchain:
        tools = {
            name: path
            for name, path in (
                ("mysql", self._client),
                ("mysqldump", self._dump),
                ("mysqlbinlog", self._binlog),
            )
            if path
        }
        return Toolchain(engine=Engine(self.engine), version=self._version, tools=tools)

    @property
    def family(self) -> MysqlFamily:
        return self._family or family_for_version(self.engine, self._version)

    @property
    def detected_version(self) -> str:
        return self._detected

    def detect_version(self) -> str:
        return self._detected or self._version

    def capabilities(self) -> Capabilities:
        family = self.family
        return Capabilities(
            engine=self.engine,
            output_format="sql",
            supports_streaming=False,
            supports_parallel_restore=False,
            supports_point_in_time=family.write_support,
            notes=(
                f"{family.label}: mysqldump full dump and a mysqlbinlog copy, "
                "verified by SHA-256 and a scratch restore. The password stays in "
                "MYSQL_PWD."
            ),
        )

    # -- client ------------------------------------------------------------

    def _require(self, path: str, setting: str, name: str) -> str:
        if not path:
            raise MysqlClientMissing(name, setting)
        return path

    def _mysql_run(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        sql: str,
        *,
        database: str | None = None,
        timeout_seconds: int = 180,
    ) -> CommandResult:
        client = self._require(self._client, CLIENT_SETTING, "mysql")
        argv = [
            client,
            "--protocol=TCP",
            "--host",
            server.host,
            "--port",
            str(server.port),
            "--user",
            credential.username,
            "--connect-timeout=15",
            "--default-character-set=utf8mb4",
            "-N",
            "-B",
        ]
        if database:
            argv.append(f"--database={database}")
        argv.extend(["-e", sql])
        result = self._runner.run(
            argv,
            timeout_seconds=timeout_seconds,
            env={"MYSQL_PWD": credential.password},
        )
        if result.exit_code != 0:
            detail = _redact(
                (result.stderr or result.stdout or "").strip(), credential.password
            )
            raise MysqlFailed(result.exit_code, " ".join(detail.split())[:500])
        return result

    def _query(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        sql: str,
        *,
        database: str | None = None,
        timeout_seconds: int = 180,
    ) -> list[list[str]]:
        result = self._mysql_run(
            server, credential, sql, database=database, timeout_seconds=timeout_seconds
        )
        return parse_rows(_redact(result.stdout, credential.password))

    def _learn(self, banner: str, version: str = "") -> MysqlFamily:
        self._detected = version or self._detected
        family = family_for_banner(self.engine, banner or version)
        self._family = family
        return family

    def connect_test(self, server: DatabaseServer, credential: DatabaseCredential) -> str:
        rows = self._query(server, credential, "SELECT VERSION(), @@version_comment;")
        version = rows[0][0] if rows and rows[0] else ""
        comment = rows[0][1] if rows and len(rows[0]) > 1 else ""
        banner = " ".join(part for part in (comment, version) if part)
        family = self._learn(banner, version)
        detail = version or "unknown version"
        return f"{banner} ({detail}) · family {family.family} · {family.support}"

    # -- backup location ---------------------------------------------------

    def check_location(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        directory: str = "",
    ) -> LocationReport:
        """Check the local dump folder: exists, is a folder, writable, free space."""
        folder, problem = normalize_folder(directory or self.default_folder)
        if problem:
            return LocationReport(ok=False, message=problem)
        return folder_report(folder, min_free_bytes=self._min_free_bytes)

    def _folder_or_raise(self, options: BackupOptions) -> str:
        folder, problem = normalize_folder(options.target_directory or self.default_folder)
        if problem:
            raise DbmonError(problem)
        return folder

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
        if kind == "differential":
            raise DbmonError(DIFFERENTIAL_REFUSAL)
        if kind not in ("full", "transaction_log"):
            raise DbmonError(f"{family.label} does not support the backup kind {kind}.")
        folder = self._folder_or_raise(options)
        workdir.mkdir(parents=True, exist_ok=True)
        started = datetime.now(UTC)
        stamp = started.strftime("%Y%m%dT%H%M%S")
        base = _safe_name(options.target_prefix or "full", 32)
        if kind == "full":
            return self._full_dump(
                server, credential, workdir, folder, base, stamp, started, progress
            )
        return self._binlog_copy(
            server, credential, workdir, folder, base, stamp, started, progress
        )

    def _full_dump(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        folder: str,
        base: str,
        stamp: str,
        started: datetime,
        progress: ProgressCallback | None,
    ) -> BackupArtifact:
        dump = self._require(self._dump, DUMP_SETTING, "mysqldump")
        name = f"dbmon_{base}_{stamp}.sql"
        target = Path(folder) / name
        argv = [
            dump,
            "--single-transaction",
            "--routines",
            "--triggers",
            "--events",
            "--quick",
            "--default-character-set=utf8mb4",
            "--host",
            server.host,
            "--port",
            str(server.port),
            "--user",
            credential.username,
            f"--result-file={target}",
        ]
        if self.engine == Engine.MYSQL.value:
            argv.append("--set-gtid-purged=OFF")
        argv.extend(["--databases", server.database])
        result = self._runner.run(
            argv,
            timeout_seconds=self._timeout,
            env={"MYSQL_PWD": credential.password},
        )
        if result.exit_code != 0:
            target.unlink(missing_ok=True)
            detail = _redact(
                (result.stderr or result.stdout or "").strip(), credential.password
            )
            raise MysqlFailed(result.exit_code, " ".join(detail.split())[:500])
        if not target.is_file():
            raise DbmonError(
                f"mysqldump finished, but {target} is not there, so check the dump "
                "folder and the free space."
            )
        artifact_path = workdir / name
        shutil.copyfile(target, artifact_path)
        size_bytes = artifact_path.stat().st_size
        if size_bytes < self._min_artifact_bytes:
            artifact_path.unlink(missing_ok=True)
            raise DbmonError(
                f"The dump {name} has {size_bytes} bytes, which is too small for a "
                "real dump, so check the mysqldump error output."
            )
        if progress:
            progress(size_bytes)
        duration = (datetime.now(UTC) - started).total_seconds()
        details: dict[str, object] = {
            "client": Path(dump).name,
            "family": self.family.family,
            "kind": "full",
            "folder": folder,
            "file": str(target),
            "exit_code": result.exit_code,
            "duration_seconds": round(duration, 3),
        }
        return BackupArtifact(
            path=artifact_path,
            size_bytes=size_bytes,
            sha256=sha256_file(artifact_path),
            engine=Engine(self.engine),
            database=server.database,
            created_at=datetime.now(UTC),
            duration_seconds=duration,
            details=details,
        )

    def _binlog_copy(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        folder: str,
        base: str,
        stamp: str,
        started: datetime,
        progress: ProgressCallback | None,
    ) -> BackupArtifact:
        binlog = self._require(self._binlog, BINLOG_SETTING, "mysqlbinlog")
        variables = self._query(server, credential, "SHOW VARIABLES LIKE 'log_bin';")
        value = variables[0][1].strip().upper() if variables and len(variables[0]) > 1 else ""
        if value != "ON":
            raise DbmonError(BINLOG_OFF)
        status = self._master_status(server, credential)
        if not status:
            raise DbmonError(
                "The server reports no binary log position, so check that the account "
                "has REPLICATION CLIENT and that log_bin is on."
            )
        position_file = status[0]
        position = status[1] if len(status) > 1 else ""
        gtid = status[3] if len(status) > 3 else ""
        self._mysql_run(server, credential, "FLUSH BINARY LOGS;")
        logs = [row[0] for row in self._query(server, credential, "SHOW BINARY LOGS;") if row]
        if not logs:
            raise DbmonError(
                "The server reports no binary log files after the flush, so check the "
                "log_bin_basename setting."
            )
        copied: list[str] = []
        for log_name in logs[-2:]:
            local = Path(folder) / log_name
            argv = [
                binlog,
                "--read-from-remote-server",
                "--raw",
                "--host",
                server.host,
                "--port",
                str(server.port),
                "--user",
                credential.username,
                f"--result-file={local}",
                log_name,
            ]
            result = self._runner.run(
                argv,
                timeout_seconds=self._timeout,
                env={"MYSQL_PWD": credential.password},
            )
            if result.exit_code != 0:
                detail = _redact(
                    (result.stderr or result.stdout or "").strip(), credential.password
                )
                raise MysqlFailed(result.exit_code, " ".join(detail.split())[:500])
            if not local.is_file():
                raise DbmonError(
                    f"mysqlbinlog finished, but {local} is not there, so check the "
                    "dump folder and the free space."
                )
            copied.append(log_name)
        verify = self._verify_binlogs(binlog, folder, copied)
        archive = workdir / f"dbmon_{base}_{stamp}_binlog.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            for log_name in copied:
                bundle.add(Path(folder) / log_name, arcname=log_name)
        size_bytes = archive.stat().st_size
        if progress:
            progress(size_bytes)
        duration = (datetime.now(UTC) - started).total_seconds()
        details: dict[str, object] = {
            "client": Path(binlog).name,
            "family": self.family.family,
            "kind": "transaction_log",
            "folder": folder,
            "files": copied,
            "position_file": position_file,
            "position": position,
            "gtid": gtid,
            "verify": verify,
            "duration_seconds": round(duration, 3),
        }
        return BackupArtifact(
            path=archive,
            size_bytes=size_bytes,
            sha256=sha256_file(archive),
            engine=Engine(self.engine),
            database=server.database,
            created_at=datetime.now(UTC),
            duration_seconds=duration,
            details=details,
        )

    def _master_status(
        self, server: DatabaseServer, credential: DatabaseCredential
    ) -> list[str]:
        """Return the binary log position. MySQL 8.4 renamed the statement."""
        for statement in ("SHOW MASTER STATUS;", "SHOW BINARY LOG STATUS;"):
            try:
                rows = self._query(server, credential, statement)
            except MysqlFailed:
                continue
            if rows and rows[0]:
                return rows[0]
        return []

    def _verify_binlogs(self, binlog: str, folder: str, names: list[str]) -> str:
        """Check the checksum of every copied file. Return ok, skipped or failed."""
        for name in names:
            result = self._runner.run(
                [binlog, "--verify-binlog-checksum", str(Path(folder) / name)],
                timeout_seconds=300,
            )
            if result.exit_code == 0:
                continue
            detail = (result.stderr or result.stdout or "").lower()
            if "unknown option" in detail or "unknown variable" in detail:
                return "skipped"
            raise DbmonError(
                f"The binary log file {name} failed its checksum check, so copy it "
                "again and check the server disk."
            )
        return "ok"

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
        """Read table counts and a table checksum. Read-only."""
        target = database or server.database
        literal = _quote_literal(target)
        objects = [
            ObjectFingerprint(target, row[0], int(row[1]))
            for row in self._query(
                server,
                credential,
                "SELECT TABLE_TYPE, COUNT(*) FROM information_schema.TABLES "
                f"WHERE TABLE_SCHEMA = {literal} GROUP BY TABLE_TYPE ORDER BY 1;",
            )
            if len(row) >= 2 and row[1].isdigit()
        ]
        tables = [
            row[0]
            for row in self._query(
                server,
                credential,
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                f"WHERE TABLE_SCHEMA = {literal} AND TABLE_TYPE = 'BASE TABLE' "
                "ORDER BY TABLE_NAME;",
            )
            if row and row[0]
        ]
        samples: list[TableFingerprint] = []
        for table in tables:
            qualified = f"{_quote_ident(target)}.{_quote_ident(table)}"
            try:
                rows = self._query(
                    server,
                    credential,
                    f"SELECT COUNT(*) FROM {qualified}; CHECKSUM TABLE {qualified};",
                )
            except (MysqlFailed, OSError):
                continue
            if not rows or not rows[0] or not rows[0][0].isdigit():
                continue
            checksum = ""
            if len(rows) > 1 and len(rows[1]) > 1:
                checksum = rows[1][-1]
            samples.append(TableFingerprint(f"{target}.{table}", int(rows[0][0]), checksum))
        return SourceFingerprint(tables=tuple(samples), objects=tuple(objects))

    # -- restore -----------------------------------------------------------

    def restore(
        self,
        artifact: Path,
        target: DatabaseServer,
        credential: DatabaseCredential,
    ) -> RestoreOutcome:
        """Load one dump into a scratch database on the same server."""
        if not target.is_scratch:
            raise RestoreError("A restore is allowed only onto a registered scratch server.")
        if not target.database.lower().startswith(SCRATCH_PREFIX):
            raise RestoreError(
                "A MySQL restore test needs a scratch database name that starts with "
                f"{SCRATCH_PREFIX}."
            )
        started = datetime.now(UTC)
        self._mysql_run(
            target,
            credential,
            f"CREATE DATABASE IF NOT EXISTS {_quote_ident(target.database)};",
        )
        self._mysql_run(
            target,
            credential,
            f"source {artifact}",
            database=target.database,
            timeout_seconds=self._timeout,
        )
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
        try:
            self._mysql_run(
                server,
                credential,
                f"DROP DATABASE IF EXISTS {_quote_ident(name)};",
                timeout_seconds=600,
            )
        except (DbmonError, OSError) as exc:
            return False, " ".join(str(exc).split())[:300]
        return True, ""


def create_temp_workdir(prefix: str = "dbmon-mysql-") -> Path:
    """Create a private temporary directory for one dump."""
    import tempfile

    return Path(tempfile.mkdtemp(prefix=prefix))


__all__ = [
    "BINLOG_OFF",
    "BINLOG_SETTING",
    "CLIENT_SETTING",
    "DIFFERENTIAL_REFUSAL",
    "DUMP_SETTING",
    "MysqlAdapter",
    "create_temp_workdir",
    "parse_rows",
]
