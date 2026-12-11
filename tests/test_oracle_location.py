"""Backup location on the target server: job value, check and audit."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.adapters.base import LocationReport
from app.adapters.oracle_location import human_bytes, normalize_name
from app.adapters.storage.local import LocalStorageAdapter
from app.api.app import create_app
from app.api.routers import jobs as jobs_router
from app.config import Settings
from app.core.domain import BackupJobSpec, BackupOptions
from app.core.enums import RunStatus
from app.db import create_db_engine
from app.models import AuditLog
from app.services.backup import run_backup
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import login, seed_admin
from tests.test_oracle_adapter import FakeRunner, FakeSession, credential, make_adapter, server

DIRECTORY_OK = "The directory DATA_PUMP_DIR points to {path}, the account can read and write it."


class DirectorySession(FakeSession):
    """Answers the ALL_DIRECTORIES and privilege queries."""

    def __init__(
        self,
        *,
        path: str = "",
        exists: bool = True,
        user_privs: tuple[str, ...] = ("READ", "WRITE"),
        role_privs: tuple[str, ...] = (),
    ) -> None:
        super().__init__()
        self.path = path
        self.exists = exists
        self.user_privs = user_privs
        self.role_privs = role_privs

    def query(self, sql: str) -> list[tuple[object, ...]]:
        self.statements.append(sql)
        if "all_directories" in sql:
            return [(self.path,)] if self.exists else []
        if "user_tab_privs" in sql:
            return [(item,) for item in self.user_privs]
        if "role_tab_privs" in sql:
            return [(item,) for item in self.role_privs]
        return super().query(sql)


def oracle_adapter(tmp_path: Path, session: DirectorySession, runner: FakeRunner | None = None):
    return make_adapter(
        tmp_path, runner or FakeRunner(tmp_path / "dumps"), session=session
    )


def plain_sentence(message: str) -> bool:
    """A failure message must be short prose, not a class dump."""
    return "Traceback" not in message and "Error(" not in message and len(message) > 20


def test_check_location_ok_reports_path_and_free_space(tmp_path: Path) -> None:
    dumps = tmp_path / "dumps"
    dumps.mkdir(parents=True, exist_ok=True)
    adapter = oracle_adapter(tmp_path, DirectorySession(path=str(dumps)))
    report = adapter.check_location(server(), credential(), "DATA_PUMP_DIR")
    assert report.ok, report.message
    assert report.path == str(dumps)
    assert report.free_bytes and report.free_bytes > 0
    assert plain_sentence(report.message)


def test_check_location_missing_directory(tmp_path: Path) -> None:
    adapter = oracle_adapter(tmp_path, DirectorySession(exists=False))
    report = adapter.check_location(server(), credential(), "ORA_DUMP")
    assert not report.ok
    assert "ORA_DUMP does not exist" in report.message
    assert "CREATE DIRECTORY" in report.message
    assert plain_sentence(report.message)


def test_check_location_missing_read_write_privilege(tmp_path: Path) -> None:
    dumps = tmp_path / "dumps"
    adapter = oracle_adapter(
        tmp_path, DirectorySession(path=str(dumps), user_privs=("READ",))
    )
    report = adapter.check_location(server(), credential(), "DATA_PUMP_DIR")
    assert not report.ok
    assert "no WRITE on directory DATA_PUMP_DIR" in report.message
    assert "GRANT WRITE ON DIRECTORY DATA_PUMP_DIR TO DBMON_BACKUP" in report.message
    assert plain_sentence(report.message)


def test_a_role_grant_counts_for_the_privilege_check(tmp_path: Path) -> None:
    dumps = tmp_path / "dumps"
    dumps.mkdir(parents=True, exist_ok=True)
    adapter = oracle_adapter(
        tmp_path,
        DirectorySession(path=str(dumps), user_privs=(), role_privs=("READ", "WRITE")),
    )
    report = adapter.check_location(server(), credential(), "DATA_PUMP_DIR")
    assert report.ok, report.message


def test_check_location_path_missing_on_the_dbmn_host(tmp_path: Path) -> None:
    adapter = oracle_adapter(tmp_path, DirectorySession(path="/nope/not-here"))
    report = adapter.check_location(server(), credential(), "DATA_PUMP_DIR")
    assert not report.ok
    assert "not a directory on the DBMON host" in report.message


def test_invalid_directory_name_gets_a_plain_message(tmp_path: Path) -> None:
    adapter = oracle_adapter(tmp_path, DirectorySession())
    report = adapter.check_location(server(), credential(), "bad name; drop")
    assert not report.ok
    assert "not valid" in report.message
    assert plain_sentence(report.message)


def test_normalize_name_and_human_bytes() -> None:
    assert normalize_name("data_pump_dir") == ("DATA_PUMP_DIR", "")
    assert normalize_name("")[1]
    assert human_bytes(2048) == "2.0 KiB"


def test_backup_uses_the_job_directory_over_the_environment_default(tmp_path: Path) -> None:
    dumps = tmp_path / "dumps"
    dumps.mkdir(parents=True, exist_ok=True)
    runner = FakeRunner(dumps)
    session = DirectorySession(path=str(dumps))
    adapter = make_adapter(tmp_path, runner, session=session)
    artifact = adapter.backup_with_options(
        server(),
        credential(),
        tmp_path,
        options=BackupOptions(target_directory="JOB_DPUMP", target_prefix="nightly"),
    )
    body = runner.parfiles[0]
    assert "DIRECTORY=JOB_DPUMP" in body
    assert "DUMPFILE=dbmon_nightly_" in body
    assert artifact.details is not None
    assert artifact.details["directory"] == "JOB_DPUMP"
    assert any("SELECT directory_path FROM all_directories" in item for item in session.statements)


def test_backup_without_a_job_directory_uses_the_environment_default(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps")
    adapter = make_adapter(tmp_path, runner, session=DirectorySession(exists=False))
    adapter.backup(server(), credential(), tmp_path)
    body = runner.parfiles[0]
    assert "DIRECTORY=DATA_PUMP_DIR" in body


def test_run_backup_refuses_before_expdp_when_the_check_fails(tmp_path: Path) -> None:
    runner = FakeRunner(tmp_path / "dumps")
    adapter = make_adapter(tmp_path, runner, session=DirectorySession(exists=False))
    job = BackupJobSpec(
        name="nightly",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target=str(tmp_path / "backups"),
        oracle_directory="ORA_DUMP",
    )
    log_path = tmp_path / "run.log"
    outcome = run_backup(
        job,
        server(),
        credential(),
        adapter,
        LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1),
        tmp_path / "work",
        log_path,
    )
    assert outcome.status is RunStatus.FAILED
    assert outcome.error is not None
    assert "ORA_DUMP does not exist" in outcome.error
    assert "CREATE DIRECTORY" in outcome.error
    assert runner.calls == []
    assert "location check failed" in log_path.read_text(encoding="utf-8")


def test_run_backup_runs_when_the_check_passes(tmp_path: Path) -> None:
    dumps = tmp_path / "dumps"
    dumps.mkdir(parents=True, exist_ok=True)
    runner = FakeRunner(dumps)
    adapter = make_adapter(tmp_path, runner, session=DirectorySession(path=str(dumps)))
    job = BackupJobSpec(
        name="nightly",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target=str(tmp_path / "backups"),
        oracle_directory="DATA_PUMP_DIR",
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
    assert runner.calls
    assert "DIRECTORY=DATA_PUMP_DIR" in runner.parfiles[0]


# --- API ------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'location.db'}",
        secret_key=key,
        field_key=key,
        min_artifact_bytes=1,
        _env_file=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        test_client.tmp_path = tmp_path  # type: ignore[attr-defined]
        seed_admin(create_db_engine(settings.database_url))
        login(test_client)
        yield test_client


def oracle_server(client) -> int:
    response = client.post(
        "/api/servers",
        json={
            "name": "ora-main",
            "engine": "oracle",
            "version": "19c",
            "host": "ora.example.com",
            "port": 1521,
            "database": "ORCLPDB1",
            "username": "dbmon_backup",
            "password": "not-a-real-password",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def job_payload(server_id: int, directory: str | None, **extra) -> dict:
    payload = {
        "name": f"nightly-{directory or 'none'}".lower(),
        "server_id": server_id,
        "backup_kind": "full",
        "schedule_cron": "0 2 * * *",
        "timezone": "UTC",
        "storage_target": str(extra.pop("storage_target", "/tmp/dbmon-location-test")),
        "oracle_directory": directory,
    }
    payload.update(extra)
    return payload


def test_an_oracle_job_requires_a_directory(client) -> None:
    server_id = oracle_server(client)
    response = client.post("/api/jobs", json=job_payload(server_id, None))
    assert response.status_code == 400, response.text
    assert "oracle_directory" in response.json()["errors"]


def test_the_location_change_is_audited(client) -> None:
    server_id = oracle_server(client)
    created = client.post("/api/jobs", json=job_payload(server_id, "DATA_PUMP_DIR"))
    assert created.status_code == 201, created.text
    job = created.json()
    assert job["oracle_directory"] == "DATA_PUMP_DIR"
    updated = client.put(
        f"/api/jobs/{job['id']}",
        json=job_payload(server_id, "ORA_DUMP", name=job["name"]),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["oracle_directory"] == "ORA_DUMP"
    with Session(client.app.state.engine) as session:
        rows = session.exec(
            select(AuditLog).where(
                AuditLog.entity_type == "job",
                AuditLog.field_name == "oracle_directory",
            )
        ).all()
    assert rows
    assert rows[-1].old_value == "DATA_PUMP_DIR"
    assert rows[-1].new_value == "ORA_DUMP"


def test_location_check_endpoint_shows_one_plain_sentence(client, monkeypatch) -> None:
    server_id = oracle_server(client)

    class StubAdapter:
        def check_location(self, server, credential, directory):
            return LocationReport(
                ok=False,
                message=(
                    f"The directory {directory} does not exist for this account, so "
                    "create it with CREATE DIRECTORY or pick another one."
                ),
            )

    monkeypatch.setattr(jobs_router, "build_adapter", lambda _row, _settings: StubAdapter())
    response = client.post(
        "/api/jobs/location/check", json={"server_id": server_id, "directory": "ORA_DUMP"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["message"].startswith("The directory ORA_DUMP does not exist")
    assert "Traceback" not in body["message"]


def test_postgres_job_has_no_location_and_no_path_needed(client) -> None:
    created = client.post(
        "/api/servers",
        json={
            "name": "pg-main",
            "engine": "postgresql",
            "version": "16",
            "host": "db.example.com",
            "port": 5432,
            "database": "appdb",
            "username": "backup",
            "password": "not-a-real-password",
        },
    )
    assert created.status_code == 201, created.text
    server_id = created.json()["id"]
    job = client.post("/api/jobs", json=job_payload(server_id, None, storage_target="/tmp/pg"))
    assert job.status_code == 201, job.text
    assert job.json()["oracle_directory"] is None
    check = client.post("/api/jobs/location/check", json={"server_id": server_id})
    assert check.status_code == 200
    assert check.json()["ok"] is True
    assert "DBMON storage" in check.json()["message"]
