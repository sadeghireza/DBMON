"""PostgreSQL engine adapter.

Backups use ``pg_dump`` in custom format. The dump is streamed to a file as
it is produced, so the progress callback reports real bytes written. The
password is passed through ``PGPASSWORD`` and never appears in ``argv``.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.base import (
    Capabilities,
    EngineAdapter,
    ProgressCallback,
    RestoreOutcome,
)
from app.adapters.hashing import sha256_file
from app.adapters.postgres_fingerprint import (
    STATEMENT_TIMEOUT_MS,
    TABLE_LIST_SQL,
    build_fingerprint_sql,
    parse_fingerprint,
    parse_tables,
)
from app.adapters.process import CommandRunner
from app.adapters.tools import pg_dump_path, pg_restore_path, psql_path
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
    BackupFailed,
    BackupTimeout,
    RestoreError,
    ToolNotFoundError,
)
from app.core.fingerprint import SourceFingerprint
from app.core.health import HealthReport, check_size, evaluate_artifact

VERSION_PATTERN = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?")
DEFAULT_COMMAND_TIMEOUT_SECONDS = 3600
DEFAULT_MIN_ARTIFACT_BYTES = 1024


def build_dump_argv(
    pg_dump: str,
    server: DatabaseServer,
    credential: DatabaseCredential,
    *,
    schema_only: bool = False,
    directory: str | None = None,
    parallel_jobs: int = 1,
) -> list[str]:
    """Build the pg_dump command. The default writes custom format to stdout."""
    argv = [
        pg_dump,
        "--format=directory" if directory else "--format=custom",
        "--no-password",
        "--host",
        server.host,
        "--port",
        str(server.port),
        "--username",
        credential.username,
        "--dbname",
        server.database,
    ]
    if schema_only:
        argv.append("--schema-only")
    if directory:
        argv.extend(["--file", directory, "--jobs", str(max(1, parallel_jobs))])
    return argv


def build_restore_argv(
    pg_restore: str,
    server: DatabaseServer,
    credential: DatabaseCredential,
    artifact: Path,
) -> list[str]:
    """Build the pg_restore command for a scratch target."""
    return [
        pg_restore,
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-password",
        "--host",
        server.host,
        "--port",
        str(server.port),
        "--username",
        credential.username,
        "--dbname",
        server.database,
        str(artifact),
    ]


def parse_version(output: str) -> str:
    """Extract the version from ``pg_dump --version`` output."""
    match = VERSION_PATTERN.search(output)
    if not match:
        raise ValueError(f"Cannot read a version from {output!r}")
    parts = [part for part in match.groups() if part is not None]
    return ".".join(parts)


class PostgresAdapter(EngineAdapter):
    """PostgreSQL adapter bound to one pg_dump version."""

    engine = Engine.POSTGRESQL.value

    def __init__(
        self,
        runner: CommandRunner,
        dump_path: str,
        restore_path: str | None = None,
        *,
        version: str = "",
        command_timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
        min_artifact_bytes: int = DEFAULT_MIN_ARTIFACT_BYTES,
        sslmode: str | None = None,
        psql_path: str | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._runner = runner
        self._dump_path = dump_path
        self._restore_path = restore_path
        self._psql_path = psql_path
        self._version = version
        self._timeout = command_timeout_seconds
        self._min_artifact_bytes = min_artifact_bytes
        self._sslmode = sslmode
        self._environ = dict(os.environ if environ is None else environ)

    @classmethod
    def for_version(
        cls,
        runner: CommandRunner,
        version: str,
        *,
        environ: Mapping[str, str] | None = None,
        **kwargs: object,
    ) -> PostgresAdapter:
        env = os.environ if environ is None else environ
        return cls(
            runner,
            dump_path=pg_dump_path(version, env),
            restore_path=pg_restore_path(version, env),
            psql_path=psql_path(version, env),
            version=version,
            environ=env,
            **kwargs,  # type: ignore[arg-type]
        )

    def discover_tools(self) -> Toolchain:
        tools = {"pg_dump": self._dump_path}
        if self._restore_path:
            tools["pg_restore"] = self._restore_path
        return Toolchain(engine=Engine.POSTGRESQL, version=self._version, tools=tools)

    def detect_version(self) -> str:
        result = self._runner.run([self._dump_path, "--version"], timeout_seconds=30)
        if result.exit_code != 0:
            raise BackupFailed(result.exit_code, result.stderr)
        return parse_version(result.stdout or result.stderr)

    def capabilities(self) -> Capabilities:
        return Capabilities(
            engine=self.engine,
            output_format="custom",
            supports_streaming=True,
            supports_parallel_restore=True,
            supports_point_in_time=False,
            notes="pg_dump custom format; verified by SHA-256 manifest.",
        )

    def _backup_env(self, credential: DatabaseCredential) -> dict[str, str]:
        env = {
            "PGPASSWORD": credential.password,
            "PGCONNECT_TIMEOUT": "15",
        }
        if self._sslmode:
            env["PGSSLMODE"] = self._sslmode
        return env

    def backup(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        progress: ProgressCallback | None = None,
    ) -> BackupArtifact:
        return self.backup_with_options(
            server, credential, workdir, progress=progress, options=BackupOptions()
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
        workdir.mkdir(parents=True, exist_ok=True)
        started = datetime.now(UTC)
        stamp = started.strftime("%Y%m%dT%H%M%SZ")
        directory_mode = options.dump_format == "directory"
        suffix = ".tar.gz" if directory_mode else ".dump"
        artifact_path = workdir / f"{server.database}_{stamp}{suffix}"
        dump_dir = workdir / f"{server.database}_{stamp}.dir"
        argv = build_dump_argv(
            self._dump_path,
            server,
            credential,
            schema_only=options.schema_only or options.backup_kind == "schema",
            directory=str(dump_dir) if directory_mode else None,
            parallel_jobs=options.parallel_jobs,
        )
        try:
            if directory_mode:
                result = self._runner.run(
                    argv, timeout_seconds=self._timeout, env=self._backup_env(credential)
                )
                if result.exit_code == 0 and dump_dir.is_dir():
                    archive = shutil.make_archive(
                        str(artifact_path)[: -len(".tar.gz")], "gzip", dump_dir
                    )
                    artifact_path = Path(archive)
            else:
                result = self._runner.run_streaming(
                    argv,
                    stdout_path=artifact_path,
                    timeout_seconds=self._timeout,
                    env=self._backup_env(credential),
                    on_progress=progress,
                )
        except BackupTimeout:
            artifact_path.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(dump_dir, ignore_errors=True)
        finished = datetime.now(UTC)
        if result.exit_code != 0:
            artifact_path.unlink(missing_ok=True)
            raise BackupFailed(result.exit_code, result.stderr)
        if not artifact_path.exists():
            raise BackupFailed(result.exit_code, "The dump command produced no file.")
        size_bytes = artifact_path.stat().st_size
        if size_bytes < self._min_artifact_bytes:
            artifact_path.unlink(missing_ok=True)
            raise ArtifactTooSmall(size_bytes, self._min_artifact_bytes)
        if progress:
            progress(size_bytes)
        return BackupArtifact(
            path=artifact_path,
            size_bytes=size_bytes,
            sha256=sha256_file(artifact_path),
            engine=Engine.POSTGRESQL,
            database=server.database,
            created_at=finished,
            duration_seconds=result.duration_seconds,
        )

    def psql_run(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        sql: str,
        *,
        database: str | None = None,
        timeout_seconds: int = 180,
    ) -> str:
        """Run one read-only or DDL statement with psql and return stdout."""
        if not self._psql_path:
            raise ToolNotFoundError("psql", self._version)
        argv = [
            self._psql_path,
            "-X",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            "--host",
            server.host,
            "--port",
            str(server.port),
            "--username",
            credential.username,
            "--dbname",
            database or server.database,
            "-c",
            sql,
        ]
        env = self._backup_env(credential)
        env["PGOPTIONS"] = f"-c statement_timeout={STATEMENT_TIMEOUT_MS}"
        result = self._runner.run(argv, timeout_seconds=timeout_seconds, env=env)
        if result.exit_code != 0:
            raise BackupFailed(result.exit_code, result.stderr)
        return result.stdout

    def fingerprint(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        *,
        database: str | None = None,
    ) -> SourceFingerprint:
        """Read the table list, row counts and a sample hash. Read-only."""
        tables = parse_tables(
            self.psql_run(server, credential, TABLE_LIST_SQL, database=database)
        )
        if not tables:
            return SourceFingerprint()
        output = self.psql_run(
            server,
            credential,
            build_fingerprint_sql(tables),
            database=database,
            timeout_seconds=600,
        )
        return parse_fingerprint(output)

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

    def restore(
        self,
        artifact: Path,
        target: DatabaseServer,
        credential: DatabaseCredential,
    ) -> RestoreOutcome:
        if not target.is_scratch:
            raise RestoreError("A restore is allowed only onto a registered scratch server.")
        if not self._restore_path:
            raise ToolNotFoundError("pg_restore", self._version)
        result = self._runner.run(
            build_restore_argv(self._restore_path, target, credential, artifact),
            timeout_seconds=self._timeout,
            env=self._backup_env(credential),
        )
        if result.exit_code != 0:
            raise RestoreError(f"pg_restore failed with exit code {result.exit_code}.")
        return RestoreOutcome(
            target_server_id=-1,
            database=target.database,
            duration_seconds=result.duration_seconds,
        )


def create_temp_workdir(prefix: str = "dbmon-pg-") -> Path:
    """Create a private temporary directory for one dump."""
    return Path(tempfile.mkdtemp(prefix=prefix))


__all__ = [
    "PostgresAdapter",
    "build_dump_argv",
    "build_restore_argv",
    "create_temp_workdir",
    "parse_version",
]
