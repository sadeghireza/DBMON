"""Oracle engine adapter: Data Pump backups, restore tests and fingerprints.

The adapter copies the PostgreSQL one:

- the thin driver (``oracledb``) runs the connect test, version detection and
  the fingerprint, so the host needs no Instant Client;
- ``expdp`` runs the backup. If the binary is missing the job fails with a
  plain English message that names the binary and the setting;
- the dump files and the expdp log are packed into one ``.tar.gz``, so the
  existing storage, manifest and remote-copy code works unchanged.

A password never enters ``argv``, a log line, an error message or an archive.
It goes into a 0600 parameter file that is deleted after the run.
"""

from __future__ import annotations

import os
import re
import shutil
import tarfile
import tempfile
from collections.abc import Mapping
from contextlib import contextmanager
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
from app.adapters.oracle_client import (
    OracleDriverMissing,
    OracleSession,
    SessionFactory,
    open_session,
)
from app.adapters.oracle_compat import OracleFamily, family_for_banner, family_for_version
from app.adapters.oracle_config import OracleConfig, oracle_config
from app.adapters.oracle_dump import (
    DumpPlan,
    archive_summary,
    build_parfile,
    dump_names,
    file_bytes,
    find_dump_files,
    find_log_file,
    log_failed,
    master_table,
    ora_errors,
    pack_archive,
    redact,
    write_parfile,
)
from app.adapters.oracle_fingerprint import (
    SESSION_SETUP,
    build_fingerprint,
    check_owner,
    columns_sql,
    group_columns,
    objects_sql,
    parse_objects,
    parse_table_result,
    parse_tables,
    table_sql,
    tables_sql,
)
from app.adapters.oracle_location import (
    directory_sql,
    filesystem_report,
    granted_privileges,
    missing_privileges,
    normalize_name,
    privilege_sql,
)
from app.adapters.process import CommandRunner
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
    ArtifactTooSmall,
    BackupTimeout,
    DbmonError,
    OracleClientMissing,
    OracleDumpFailed,
    OracleNotSupported,
    OracleSysdbaRefused,
    RestoreError,
)
from app.core.fingerprint import SourceFingerprint
from app.core.health import HealthReport, check_size, evaluate_artifact

DEFAULT_COMMAND_TIMEOUT_SECONDS = 3600
DEFAULT_MIN_ARTIFACT_BYTES = 1024
IMPDP_SETTING = "DBMON_ORACLE_IMPDP_PATH_{suffix}"
SYSDBA_SQL = "SELECT SYS_CONTEXT('USERENV','ISDBA') FROM dual"
SAFE_NAME = re.compile(r"[^A-Za-z0-9_]+")


def _safe_name(value: str, limit: int = 24) -> str:
    """Return a short identifier that is safe in a dump file name."""
    cleaned = SAFE_NAME.sub("_", value).strip("_") or "dbmon"
    return cleaned[:limit]


def family_for(version: str) -> OracleFamily:
    """Return the compatibility row for a configured version."""
    return family_for_version(version)


