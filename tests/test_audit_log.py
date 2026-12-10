"""Field-level audit rows and secret masking in the API."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.api.app import create_app
from app.config import Settings
from app.db import create_db_engine, create_tables
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient

from tests.conftest import login, seed_admin


@pytest.fixture
def client(tmp_path: Path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'audit.db'}",
        secret_key=SecretCipher.generate_key(),
        workdir=str(tmp_path / "work"),
        log_dir=str(tmp_path / "logs"),
        _env_file=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        engine = create_db_engine(settings.database_url)
        create_tables(engine)
        seed_admin(engine)
        login(test_client)
        yield test_client


def server_payload() -> dict:
    return {
        "name": "pg-main",
        "engine": "postgresql",
        "version": "16",
        "host": "127.0.0.1",
        "port": 5432,
        "database": "appdb",
        "username": "backup",
        "password": "super-secret-value",
    }


def job_payload(server_id: int) -> dict:
    return {
        "name": "nightly",
        "server_id": server_id,
        "schedule_cron": "0 2 * * *",
        "timezone": "UTC",
        "storage_target": "/var/lib/dbmon/backups",
        "retention_days": 30,
        "retention_copies": 7,
        "keep_daily": 7,
        "keep_weekly": 4,
        "keep_monthly": 12,
        "enabled": True,
    }


def audit_rows(client: TestClient, **params) -> list[dict]:
    response = client.get("/api/audit", params={"page_size": 200, **params})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_server_secret_is_not_returned_and_audit_is_masked(client: TestClient) -> None:
    created = client.post("/api/servers", json=server_payload())
    assert created.status_code == 201, created.text
    assert "password" not in created.json()
    assert "super-secret-value" not in created.text

    rows = audit_rows(client, entity_type="server")
    assert rows
    password = [row for row in rows if row["field_name"] == "password"]
    assert password
    assert password[0]["new_value"] == "••••"
    assert "super-secret-value" not in str(rows)


def test_one_audit_row_for_each_changed_job_field(client: TestClient) -> None:
    server = client.post("/api/servers", json=server_payload()).json()
    created = client.post("/api/jobs", json=job_payload(server["id"]))
    assert created.status_code == 201, created.text
    job = created.json()
    edited = client.put(
        f"/api/jobs/{job['id']}",
        json=job_payload(server["id"])
        | {"schedule_cron": "30 3 * * *", "retention_days": 14},
    )
    assert edited.status_code == 200, edited.text

    rows = audit_rows(client, entity_type="job", action="update")
    fields = {row["field_name"] for row in rows}
    assert {"schedule_cron", "retention_days"} <= fields
    assert all(row["entity_name"] == "nightly" for row in rows)
    cron = next(row for row in rows if row["field_name"] == "schedule_cron")
    assert cron["old_value"] == "0 2 * * *"


def test_settings_change_writes_audit_rows(client: TestClient) -> None:
    response = client.put(
        "/api/settings/email",
        json={
            "host": "smtp.example.com",
            "port": 587,
            "username": "mailer",
            "password": "smtp-secret-value",
            "from_address": "dbmon@example.com",
            "to_address": "ops@example.com",
            "use_tls": True,
            "enabled": True,
        },
    )
    assert response.status_code == 200, response.text
    rows = audit_rows(client, entity_type="notification channel", entity_name="email")
    fields = {row["field_name"] for row in rows}
    assert {"host", "password"} <= fields
    password = next(row for row in rows if row["field_name"] == "password")
    assert password["new_value"] == "••••"
    assert "smtp-secret-value" not in str(rows)


def test_failed_login_and_csv_export(client: TestClient) -> None:
    client.headers.pop("X-CSRF-Token", None)
    client.cookies.clear()
    failed = client.post(
        "/api/auth/login", json={"username": "operator", "password": "wrong-password"}
    )
    assert failed.status_code == 401

    login(client)
    rows = audit_rows(client, action="failed-login")
    assert rows and rows[0]["entity_name"] == "operator"
    export = client.get("/api/audit/export.csv")
    assert export.status_code == 200
    assert "text/csv" in export.headers["content-type"]
    assert "old_value" in export.text
