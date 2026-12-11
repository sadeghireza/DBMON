"""Agent enrolment, certificate pin, lease, resume upload and job validation.

The suite is offline: the server runs through TestClient, and the agent
transport is a fake callable that answers bytes.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from app.api.app import create_app
from app.config import Settings
from app.core.domain import DatabaseCredential
from app.db import create_db_engine, create_tables
from app.models import Server
from app.services.agent_client import (
    AgentClient,
    CertificateMismatch,
    backoff_delay,
)
from app.services.agent_runner import validate_job
from app.services.secrets import SecretCipher, save_credential
from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.conftest import login, seed_admin

AGENT_VERSION = "0.2.0"
PIN = "a" * 64


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'agent-site.db'}",
        secret_key=key,
        workdir=str(tmp_path / "work"),
        log_dir=str(tmp_path / "logs"),
        min_artifact_bytes=1,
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
            test_client.server_id = server.id or 0  # type: ignore[attr-defined]
        seed_admin(engine)
        login(test_client)
        yield test_client


def create_agent(client: TestClient, name: str = "site-a") -> dict:
    response = client.post("/api/agents", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def pair(client: TestClient, token: str, host: str = "db-host-1") -> str:
    response = client.post(
        "/api/agent/pair",
        json={"token": token, "version": AGENT_VERSION, "host_name": host},
    )
    assert response.status_code == 200, response.text
    return response.json()["credential"]


def auth(credential: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {credential}"}


def create_job(
    client: TestClient, agent_id: int, *, delivery: str = "local", name: str = "nightly-a"
) -> dict:
    payload = {
        "name": name,
        "server_id": client.server_id,  # type: ignore[attr-defined]
        "agent_id": agent_id,
        "schedule_cron": "0 2 * * *",
        "timezone": "Asia/Tehran",
        "storage_target": str(client.tmp_path / "backups"),  # type: ignore[attr-defined]
        "agent_delivery": delivery,
        "retention_days": 30,
        "retention_copies": 7,
        "keep_daily": 7,
        "keep_weekly": 4,
        "keep_monthly": 12,
        "enabled": True,
    }
    response = client.post("/api/jobs", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def start(client: TestClient, credential: str, job_id: int):
    return client.post(
        "/api/agent/runs", json={"job_id": job_id}, headers=auth(credential)
    )


# -- enrolment and identity -------------------------------------------------


def test_enrolment_stores_the_host_name_and_shows_it(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"], host="db-host-1")
    assert credential
    row = client.get("/api/agents").json()[0]
    assert row["paired"] is True
    assert row["host_name"] == "db-host-1"
    assert row["certificate_ok"] is None

    again = client.post(
        "/api/agent/pair",
        json={"token": created["token"], "version": AGENT_VERSION},
    )
    assert again.status_code == 400


def test_revocation_refuses_the_next_poll(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"])
    assert client.get("/api/agent/jobs", headers=auth(credential)).status_code == 200
    client.post(f"/api/agents/{created['id']}/revoke")
    assert client.get("/api/agent/jobs", headers=auth(credential)).status_code == 401


# -- certificate pin --------------------------------------------------------


def test_the_panel_tells_when_the_certificate_does_not_match(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"])
    client.post(f"/api/agents/{created['id']}/pin", json={"pin_sha256": PIN})
    client.get(
        "/api/agent/jobs",
        headers=auth(credential) | {"X-DBMON-TLS-Fingerprint": "b" * 64},
    )
    row = client.get("/api/agents").json()[0]
    assert row["pin_sha256"] == PIN
    assert row["tls_fingerprint"] == "b" * 64
    assert row["certificate_ok"] is False

    client.post(f"/api/agents/{created['id']}/pin", json={"pin_sha256": "b" * 64})
    row = client.get("/api/agents").json()[0]
    assert row["certificate_ok"] is True


def test_the_client_refuses_a_certificate_that_does_not_match_the_pin() -> None:
    def opener(request, timeout):
        return b"[]", "c" * 64

    client = AgentClient(
        "https://dbmon.example.com",
        "secret",
        pin_sha256="d" * 64,
        opener=opener,
    )
    with pytest.raises(CertificateMismatch) as caught:
        client.jobs()
    assert "does not match the pin" in str(caught.value)
    assert "secret" not in str(caught.value)

    good = AgentClient(
        "https://dbmon.example.com",
        "secret",
        pin_sha256="c" * 64,
        opener=opener,
    )
    assert good.jobs() == []
    assert good.peer_fingerprint == "c" * 64


def test_backoff_grows_and_stays_bounded() -> None:
    delays = [backoff_delay(attempt) for attempt in range(7)]
    assert delays[0] >= 5.0
    assert delays[2] > delays[0]
    assert max(delays) <= 300.0 * 1.2
    assert all(delay >= 5.0 for delay in delays)


# -- lease, stop and progress ----------------------------------------------


def test_a_live_lease_stops_a_second_run(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"])
    job = create_job(client, created["id"])
    first = start(client, credential, job["id"])
    assert first.status_code == 200, first.text
    assert first.json()["lease_seconds"] > 0
    second = start(client, credential, job["id"])
    assert second.status_code == 409
    assert "lease" in second.json()["errors"]["job"]

    reported = client.post(
        "/api/agent/report",
        json={"run_id": first.json()["run_id"], "status": "stopped"},
        headers=auth(credential),
    )
    assert reported.status_code == 200, reported.text
    again = start(client, credential, job["id"])
    assert again.status_code == 200


def test_progress_stores_bytes_and_returns_a_stop(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"])
    job = create_job(client, created["id"])
    run_id = start(client, credential, job["id"]).json()["run_id"]

    quiet = client.post(
        "/api/agent/progress",
        json={"run_id": run_id, "bytes_written": 2048},
        headers=auth(credential),
    )
    assert quiet.status_code == 200
    assert quiet.json()["progress_bytes"] == 2048
    assert quiet.json()["stop_requested"] == ""

    control = client.post(
        f"/api/agents/runs/{run_id}/control?agent_id={created['id']}",
        json={"action": "stop"},
    )
    assert control.status_code == 200, control.text
    stopped = client.post(
        "/api/agent/progress",
        json={"run_id": run_id, "bytes_written": 4096},
        headers=auth(credential),
    )
    assert stopped.json()["stop_requested"] == "stop"


# -- job payload safety -----------------------------------------------------


def base_payload() -> dict:
    return {
        "job_id": 1,
        "name": "nightly",
        "storage_target": "/tmp",
        "engine": "postgresql",
        "engine_version": "16",
        "host": "127.0.0.1",
        "port": 5432,
        "database": "appdb",
        "username": "backup",
        "password": "x",
    }


def test_an_unknown_job_type_or_field_is_refused() -> None:
    with pytest.raises(ValueError, match="not available"):
        validate_job(base_payload() | {"backup_kind": "base"})
    with pytest.raises(ValueError, match="not one that DBMON knows"):
        validate_job(base_payload() | {"engine": "mysql", "backup_kind": "oplog"})
    with pytest.raises(ValueError, match="does not send"):
        validate_job(base_payload() | {"command": "rm -rf /"})
    with pytest.raises(ValueError, match="agent_delivery"):
        validate_job(base_payload() | {"agent_delivery": "ftp"})


def test_the_job_payload_carries_the_folder_and_delivery(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"])
    job = create_job(client, created["id"], delivery="upload")
    assert job["agent_delivery"] == "upload"
    seen = client.get("/api/agent/jobs", headers=auth(credential)).json()
    assert seen[0]["agent_delivery"] == "upload"
    assert "oracle_directory" in seen[0]
    assert "password" in seen[0]


# -- chunked upload ---------------------------------------------------------


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def blob_headers(credential: str, offset: int) -> dict[str, str]:
    return auth(credential) | {
        "X-DBMON-Offset": str(offset),
        "Content-Type": "application/octet-stream",
    }


def test_chunked_upload_resumes_and_checks_the_sum(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"])
    job = create_job(client, created["id"], delivery="upload")
    run_id = start(client, credential, job["id"]).json()["run_id"]
    payload = b"DUMP-" + b"x" * 5000
    half = len(payload) // 2

    opened = client.post(
        "/api/agent/uploads",
        json={
            "run_id": run_id,
            "artifact_name": "nightly.dump",
            "size_bytes": len(payload),
            "sha256": _sha(payload),
        },
        headers=auth(credential),
    )
    assert opened.status_code == 200, opened.text
    upload_id = opened.json()["upload_id"]
    assert opened.json()["offset"] == 0

    first = client.put(
        f"/api/agent/uploads/{upload_id}",
        content=payload[:half],
        headers=blob_headers(credential, 0),
    )
    assert first.status_code == 200
    assert first.json()["offset"] == half

    status = client.get(f"/api/agent/uploads/{upload_id}", headers=auth(credential))
    assert status.json()["offset"] == half

    wrong = client.put(
        f"/api/agent/uploads/{upload_id}",
        content=payload[half:],
        headers=blob_headers(credential, 0),
    )
    assert wrong.status_code == 409
    assert "offset" in wrong.json()["errors"]

    resume_at = client.get(
        f"/api/agent/uploads/{upload_id}", headers=auth(credential)
    ).json()["offset"]
    rest = client.put(
        f"/api/agent/uploads/{upload_id}",
        content=payload[resume_at:],
        headers=blob_headers(credential, resume_at),
    )
    assert rest.status_code == 200, rest.text

    done = client.post(
        f"/api/agent/uploads/{upload_id}/complete",
        json={"manifest": None},
        headers=auth(credential),
    )
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["sha256"] == _sha(payload)
    assert body["size_bytes"] == len(payload)
    assert body["artifact_path"].endswith("nightly.dump")


def test_a_bad_checksum_is_refused(client: TestClient) -> None:
    created = create_agent(client)
    credential = pair(client, created["token"])
    job = create_job(client, created["id"], delivery="upload", name="nightly-b")
    run_id = start(client, credential, job["id"]).json()["run_id"]
    payload = b"DUMP-bad"
    opened = client.post(
        "/api/agent/uploads",
        json={
            "run_id": run_id,
            "artifact_name": "bad.dump",
            "size_bytes": len(payload),
            "sha256": "0" * 64,
        },
        headers=auth(credential),
    ).json()
    upload_id = opened["upload_id"]
    client.put(
        f"/api/agent/uploads/{upload_id}",
        content=payload,
        headers=blob_headers(credential, 0),
    )
    refused = client.post(
        f"/api/agent/uploads/{upload_id}/complete",
        json={"manifest": None},
        headers=auth(credential),
    )
    assert refused.status_code == 400
    assert "checksum" in refused.json()["errors"]["complete"]


def test_the_agent_client_uploads_in_chunks_with_a_resume() -> None:
    from pathlib import Path as LocalPath

    calls: list[tuple[str, str, dict]] = []
    server = {"offset": 0}

    def opener(request, timeout):
        path = request.full_url
        body = request.data or b""
        calls.append((request.get_method(), path, dict(request.headers)))
        if path.endswith("/uploads"):
            return json.dumps({"upload_id": "abc", "offset": 0}).encode(), ""
        if "/uploads/abc" in path and request.get_method() == "PUT":
            server["offset"] += len(body)
            return json.dumps({"upload_id": "abc", "offset": server["offset"]}).encode(), ""
        if path.endswith("/complete"):
            return json.dumps({"artifact_path": "/backups/x", "sha256": "c" * 64}).encode(), ""
        return b"{}", ""

    client = AgentClient("https://dbmon", "secret", opener=opener, sleep=lambda _s: None)
    source = LocalPath("/tmp") / "dbmon-agent-test.bin"
    source.write_bytes(b"y" * 300)
    try:
        result = client.upload_artifact(1, source, _sha(source.read_bytes()), None, chunk_size=100)
    finally:
        source.unlink(missing_ok=True)
    assert result["artifact_path"] == "/backups/x"
    assert server["offset"] == 300
    methods = [method for method, _path, _headers in calls]
    assert methods.count("PUT") == 3
