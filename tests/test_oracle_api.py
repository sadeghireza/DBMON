"""Oracle rows in the panel API: compatibility table, server family, test button."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.api.app import create_app
from app.api.routers import servers as servers_router
from app.config import Settings
from app.core.domain import DatabaseCredential
from app.core.errors import DbmonError
from app.db import create_db_engine
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient

from tests.conftest import login, seed_admin


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'oracle-api.db'}",
        secret_key=key,
        min_artifact_bytes=1,
        _env_file=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        test_client.tmp_path = tmp_path  # type: ignore[attr-defined]
        seed_admin(create_db_engine(settings.database_url))
        login(test_client)
        yield test_client


def oracle_payload(**overrides) -> dict:
    payload = {
        "name": "ora-main",
        "engine": "oracle",
        "version": "19c",
        "host": "ora.example.com",
        "port": 1521,
        "database": "ORCLPDB1",
        "username": "dbmon_backup",
        "password": "not-a-real-password",
    }
    payload.update(overrides)
    return payload


def test_compatibility_table_is_served(client) -> None:
    response = client.get("/api/oracle/compatibility")
    assert response.status_code == 200, response.text
    rows = response.json()
    families = {row["family"] for row in rows}
    assert {"19c", "21c", "23ai", "11g", "12c"} <= families
    supported = next(row for row in rows if row["family"] == "19c")
    assert "expdp" in supported["datapump_client"]
    assert supported["min_privileges"]
    assert supported["not_supported"]


def test_server_row_shows_the_oracle_family(client) -> None:
    created = client.post("/api/servers", json=oracle_payload())
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["version_family"] == "19c"
    assert row["version_label"].startswith("Oracle 19c")
    assert row["write_support"] is True
    assert row["unsupported"]
    assert row["min_privileges"]


def test_read_only_family_is_flagged_in_the_panel(client) -> None:
    created = client.post("/api/servers", json=oracle_payload(name="ora-old", version="11g"))
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["write_support"] is False
    assert row["version_family"] == "11g"


def test_connect_test_stores_the_detected_version(client, monkeypatch) -> None:
    created = client.post("/api/servers", json=oracle_payload())
    server_id = created.json()["id"]

    detected = ".".join(["19", "0", "0", "0", "0"])

    class StubAdapter:
        engine = "oracle"
        detected_version = detected

        def connect_test(self, server, credential: DatabaseCredential) -> str:
            assert credential.username == "dbmon_backup"
            assert server.database == "ORCLPDB1"
            return f"Oracle Database 19c Enterprise Edition ({detected}) · family 19c"

    monkeypatch.setattr(
        servers_router, "build_adapter", lambda _row, _settings: StubAdapter()
    )
    result = client.post(f"/api/servers/{server_id}/test")
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["ok"] is True
    assert "Oracle Database 19c" in body["message"]
    listing = client.get("/api/servers").json()
    row = next(item for item in listing if item["id"] == server_id)
    assert row["detected_version"] == detected


def test_an_oracle_job_validates_and_saves(client) -> None:
    created = client.post("/api/servers", json=oracle_payload())
    server_id = created.json()["id"]
    kinds = client.get("/api/jobs/kinds?engine=oracle").json()
    assert any(item["key"] == "full" and item["implemented"] for item in kinds)
    jobs_dir = client.tmp_path / "backups"  # type: ignore[attr-defined]
    jobs_dir.mkdir(exist_ok=True)
    payload = {
        "name": "nightly-oracle",
        "server_id": server_id,
        "backup_kind": "full",
        "schedule_cron": "0 2 * * *",
        "timezone": "UTC",
        "storage_target": str(jobs_dir),
        "parallel_jobs": 2,
        "oracle_directory": "DATA_PUMP_DIR",
        "oracle_remap_schema": "DBMON_RESTORE",
        "oracle_remap_tablespace": "USERS:TESTDATA",
    }
    validation = client.post("/api/jobs/validate", json=payload)
    assert validation.status_code == 200, validation.text
    assert validation.json()["errors"] == {}
    saved = client.post("/api/jobs", json=payload)
    assert saved.status_code == 201, saved.text
    row = saved.json()
    assert row["oracle_remap_schema"] == "DBMON_RESTORE"
    assert row["oracle_remap_tablespace"] == "USERS:TESTDATA"
    assert row["kind_label"] == "Data Pump export"


def test_connect_test_reports_a_clear_failure(client, monkeypatch) -> None:
    created = client.post("/api/servers", json=oracle_payload())
    server_id = created.json()["id"]

    class StubAdapter:
        engine = "oracle"
        detected_version = ""

        def connect_test(self, server, credential) -> str:
            raise DbmonError("ORA-01017: invalid username/password; logon denied")

    monkeypatch.setattr(
        servers_router, "build_adapter", lambda _row, _settings: StubAdapter()
    )
    result = client.post(f"/api/servers/{server_id}/test")
    assert result.status_code == 200
    body = result.json()
    assert body["ok"] is False
    assert "ORA-01017" in body["message"]
    assert "not-a-real-password" not in body["message"]
