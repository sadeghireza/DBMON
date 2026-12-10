"""Settings API tests: servers, destinations, jobs and run checks."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.hashing import sha256_file
from app.adapters.storage.local import LocalStorageAdapter
from app.adapters.storage.sftp import SftpStorageAdapter
from app.api.app import create_app
from app.api.routers import destinations as destinations_router
from app.config import Settings
from app.core.artifact_manifest import manifest_name
from app.core.domain import BackupArtifact
from app.core.enums import Engine
from app.core.errors import StorageError
from app.db import create_db_engine
from app.models import BackupJob, BackupRun, Server
from app.services.destinations import probe_destination
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlmodel import Session

from tests.conftest import login, seed_admin, write_test_manifest
from tests.test_remote_adapters import FakeSftp

PASSWORD = "secret-password-value"
SECRET_KEY = "secret-key-value"


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'settings.db'}",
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


def server_payload(**overrides) -> dict:
    payload = {
        "name": "pg-main",
        "engine": "postgresql",
        "version": "16",
        "host": "db.example.com",
        "port": 5432,
        "database": "appdb",
        "username": "backup",
        "password": PASSWORD,
        "tool_path": "/usr/lib/postgresql/16/bin/pg_dump",
        "sslmode": "require",
        "is_scratch": False,
        "enabled": True,
    }
    payload.update(overrides)
    return payload


def destination_payload(**overrides) -> dict:
    payload = {
        "name": "backup-vps",
        "kind": "sftp",
        "path": "/var/backups/dbmon",
        "host": "backup.example.com",
        "port": 22,
        "username": "dbmon",
        "key_file": "/etc/dbmon/id_ed25519",
        "host_key_fingerprint": "SHA256:abc",
        "secret": SECRET_KEY,
    }
    payload.update(overrides)
    return payload


def test_create_server_never_returns_the_password(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        response = client.post("/api/servers", json=server_payload())
    assert response.status_code == 201
    assert PASSWORD not in response.text
    body = response.json()
    assert body["password_set"] is True
    assert body["username"] == "backup"
    assert body["tool_path"].endswith("pg_dump")
    assert body["sslmode"] == "require"
    assert "credential_ref" not in body
    assert PASSWORD not in caplog.text


def test_update_server_keeps_the_stored_password(client: TestClient) -> None:
    created = client.post("/api/servers", json=server_payload()).json()
    payload = server_payload(host="db2.example.com")
    payload.pop("password")
    response = client.put(f"/api/servers/{created['id']}", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["host"] == "db2.example.com"
    assert body["password_set"] is True
    assert PASSWORD not in response.text


def test_duplicate_server_name_is_a_field_error(client: TestClient) -> None:
    client.post("/api/servers", json=server_payload())
    response = client.post("/api/servers", json=server_payload())
    assert response.status_code == 409
    assert "name" in response.json()["errors"]


def test_delete_server_refused_while_a_job_uses_it(client: TestClient) -> None:
    server = client.post("/api/servers", json=server_payload()).json()
    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        session.add(
            BackupJob(
                name="nightly",
                server_id=server["id"],
                schedule_cron="0 2 * * *",
                storage_target="./backups",
            )
        )
        session.commit()
    response = client.delete(f"/api/servers/{server['id']}")
    assert response.status_code == 409
    assert "nightly" in response.json()["errors"]["server"]

    with Session(engine) as session:
        session.exec(delete(BackupJob))  # type: ignore[arg-type]
        session.commit()
    assert client.delete(f"/api/servers/{server['id']}").status_code == 204
    assert client.get("/api/servers").json() == []


def test_create_destination_hides_the_secret(client: TestClient) -> None:
    response = client.post("/api/destinations", json=destination_payload())
    assert response.status_code == 201
    body = response.json()
    assert body["secret_set"] is True
    assert SECRET_KEY not in response.text
    assert "secret" not in body
    listed = client.get("/api/destinations")
    assert SECRET_KEY not in listed.text
    assert listed.json()[0]["host"] == "backup.example.com"


def test_destination_validation_is_per_field(client: TestClient) -> None:
    no_host = client.post("/api/destinations", json=destination_payload(host=""))
    assert no_host.status_code == 400
    assert "host" in no_host.json()["errors"]

    no_path = client.post(
        "/api/destinations", json=destination_payload(name="local-one", kind="local", path="")
    )
    assert no_path.status_code == 400
    assert "path" in no_path.json()["errors"]

    no_secret = client.post("/api/destinations", json=destination_payload(secret=None))
    assert no_secret.status_code == 400
    assert "secret" in no_secret.json()["errors"]


def test_destination_test_connection_success(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    destination = client.post("/api/destinations", json=destination_payload()).json()
    probe_root = tmp_path / "probe"
    monkeypatch.setattr(
        destinations_router,
        "build_probe_storage",
        lambda session, row, settings: LocalStorageAdapter(probe_root, min_size_bytes=1),
    )
    response = client.post(f"/api/destinations/{destination['id']}/test")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert "read and deleted" in body["message"]
    assert list(probe_root.iterdir()) == []


def test_destination_test_connection_failure(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    destination = client.post("/api/destinations", json=destination_payload()).json()

    class Broken(LocalStorageAdapter):
        def put(self, source: Path, name: str):
            raise StorageError("connection refused")

    monkeypatch.setattr(
        destinations_router,
        "build_probe_storage",
        lambda session, row, settings: Broken(tmp_path / "probe", min_size_bytes=1),
    )
    response = client.post(f"/api/destinations/{destination['id']}/test")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert "StorageError" in body["message"]


def test_sftp_probe_uses_a_fake_client() -> None:
    fake = FakeSftp()
    adapter = SftpStorageAdapter(
        host="backup.example.com",
        remote_path="/var/backups/dbmon",
        username="dbmon",
        password=PASSWORD,
        client_factory=lambda: fake,
        min_size_bytes=1,
    )
    ok, message = probe_destination(adapter)
    assert ok is True, message
    assert "read and deleted" in message
    assert fake.files == {}

    class Unreachable(FakeSftp):
        def put(self, localpath: str, remotepath: str) -> object:
            raise OSError("no route to host")

    failed, failure_message = probe_destination(
        SftpStorageAdapter(
            host="backup.example.com",
            remote_path="/x",
            client_factory=Unreachable,
            min_size_bytes=1,
        )
    )
    assert failed is False
    assert "Probe failed" in failure_message


def test_job_remote_destination_and_delete_refusal(client: TestClient) -> None:
    server = client.post("/api/servers", json=server_payload()).json()
    destination = client.post("/api/destinations", json=destination_payload()).json()
    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        job = BackupJob(
            name="nightly",
            server_id=server["id"],
            schedule_cron="0 2 * * *",
            storage_target="./backups",
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        job_id = job.id or 0

    response = client.put(
        f"/api/jobs/{job_id}/remote", json={"remote_destination_id": destination["id"]}
    )
    assert response.status_code == 200
    assert client.get("/api/jobs").json()[0]["remote_destination_id"] == destination["id"]

    refused = client.delete(f"/api/destinations/{destination['id']}")
    assert refused.status_code == 409
    assert "nightly" in refused.json()["errors"]["destination"]

    cleared = client.put(f"/api/jobs/{job_id}/remote", json={"remote_destination_id": None})
    assert cleared.status_code == 200
    assert client.delete(f"/api/destinations/{destination['id']}").status_code == 204


def test_run_checks_reports_local_and_manifest(client: TestClient) -> None:
    tmp_path: Path = client.tmp_path  # type: ignore[attr-defined]
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=10)
    data = b"PGDMP" + b"c" * 2048
    source = tmp_path / "appdb.dump"
    source.write_bytes(data)
    artifact = BackupArtifact(
        path=source,
        size_bytes=len(data),
        sha256=sha256_file(source),
        engine=Engine.POSTGRESQL,
        database="appdb",
        created_at=datetime.now(UTC),
    )
    stored = storage.store(artifact, "nightly-appdb.dump")
    write_test_manifest(
        storage,
        "nightly-appdb.dump",
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
    )
    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        server = Server(
            name="pg-local",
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
            storage_target=str(storage.root),
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        run = BackupRun(
            job_id=job.id or 0,
            status="verified",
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

    body = client.get(f"/api/runs/{run_id}/checks").json()
    assert body["local"] == "ok"
    assert body["manifest"] == "ok"
    assert body["remote"] == "not set"

    Path(stored.artifact_path).write_bytes(b"X" * len(data))
    broken = client.get(f"/api/runs/{run_id}/checks").json()
    assert broken["local"] == "bad"
    assert broken["manifest"] == "bad"

    (storage.root / manifest_name("nightly-appdb.dump")).unlink()
    missing = client.get(f"/api/runs/{run_id}/checks").json()
    assert missing["manifest"] == "missing"


def test_telegram_settings_are_write_only(
    client: TestClient, monkeypatch
) -> None:
    from app.api.routers import alert_settings as alert_router

    response = client.put(
        "/api/settings/telegram",
        json={"bot_token": "123:bot-token-value", "chat_id": "998877", "enabled": True},
    )
    assert response.status_code == 200
    assert "bot-token-value" not in response.text
    assert "998877" not in response.text
    assert response.json()["configured"] is True

    read = client.get("/api/settings/telegram")
    assert "bot-token-value" not in read.text
    assert "998877" not in read.text
    assert read.json()["configured"] is True

    monkeypatch.setattr(
        alert_router, "send_test_message", lambda session: (True, "Test message sent.")
    )
    tested = client.post("/api/settings/telegram/test")
    assert tested.status_code == 200
    assert tested.json() == {"ok": True, "message": "Test message sent."}


def test_destination_response_has_no_password_key(client: TestClient) -> None:
    body = client.post("/api/destinations", json=destination_payload()).json()
    assert "password" not in body
    assert "secret" not in body
    assert json.dumps(body).find(SECRET_KEY) == -1
