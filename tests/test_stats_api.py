"""Dashboard aggregate endpoint tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.api.app import create_app
from app.config import Settings
from app.db import create_db_engine, create_tables
from app.models import BackupJob, BackupRun, Server
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.conftest import login, seed_admin


@pytest.fixture
def client(tmp_path: Path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'stats.db'}",
        secret_key=SecretCipher.generate_key(),
        workdir=str(tmp_path / "work"),
        log_dir=str(tmp_path / "logs"),
        _env_file=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        engine = create_db_engine(settings.database_url)
        create_tables(engine)
        now = datetime.now(UTC)
        with Session(engine) as session:
            server = Server(
                name="pg-main",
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
                storage_target="/var/lib/dbmon/backups",
            )
            session.add(job)
            session.commit()
            session.refresh(job)
            session.add(
                BackupRun(
                    job_id=job.id or 0,
                    status="verified",
                    started_at=now - timedelta(minutes=10),
                    finished_at=now - timedelta(minutes=8),
                    size_bytes=1000,
                )
            )
            session.add(
                BackupRun(
                    job_id=job.id or 0,
                    status="failed",
                    started_at=now - timedelta(days=1),
                    finished_at=now - timedelta(days=1),
                    error="dump failed",
                )
            )
            session.add(
                BackupRun(
                    job_id=job.id or 0,
                    status="verified",
                    started_at=now - timedelta(days=3),
                    finished_at=now - timedelta(days=3),
                    size_bytes=600,
                )
            )
            session.commit()
        seed_admin(engine)
        login(test_client)
        yield test_client


def test_dashboard_returns_kpis_series_board_and_recent(client: TestClient) -> None:
    response = client.get("/api/stats/dashboard")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["kpis"]["runs_today"] == 1
    assert body["kpis"]["success_rate_7d"] == 66.7
    assert body["kpis"]["total_size_bytes"] == 1000
    assert body["kpis"]["last_failure_job"] == "nightly"
    assert body["kpis"]["last_failure_at"] is not None

    assert len(body["runs_series"]) == 14
    assert body["runs_series"][-1]["succeeded"] == 1
    assert len(body["size_series"]) == 30
    assert body["size_series"][-1]["size_bytes"] == 1000
    assert body["size_series"][-2]["size_bytes"] == 600

    assert body["servers"][0]["name"] == "pg-main"
    assert body["servers"][0]["jobs"][0]["last_status"] == "verified"
    assert body["servers"][0]["jobs"][0]["next_run_at"]

    assert [row["status"] for row in body["recent_runs"]] == [
        "verified",
        "failed",
        "verified",
    ]


def test_dashboard_does_not_leak_without_a_session(tmp_path: Path) -> None:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'anon.db'}",
        secret_key=SecretCipher.generate_key(),
        workdir=str(tmp_path / "work"),
        log_dir=str(tmp_path / "logs"),
        _env_file=None,
    )
    with TestClient(create_app(settings)) as anon:
        assert anon.get("/api/stats/dashboard").status_code == 401
