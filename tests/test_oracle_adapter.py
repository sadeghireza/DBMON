"""Oracle adapter tests with a fake expdp runner and a fake driver session.

No Oracle client and no database is needed: the runner writes the dump files
and the log that expdp would write, and the session answers catalog queries.
"""

from __future__ import annotations

import re
import tarfile
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from app.adapters.oracle import OracleAdapter
from app.adapters.oracle_config import oracle_config
from app.adapters.process import CommandResult
from app.core.domain import BackupOptions, DatabaseCredential, DatabaseServer
from app.core.enums import Engine
from app.core.errors import (
    ArtifactTooSmall,
    DbmonError,
    OracleClientMissing,
    OracleDumpFailed,
    OracleNotSupported,
    OracleSysdbaRefused,
    RestoreError,
)
from app.core.health import HealthRules

PASSWORD = "S3cret!pass"
VERSION = ".".join(["19", "0", "0", "0", "0"])
BANNER = f"Oracle Database 19c Enterprise Edition Release {VERSION} - Production"
MASTER = 'Master table "SYSTEM"."SYS_EXPORT_SCHEMA_01" successfully loaded/unloaded'


def server(version: str = "19c") -> DatabaseServer:
    return DatabaseServer(
        name="ora-main",
        engine=Engine.ORACLE,
        version=version,
        host="127.0.0.1",
        port=1521,
        database="ORCLPDB1",
    )


def credential() -> DatabaseCredential:
    return DatabaseCredential(username="dbmon_backup", password=PASSWORD)


class FakeSession:
    """Answers the catalog queries the adapter sends."""

    banner = BANNER
    version = VERSION

    def __init__(self, *, dba: str = "FALSE") -> None:
        self.dba = dba
        self.statements: list[str] = []
        self.closed = False

    def query(self, sql: str) -> list[tuple[object, ...]]:
        self.statements.append(sql)
        if "SYS_CONTEXT" in sql:
            return [(self.dba,)]
        if "all_objects" in sql:
            return [("APP", "TABLE", 2), ("APP", "INDEX", 1)]
        if "all_tab_columns" in sql:
            return [("APP", "ORDERS", "ID", "NUMBER"), ("APP", "ORDERS", "NOTE", "CLOB")]
        if "all_tables" in sql:
            return [("APP", "ORDERS")]
        if "LISTAGG" in sql or "COUNT(*)" in sql:
            return [(3, "abc123")]
        return []

    def execute(self, sql: str) -> None:
        self.statements.append(sql)

    def close(self) -> None:
        self.closed = True


