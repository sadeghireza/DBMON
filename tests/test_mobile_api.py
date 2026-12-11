"""Phone app tests: PWA files, read-only enforcement, SSE and subscriptions."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.api.app import create_app
from app.config import Settings
from app.db import create_db_engine
from app.models import AlertDelivery, AuditLog, BackupJob, BackupRun, PushSubscription, Server
from app.services.push import generate_vapid_keys
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import ADMIN_PASSWORD, ADMIN_USERNAME, login, seed_admin


def mobile_settings(tmp_path: Path) -> Settings:
    public, private = generate_vapid_keys()
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'mobile.db'}",
        secret_key=SecretCipher.generate_key(),
        vapid_public_key=public,
        vapid_private_key=private,
        _env_file=None,
    )


def seed_data(engine) -> None:
    """One server, one job, one failed run and one alert."""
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
            storage_target="./backups",
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        run = BackupRun(
            job_id=job.id or 0,
            status="failed",
            error="pg_dump exited with code 1",
            started_at=datetime.now(UTC),
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        session.add(
            AlertDelivery(
                channel="telegram",
                kind="backup_failed",
                run_id=run.id or 0,
                detail="pg_dump exited with code 1",
                status="sent",
            )
        )
        session.commit()


@pytest.fixture
def app_client(tmp_path: Path):
    settings = mobile_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        engine = create_db_engine(settings.database_url)
        seed_admin(engine)
        seed_data(engine)
        client.app.state.test_engine = engine
        yield client


def mobile_login(client: TestClient) -> None:
    """Sign in the way the phone app does."""
    response = client.post(
        "/api/auth/login",
        json={
            "username": ADMIN_USERNAME,
            "password": ADMIN_PASSWORD,
            "device_name": "Pixel 7",
        },
        headers={"X-DBMON-Client": "mobile"},
    )
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]


def test_manifest_icons_and_service_worker_are_served(app_client: TestClient) -> None:
    manifest = app_client.get("/m/manifest.webmanifest")
    assert manifest.status_code == 200
    body = manifest.json()
    assert body["short_name"] == "DBMON"
    assert body["display"] == "standalone"
    assert {icon["sizes"] for icon in body["icons"]} >= {"192x192", "512x512"}
    assert body["theme_color"] and body["background_color"]

    worker = app_client.get("/m/sw.js")
    assert worker.status_code == 200
    assert "text/javascript" in worker.headers["content-type"]
    assert worker.headers["service-worker-allowed"] == "/m/"
    assert "/m/api/" in worker.text

    icon = app_client.get("/m/icons/icon-192.png")
    assert icon.status_code == 200
    assert icon.headers["content-type"] == "image/png"
    assert icon.content.startswith(b"\x89PNG")


def test_mobile_session_reads_the_api(app_client: TestClient) -> None:
    mobile_login(app_client)
    overview = app_client.get("/m/api/overview")
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["jobs"][0]["name"] == "nightly"
    assert body["jobs"][0]["last_status"] == "failed"
    assert body["failed_24h"] == 1
    assert body["destinations"] == []

    alerts = app_client.get("/m/api/alerts")
    assert alerts.status_code == 200
    assert alerts.json()[0]["kind"] == "backup_failed"

    detail = app_client.get(f"/m/api/jobs/{body['jobs'][0]['id']}")
    assert detail.status_code == 200
    assert detail.json()["runs"][0]["error"] == "pg_dump exited with code 1"


def test_mobile_session_write_is_refused_and_audited(app_client: TestClient) -> None:
    mobile_login(app_client)
    refused = app_client.post(
        "/api/servers",
        json={
            "name": "other",
            "engine": "postgresql",
            "version": "16",
            "host": "127.0.0.1",
            "port": 5432,
            "database": "x",
            "username": "u",
            "password": "p",
        },
    )
    assert refused.status_code == 403
    assert "read-only" in refused.json()["detail"]

    # A mobile session may not read panel endpoints either.
    assert app_client.get("/api/stats/dashboard").status_code == 403

    engine = app_client.app.state.test_engine
    with Session(engine) as session:
        rows = session.exec(select(AuditLog).where(AuditLog.action == "refused")).all()
    assert any(row.entity_name == "/api/servers" for row in rows)


def test_panel_session_still_writes(tmp_path: Path) -> None:
    settings = mobile_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        seed_admin(create_db_engine(settings.database_url))
        login(client)
        assert client.get("/api/stats/dashboard").status_code == 200


def test_sse_sends_a_new_alert(app_client: TestClient) -> None:
    mobile_login(app_client)
    engine = app_client.app.state.test_engine
    with app_client.stream("GET", "/m/api/events") as response:
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]
        lines = response.iter_lines()
        assert next(lines).startswith("retry")

        with Session(engine) as session:
            run = session.exec(select(BackupRun)).first()
            session.add(
                AlertDelivery(
                    channel="email",
                    kind="restore_test_failed",
                    run_id=run.id or 0,
                    detail="the restore test failed",
                    status="sent",
                )
            )
            session.commit()

        payload = None
        for line in lines:
            if line.startswith("data: "):
                payload = json.loads(line[6:])
                break
        assert payload is not None
        assert payload["kind"] == "restore_test_failed"
        assert payload["job"] == "nightly"
        assert "text" in payload and "time" in payload


def test_push_subscription_is_stored(app_client: TestClient) -> None:
    mobile_login(app_client)
    endpoint = "https://push.example.com/send/abc123"
    saved = app_client.post(
        "/m/api/push/subscribe",
        json={
            "endpoint": endpoint,
            "p256dh": "B" * 87,
            "auth": "C" * 22,
            "device": "Pixel 7",
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["ok"] is True

    engine = app_client.app.state.test_engine
    with Session(engine) as session:
        row = session.exec(
            select(PushSubscription).where(PushSubscription.endpoint == endpoint)
        ).first()
    assert row is not None
    assert row.device == "Pixel 7"
    assert row.user_id

    removed = app_client.post("/m/api/push/unsubscribe", json={"endpoint": endpoint})
    assert removed.json()["ok"] is True
    with Session(engine) as session:
        assert session.exec(select(PushSubscription)).first() is None


def test_push_key_and_status(app_client: TestClient) -> None:
    mobile_login(app_client)
    key = app_client.get("/m/api/push/key").json()
    assert key["configured"] is True
    assert key["public_key"]
    status = app_client.get("/m/api/push/status").json()
    assert status == {"configured": True, "subscriptions": 0}
