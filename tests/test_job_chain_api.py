"""Job kind, chain, duplicate and artifact inventory endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.api.app import create_app
from app.config import Settings
from app.core.enums import RunStatus
from app.db import create_db_engine, create_tables
from app.models import BackupJob, BackupRun, Server
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.conftest import login, seed_admin


@pytest.fixture
def client(tmp_path: Path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'chain.db'}",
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
            session.add(
                Server(
                    name="pg-main",
                    engine="postgresql",
                    version="16",
                    host="127.0.0.1",
                    port=5432,
                    database="appdb",
                )
            )
            session.commit()
        seed_admin(engine)
        login(test_client)
        yield test_client


def payload(**overrides) -> dict:
    data = {
        "name": "nightly",
        "server_id": 1,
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
    data.update(overrides)
    return data


def test_kinds_follow_the_engine(client: TestClient) -> None:
    rows = client.get("/api/jobs/kinds", params={"engine": "postgresql"}).json()
    keys = {row["key"] for row in rows}
    assert {"full", "directory", "schema", "base", "wal"} <= keys
    assert next(row for row in rows if row["key"] == "wal")["requires_full"] is True

    oracle = client.get("/api/jobs/kinds", params={"engine": "oracle"}).json()
    assert {row["key"] for row in oracle} >= {"level0", "level1", "archivelog"}


def test_a_chain_piece_without_a_parent_will_not_run(client: TestClient) -> None:
    engine = create_db_engine(f"sqlite:///{client.tmp_path / 'chain.db'}")  # type: ignore[attr-defined]
    with Session(engine) as session:
        job = BackupJob(
            name="diff",
            server_id=1,
            schedule_cron="0 3 * * *",
            storage_target="/var/lib/dbmon/backups",
            backup_kind="differential",
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        job_id = job.id or 0
    body = next(row for row in client.get("/api/jobs").json() if row["id"] == job_id)
    assert body["runnable"] is False
    assert body["chain_reason"]

    refused = client.post(f"/api/jobs/{job_id}/run")
    assert refused.status_code == 409
    assert "job" in refused.json()["errors"]


def test_duplicate_makes_a_disabled_draft(client: TestClient) -> None:
    job = client.post("/api/jobs", json=payload()).json()
    copy = client.post(f"/api/jobs/{job['id']}/duplicate")
    assert copy.status_code == 201, copy.text
    assert copy.json()["id"] != job["id"]
    assert copy.json()["enabled"] is False
    assert "copy" in copy.json()["name"]


def test_validate_reports_overlap_and_schedule_builder_preview(client: TestClient) -> None:
    client.post("/api/jobs", json=payload())
    result = client.post("/api/jobs/validate", json=payload(name="second"))
    assert result.status_code == 200, result.text
    assert result.json()["ok"] is False
    assert "schedule_cron" in result.json()["errors"]

    preview = client.get(
        "/api/jobs/preview", params={"cron": "0 2 * * *", "timezone": "UTC", "count": 5}
    )
    assert preview.status_code == 200
    assert len(preview.json()["next_runs"]) == 5


def test_artifact_inventory_and_hold(client: TestClient) -> None:
    job = client.post("/api/jobs", json=payload()).json()
    engine = create_db_engine(f"sqlite:///{client.tmp_path / 'chain.db'}")  # type: ignore[attr-defined]
    with Session(engine) as session:
        session.add(
            BackupRun(
                job_id=job["id"],
                status=RunStatus.VERIFIED.value,
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
                size_bytes=128,
                sha256="a" * 64,
                artifact_path="/var/lib/dbmon/backups/nightly.dump",
            )
        )
        session.commit()
    rows = client.get("/api/artifacts").json()
    assert len(rows) == 1
    assert rows[0]["job_name"] == "nightly"
    assert rows[0]["state"] == "verified"

    held = client.post(f"/api/artifacts/{rows[0]['run_id']}/hold", json={"held": True})
    assert held.status_code == 200, held.text
    assert held.json()["held"] is True
    assert held.json()["state"] == "held"