class FakeRunner:
    """Writes the dump files and the log that expdp would write."""

    def __init__(
        self,
        dump_path: Path,
        *,
        payload: bytes = b"EXPDP" + b"x" * 4096,
        exit_code: int = 0,
        log_text: str = MASTER + "\nJob successfully completed\n",
        stderr: str = "",
        write_files: bool = True,
        timeout: bool = False,
    ) -> None:
        self.dump_path = dump_path
        self.payload = payload
        self.exit_code = exit_code
        self.log_text = log_text
        self.stderr = stderr
        self.write_files = write_files
        self.timeout = timeout
        self.calls: list[list[str]] = []
        self.parfiles: list[str] = []
        self.envs: list[Mapping[str, str] | None] = []

    def run(
        self,
        argv: Sequence[str],
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        self.calls.append(list(argv))
        self.envs.append(env)
        parfile = Path(str(argv[-1]).split("=", 1)[1])
        body = parfile.read_text(encoding="utf-8")
        self.parfiles.append(body)
        dump = re.search(r"^DUMPFILE=(.+)$", body, re.MULTILINE)
        log = re.search(r"^LOGFILE=(.+)$", body, re.MULTILINE)
        if self.write_files and dump and log:
            pattern = dump.group(1).strip()
            prefix = pattern.removesuffix(".dmp").removesuffix("_%U")
            names = (
                [f"{prefix}_01.dmp", f"{prefix}_02.dmp"]
                if "_%U" in pattern
                else [pattern]
            )
            self.dump_path.mkdir(parents=True, exist_ok=True)
            for name in names:
                (self.dump_path / name).write_bytes(self.payload)
            (self.dump_path / log.group(1).strip()).write_text(
                self.log_text, encoding="utf-8"
            )
        return CommandResult(
            argv=tuple(argv),
            exit_code=self.exit_code,
            stdout="",
            stderr=self.stderr,
            duration_seconds=0.4,
        )


def make_adapter(
    tmp_path: Path,
    runner: FakeRunner,
    *,
    version: str = "19c",
    session: FakeSession | None = None,
    extra: Mapping[str, str] | None = None,
) -> OracleAdapter:
    env = {
        "DBMON_ORACLE_EXPDP_PATH_19C": "/opt/oracle/19c/bin/expdp",
        "DBMON_ORACLE_IMPDP_PATH_19C": "/opt/oracle/19c/bin/impdp",
        "DBMON_ORACLE_DUMP_PATH": str(tmp_path / "dumps"),
        "DBMON_ORACLE_TNS_ADMIN": "/etc/oracle/network/admin",
        "DBMON_ORACLE_HOME_19C": "/opt/oracle/19c",
        "PATH": "/usr/bin:/bin",
    }
    env.update(extra or {})
    (tmp_path / "dumps").mkdir(parents=True, exist_ok=True)
    fake = session or FakeSession()
    return OracleAdapter(
        runner,  # type: ignore[arg-type]
        version,
        config=oracle_config(version, env),
        session_factory=lambda _server, _credential: fake,
        min_artifact_bytes=1024,
    )


def test_connect_test_shows_the_banner_and_the_family(tmp_path: Path) -> None:
    adapter = make_adapter(tmp_path, FakeRunner(tmp_path / "dumps"))
    message = adapter.connect_test(server(), credential())
    assert "Oracle Database 19c" in message
    assert "family 19c" in message
    assert adapter.detected_version == VERSION
    assert PASSWORD not in message


def test_bad_credentials_give_a_clear_message(tmp_path: Path) -> None:
    def factory(_server, _credential):
        raise DbmonError("ORA-01017: invalid username/password; logon denied")

    adapter = OracleAdapter(
        FakeRunner(tmp_path / "dumps"),  # type: ignore[arg-type]
        "19c",
        config=oracle_config(
            "19c",
            {"DBMON_ORACLE_EXPDP_PATH_19C": "/opt/expdp", "PATH": "/bin"},
        ),
        session_factory=factory,
    )
    with pytest.raises(DbmonError, match="ORA-01017"):
        adapter.connect_test(server(), credential())


def test_missing_expdp_names_the_binary_and_the_setting(tmp_path: Path) -> None:
    adapter = OracleAdapter(
        FakeRunner(tmp_path / "dumps"),  # type: ignore[arg-type]
        "19c",
        config=oracle_config(
            "19c",
            {"DBMON_ORACLE_DUMP_PATH": str(tmp_path), "PATH": "/nonexistent"},
        ),
        session_factory=lambda _s, _c: FakeSession(),
    )
    with pytest.raises(OracleClientMissing) as caught:
        adapter.backup(server(), credential(), tmp_path)
    message = str(caught.value)
    assert "'expdp'" in message
    assert "DBMON_ORACLE_EXPDP_PATH_19C" in message
    assert "ORACLE_HOME" in message
    assert PASSWORD not in message


def test_missing_dump_path_names_the_setting(tmp_path: Path) -> None:
    adapter = make_adapter(
        tmp_path, FakeRunner(tmp_path / "dumps"), extra={"DBMON_ORACLE_DUMP_PATH": ""}
    )
    with pytest.raises(DbmonError, match="DBMON_ORACLE_DUMP_PATH"):
        adapter.backup(server(), credential(), tmp_path)


def test_sysdba_is_refused_unless_the_setting_asks(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps")
    adapter = make_adapter(tmp_path, runner, session=FakeSession(dba="TRUE"))
    with pytest.raises(OracleSysdbaRefused):
        adapter.backup(server(), credential(), tmp_path)
    assert runner.calls == []


def test_sysdba_is_allowed_when_the_setting_asks(tmp_path: Path) -> None:
    adapter = make_adapter(
        tmp_path,
        FakeRunner(tmp_path / "dumps"),
        session=FakeSession(dba="TRUE"),
        extra={"DBMON_ORACLE_ALLOW_SYSDBA": "1"},
    )
    artifact = adapter.backup(server(), credential(), tmp_path)
    assert artifact.size_bytes > 0


def test_read_only_family_refuses_a_backup(tmp_path: Path) -> None:
    adapter = make_adapter(
        tmp_path,
        FakeRunner(tmp_path / "dumps"),
        version="11g",
        extra={"DBMON_ORACLE_EXPDP_PATH_11G": "/opt/expdp"},
    )
    with pytest.raises(OracleNotSupported, match="read-only"):
        adapter.backup(server("11g"), credential(), tmp_path)


def test_backup_packs_the_dump_and_the_log(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps")
    adapter = make_adapter(tmp_path, runner)
    artifact = adapter.backup(server(), credential(), tmp_path)
    assert artifact.path.suffix == ".gz"
    assert artifact.engine is Engine.ORACLE
    assert len(artifact.sha256) == 64
    assert artifact.details is not None
    assert artifact.details["client"] == "expdp"
    assert artifact.details["exit_code"] == 0
    assert artifact.details["master_table"] == "SYSTEM.SYS_EXPORT_SCHEMA_01"
    assert artifact.details["directory"] == "DATA_PUMP_DIR"
    assert artifact.details["dump_bytes"] == 4101
    assert artifact.details["log_bytes"] > 0
    assert len(artifact.details["dump_files"]) == 1  # type: ignore[arg-type]
    with tarfile.open(artifact.path, "r:gz") as archive:
        names = archive.getnames()
    assert any(name.endswith(".dmp") for name in names)
    assert any(name.endswith(".log") for name in names)
    parfile = Path(str(runner.calls[0][-1]).split("=", 1)[1])
    assert not parfile.exists()
    body = runner.parfiles[0]
    assert "REUSE_DUMPFILES=NO" in body
    assert "LOGTIME=ALL" in body
    assert "CONTENT=ALL" in body
    assert "DIRECTORY=DATA_PUMP_DIR" in body


def test_parallel_backup_uses_the_u_pattern(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps")
    adapter = make_adapter(tmp_path, runner)
    artifact = adapter.backup_with_options(
        server(),
        credential(),
        tmp_path,
        options=BackupOptions(parallel_jobs=4),
    )
    assert "_%U.dmp" in runner.parfiles[0]
    assert "PARALLEL=4" in runner.parfiles[0]
    assert len(artifact.details["dump_files"]) == 2  # type: ignore[arg-type]
    assert artifact.details["dump_bytes"] == 8202


def test_dump_too_small_is_refused(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps", payload=b"EXPDP")
    adapter = make_adapter(tmp_path, runner)
    with pytest.raises(ArtifactTooSmall):
        adapter.backup(server(), credential(), tmp_path)


def test_an_ora_error_in_the_log_fails_the_run(tmp_path: Path) -> None:
    runner = FakeRunner(
        tmp_path / "dumps",
        log_text="ORA-39125: Worker unexpected fatal error\nORA-01652: unable to extend temp",
    )
    adapter = make_adapter(tmp_path, runner)
    with pytest.raises(OracleDumpFailed) as caught:
        adapter.backup(server(), credential(), tmp_path)
    message = str(caught.value)
    assert "ORA-39125" in message
    assert PASSWORD not in message


def test_no_dump_file_fails_the_run(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps", write_files=False)
    adapter = make_adapter(tmp_path, runner)
    with pytest.raises(OracleDumpFailed, match="no dump file"):
        adapter.backup(server(), credential(), tmp_path)


def test_password_never_reaches_argv_or_the_archive(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps")
    adapter = make_adapter(tmp_path, runner)
    artifact = adapter.backup(server(), credential(), tmp_path)
    assert PASSWORD not in runner.calls[0][0]
    assert PASSWORD not in str(runner.calls[0])
    with tarfile.open(artifact.path, "r:gz") as archive:
        for member in archive.getmembers():
            data = archive.extractfile(member)
            assert data is not None
            assert PASSWORD.encode() not in data.read()
    assert adapter.connect_test(server(), credential())


def test_child_env_carries_oracle_home_and_tns_admin(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps")
    adapter = make_adapter(tmp_path, runner)
    adapter.backup(server(), credential(), tmp_path)
    env = runner.envs[0] or {}
    assert env["ORACLE_HOME"] == "/opt/oracle/19c"
    assert env["TNS_ADMIN"] == "/etc/oracle/network/admin"
    assert env["PATH"].startswith("/opt/oracle/19c/bin")


def test_verify_reports_size_and_hash(tmp_path: Path) -> None:
    adapter = make_adapter(tmp_path, FakeRunner(tmp_path / "dumps"))
    artifact = adapter.backup(server(), credential(), tmp_path)
    report = adapter.verify(artifact.path, HealthRules(minimum_size_bytes=1))
    assert report.size_bytes == artifact.size_bytes
    assert report.sha256 == artifact.sha256
    assert report.issue_codes() == ("checksum_missing",)


def test_restore_needs_a_scratch_target(tmp_path: Path) -> None:
    adapter = make_adapter(tmp_path, FakeRunner(tmp_path / "dumps"))
    artifact = adapter.backup(server(), credential(), tmp_path)
    with pytest.raises(RestoreError, match="scratch"):
        adapter.restore(artifact.path, server(), credential())


def test_import_into_schema_remaps_the_source_owner(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps")
    adapter = make_adapter(tmp_path, runner)
    artifact = adapter.backup(server(), credential(), tmp_path)
    runner.parfiles.clear()
    adapter.import_into_schema(
        artifact.path,
        server(),
        credential(),
        source_owner="APP",
        schema="DBMON_V_ABC123",
        remap_tablespace="USERS:TEST",
    )
    body = runner.parfiles[0]
    assert "REMAP_SCHEMA=APP:DBMON_V_ABC123" in body
    assert "REMAP_TABLESPACE=USERS:TEST" in body
    assert "DUMPFILE=" in body
    assert PASSWORD not in str(runner.calls[-1])


def test_import_fails_on_a_log_ora_error(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps")
    adapter = make_adapter(tmp_path, runner)
    artifact = adapter.backup(server(), credential(), tmp_path)
    runner.log_text = "ORA-39083: Object type TABLE failed to create"
    with pytest.raises(OracleDumpFailed, match="ORA-39083"):
        adapter.import_into_schema(
            artifact.path, server(), credential(), source_owner="APP", schema="DBMON_V_ABC"
        )
