"""SQL Server adapter tests with a fake sqlcmd.

No SQL Server and no sqlcmd is needed: the fake runner answers each T-SQL
statement and writes the backup file that the real server would write.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from app.adapters.base import LocationReport
from app.adapters.process import CommandResult
from app.adapters.sqlserver import (
    SqlServerAdapter,
    compression_allowed,
    parse_rows,
)
from app.adapters.sqlserver_location import (
    DRIVE_TOKEN,
    FOLDER_TOKEN,
    WRITE_TOKEN,
    normalize_folder,
)
from app.adapters.storage.local import LocalStorageAdapter
from app.core.domain import BackupJobSpec, BackupOptions, DatabaseCredential, DatabaseServer
from app.core.enums import Engine, RunStatus
from app.core.errors import DbmonError, SqlcmdMissing, SqlServerFailed
from app.core.health import HealthRules
from app.services.backup import run_backup

PASSWORD = "S3cret!pass"
FOLDER = "D:\\Backups\\DBMON"
BANNER = (
    "Microsoft SQL Server 2022 (RTM) - 16.0.1000.6 (X64)\n"
    "Developer Edition (64-bit) on Windows 10 Pro 10.0 <X64>"
)


class FakeSqlcmd:
    """Answers the statements the adapter sends and writes backup files."""

    def __init__(
        self,
        local_root: Path,
        *,
        check_output: str | None = None,
        banner: str = BANNER,
        edition: tuple[int, str] = (16, "Developer Edition (64-bit)"),
        backup_exit: int = 0,
        verify_exit: int = 0,
        drop_exit: int = 0,
        stderr: str = "",
        payload: bytes = b"BAK" + b"x" * 4096,
        tables: tuple[str, ...] = ("APP.ORDERS", "APP.NOTES"),
        write_backup: bool = True,
    ) -> None:
        self.local_root = local_root
        self.check_output = check_output or (
            f"{FOLDER_TOKEN}1|1\n{WRITE_TOKEN}1|\n{DRIVE_TOKEN}D|20480\n"
        )
        self.banner = banner
        self.edition = edition
        self.backup_exit = backup_exit
        self.verify_exit = verify_exit
        self.drop_exit = drop_exit
        self.stderr = stderr
        self.payload = payload
        self.tables = tables
        self.write_backup = write_backup
        self.calls: list[list[str]] = []
        self.envs: list[Mapping[str, str] | None] = []

    def run(
        self,
        argv: Sequence[str],
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        self.calls.append(list(argv))
        self.envs.append(env)
        sql = str(argv[-1])
        code, stdout, stderr = self.answer(sql)
        return CommandResult(
            argv=tuple(argv),
            exit_code=code,
            stdout=stdout,
            stderr=stderr,
            duration_seconds=0.2,
        )

    def run_streaming(self, *args, **kwargs):  # pragma: no cover - not used
        raise AssertionError("sqlcmd does not stream")

    def answer(self, sql: str) -> tuple[int, str, str]:
        if "SELECT @@VERSION" in sql:
            return 0, self.banner, ""
        if "ProductVersion" in sql and "ProductMajorVersion" not in sql:
            return 0, "16.0.1000.6", ""
        if "ProductMajorVersion" in sql:
            return 0, f"{self.edition[0]}|{self.edition[1]}", ""
        if "DBMON_FOLDER" in sql:
            return 0, self.check_output, ""
        if "RESTORE VERIFYONLY" in sql:
            return self.verify_exit, "", self.stderr if self.verify_exit else ""
        if "RESTORE FILELISTONLY" in sql:
            return 0, (
                "App|D:\\Data\\app.mdf|D|PRIMARY|65536|0\n"
                "App_log|D:\\Data\\app_log.ldf|L|NULL|1024|0\n"
            ), ""
        if sql.startswith("BACKUP"):
            match = re.search(r"TO DISK = N'([^']+)'", sql)
            name = match.group(1).rsplit("\\", 1)[-1] if match else "backup.bak"
            if self.write_backup:
                self.local_root.mkdir(parents=True, exist_ok=True)
                (self.local_root / name).write_bytes(self.payload)
            return self.backup_exit, (
                "10 percent processed.\n100 percent processed.\n"
                "BACKUP DATABASE successfully processed 100 pages."
            ), self.stderr if self.backup_exit else ""
        if "DROP DATABASE" in sql:
            return self.drop_exit, "", self.stderr if self.drop_exit else ""
        if "sys.objects" in sql:
            return 0, "APP|USER_TABLE|2\nAPP|SQL_STORED_PROCEDURE|1", ""
        if "sys.tables" in sql:
            return 0, "\n".join(
                name.replace(".", "|") for name in self.tables
            ), ""
        if "CHECKSUM_AGG" in sql:
            return 0, "3|12345", ""
        return 0, "", ""


def make_adapter(
    tmp_path: Path,
    fake: FakeSqlcmd,
    *,
    version: str = "2022",
    sqlcmd: str = "/opt/mssql-tools/bin/sqlcmd",
    extra: Mapping[str, str] | None = None,
) -> SqlServerAdapter:
    env = {"DBMON_MSSQL_SQLCMD_PATH": sqlcmd, "PATH": "/usr/bin:/bin"}
    env.update(extra or {})
    adapter = SqlServerAdapter(
        fake,  # type: ignore[arg-type]
        env.get("DBMON_MSSQL_SQLCMD_PATH", sqlcmd),
        version=version,
        local_root=str(tmp_path / "share"),
        min_artifact_bytes=1,
        environ=env,
    )
    adapter.default_folder = FOLDER
    return adapter


def server(version: str = "2022") -> DatabaseServer:
    return DatabaseServer(
        name="mssql-main",
        engine=Engine.SQLSERVER,
        version=version,
        host="mssql.example.com",
        port=1433,
        database="appdb",
    )


def credential() -> DatabaseCredential:
    return DatabaseCredential(username="dbmon_backup", password=PASSWORD)


@pytest.fixture
def fake(tmp_path: Path) -> FakeSqlcmd:
    (tmp_path / "share").mkdir()
    return FakeSqlcmd(tmp_path / "share")


def test_connect_test_shows_the_version_and_the_family(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    message = adapter.connect_test(server(), credential())
    assert "Microsoft SQL Server 2022" in message
    assert "family 2022" in message
    assert adapter.detected_version == "16.0.1000.6"
    assert PASSWORD not in message


def test_backup_kinds_are_full_differential_and_log(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    keys = [kind.key for kind in adapter.backup_kinds()]
    assert keys == ["full", "differential", "transaction_log"]
    for kind in adapter.backup_kinds():
        assert "chain" in kind.description.lower()


def test_detect_version_reads_the_product_version(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    assert adapter.detect_version() == "2022"


def test_full_backup_writes_one_file_and_verifies_it(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    adapter.restore_folder = FOLDER
    artifact = adapter.backup_with_options(
        server(), credential(), tmp_path / "work", options=BackupOptions()
    )
    assert artifact.path.suffix == ".bak"
    assert artifact.engine is Engine.SQLSERVER
    assert artifact.details is not None
    assert artifact.details["kind"] == "full"
    assert artifact.details["verify"] == "ok"
    assert artifact.details["compression"] is True
    assert artifact.details["stats_percent"] == 100
    assert artifact.details["server_file"].startswith(FOLDER)
    backup = next(call[-1] for call in fake.calls if call[-1].startswith("BACKUP"))
    assert "BACKUP DATABASE [appdb] TO DISK = N'" in backup
    assert "WITH CHECKSUM" in backup
    assert "COMPRESSION" in backup
    assert "STATS = 10" in backup
    assert any(call[-1].startswith("RESTORE VERIFYONLY") for call in fake.calls)


def test_differential_backup_uses_the_differential_option(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    adapter.backup_with_options(
        server(),
        credential(),
        tmp_path / "work",
        options=BackupOptions(backup_kind="differential"),
    )
    backup = next(call[-1] for call in fake.calls if call[-1].startswith("BACKUP"))
    assert "DIFFERENTIAL" in backup
    assert "BACKUP DATABASE [appdb]" in backup


def test_transaction_log_backup_uses_backup_log_and_trn(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    artifact = adapter.backup_with_options(
        server(),
        credential(),
        tmp_path / "work",
        options=BackupOptions(backup_kind="transaction_log"),
    )
    backup = next(call[-1] for call in fake.calls if call[-1].startswith("BACKUP"))
    assert backup.startswith("BACKUP LOG [appdb]")
    assert artifact.path.suffix == ".trn"
    assert artifact.details is not None
    assert artifact.details["kind"] == "transaction_log"


def test_express_edition_gets_no_compression(tmp_path) -> None:
    fake = FakeSqlcmd(tmp_path / "share", edition=(15, "Express Edition (64-bit)"))
    adapter = make_adapter(tmp_path, fake)
    adapter.backup(server("2019"), credential(), tmp_path / "work")
    backup = next(call[-1] for call in fake.calls if call[-1].startswith("BACKUP"))
    assert "COMPRESSION" not in backup


def test_compression_rules_by_edition() -> None:
    assert compression_allowed(16, "Enterprise Edition (64-bit)")
    assert compression_allowed(13, "Standard Edition (64-bit)")
    assert not compression_allowed(12, "Standard Edition (64-bit)")
    assert not compression_allowed(16, "Express Edition (64-bit)")


def test_a_failed_verify_stops_the_backup(tmp_path) -> None:
    fake = FakeSqlcmd(tmp_path / "share", verify_exit=1, stderr="Msg 3203: Read on disk failed")
    adapter = make_adapter(tmp_path, fake)
    with pytest.raises(DbmonError, match="RESTORE VERIFYONLY failed"):
        adapter.backup(server(), credential(), tmp_path / "work")


def test_a_failed_backup_reports_the_sqlcmd_error(tmp_path) -> None:
    fake = FakeSqlcmd(
        tmp_path / "share", backup_exit=1, stderr="Msg 3201: Cannot open backup device"
    )
    adapter = make_adapter(tmp_path, fake)
    with pytest.raises(SqlServerFailed, match="Msg 3201"):
        adapter.backup(server(), credential(), tmp_path / "work")


def test_a_missing_binary_names_sqlcmd_and_the_setting(tmp_path) -> None:
    fake = FakeSqlcmd(tmp_path / "share")
    adapter = SqlServerAdapter(fake, "", version="2022")  # type: ignore[arg-type]
    with pytest.raises(SqlcmdMissing) as caught:
        adapter.connect_test(server(), credential())
    message = str(caught.value)
    assert "'sqlcmd'" in message
    assert "DBMON_MSSQL_SQLCMD_PATH" in message
    assert PASSWORD not in message
    report = adapter.check_location(server(), credential(), FOLDER)
    assert report.ok is False
    assert "sqlcmd" in report.message


def test_read_only_family_refuses_a_backup(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake, version="2012")
    with pytest.raises(DbmonError, match="read-only"):
        adapter.backup(server("2012"), credential(), tmp_path / "work")
    assert fake.calls == []


def test_folder_check_ok(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    report = adapter.check_location(server(), credential(), FOLDER)
    assert report.ok, report.message
    assert report.path == FOLDER
    assert report.free_bytes == 20480 * 1024 * 1024
    assert "can write" in report.message
    assert PASSWORD not in report.message


def test_folder_check_missing_folder(tmp_path) -> None:
    fake = FakeSqlcmd(
        tmp_path / "share", check_output=f"{FOLDER_TOKEN}0|0\n{WRITE_TOKEN}0|\n"
    )
    adapter = make_adapter(tmp_path, fake)
    report = adapter.check_location(server(), credential(), FOLDER)
    assert report.ok is False
    assert "does not exist on the SQL Server" in report.message
    assert "create it" in report.message


def test_folder_check_not_a_folder(tmp_path) -> None:
    fake = FakeSqlcmd(tmp_path / "share", check_output=f"{FOLDER_TOKEN}1|0\n{WRITE_TOKEN}1|")
    adapter = make_adapter(tmp_path, fake)
    report = adapter.check_location(server(), credential(), FOLDER)
    assert report.ok is False
    assert "is a file, not a folder" in report.message


def test_folder_check_no_write_permission(tmp_path) -> None:
    fake = FakeSqlcmd(
        tmp_path / "share",
        check_output=f"{FOLDER_TOKEN}1|1\n{WRITE_TOKEN}0|Access is denied.\n",
    )
    adapter = make_adapter(tmp_path, fake)
    report = adapter.check_location(server(), credential(), FOLDER)
    assert report.ok is False
    assert "service account cannot write" in report.message
    assert "Access is denied" in report.message


def test_folder_check_low_space(tmp_path) -> None:
    fake = FakeSqlcmd(
        tmp_path / "share",
        check_output=f"{FOLDER_TOKEN}1|1\n{WRITE_TOKEN}1|\n{DRIVE_TOKEN}D|100\n",
    )
    adapter = make_adapter(tmp_path, fake)
    report = adapter.check_location(server(), credential(), FOLDER)
    assert report.ok is False
    assert "only 100.0 MiB free" in report.message


def test_folder_check_needs_an_absolute_path(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    report = adapter.check_location(server(), credential(), "Backups\\DBMON")
    assert report.ok is False
    assert "not an absolute Windows path" in report.message
    assert fake.calls == []


def test_folder_name_helpers() -> None:
    folder, problem = normalize_folder("D:\\Backups\\DBMON\\")
    assert folder == "D:\\Backups\\DBMON" and problem == ""
    assert normalize_folder("\\\\srv\\share\\dbmon")[1] == ""
    assert normalize_folder("")[1]
    assert parse_rows("a|b\n\nnoise\nc|d") == [["a", "b"], ["c", "d"]]


def test_run_backup_refuses_before_the_backup_when_the_check_fails(tmp_path) -> None:
    fake = FakeSqlcmd(
        tmp_path / "share", check_output=f"{FOLDER_TOKEN}0|0\n{WRITE_TOKEN}0|\n"
    )
    adapter = make_adapter(tmp_path, fake)
    job = BackupJobSpec(
        name="nightly-mssql",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target=str(tmp_path / "backups"),
        oracle_directory=FOLDER,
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
    assert "does not exist on the SQL Server" in outcome.error
    assert not any(call[-1].startswith("BACKUP") for call in fake.calls)


def test_run_backup_stores_the_sqlserver_file(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    job = BackupJobSpec(
        name="nightly-mssql",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target=str(tmp_path / "backups"),
        oracle_directory=FOLDER,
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
    assert outcome.details is not None
    assert '"verify": "ok"' in outcome.details


def test_restore_uses_move_for_every_file(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    adapter.restore_folder = FOLDER
    artifact = adapter.backup(server(), credential(), tmp_path / "work")
    target = DatabaseServer(
        name="mssql-main",
        engine=Engine.SQLSERVER,
        version="2022",
        host="mssql.example.com",
        port=1433,
        database="dbmon_verify_abc123",
        is_scratch=True,
    )
    outcome = adapter.restore(artifact.path, target, credential())
    restore = next(
        call[-1] for call in fake.calls if call[-1].startswith("RESTORE DATABASE")
    )
    assert "MOVE N'App' TO N'" in restore
    assert "MOVE N'App_log' TO N'" in restore
    assert "REPLACE" in restore
    assert outcome.database == "dbmon_verify_abc123"


def test_restore_refuses_a_non_scratch_name(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    adapter.restore_folder = FOLDER
    artifact = adapter.backup(server(), credential(), tmp_path / "work")
    with pytest.raises(DbmonError, match="scratch"):
        adapter.restore(artifact.path, server(), credential())


def test_drop_scratch_database_returns_a_result(tmp_path) -> None:
    fake = FakeSqlcmd(tmp_path / "share", drop_exit=1, stderr="Msg 3702: cannot drop")
    adapter = make_adapter(tmp_path, fake)
    ok, note = adapter.drop_scratch_database(server(), credential(), "dbmon_verify_abc")
    assert ok is False
    assert "Msg 3702" in note
    ok, note = adapter.drop_scratch_database(server(), credential(), "public")
    assert ok is False and "dbmon_verify_" in note


def test_fingerprint_reads_tables_and_objects(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    result = adapter.fingerprint(server(), credential())
    assert [table.table for table in result.tables] == ["APP.ORDERS", "APP.NOTES"]
    assert result.tables[0].row_count == 3
    assert result.tables[0].checksum == "12345"
    assert any(item.object_type == "USER_TABLE" for item in result.objects)


def test_verify_reports_size_and_hash(tmp_path, fake) -> None:
    adapter = make_adapter(tmp_path, fake)
    artifact = adapter.backup(server(), credential(), tmp_path / "work")
    report = adapter.verify(artifact.path, HealthRules(minimum_size_bytes=1))
    assert report.size_bytes == artifact.size_bytes
    assert report.sha256 == artifact.sha256


def test_the_password_never_reaches_argv_the_archive_or_an_error(tmp_path) -> None:
    fake = FakeSqlcmd(tmp_path / "share")
    adapter = make_adapter(tmp_path, fake)
    artifact = adapter.backup(server(), credential(), tmp_path / "work")
    adapter.fingerprint(server(), credential())
    adapter.check_location(server(), credential(), FOLDER)
    for call in fake.calls:
        assert PASSWORD not in " ".join(call)
    assert PASSWORD.encode() not in artifact.path.read_bytes()
    env = fake.envs[0] or {}
    assert env["SQLCMDPASSWORD"] == PASSWORD

    failing = FakeSqlcmd(
        tmp_path / "share2",
        backup_exit=1,
        stderr=f"Msg 3201: login failed for password {PASSWORD}",
    )
    bad = make_adapter(tmp_path, failing)
    with pytest.raises(SqlServerFailed) as caught:
        bad.backup(server(), credential(), tmp_path / "work2")
    assert PASSWORD not in str(caught.value)
    assert PASSWORD not in " ".join(failing.calls[0])


# --- API ------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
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
        database_url=f"sqlite:///{tmp_path / 'mssql.db'}",
        secret_key=key,
        field_key=key,
        min_artifact_bytes=1,
        _env_file=None,
    )
    app = create_app(settings)
    monkeypatch.setattr(
        jobs_router,
        "build_adapter",
        lambda _row, _settings: type(
            "Stub",
            (),
            {
                "check_location": lambda self, _server, _credential, _folder: LocationReport(
                    ok=True,
                    message="The folder D:\\Backups\\DBMON exists.",
                    path=_folder,
                    free_bytes=1024,
                )
            },
        )(),
    )
    with TestClient(app) as test_client:
        seed_admin(create_db_engine(settings.database_url))
        login(test_client)
        yield test_client


def add_server(client) -> int:
    response = client.post(
        "/api/servers",
        json={
            "name": "mssql-main",
            "engine": "sqlserver",
            "version": "2022",
            "host": "mssql.example.com",
            "port": 1433,
            "database": "appdb",
            "username": "dbmon_backup",
            "password": "not-a-real-password",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["engine"] == "sqlserver"
    assert body["version_label"] == "SQL Server 2022"
    return body["id"]


def job_payload(server_id: int, folder: str | None) -> dict:
    return {
        "name": "nightly-mssql",
        "server_id": server_id,
        "backup_kind": "full",
        "schedule_cron": "0 2 * * *",
        "timezone": "UTC",
        "storage_target": "/tmp/mssql-backups",
        "oracle_directory": folder,
    }


def test_a_sqlserver_job_needs_the_folder(client) -> None:
    server_id = add_server(client)
    response = client.post("/api/jobs", json=job_payload(server_id, None))
    assert response.status_code == 400
    assert "backup folder" in response.json()["errors"]["oracle_directory"]
    bad = client.post("/api/jobs", json=job_payload(server_id, "relative\\path"))
    assert bad.status_code == 400
    good = client.post("/api/jobs", json=job_payload(server_id, FOLDER))
    assert good.status_code == 201, good.text
    assert good.json()["oracle_directory"] == FOLDER


def test_sqlserver_kinds_and_location_check(client) -> None:
    server_id = add_server(client)
    kinds = client.get("/api/jobs/kinds?engine=sqlserver").json()
    assert [item["key"] for item in kinds] == ["full", "differential", "transaction_log"]
    check = client.post(
        "/api/jobs/location/check", json={"server_id": server_id, "directory": FOLDER}
    )
    assert check.status_code == 200
    assert check.json()["ok"] is True
    compatibility = client.get("/api/sqlserver/compatibility").json()
    assert compatibility and compatibility[0]["family"] == "2022"
    assert "BACKUP DATABASE" in compatibility[0]["min_privileges"][1]


class FakeServiceAdapter:
    """A SQL Server adapter with no server behind it, for the restore test."""

    engine = "sqlserver"

    def __init__(self, *, drop_ok: bool = True) -> None:
        self.drop_ok = drop_ok
        self.restore_folder = ""
        self.folder = ""
        self.restored: tuple[str, bool, str] | None = None
        self.dropped: list[str] = []

    def restore(self, artifact, target, credential):
        self.folder = self.restore_folder
        self.restored = (target.database, target.is_scratch, Path(artifact).name)

    def fingerprint(self, server, credential, *, database=None):
        from app.core.fingerprint import SourceFingerprint, TableFingerprint

        return SourceFingerprint(tables=(TableFingerprint("APP.ORDERS", 3, "12345"),))

    def drop_scratch_database(self, server, credential, name):
        self.dropped.append(name)
        return self.drop_ok, "" if self.drop_ok else "Msg 3702: cannot drop database"


@pytest.fixture
def restore_env(tmp_path: Path, monkeypatch):
    from datetime import UTC, datetime

    from app.adapters.storage.local import LocalStorageAdapter
    from app.config import Settings
    from app.core.domain import BackupJobSpec, DatabaseCredential, DatabaseServer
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
        database_url=f"sqlite:///{tmp_path / 'mssql-restore.db'}",
        secret_key=key,
        field_key=key,
        workdir=str(tmp_path / "work"),
        min_artifact_bytes=1,
        _env_file=None,
    )
    engine = create_db_engine(settings.database_url)
    create_tables(engine)
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1)
    source_file = tmp_path / "nightly.bak"
    source_file.write_bytes(b"BAK" + b"r" * 2048)
    stored = storage.put(source_file, "nightly.bak")
    now = datetime.now(UTC)
    source = SourceFingerprint(tables=(TableFingerprint("APP.ORDERS", 3, "12345"),))
    with Session(engine) as session:
        server_row = Server(
            name="mssql-main",
            engine="sqlserver",
            version="2022",
            host="mssql.example.com",
            port=1433,
            database="appdb",
        )
        session.add(server_row)
        session.commit()
        session.refresh(server_row)
        job = BackupJob(
            name="nightly-mssql",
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
        artifact_name="nightly.bak",
        engine="sqlserver",
        engine_version="2022",
        server_id=1,
        job_id=job_id,
        run_id=run_id,
        started_at=now,
        finished_at=now,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        destination=storage.target,
        tool_version="16.0.1000.6",
        fingerprint=source,
    )
    write_manifest(storage, manifest)
    execution = JobExecution(
        job=BackupJobSpec(
            name="nightly-mssql",
            server_id=1,
            schedule_cron="0 2 * * *",
            storage_target=storage.target,
            oracle_directory=FOLDER,
        ),
        server=DatabaseServer(
            name="mssql-main",
            engine=Engine.SQLSERVER,
            version="2022",
            host="mssql.example.com",
            port=1433,
            database="appdb",
        ),
        credential=DatabaseCredential("dbmon_backup", PASSWORD),
        adapter=None,  # type: ignore[arg-type]
        storage=storage,
        remote=None,
    )
    return settings, engine, storage, job_id, run_id, execution


def test_restore_test_restores_on_the_same_server_and_drops_it(restore_env) -> None:
    from app.models import BackupJob, BackupRun
    from app.services.restore_test import run_restore_test
    from sqlmodel import Session

    settings, engine, _storage, job_id, run_id, execution = restore_env
    adapter = FakeServiceAdapter()
    execution = type(execution)(
        job=execution.job,
        server=execution.server,
        credential=execution.credential,
        adapter=adapter,  # type: ignore[arg-type]
        storage=execution.storage,
        remote=None,
    )
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run_row = session.get(BackupRun, run_id)
        assert job is not None and run_row is not None
        result = run_restore_test(
            session=session, run=run_row, job=job, execution=execution, settings=settings
        )
    assert result.status == "passed", result.detail
    assert adapter.folder == FOLDER
    assert adapter.restored is not None
    assert adapter.restored[1] is True
    assert adapter.restored[0].startswith("dbmon_verify_")
    assert adapter.dropped == [adapter.restored[0]]


def test_a_failed_drop_is_loud_in_the_run_record(restore_env) -> None:
    from app.models import BackupJob, BackupRun
    from app.services.restore_test import run_restore_test
    from sqlmodel import Session

    settings, engine, _storage, job_id, run_id, execution = restore_env
    adapter = FakeServiceAdapter(drop_ok=False)
    execution = type(execution)(
        job=execution.job,
        server=execution.server,
        credential=execution.credential,
        adapter=adapter,  # type: ignore[arg-type]
        storage=execution.storage,
        remote=None,
    )
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run_row = session.get(BackupRun, run_id)
        assert job is not None and run_row is not None
        result = run_restore_test(
            session=session, run=run_row, job=job, execution=execution, settings=settings
        )
        assert result.status == "failed"
        assert result.detail.startswith("CLEANUP FAILED")
        assert run_row.restore_test_error is not None
        assert "CLEANUP FAILED" in run_row.restore_test_error


def test_a_broken_log_chain_refuses_the_run(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from app.db import create_db_engine, create_tables
    from app.models import BackupJob, BackupRun, Server
    from app.services.chains import chain_problem
    from sqlmodel import Session

    engine = create_db_engine(f"sqlite:///{tmp_path / 'chain.db'}")
    create_tables(engine)
    with Session(engine) as session:
        server_row = Server(
            name="mssql-main",
            engine="sqlserver",
            version="2022",
            host="h",
            port=1433,
            database="appdb",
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
        log_job = BackupJob(
            name="logs",
            server_id=server_row.id or 0,
            backup_kind="transaction_log",
            parent_job_id=full.id,
            schedule_cron="0 * * * *",
            storage_target="/tmp/x",
        )
        session.add(log_job)
        session.commit()
        session.refresh(log_job)
        assert chain_problem(session, log_job) is None
        session.add(
            BackupRun(
                job_id=log_job.id or 0,
                status=RunStatus.FAILED.value,
                started_at=datetime.now(UTC),
            )
        )
        session.commit()
        problem = chain_problem(session, log_job)
    assert problem is not None
    assert "log chain is broken" in problem


def test_differential_needs_a_full_parent(client) -> None:
    server_id = add_server(client)
    payload = job_payload(server_id, FOLDER) | {
        "name": "nightly-diff",
        "backup_kind": "differential",
    }
    response = client.post("/api/jobs", json=payload)
    assert response.status_code == 400
    assert "parent_job_id" in response.json()["errors"]
