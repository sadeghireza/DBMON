"""Job create, edit, delete, preview, run-now and history endpoint tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.storage.local import LocalStorageAdapter
from app.api.app import create_app
from app.config import Settings
from app.core.enums import RunStatus
from app.db import create_db_engine, create_tables, session_factory
from app.models import BackupRun, Server
from app.services.locks import JobLockManager
from app.services.scheduler import SchedulerDaemon, SchedulerOptions
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import login, seed_admin, write_test_manifest


@pytest.fixture
def client(tmp_path: Path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'jobs.db'}",
        secret_key=SecretCipher.generate_key(),
        workdir=str(tmp_path / "work"),
        log_dir=str(tmp_path / "logs"),
        _env_file=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        test_client.tmp_path = tmp_path  # type: ignore[attr-defined]
        engine = create_db_engine(settings.database_url)
        create_tables(engine)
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
        seed_admin(engine)
        login(test_client)
        yield test_client


def payload(**overrides) -> dict:
    data = {
        "name": "nightly",
        "server_id": 1,
        "schedule_cron": "0 2 * * *",
        "timezone": "Asia/Tehran",
        "storage_target": "/var/lib/dbmon/backups",
        "remote_destination_id": None,
        "retention_days": 30,
        "retention_copies": 7,
        "keep_daily": 7,
        "keep_weekly": 4,
        "keep_monthly": 12,
        "enabled": True,
    }
    data.update(overrides)
    return data


def test_create_read_and_edit_a_job(client: TestClient) -> None:
    created = client.post("/api/jobs", json=payload())
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "nightly"
    assert body["server_name"] == "pg-main"
    assert body["server_database"] == "appdb"
    assert body["schedule_cron"] == "0 2 * * *"
    assert client.get("/api/jobs").json()[0]["id"] == body["id"]

    edited = client.put(
        f"/api/jobs/{body['id']}",
        json=payload(name="nightly-2", schedule_cron="30 3 * * *", retention_days=14),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["name"] == "nightly-2"
    assert edited.json()["schedule_cron"] == "30 3 * * *"
    assert edited.json()["retention_days"] == 14


def test_bad_cron_is_refused_and_not_saved(client: TestClient) -> None:
    created = client.post("/api/jobs", json=payload()).json()
    response = client.put(
        f"/api/jobs/{created['id']}", json=payload(schedule_cron="not a cron")
    )
    assert response.status_code == 400
    assert "schedule_cron" in response.json()["errors"]
    listed = client.get("/api/jobs").json()[0]
    assert listed["schedule_cron"] == "0 2 * * *"

    refused = client.post("/api/jobs", json=payload(name="bad", schedule_cron="60 * * * *"))
    assert refused.status_code == 400
    assert "schedule_cron" in refused.json()["errors"]
    assert len(client.get("/api/jobs").json()) == 1


def test_duplicate_name_and_unknown_server_are_field_errors(client: TestClient) -> None:
    client.post("/api/jobs", json=payload())
    duplicate = client.post("/api/jobs", json=payload())
    assert duplicate.status_code == 400
    assert "name" in duplicate.json()["errors"]

    missing = client.post("/api/jobs", json=payload(name="other", server_id=99))
    assert missing.status_code == 400
    assert "server_id" in missing.json()["errors"]


def test_preview_returns_three_runs_and_refuses_a_bad_cron(client: TestClient) -> None:
    response = client.get("/api/jobs/preview", params={"cron": "0 2 * * *", "timezone": "UTC"})
    assert response.status_code == 200, response.text
    runs = response.json()["next_runs"]
    assert len(runs) == 3
    assert runs == sorted(runs)
    assert all("02:00:00" in item or "T02:00" in item for item in runs)

    bad = client.get("/api/jobs/preview", params={"cron": "0 2 * *"})
    assert bad.status_code == 400
    assert "cron" in bad.json()["detail"].lower()


def test_delete_job_refuses_when_runs_exist(client: TestClient) -> None:
    created = client.post("/api/jobs", json=payload()).json()
    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        session.add(
            BackupRun(
                job_id=created["id"],
                status=RunStatus.VERIFIED.value,
                started_at=datetime.now(UTC),
            )
        )
        session.commit()
    refused = client.delete(f"/api/jobs/{created['id']}")
    assert refused.status_code == 409
    assert "runs" in refused.json()["errors"]["job"]

    second = client.post("/api/jobs", json=payload(name="weekly")).json()
    assert client.delete(f"/api/jobs/{second['id']}").status_code == 204
    assert [row["name"] for row in client.get("/api/jobs").json()] == ["nightly"]


def test_disabled_job_does_not_run(client: TestClient) -> None:
    client.post("/api/jobs", json=payload(enabled=False))
    engine = create_db_engine(client.app.state.settings.database_url)
    settings = client.app.state.settings
    daemon = SchedulerDaemon(
        session_factory(engine),
        settings,
        options=SchedulerOptions(owner="test", interval_seconds=30),
        clock=lambda: datetime(2026, 1, 1, 22, 30, tzinfo=UTC),
    )
    report = daemon.tick(datetime(2026, 1, 1, 22, 30, tzinfo=UTC))
    assert report.runs == []
    with Session(engine) as session:
        assert session.exec(select(BackupRun)).first() is None


def test_run_now_is_refused_while_the_lock_is_held(client: TestClient) -> None:
    created = client.post("/api/jobs", json=payload()).json()
    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        assert JobLockManager(session).acquire(created["id"], "other-process")
    response = client.post(f"/api/jobs/{created['id']}/run")
    assert response.status_code == 409
    assert "already running" in response.json()["errors"]["job"]


def test_history_lists_job_name_and_detail_reads_the_manifest(client: TestClient) -> None:
    tmp_path: Path = client.tmp_path  # type: ignore[attr-defined]
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1)
    created = client.post("/api/jobs", json=payload(storage_target=str(storage.root))).json()
    artifact = tmp_path / "nightly.dump"
    artifact.write_bytes(b"PGDMP" + b"x" * 100)
    stored = storage.put(artifact, "nightly.dump")
    write_test_manifest(
        storage,
        "nightly.dump",
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        job_id=created["id"],
        run_id=1,
    )
    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        run = BackupRun(
            job_id=created["id"],
            status=RunStatus.VERIFIED.value,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            artifact_path=stored.artifact_path,
            manifest_path=stored.manifest_path,
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        run_id = run.id or 0

    listed = client.get("/api/runs")
    assert listed.status_code == 200
    assert listed.json()[0]["job_name"] == "nightly"

    detail = client.get(f"/api/runs/{run_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["job_name"] == "nightly"
    assert body["manifest"]["artifact_name"] == "nightly.dump"
    assert body["manifest_error"] is None

    assert client.get("/api/runs/9999").status_code == 404
