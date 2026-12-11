"""MySQL and MariaDB adapter tests with fake client binaries.

No MySQL server and no client tools are needed: the fake runner answers each
statement, and writes the dump and binary log files that the real tools would
write. The password must never appear in argv, an artifact or an error.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from app.adapters.mysql import (
    BINLOG_OFF,
    DIFFERENTIAL_REFUSAL,
    MysqlAdapter,
    parse_rows,
)
from app.adapters.mysql_location import folder_report, normalize_folder
from app.adapters.storage.local import LocalStorageAdapter
from app.core.domain import BackupJobSpec, BackupOptions, DatabaseCredential, DatabaseServer
from app.core.enums import Engine, RunStatus
from app.core.errors import DbmonError, MysqlClientMissing, MysqlFailed
from app.core.health import HealthRules
from app.services.backup import run_backup

PASSWORD = "S3cret!pass"
FOLDER = "/var/backups/dbmon"
VERSION = ".".join(["8", "0", "36"])
COMMENT = "MySQL Community Server - GPL"


class FakeMysql:
    """Answers the client calls the adapter makes and writes the files."""

    def __init__(
        self,
        *,
        log_bin: str = "ON",
        version: str = VERSION,
        comment: str = COMMENT,
        tables: tuple[str, ...] = ("orders", "notes"),
        dump_exit: int = 0,
        binlog_exit: int = 0,
        verify_exit: int = 0,
        restore_exit: int = 0,
        drop_exit: int = 0,
        stderr: str = "",
        payload: bytes = b"CREATE TABLE orders (id int);\n" + b"x" * 4096,
        write_dump: bool = True,
        write_binlog: bool = True,
        logs: tuple[str, ...] = ("binlog.000041", "binlog.000042", "binlog.000043"),
    ) -> None:
        self.log_bin = log_bin
        self.version = version
        self.comment = comment
        self.tables = tables
        self.dump_exit = dump_exit
        self.binlog_exit = binlog_exit
        self.verify_exit = verify_exit
        self.restore_exit = restore_exit
        self.drop_exit = drop_exit
        self.stderr = stderr
        self.payload = payload
        self.write_dump = write_dump
        self.write_binlog = write_binlog
        self.logs = logs
        self.calls: list[list[str]] = []
        self.envs: list[Mapping[str, str] | None] = []

    def run(
        self,
        argv: Sequence[str],
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
    ) -> CommandResultLike:
        self.calls.append(list(argv))
        self.envs.append(env)
        name = Path(argv[0]).name
        if name == "mysqldump":
            return self.answer_dump(argv)
        if name == "mysqlbinlog":
            return self.answer_binlog(argv)
        return self.answer_sql(str(argv[-1]))

    def run_streaming(self, *args, **kwargs):  # pragma: no cover - not used
        raise AssertionError("the mysql client does not stream")

    def answer_dump(self, argv: Sequence[str]) -> CommandResultLike:
        match = next(
            (item for item in argv if str(item).startswith("--result-file=")), ""
        )
        target = Path(str(match).split("=", 1)[1]) if match else Path("dump.sql")
        if self.dump_exit == 0 and self.write_dump:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.payload)
        return result(self.dump_exit, "", self.stderr if self.dump_exit else "")

    def answer_binlog(self, argv: Sequence[str]) -> CommandResultLike:
        if "--verify-binlog-checksum" in argv:
            return result(
                self.verify_exit, "", self.stderr if self.verify_exit else ""
            )
        match = next(
            (item for item in argv if str(item).startswith("--result-file=")), ""
        )
        target = Path(str(match).split("=", 1)[1]) if match else Path("binlog.000001")
        if self.binlog_exit == 0 and self.write_binlog:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\xfebin" + b"b" * 1024)
        return result(self.binlog_exit, "", self.stderr if self.binlog_exit else "")

    def answer_sql(self, sql: str) -> CommandResultLike:
        if "@@version_comment" in sql:
            return result(0, f"{self.version}\t{self.comment}\n", "")
        if sql.strip().upper().startswith("SELECT VERSION()"):
            return result(0, self.version + "\n", "")
        if "log_bin" in sql:
            return result(0, f"log_bin\t{self.log_bin}\n", "")
        if "SHOW MASTER STATUS" in sql or "SHOW BINARY LOG STATUS" in sql:
            return result(0, f"{self.logs[-1]}\t154\t\t3e11b2c4-aa\n", "")
        if "FLUSH BINARY LOGS" in sql:
            return result(0, "", "")
        if "SHOW BINARY LOGS" in sql:
            return result(0, "".join(f"{name}\t1024\n" for name in self.logs), "")
        if "GROUP BY TABLE_TYPE" in sql:
            return result(0, "BASE TABLE\t2\n", "")
        if "information_schema.TABLES" in sql:
            return result(0, "".join(f"{name}\n" for name in self.tables), "")
        if "CHECKSUM TABLE" in sql:
            inline = re.findall(r"`(?:[^`]|``)*`\.`([^`]+)`", sql)
            name = inline[0] if inline else (self.tables[0] if self.tables else "t")
            return result(0, f"3\napp.{name}\t12345\n", "")
        if "DROP DATABASE" in sql:
            return result(self.drop_exit, "", self.stderr if self.drop_exit else "")
        if "CREATE DATABASE" in sql:
            return result(self.restore_exit, "", "")
        if sql.startswith("source "):
            return result(self.restore_exit, "", self.stderr if self.restore_exit else "")
        return result(0, "", "")


class CommandResultLike:
    """The shape the adapter reads from ``CommandRunner.run``."""

    def __init__(
        self, argv: tuple[str, ...], exit_code: int, stdout: str, stderr: str
    ) -> None:
        self.argv = argv
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.duration_seconds = 0.1


def result(exit_code: int, stdout: str, stderr: str) -> CommandResultLike:
    return CommandResultLike((), exit_code, stdout, stderr)


def make_adapter(
    tmp_path: Path,
    fake: FakeMysql,
    *,
    engine: str = "mysql",
    version: str = "8.0",
    paths: bool = True,
) -> MysqlAdapter:
    folder = tmp_path / "dumps"
    folder.mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin"}
    adapter = MysqlAdapter(
        fake,  # type: ignore[arg-type]
        str(folder / "mysql") if paths else "",
        dump=str(folder / "mysqldump") if paths else "",
        binlog=str(folder / "mysqlbinlog") if paths else "",
        engine=engine,
        version=version,
        min_artifact_bytes=1,
        min_free_bytes=1,
        environ=env,
    )
    adapter.default_folder = str(folder)
    return adapter


def server(engine: str = "mysql", version: str = "8.0") -> DatabaseServer:
    return DatabaseServer(
        name="mysql-main",
        engine=Engine(engine),
        version=version,
        host="mysql.example.com",
        port=3306,
        database="app",
    )


def credential() -> DatabaseCredential:
    return DatabaseCredential(username="dbmon_backup", password=PASSWORD)


def backup(adapter: MysqlAdapter, tmp_path: Path, kind: str = "full"):
    return adapter.backup_with_options(
        server(adapter.engine),
        credential(),
        tmp_path / "work",
        options=BackupOptions(backup_kind=kind, target_prefix="nightly"),
    )


def test_connect_test_shows_the_version_and_the_family(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMysql())
    message = adapter.connect_test(server(), credential())
    assert "MySQL Community Server - GPL" in message
    assert VERSION in message
    assert "family 8.0" in message
    assert "supported" in message
    assert adapter.detected_version == VERSION


def test_mariadb_banner_maps_to_the_mariadb_row(tmp_path) -> None:
    fake = FakeMysql(
        version=".".join(["10", "11", "6"]) + "-MariaDB",
        comment="mariadb.org binary distribution",
    )
    adapter = make_adapter(tmp_path, fake, engine="mariadb", version="10.11")
    message = adapter.connect_test(server("mariadb"), credential())
    assert "family 10.x" in message
    assert adapter.family.family == "10.x"


def test_kinds_are_full_differential_and_binary_log(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMysql())
    keys = [kind.key for kind in adapter.backup_kinds()]
    assert keys == ["full", "differential", "transaction_log"]
    refusal = next(kind for kind in adapter.backup_kinds() if kind.key == "differential")
    assert refusal.implemented is False
    assert "no differential backup" in refusal.refused_reason


def test_full_dump_uses_mysqldump_and_keeps_the_password_out(tmp_path) -> None:
    fake = FakeMysql()
    adapter = make_adapter(tmp_path, fake)
    artifact = backup(adapter, tmp_path)
    call = next(call for call in fake.calls if Path(call[0]).name == "mysqldump")
    assert "--single-transaction" in call
    assert "--routines" in call
    assert "--triggers" in call
    assert "--events" in call
    assert "--set-gtid-purged=OFF" in call
    assert "--databases" in call
    assert any(str(item).startswith("--result-file=") for item in call)
    assert PASSWORD not in " ".join(call)
    assert artifact.path.suffix == ".sql"
    assert artifact.engine is Engine.MYSQL
    assert artifact.details is not None
    assert artifact.details["kind"] == "full"
    assert PASSWORD.encode() not in artifact.path.read_bytes()
    assert (fake.envs[0] or {})["MYSQL_PWD"] == PASSWORD


def test_mariadb_dump_skips_the_mysql_only_gtid_flag(tmp_path) -> None:
    fake = FakeMysql(version=".".join(["10", "11", "6"]) + "-MariaDB")
    adapter = make_adapter(tmp_path, fake, engine="mariadb", version="10.11")
    backup(adapter, tmp_path)
    call = next(call for call in fake.calls if Path(call[0]).name == "mysqldump")
    assert "--set-gtid-purged=OFF" not in call


def test_differential_is_refused_with_the_binary_log_sentence(tmp_path) -> None:
    fake = FakeMysql()
    adapter = make_adapter(tmp_path, fake)
    with pytest.raises(DbmonError) as caught:
        backup(adapter, tmp_path, kind="differential")
    assert str(caught.value) == DIFFERENTIAL_REFUSAL
    assert "binary log" in str(caught.value)
    assert fake.calls == []


def test_binary_log_off_is_refused_and_names_the_setting(tmp_path) -> None:
    fake = FakeMysql(log_bin="OFF")
    adapter = make_adapter(tmp_path, fake)
    with pytest.raises(DbmonError) as caught:
        backup(adapter, tmp_path, kind="transaction_log")
    assert str(caught.value) == BINLOG_OFF
    assert "log_bin" in str(caught.value)
    assert not any(Path(call[0]).name == "mysqlbinlog" for call in fake.calls)


def test_binary_log_run_copies_the_newest_files_and_records_the_position(tmp_path) -> None:
    fake = FakeMysql()
    adapter = make_adapter(tmp_path, fake)
    artifact = backup(adapter, tmp_path, kind="transaction_log")
    assert any("FLUSH BINARY LOGS" in call[-1] for call in fake.calls)
    raw = [
        call
        for call in fake.calls
        if Path(call[0]).name == "mysqlbinlog"
        and "--read-from-remote-server" in call
        and "--raw" in call
    ]
    assert len(raw) == 2
    assert raw[0][-1] == "binlog.000042"
    assert raw[1][-1] == "binlog.000043"
    assert artifact.path.suffix == ".gz"
    assert artifact.details is not None
    assert artifact.details["kind"] == "transaction_log"
    assert artifact.details["files"] == ["binlog.000042", "binlog.000043"]
    assert artifact.details["position_file"] == "binlog.000043"
    assert artifact.details["position"] == "154"
    assert artifact.details["gtid"] == "3e11b2c4-aa"
    assert artifact.details["verify"] == "ok"
    assert PASSWORD.encode() not in artifact.path.read_bytes()


def test_a_failed_binlog_checksum_stops_the_run(tmp_path) -> None:
    fake = FakeMysql(verify_exit=1, stderr="checksum mismatch")
    adapter = make_adapter(tmp_path, fake)
    with pytest.raises(DbmonError, match="checksum"):
        backup(adapter, tmp_path, kind="transaction_log")


def test_a_failed_dump_reports_the_error_without_the_password(tmp_path) -> None:
    fake = FakeMysql(
        dump_exit=2, stderr=f"mysqldump: Access denied for password {PASSWORD}"
    )
    adapter = make_adapter(tmp_path, fake)
    with pytest.raises(MysqlFailed) as caught:
        backup(adapter, tmp_path)
    assert "Access denied" in str(caught.value)
    assert PASSWORD not in str(caught.value)


def test_a_missing_client_names_the_binary_and_the_setting(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMysql(), paths=False)
    with pytest.raises(MysqlClientMissing) as caught:
        adapter.connect_test(server(), credential())
    message = str(caught.value)
    assert "'mysql'" in message
    assert "DBMON_MYSQL_CLIENT_PATH" in message
    assert PASSWORD not in message
    report = adapter.check_location(server(), credential(), FOLDER)
    assert report.ok is False


def test_folder_check_ok(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMysql())
    report = adapter.check_location(server(), credential(), str(tmp_path))
    assert report.ok, report.message
    assert "can write to it" in report.message
    assert PASSWORD not in report.message


def test_folder_check_missing_folder(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMysql())
    report = adapter.check_location(
        server(), credential(), str(tmp_path / "not-there")
    )
    assert report.ok is False
    assert "does not exist on the DBMON host" in report.message
    assert "create it" in report.message


def test_folder_check_not_a_folder(tmp_path) -> None:
    file_path = tmp_path / "a-file"
    file_path.write_text("x")
    report = folder_report(str(file_path), min_free_bytes=1)
    assert report.ok is False
    assert "is a file, not a folder" in report.message


def test_folder_check_low_space(tmp_path) -> None:
    report = folder_report(str(tmp_path), min_free_bytes=10**18)
    assert report.ok is False
    assert "free, so free some space" in report.message


def test_folder_check_needs_an_absolute_path(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMysql())
    report = adapter.check_location(server(), credential(), "backups/dbmon")
    assert report.ok is False
    assert "not an absolute path" in report.message
    assert fake_calls(adapter) == []


def fake_calls(adapter: MysqlAdapter) -> list:
    return adapter._runner.calls  # type: ignore[attr-defined]


def test_folder_helpers() -> None:
    folder, problem = normalize_folder("/var/backups/dbmon/")
    assert folder == "/var/backups/dbmon" and problem == ""
    assert normalize_folder("")[1]
    assert parse_rows("a\tb\n\nnoise\nc\td") == [["a", "b"], ["noise"], ["c", "d"]]


def test_fingerprint_reads_table_counts_and_checksums(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMysql())
    fingerprint = adapter.fingerprint(server(), credential())
    assert [table.table for table in fingerprint.tables] == ["app.orders", "app.notes"]
    assert fingerprint.tables[0].row_count == 3
    assert fingerprint.tables[0].checksum == "12345"
    assert any(item.object_type == "BASE TABLE" for item in fingerprint.objects)


def test_verify_reports_size_and_hash(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMysql())
    artifact = backup(adapter, tmp_path)
    report = adapter.verify(artifact.path, HealthRules(minimum_size_bytes=1))
    assert report.size_bytes == artifact.size_bytes
    assert report.sha256 == artifact.sha256


def test_restore_loads_the_dump_into_a_scratch_database(tmp_path) -> None:
    fake = FakeMysql()
    adapter = make_adapter(tmp_path, fake)
    artifact = backup(adapter, tmp_path)
    target = DatabaseServer(
        name="mysql-main",
        engine=Engine.MYSQL,
        version="8.0",
        host="mysql.example.com",
        port=3306,
        database="dbmon_verify_abc123",
        is_scratch=True,
    )
    outcome = adapter.restore(artifact.path, target, credential())
    sources = [call[-1] for call in fake.calls if call[-1].startswith("source ")]
    assert sources and str(artifact.path) in sources[0]
    assert outcome.database == "dbmon_verify_abc123"
    with pytest.raises(DbmonError, match="scratch"):
        adapter.restore(artifact.path, server(), credential())


def test_drop_scratch_database_returns_a_result(tmp_path) -> None:
    fake = FakeMysql(drop_exit=1, stderr="ERROR 1044: access denied")
    adapter = make_adapter(tmp_path, fake)
    ok, note = adapter.drop_scratch_database(server(), credential(), "dbmon_verify_abc")
    assert ok is False
    assert "ERROR 1044" in note
    ok, note = adapter.drop_scratch_database(server(), credential(), "app")
    assert ok is False and "dbmon_verify_" in note


def test_run_backup_refuses_before_the_dump_when_the_folder_is_missing(tmp_path) -> None:
    fake = FakeMysql()
    adapter = make_adapter(tmp_path, fake)
    job = BackupJobSpec(
        name="nightly-mysql",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target=str(tmp_path / "backups"),
        oracle_directory=str(tmp_path / "not-there"),
    )
    outcome = run_backup(
        job,
        server(),
        credential(),
        adapter,
        LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1),
        tmp_path / "work",
        tmp_path / "run.log",
    )
    assert outcome.status is RunStatus.FAILED
    assert outcome.error is not None
    assert "does not exist on the DBMON host" in outcome.error
    assert not any(Path(call[0]).name == "mysqldump" for call in fake.calls)


def test_run_backup_stores_the_dump(tmp_path) -> None:
    fake = FakeMysql()
    adapter = make_adapter(tmp_path, fake)
    job = BackupJobSpec(
        name="nightly-mysql",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target=str(tmp_path / "backups"),
        oracle_directory=str(tmp_path / "dumps"),
        oracle_file_prefix="nightly",
    )
    outcome = run_backup(
        job,
        server(),
        credential(),
        adapter,
        LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1),
        tmp_path / "work",
        tmp_path / "run.log",
    )
    assert outcome.status is RunStatus.VERIFIED, outcome.error


# --- API ------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    from app.adapters.base import LocationReport
    from app.api.app import create_app
    from app.api.routers import jobs as jobs_router
    from app.config import Settings
    from app.db import create_db_engine
    from app.services.secrets import SecretCipher
    from fastapi.testclient import TestClient

    from tests.conftest import login, seed_admin

    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'mysql.db'}",
        secret_key=key,
        field_key=key,
        min_artifact_bytes=1,
        _env_file=None,
    )
    app = create_app(settings)
    folder = str(tmp_path / "dumps")
    monkeypatch.setattr(
        jobs_router,
        "build_adapter",
        lambda _row, _settings: type(
            "Stub",
            (),
            {
                "check_location": lambda self, _server, _credential, _folder: LocationReport(
                    ok=True,
                    message=f"The folder {_folder} exists and DBMON can write to it.",
                    path=_folder,
                    free_bytes=1024,
                )
            },
        )(),
    )
    with TestClient(app) as test_client:
        seed_admin(create_db_engine(settings.database_url))
        login(test_client)
        yield test_client, folder


def add_server(client) -> int:
    response = client.post(
        "/api/servers",
        json={
            "name": "mysql-main",
            "engine": "mysql",
            "version": "8.0",
            "host": "mysql.example.com",
            "port": 3306,
            "database": "app",
            "username": "dbmon_backup",
            "password": "not-a-real-password",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["engine"] == "mysql"
    assert body["version_label"] == "MySQL 8.0"
    assert "SELECT" in body["min_privileges"][0]
    return body["id"]


def test_a_mariadb_server_is_accepted(client) -> None:
    test_client, _folder = client
    response = test_client.post(
        "/api/servers",
        json={
            "name": "mariadb-main",
            "engine": "mariadb",
            "version": "10.11",
            "host": "mariadb.example.com",
            "port": 3306,
            "database": "app",
            "username": "dbmon_backup",
            "password": "not-a-real-password",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["version_label"] == "MariaDB 10.x"


def test_a_mysql_job_needs_the_dump_folder(client) -> None:
    test_client, folder = client
    server_id = add_server(test_client)
    payload = {
        "name": "nightly-mysql",
        "server_id": server_id,
        "backup_kind": "full",
        "schedule_cron": "0 2 * * *",
        "timezone": "UTC",
        "storage_target": "/tmp/mysql-backups",
    }
    missing = test_client.post("/api/jobs", json=payload)
    assert missing.status_code == 400
    assert "dump files" in missing.json()["errors"]["oracle_directory"]
    relative = test_client.post(
        "/api/jobs", json=payload | {"oracle_directory": "backups/mysql"}
    )
    assert relative.status_code == 400
    good = test_client.post("/api/jobs", json=payload | {"oracle_directory": folder})
    assert good.status_code == 201, good.text


def test_kinds_and_the_compatibility_table(client) -> None:
    test_client, _folder = client
    kinds = test_client.get("/api/jobs/kinds?engine=mysql").json()
    assert [item["key"] for item in kinds] == ["full", "differential", "transaction_log"]
    refusal = next(item for item in kinds if item["key"] == "differential")
    assert refusal["implemented"] is False
    assert "no differential backup" in refusal["refused_reason"]
    rows = test_client.get("/api/mysql/compatibility").json()
    assert [row["family"] for row in rows] == ["8.4", "8.0", "5.7", "10.x", "5.6"]
    assert "RELOAD" in " ".join(rows[0]["min_privileges"])
    assert "Differential backup" in " ".join(rows[0]["not_supported"])


def test_a_differential_mysql_job_is_refused_by_the_chain(client, tmp_path) -> None:
    from datetime import UTC, datetime

    from app.db import create_db_engine, create_tables
    from app.models import BackupJob, BackupRun, Server
    from app.services.chains import chain_problem
    from sqlmodel import Session

    engine = create_db_engine(f"sqlite:///{tmp_path / 'mysql-chain.db'}")
    create_tables(engine)
    with Session(engine) as session:
        server_row = Server(
            name="mysql-main",
            engine="mysql",
            version="8.0",
            host="h",
            port=3306,
            database="app",
        )
        session.add(server_row)
        session.commit()
        session.refresh(server_row)
        full = BackupJob(
            name="full",
            server_id=server_row.id or 0,
            schedule_cron="0 2 * * *",
            storage_target="/tmp/x",
        )
        session.add(full)
        session.commit()
        session.refresh(full)
        session.add(
            BackupRun(
                job_id=full.id or 0,
                status=RunStatus.VERIFIED.value,
                started_at=datetime.now(UTC),
            )
        )
        diff = BackupJob(
            name="diff",
            server_id=server_row.id or 0,
            backup_kind="differential",
            parent_job_id=full.id,
            schedule_cron="0 3 * * *",
            storage_target="/tmp/x",
        )
        session.add(diff)
        session.commit()
        session.refresh(diff)
        problem = chain_problem(session, diff)
    assert problem == DIFFERENTIAL_REFUSAL


# --- restore test service --------------------------------------------------


class FakeServiceAdapter:
    """A MySQL adapter with no server behind it, for the restore test."""

    engine = "mysql"

    def __init__(self, *, drop_ok: bool = True) -> None:
        self.drop_ok = drop_ok
        self.restored: tuple[str, bool, str] | None = None
        self.dropped: list[str] = []

    def restore(self, artifact, target, credential):
        self.restored = (target.database, target.is_scratch, Path(artifact).name)

    def fingerprint(self, server, credential, *, database=None):
        from app.core.fingerprint import SourceFingerprint, TableFingerprint

        return SourceFingerprint(tables=(TableFingerprint("app.orders", 3, "12345"),))

    def drop_scratch_database(self, server, credential, name):
        self.dropped.append(name)
        return self.drop_ok, "" if self.drop_ok else "ERROR 1044: access denied"


@pytest.fixture
def restore_env(tmp_path: Path, monkeypatch):
    from datetime import UTC, datetime

    from app.config import Settings
    from app.core.fingerprint import SourceFingerprint, TableFingerprint
    from app.db import create_db_engine, create_tables
    from app.models import BackupJob, BackupRun, Server
    from app.services.manifests import build_manifest, write_manifest
    from app.services.runtime import JobExecution
    from app.services.secrets import SecretCipher
    from sqlmodel import Session

    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    monkeypatch.setenv("DBMON_FIELD_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'mysql-restore.db'}",
        secret_key=key,
        field_key=key,
        workdir=str(tmp_path / "work"),
        min_artifact_bytes=1,
        _env_file=None,
    )
    engine = create_db_engine(settings.database_url)
    create_tables(engine)
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1)
    source_file = tmp_path / "nightly.sql"
    source_file.write_bytes(b"CREATE TABLE app.orders (id int);\n")
    stored = storage.put(source_file, "nightly.sql")
    now = datetime.now(UTC)
    source = SourceFingerprint(tables=(TableFingerprint("app.orders", 3, "12345"),))
    with Session(engine) as session:
        server_row = Server(
            name="mysql-main",
            engine="mysql",
            version="8.0",
            host="mysql.example.com",
            port=3306,
            database="app",
        )
        session.add(server_row)
        session.commit()
        session.refresh(server_row)
        job = BackupJob(
            name="nightly-mysql",
            server_id=server_row.id or 0,
            schedule_cron="0 2 * * *",
            storage_target=str(storage.root),
            oracle_directory=FOLDER,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        run = BackupRun(
            job_id=job.id or 0,
            status=RunStatus.VERIFIED.value,
            started_at=now,
            finished_at=now,
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            artifact_path=stored.artifact_path,
            manifest_path=stored.manifest_path,
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        job_id = job.id or 0
        run_id = run.id or 0
    manifest = build_manifest(
        artifact_name="nightly.sql",
        engine="mysql",
        engine_version="8.0",
        server_id=1,
        job_id=job_id,
        run_id=run_id,
        started_at=now,
        finished_at=now,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        destination=storage.target,
        tool_version=VERSION,
        fingerprint=source,
    )
    write_manifest(storage, manifest)
    execution = JobExecution(
        job=BackupJobSpec(
            name="nightly-mysql",
            server_id=1,
            schedule_cron="0 2 * * *",
            storage_target=storage.target,
            oracle_directory=FOLDER,
        ),
        server=DatabaseServer(
            name="mysql-main",
            engine=Engine.MYSQL,
            version="8.0",
            host="mysql.example.com",
            port=3306,
            database="app",
        ),
        credential=DatabaseCredential("dbmon_backup", PASSWORD),
        adapter=None,  # type: ignore[arg-type]
        storage=storage,
        remote=None,
    )
    return settings, engine, job_id, run_id, execution


def _with_adapter(execution, adapter):
    return type(execution)(
        job=execution.job,
        server=execution.server,
        credential=execution.credential,
        adapter=adapter,  # type: ignore[arg-type]
        storage=execution.storage,
        remote=None,
    )


def test_restore_test_restores_and_drops_the_scratch_database(restore_env) -> None:
    from app.models import BackupJob, BackupRun
    from app.services.restore_test import run_restore_test
    from sqlmodel import Session

    settings, engine, job_id, run_id, execution = restore_env
    adapter = FakeServiceAdapter()
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run_row = session.get(BackupRun, run_id)
        assert job is not None and run_row is not None
        outcome = run_restore_test(
            session=session,
            run=run_row,
            job=job,
            execution=_with_adapter(execution, adapter),
            settings=settings,
        )
    assert outcome.status == "passed", outcome.detail
    assert adapter.restored is not None
    assert adapter.restored[0].startswith("dbmon_verify_")
    assert adapter.restored[1] is True
    assert adapter.dropped == [adapter.restored[0]]


def test_a_failed_drop_is_loud_in_the_run_record(restore_env) -> None:
    from app.models import BackupJob, BackupRun
    from app.services.restore_test import run_restore_test
    from sqlmodel import Session

    settings, engine, job_id, run_id, execution = restore_env
    adapter = FakeServiceAdapter(drop_ok=False)
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run_row = session.get(BackupRun, run_id)
        assert job is not None and run_row is not None
        outcome = run_restore_test(
            session=session,
            run=run_row,
            job=job,
            execution=_with_adapter(execution, adapter),
            settings=settings,
        )
        assert outcome.status == "failed"
        assert outcome.detail.startswith("CLEANUP FAILED")
        assert run_row.restore_test_error is not None
        assert "CLEANUP FAILED" in run_row.restore_test_error


def test_a_binary_log_run_is_not_restored_on_its_own(restore_env) -> None:
    from app.models import BackupJob, BackupRun
    from app.services.restore_test import run_restore_test
    from sqlmodel import Session

    settings, engine, job_id, run_id, execution = restore_env
    adapter = FakeServiceAdapter()
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run_row = session.get(BackupRun, run_id)
        assert job is not None and run_row is not None
        job.backup_kind = "transaction_log"
        session.add(job)
        session.commit()
        outcome = run_restore_test(
            session=session,
            run=run_row,
            job=job,
            execution=_with_adapter(execution, adapter),
            settings=settings,
        )
    assert outcome.status == "refused"
    assert "binary log" in outcome.detail
    assert adapter.restored is None
