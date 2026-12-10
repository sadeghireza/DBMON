"""FastAPI read-only endpoint tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.api.app import create_app
from app.config import Settings
from app.db import create_db_engine
from app.models import BackupJob, BackupRun, Server
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.conftest import login, seed_admin


@pytest.fixture
def client(tmp_path: Path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'api.db'}",
        secret_key=SecretCipher.generate_key(),
        _env_file=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        engine = create_db_engine(settings.database_url)
        with Session(engine) as session:
            server = Server(
                name="pg-test",
                engine="postgresql",
                version="16",
                host="127.0.0.1",
                port=5432,
                database="appdb",
            )
            session.add(server)
            session.commit()
            session.refresh(server)
            job = BackupJob(
                name="nightly",
                server_id=server.id or 0,
                schedule_cron="0 2 * * *",
                storage_target="./backups",
            )
            session.add(job)
            session.commit()
            session.refresh(job)
            session.add(
                BackupRun(
                    job_id=job.id or 0,
                    status="verified",
                    size_bytes=4096,
                    sha256="a" * 64,
                )
            )
            session.commit()
        seed_admin(engine)
        login(test_client)
        yield test_client


def test_health_endpoint(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"


def test_list_servers_hides_credentials(client: TestClient) -> None:
    response = client.get("/api/servers")
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["name"] == "pg-test"
    assert "credential_ref" not in body[0]


def test_list_runs_returns_newest_first(client: TestClient) -> None:
    response = client.get("/api/runs")
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["status"] == "verified"
    assert body[0]["sha256"] == "a" * 64


def test_list_runs_filters_by_status(client: TestClient) -> None:
    assert client.get("/api/runs?status=failed").json() == []
    assert len(client.get("/api/runs?status=verified").json()) == 1
