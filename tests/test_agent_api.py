"""Agent pairing, identity, scheduler exclusion and the report path."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.api.app import create_app
from app.config import Settings
from app.core.domain import DatabaseCredential
from app.core.enums import RunStatus
from app.db import create_db_engine, create_tables, session_factory
from app.models import Agent, BackupJob, BackupRun, Server
from app.services.agent_runner import validate_job
from app.services.manifests import build_manifest
from app.services.scheduler import SchedulerDaemon, SchedulerOptions
from app.services.secrets import SecretCipher, save_credential
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import login, seed_admin

AGENT_VERSION = "0.2.0"


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'agents.db'}",
        secret_key=key,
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
            session.refresh(server)
            secret = save_credential(
                session,
                SecretCipher(key),
                "server:pg-main",
                DatabaseCredential("backup", "db-password"),
            )
            server.credential_ref = secret.id
            session.add(server)
            session.commit()
            server_id = server.id or 0
        test_client.server_id = server_id  # type: ignore[attr-defined]
        seed_admin(engine)
        login(test_client)
        yield test_client


def create_agent(client: TestClient, name: str = "site-a") -> dict:
    response = client.post("/api/agents", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def pair(client: TestClient, token: str) -> str:
    response = client.post(
        "/api/agent/pair", json={"token": token, "version": AGENT_VERSION}
    )
    assert response.status_code == 200, response.text
    return response.json()["credential"]


def auth(credential: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {credential}"}


def job_payload(client: TestClient, name: str, agent_id: int | None = None) -> dict:
    return {
        "name": name,
        "server_id": client.server_id,  # type: ignore[attr-defined]
        "agent_id": agent_id,
        "schedule_cron": "0 2 * * *",
        "timezone": "Asia/Tehran",
        "storage_target": str(client.tmp_path / "backups"),  # type: ignore[attr-defined]
        "retention_days": 30,
        "retention_copies": 7,
        "keep_daily": 7,
        "keep_weekly": 4,
        "keep_monthly": 12,
        "enabled": True,
    }


def create_job(client: TestClient, name: str, agent_id: int | None = None) -> dict:
    response = client.post("/api/jobs", json=job_payload(client, name, agent_id))
    assert response.status_code == 201, response.text
    return response.json()


def test_pairing_is_single_use_and_the_token_is_shown_once(client: TestClient) -> None:
    created = create_agent(client)
    assert created["token"].startswith("dbmon_pair_")
    assert created["paired"] is False
    assert "token" not in client.get("/api/agents").json()[0]

    credential = pair(client, created["token"])
    assert credential
    assert client.get("/api/agents").json()[0]["paired"] is True

    again = client.post(
        "/api/agent/pair", json={"token": created["token"], "version": AGENT_VERSION}
    )
    assert again.status_code == 400
    assert "not valid" in again.json()["detail"]


def test_expired_pairing_token_is_refused(client: TestClient) -> None:
    created = create_agent(client)
    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        agent = session.get(Agent, created["id"])
        assert agent is not None
        agent.pairing_expires_at = datetime.now(UTC) - timedelta(minutes=1)
        session.add(agent)
        session.commit()
    response = client.post(
        "/api/agent/pair", json={"token": created["token"], "version": AGENT_VERSION}
    )
    assert response.status_code == 400
    assert "expired" in response.json()["detail"]


def test_revoked_agent_is_refused_on_the_next_poll(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"])
    assert client.get("/api/agent/jobs", headers=auth(credential)).status_code == 200

    revoked = client.post(f"/api/agents/{created['id']}/revoke")
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] is True
    refused = client.get("/api/agent/jobs", headers=auth(credential))
    assert refused.status_code == 401


def test_an_agent_sees_only_its_own_jobs(client: TestClient) -> None:
    first = create_agent(client, "site-a")
    second = create_agent(client, "site-b")
    first_credential = pair(client, first["token"])
    second_credential = pair(client, second["token"])
    first_job = create_job(client, "nightly-a", first["id"])
    second_job = create_job(client, "nightly-b", second["id"])

    first_seen = client.get("/api/agent/jobs", headers=auth(first_credential)).json()
    second_seen = client.get("/api/agent/jobs", headers=auth(second_credential)).json()
    assert [job["job_id"] for job in first_seen] == [first_job["id"]]
    assert [job["job_id"] for job in second_seen] == [second_job["id"]]
    assert first_seen[0]["password"] == "db-password"

    stolen = client.post(
        "/api/agent/runs",
        json={"job_id": second_job["id"]},
        headers=auth(first_credential),
    )
    assert stolen.status_code == 404
    assert client.get("/api/agent/jobs").status_code == 401


def test_scheduler_skips_a_job_assigned_to_an_agent(client: TestClient) -> None:
    created = create_agent(client)
    job = create_job(client, "nightly-agent", created["id"])
    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        row = session.get(BackupJob, job["id"])
        assert row is not None
        row.created_at = datetime(2025, 12, 31, tzinfo=UTC)
        session.add(row)
        session.commit()

    now = datetime(2026, 1, 1, 22, 30, tzinfo=UTC)
    daemon = SchedulerDaemon(
        session_factory(engine),
        client.app.state.settings,
        options=SchedulerOptions(owner="test", interval_seconds=30),
        clock=lambda: now,
    )
    report = daemon.tick(now)
    assert report.runs == []
    with Session(engine) as session:
        assert session.exec(select(BackupRun)).first() is None


def test_run_now_refuses_an_agent_job(client: TestClient) -> None:
    created = create_agent(client)
    job = create_job(client, "nightly-agent", created["id"])
    response = client.post(f"/api/jobs/{job['id']}/run")
    assert response.status_code == 409
    assert "agent" in response.json()["errors"]["job"]


def test_report_updates_the_run_and_checks_the_manifest(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"])
    job = create_job(client, "nightly-a", created["id"])

    started = client.post(
        "/api/agent/runs", json={"job_id": job["id"]}, headers=auth(credential)
    )
    assert started.status_code == 200, started.text
    run_id = started.json()["run_id"]

    moment = datetime.now(UTC)
    manifest = build_manifest(
        artifact_name="nightly.dump",
        engine="postgresql",
        engine_version="16",
        server_id=1,
        job_id=job["id"],
        run_id=run_id,
        started_at=moment,
        finished_at=moment,
        size_bytes=4096,
        sha256="a" * 64,
        destination="/var/lib/dbmon/backups",
        tool_version="16.3",
    )
    payload = {
        "run_id": run_id,
        "status": "verified",
        "size_bytes": 4096,
        "sha256": "a" * 64,
        "artifact_path": "/var/lib/dbmon/backups/nightly.dump",
        "manifest_path": "/var/lib/dbmon/backups/nightly.dump.dbmon.json",
        "log_path": "/var/lib/dbmon/logs/nightly.log",
        "manifest": manifest.to_dict(),
    }
    reported = client.post("/api/agent/report", json=payload, headers=auth(credential))
    assert reported.status_code == 200, reported.text

    run = client.get("/api/runs").json()[0]
    assert run["status"] == RunStatus.VERIFIED.value
    assert run["sha256"] == "a" * 64
    assert run["size_bytes"] == 4096
    assert run["job_name"] == "nightly-a"

    wrong = dict(payload, manifest=dict(payload["manifest"] or {}, run_id=run_id + 1))
    refused = client.post("/api/agent/report", json=wrong, headers=auth(credential))
    assert refused.status_code == 400
    assert "manifest" in refused.json()["errors"]


def test_report_validation_and_wrong_agent_are_refused(client: TestClient) -> None:
    created = create_agent(client, "site-a")
    other = create_agent(client, "site-b")
    credential = pair(client, created["token"])
    other_credential = pair(client, other["token"])
    job = create_job(client, "nightly-a", created["id"])
    started = client.post(
        "/api/agent/runs", json={"job_id": job["id"]}, headers=auth(credential)
    )
    run_id = started.json()["run_id"]

    bad_sha = client.post(
        "/api/agent/report",
        json={"run_id": run_id, "status": "verified", "sha256": "short"},
        headers=auth(credential),
    )
    assert bad_sha.status_code == 422

    stolen = client.post(
        "/api/agent/report",
        json={"run_id": run_id, "status": "failed", "error": "x"},
        headers=auth(other_credential),
    )
    assert stolen.status_code == 404


def test_the_agent_validates_the_job_payload() -> None:
    with pytest.raises(ValueError):
        validate_job({"job_id": 1})
    with pytest.raises(ValueError):
        validate_job(
            {
                "job_id": 1,
                "name": "a",
                "storage_target": "/tmp",
                "engine": "postgresql",
                "engine_version": "16",
                "host": "127.0.0.1",
                "port": 70000,
                "database": "appdb",
                "username": "backup",
                "password": "x",
            }
        )


def test_a_revoked_agent_cannot_be_assigned(client: TestClient) -> None:
    created = create_agent(client)
    client.post(f"/api/agents/{created['id']}/revoke")
    response = client.post(
        "/api/jobs", json=job_payload(client, "nightly-x", created["id"])
    )
    assert response.status_code == 400
    assert "agent_id" in response.json()["errors"]