class OracleAdapter(EngineAdapter):
    """Oracle adapter bound to one Data Pump client version."""

    engine = Engine.ORACLE.value

    def __init__(
        self,
        runner: CommandRunner,
        version: str,
        tools: Mapping[str, str] | None = None,
        *,
        config: OracleConfig | None = None,
        session_factory: SessionFactory | None = None,
        impdp_path: str = "",
        command_timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
        min_artifact_bytes: int = DEFAULT_MIN_ARTIFACT_BYTES,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._runner = runner
        self._version = version
        self._config = config or oracle_config(version, environ)
        self._tools = dict(tools if tools is not None else self._config.tools)
        self._session_factory = session_factory or self._thin_session
        self._impdp = impdp_path or self._config.impdp
        self._timeout = command_timeout_seconds
        self._min_artifact_bytes = min_artifact_bytes
        self._detected = ""
        self._family: OracleFamily | None = None
        self.remap_source = ""
        self.remap_schema = ""
        self.remap_tablespace = ""

    @classmethod
    def for_version(
        cls,
        runner: CommandRunner,
        version: str,
        environ: Mapping[str, str] | None = None,
        **kwargs: object,
    ) -> OracleAdapter:
        env = os.environ if environ is None else environ
        return cls(
            runner,
            version,
            config=oracle_config(version, env),
            environ=env,
            **kwargs,  # type: ignore[arg-type]
        )

    # -- discovery ---------------------------------------------------------

    def discover_tools(self) -> Toolchain:
        """Return the Oracle tools that exist on this host."""
        return Toolchain(engine=Engine.ORACLE, version=self._version, tools=dict(self._tools))

    @property
    def config(self) -> OracleConfig:
        return self._config

    @property
    def family(self) -> OracleFamily:
        return self._family or family_for_version(self._version)

    @property
    def detected_version(self) -> str:
        return self._detected

    def detect_version(self) -> str:
        """Return the detected server version, or the configured one."""
        return self._detected or self._version

    def capabilities(self) -> Capabilities:
        family = self.family
        return Capabilities(
            engine=self.engine,
            output_format="datapump",
            supports_streaming=False,
            supports_parallel_restore=True,
            supports_point_in_time=False,
            notes=(
                f"{family.label}: expdp dump packed with its log. "
                f"Backup support: {family.support}. RMAN is not available."
            ),
        )

    # -- connection --------------------------------------------------------

    def _thin_session(self, server: DatabaseServer, credential: DatabaseCredential):
        return open_session(server, credential, self._config)

    @contextmanager
    def _session(self, server: DatabaseServer, credential: DatabaseCredential):
        session: OracleSession = self._session_factory(server, credential)
        try:
            yield session
        finally:
            session.close()

    def _learn(self, banner: str, version: str) -> OracleFamily:
        self._detected = version or self._detected
        family = family_for_banner(banner) if banner else family_for_version(version)
        self._family = family
        return family

    def connect_test(self, server: DatabaseServer, credential: DatabaseCredential) -> str:
        """Open one thin connection and return the server banner."""
        with self._session(server, credential) as session:
            family = self._learn(session.banner, session.version)
        detail = session.version or "unknown version"
        return f"{session.banner} ({detail}) · family {family.family} · {family.support}"

    def sysdba(self, server: DatabaseServer, credential: DatabaseCredential) -> bool:
        """Return true when the account is connected as SYSDBA."""
        with self._session(server, credential) as session:
            rows = session.query(SYSDBA_SQL)
        value = str(rows[0][0]).strip().upper() if rows and rows[0] else "FALSE"
        return value == "TRUE"

    def _guard_account(
        self, server: DatabaseServer, credential: DatabaseCredential
    ) -> None:
        """Refuse a SYSDBA account unless the setting asks for it."""
        try:
            is_sysdba = self.sysdba(server, credential)
        except OracleDriverMissing:
            raise
        if is_sysdba and not self._config.allow_sysdba:
            raise OracleSysdbaRefused()

    def _require_write(self) -> OracleFamily:
        family = self.family
        if not family.write_support:
            raise OracleNotSupported(
                f"{family.label} is read-only in DBMON. The compatibility table "
                f"lists what is not supported: {'; '.join(family.not_supported)}."
            )
        return family

    def _client(self, name: str, setting: str) -> str:
        path = getattr(self._config, name, "") or self._tools.get(name, "")
        if not path:
            variable = setting.format(suffix=_suffix(self._version))
            raise OracleClientMissing(name, variable, self._version)
        return path

    # -- backup location ---------------------------------------------------

    def check_location(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        directory: str = "",
    ) -> LocationReport:
        """Check the DIRECTORY object, its privileges and its OS path."""
        name, problem = normalize_name(directory or self._config.directory_object)
        if problem:
            return LocationReport(ok=False, message=problem)
        try:
            with self._session(server, credential) as session:
                rows = session.query(directory_sql(name))
                if not rows:
                    return LocationReport(
                        ok=False,
                        message=(
                            f"The directory {name} does not exist for this account, so "
                            "create it with CREATE DIRECTORY or pick another one."
                        ),
                    )
                path = str(rows[0][0] or "").strip()
                granted = granted_privileges(
                    session.query(privilege_sql("user_tab_privs", name))
                )
                granted |= granted_privileges(
                    session.query(privilege_sql("role_tab_privs", name))
                )
        except OracleDriverMissing as exc:
            return LocationReport(ok=False, message=str(exc))
        except (DbmonError, OSError) as exc:
            detail = " ".join(str(exc).split())[:200]
            return LocationReport(
                ok=False,
                message=(
                    "DBMON cannot read the Oracle directory list, so check the "
                    f"account and its SELECT_CATALOG_ROLE: {detail}"
                ),
            )
        missing = missing_privileges(granted)
        if missing:
            grants = ", ".join(
                f"GRANT {item} ON DIRECTORY {name} TO {credential.username.upper()}"
                for item in missing
            )
            return LocationReport(
                ok=False,
                path=path,
                message=(
                    f"The account has no {' and no '.join(missing)} on directory "
                    f"{name}, so run {grants}."
                ),
            )
        return filesystem_report(name, path)

    def _resolve_directory(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        directory: str,
    ) -> tuple[str, Path]:
        """Return the DIRECTORY name and its local path for one dump."""
        name, problem = normalize_name(directory or self._config.directory_object)
        if problem:
            raise DbmonError(problem)
        path = ""
        try:
            with self._session(server, credential) as session:
                rows = session.query(directory_sql(name))
            if rows:
                path = str(rows[0][0] or "").strip()
        except (DbmonError, OSError):
            path = ""
        raw = path or self._config.dump_path
        if not raw:
            raise DbmonError(
                f"The directory {name} has no OS path that DBMON can read and "
                "DBMON_ORACLE_DUMP_PATH is not set, so set the directory path in "
                "Oracle or set DBMON_ORACLE_DUMP_PATH as a default."
            )
        folder = Path(raw)
        if not folder.is_dir():
            raise DbmonError(
                f"The directory {name} points to {raw}, but this path is not a "
                "directory on the DBMON host, so mount it here or point the "
                "directory at a shared path."
            )
        return name, folder

    def _dump_path(self) -> Path:
        raw = self._config.dump_path
        if not raw:
            raise DbmonError(
                "DBMON_ORACLE_DUMP_PATH is not set. DBMON needs the local path of the "
                f"Oracle DIRECTORY object '{self._config.directory_object}' to read the "
                "expdp log and to pack the dump files."
            )
        folder = Path(raw)
        if not folder.is_dir():
            raise DbmonError(
                f"DBMON_ORACLE_DUMP_PATH={raw} is not a directory on the DBMON host. "
                "It must be the local path of the Oracle DIRECTORY object "
                f"'{self._config.directory_object}'."
            )
        return folder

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
        family = self._require_write()
        client = self._client("expdp", "DBMON_ORACLE_EXPDP_PATH_{suffix}")
        self._guard_account(server, credential)
        directory_object, dump_path = self._resolve_directory(
            server, credential, options.target_directory
        )
        workdir.mkdir(parents=True, exist_ok=True)
        started = datetime.now(UTC)
        stamp = started.strftime("%Y%m%dT%H%M%S")
        base = _safe_name(options.target_prefix or server.database, 32)
        prefix = f"dbmon_{base}_{stamp}"
        parallel = max(1, options.parallel_jobs)
        dump_files, log_name = dump_names(prefix, parallel=parallel, data_pump=True)
        plan = DumpPlan(
            client=client,
            data_pump=True,
            prefix=prefix,
            dump_files=dump_files,
            log_file=log_name,
            directory_object=directory_object,
            dump_path=dump_path,
            content="METADATA_ONLY" if options.schema_only else "ALL",
            parallel=parallel,
            compression=self._config.compression,
        )
        body = build_parfile(
            plan,
            server,
            credential,
            connect=self._config.connect_string(server.host, server.port, server.database),
            export_mode="schemas" if self._config.owners else "full",
            owners=self._config.owners,
            logtime="LOGTIME=ALL" in family.dump_parameters,
            reuse_dumpfiles=False,
        )
        parfile = write_parfile(workdir / f"{prefix}.par", body)
        output = ""
        try:
            result = self._runner.run(
                [client, f"parfile={parfile}"],
                timeout_seconds=self._timeout,
                env=self._config.child_env(),
            )
            output = redact((result.stdout or "") + (result.stderr or ""), credential.password)
        except BackupTimeout:
            raise
        finally:
            parfile.unlink(missing_ok=True)
        log_file = find_log_file(dump_path, log_name)
        log_text = ""
        if log_file is not None:
            log_text = redact(
                log_file.read_text(encoding="utf-8", errors="replace"), credential.password
            )
        combined = log_text + "\n" + output
        if result.exit_code != 0 or log_failed(combined):
            detail = "; ".join(ora_errors(combined)) or " ".join(combined.split())[:500]
            raise OracleDumpFailed(Path(client).name, result.exit_code, detail)
        files = find_dump_files(dump_path, prefix)
        if not files:
            raise OracleDumpFailed(
                Path(client).name,
                result.exit_code,
                f"no dump file was written to {dump_path}",
            )
        total = file_bytes(files)
        if total < self._min_artifact_bytes:
            raise ArtifactTooSmall(total, self._min_artifact_bytes)
        if progress:
            progress(total)
        archive_path = pack_archive(workdir / f"{prefix}.tar.gz", files, log_file)
        finished = datetime.now(UTC)
        details: dict[str, object] = {
            "client": Path(client).name,
            "family": family.family,
            "directory": directory_object,
            "exit_code": result.exit_code,
            "master_table": master_table(combined),
            "parallel": parallel,
            "content": plan.content,
            **archive_summary(files, log_file),
            "dump_bytes": total,
            "duration_seconds": round(result.duration_seconds, 3),
        }
        return BackupArtifact(
            path=archive_path,
            size_bytes=archive_path.stat().st_size,
            sha256=sha256_file(archive_path),
            engine=Engine.ORACLE,
            database=server.database,
            created_at=finished,
            duration_seconds=result.duration_seconds,
            details=details,
        )

    # -- fingerprint -------------------------------------------------------

    def fingerprint(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        *,
        database: str | None = None,
        owners: tuple[str, ...] | None = None,
    ) -> SourceFingerprint:
        """Return object counts and an ordered content sample. Read-only."""
        selected = owners or self._config.owners or (credential.username.upper(),)
        checked = tuple(check_owner(owner) for owner in selected)
        family = self.family
        with self._session(server, credential) as session:
            for statement in SESSION_SETUP:
                session.execute(statement)
            objects = parse_objects(session.query(objects_sql(checked)))
            columns = group_columns(session.query(columns_sql(checked)))
            tables = parse_tables(session.query(tables_sql(checked)))
            rows = []
            for owner, table in tables:
                result = session.query(
                    table_sql(owner, table, columns.get((owner, table), []), family=family.family)
                )
                rows.append(
                    parse_table_result(f"{owner}.{table}", result[0] if result else ())
                )
        return build_fingerprint(objects, rows)

    # -- verify and restore ------------------------------------------------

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

    def _extract(self, artifact: Path, dump_path: Path) -> list[str]:
        """Extract the dump files into the DIRECTORY path. Return their names."""
        names: list[str] = []
        with tarfile.open(artifact, "r:gz") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                name = Path(member.name).name
                if not name.lower().endswith((".dmp", ".log")):
                    continue
                source = archive.extractfile(member)
                if source is None:
                    continue
                target = dump_path / name
                with target.open("wb") as handle:
                    shutil.copyfileobj(source, handle)
                if name.lower().endswith(".dmp"):
                    names.append(name)
        if not names:
            raise RestoreError("The archive has no .dmp file for impdp.")
        return names

    def restore(
        self,
        artifact: Path,
        target: DatabaseServer,
        credential: DatabaseCredential,
    ) -> RestoreOutcome:
        """Import one archive into the target schema. Never onto the source."""
        if not target.is_scratch:
            raise RestoreError("A restore is allowed only onto a registered scratch server.")
        family = self._require_write()
        impdp = self._client("impdp", IMPDP_SETTING)
        dump_path = self._dump_path()
        schema = self.remap_schema or target.database.upper()
        source = self.remap_source
        names = self._extract(artifact, dump_path)
        started = datetime.now(UTC)
        plan = DumpPlan(
            client=impdp,
            data_pump=True,
            prefix=Path(artifact).stem,
            dump_files=tuple(names),
            log_file=f"{Path(artifact).stem}.impdp.log",
            directory_object=self._config.directory_object,
            dump_path=dump_path,
        )
        body = build_parfile(
            plan,
            target,
            credential,
            connect=self._config.connect_string(target.host, target.port, target.database),
            export_mode="schemas",
            owners=(),
            logtime="LOGTIME=ALL" in family.dump_parameters,
            reuse_dumpfiles=True,
            remap_schema=f"{source}:{schema}" if source else "",
            remap_tablespace=self.remap_tablespace,
        )
        parfile = write_parfile(dump_path / f"{plan.prefix}.imp.par", body)
        try:
            result = self._runner.run(
                [impdp, f"parfile={parfile}"],
                timeout_seconds=self._timeout,
                env=self._config.child_env(),
            )
        finally:
            parfile.unlink(missing_ok=True)
            for name in names:
                (dump_path / name).unlink(missing_ok=True)
        output = redact((result.stdout or "") + (result.stderr or ""), credential.password)
        if result.exit_code != 0 or log_failed(output):
            detail = "; ".join(ora_errors(output)) or " ".join(output.split())[:500]
            raise OracleDumpFailed(Path(impdp).name, result.exit_code, detail)
        return RestoreOutcome(
            target_server_id=-1,
            database=target.database,
            duration_seconds=(datetime.now(UTC) - started).total_seconds(),
        )

    # -- scratch schema helpers for the restore test -----------------------

    def create_scratch_schema(self, server, credential, schema: str, password: str) -> None:
        """Create one throwaway schema on the test server."""
        name = check_owner(schema)
        with self._session(server, credential) as session:
            session.execute(
                f"CREATE USER {name} IDENTIFIED BY \"{password}\" "
                "QUOTA UNLIMITED ON USERS ACCOUNT UNLOCK"
            )

    def drop_scratch_schema(self, server, credential, schema: str) -> tuple[bool, str]:
        """Drop one throwaway schema. Return ``(ok, message)`` and never raise."""
        name = check_owner(schema)
        try:
            with self._session(server, credential) as session:
                session.execute(f"DROP USER {name} CASCADE")
        except (DbmonError, OSError, ValueError) as exc:
            return False, f"{type(exc).__name__}: {exc}"
        return True, ""

    def import_into_schema(
        self,
        artifact: Path,
        server: DatabaseServer,
        credential: DatabaseCredential,
        *,
        source_owner: str,
        schema: str,
        remap_tablespace: str = "",
    ) -> None:
        """Run impdp with REMAP_SCHEMA into a scratch schema on the test server."""
        family = self._require_write()
        impdp = self._client("impdp", IMPDP_SETTING)
        dump_path = self._dump_path()
        names = self._extract(artifact, dump_path)
        prefix = Path(artifact).name.replace(".tar.gz", "")
        plan = DumpPlan(
            client=impdp,
            data_pump=True,
            prefix=prefix,
            dump_files=tuple(names),
            log_file=f"{prefix}.impdp.log",
            directory_object=self._config.directory_object,
            dump_path=dump_path,
        )
        remap = f"{check_owner(source_owner)}:{check_owner(schema)}"
        body = build_parfile(
            plan,
            server,
            credential,
            connect=self._config.connect_string(server.host, server.port, server.database),
            export_mode="schemas",
            owners=(),
            logtime="LOGTIME=ALL" in family.dump_parameters,
            reuse_dumpfiles=True,
            remap_schema=remap,
            remap_tablespace=remap_tablespace,
        )
        parfile = write_parfile(dump_path / f"{prefix}.imp.par", body)
        try:
            result = self._runner.run(
                [impdp, f"parfile={parfile}"],
                timeout_seconds=self._timeout,
                env=self._config.child_env(),
            )
        finally:
            parfile.unlink(missing_ok=True)
            for name in names:
                (dump_path / name).unlink(missing_ok=True)
        output = redact((result.stdout or "") + (result.stderr or ""), credential.password)
        log_file = find_log_file(dump_path, plan.log_file)
        if log_file is not None:
            output += "\n" + redact(
                log_file.read_text(encoding="utf-8", errors="replace"), credential.password
            )
        if result.exit_code != 0 or log_failed(output):
            detail = "; ".join(ora_errors(output)) or " ".join(output.split())[:500]
            raise OracleDumpFailed(Path(impdp).name, result.exit_code, detail)


def _suffix(version: str) -> str:
    from app.adapters.tools import version_key

    return version_key(version)


def create_temp_workdir(prefix: str = "dbmon-oracle-") -> Path:
    """Create a private temporary directory for one dump."""
    return Path(tempfile.mkdtemp(prefix=prefix))


__all__ = [
    "IMPDP_SETTING",
    "OracleAdapter",
    "create_temp_workdir",
    "family_for",
]
