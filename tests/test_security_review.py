"""Security review regression tests.

These tests cover the classes in the review: authorisation, secret exposure,
SQL injection, path traversal, an oversized body, rate-limit identity and the
single-admin/read-only-phone model.
"""

from __future__ import annotations

from pathlib import Path

from app.adapters.storage.local import LocalStorageAdapter
from app.api.app import create_app
from app.api.security import MAX_JSON_BODY_BYTES
from app.config import Settings
from app.core.domain import DatabaseCredential
from app.db import create_db_engine
from app.models import AuditLog, BackupJob, BackupRun, Server
from app.services.agent_uploads import safe_name
from app.services.audit import record_audit
from app.services.secrets import MASK, SecretCipher, save_credential
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import ADMIN_PASSWORD, ADMIN_USERNAME, seed_admin

KEY = SecretCipher.generate_key()
PASSWORD = "top-secret-database-password"


def build_client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setenv("DBMON_SECRET_KEY", KEY)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'security.db'}",
        secret_key=KEY,
        _env_file=None,
    )
    return TestClient(create_app(settings))


def engine_for(client: TestClient):
    return create_db_engine(client.app.state.settings.database_url)


def seed_server(engine, *, password: str = PASSWORD) -> int:
    with Session(engine) as session:
        secret = save_credential(
            session,
            SecretCipher(KEY),
            "server:pg-test",
            DatabaseCredential(username="backup", password=password),
        )
        server = Server(
            name="pg-test",
            engine="postgresql",
            version="16",
            host="127.0.0.1",
            port=5432,
            database="appdb",
            username="backup",
            credential_ref=secret.id,
        )
        session.add(server)
        session.commit()
        session.refresh(server)
        return server.id or 0


def test_no_session_cannot_write_or_clean_up(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        seed_admin(engine_for(client))
        for method, path in (
            ("POST", "/api/servers"),
            ("PUT", "/api/servers/1"),
            ("DELETE", "/api/servers/1"),
            ("POST", "/api/jobs"),
            ("PUT", "/api/jobs/1"),
            ("DELETE", "/api/jobs/1"),
            ("POST", "/api/jobs/1/run"),
            ("POST", "/api/jobs/1/cleanup"),
            ("POST", "/api/agents"),
            ("PUT", "/api/settings/email"),
            ("POST", "/api/artifacts/1/hold"),
        ):
            response = client.request(method, path, json={})
            assert response.status_code == 401, (method, path, response.text)


def test_phone_session_is_read_only_outside_its_own_routes(
    tmp_path: Path, monkeypatch
) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        seed_admin(engine_for(client))
        login = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
            headers={"x-dbmon-client": "mobile"},
        )
        assert login.status_code == 200
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        assert client.get("/m/api/overview").status_code == 200
        assert client.get("/api/servers").status_code == 403
        assert client.post("/api/servers", json={}).status_code == 403
        assert client.post("/api/jobs/1/cleanup").status_code == 403


def test_login_answer_is_the_same_for_unknown_and_wrong_user(
    tmp_path: Path, monkeypatch
) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        seed_admin(engine_for(client))
        unknown = client.post(
            "/api/auth/login",
            json={"username": "no-such-user", "password": "whatever"},
        )
        wrong = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": "wrong-password"},
        )
        assert unknown.status_code == wrong.status_code == 401
        assert unknown.json()["detail"] == wrong.json()["detail"]


def test_forwarded_ip_is_ignored_from_a_direct_public_peer(
    tmp_path: Path, monkeypatch
) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        engine = engine_for(client)
        seed_admin(engine)
        response = client.post(
            "/api/auth/login",
            json={"username": "ghost", "password": "wrong"},
            headers={"X-Forwarded-For": "203.0.113.9"},
        )
        assert response.status_code == 401
        with Session(engine) as session:
            row = session.exec(
                select(AuditLog)
                .where(AuditLog.action == "failed-login")
                .order_by(AuditLog.id.desc())
            ).first()
            assert row is not None
            assert row.client_ip == "testclient"


def test_oversized_json_body_is_refused(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        response = client.post(
            "/api/auth/login",
            content=b"x" * (MAX_JSON_BODY_BYTES + 10),
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 413
        assert "too large" in response.json()["detail"]


def test_secret_is_masked_in_the_audit_log_and_absent_from_reads(
    tmp_path: Path, monkeypatch
) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        engine = engine_for(client)
        seed_admin(engine)
        login = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        created = client.post(
            "/api/servers",
            json={
                "name": "pg-test",
                "engine": "postgresql",
                "version": "16",
                "host": "127.0.0.1",
                "port": 5432,
                "database": "appdb",
                "username": "backup",
                "password": PASSWORD,
            },
        )
        assert created.status_code == 201, created.text
        assert PASSWORD not in created.text
        assert PASSWORD not in client.get("/api/servers").text
        with Session(engine) as session:
            rows = session.exec(
                select(AuditLog).where(AuditLog.entity_type == "server")
            ).all()
            password_rows = [row for row in rows if row.field_name == "password"]
            assert password_rows
            assert all(row.new_value == MASK for row in password_rows)
            for row in rows:
                assert PASSWORD not in (row.old_value or "")
                assert PASSWORD not in (row.new_value or "")


def test_download_refuses_a_path_outside_the_job_folder(
    tmp_path: Path, monkeypatch
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("do-not-serve-this", encoding="utf-8")
    with build_client(tmp_path, monkeypatch) as client:
        engine = engine_for(client)
        seed_admin(engine)
        server_id = seed_server(engine)
        with Session(engine) as session:
            job = BackupJob(
                name="nightly",
                server_id=server_id,
                schedule_cron="0 2 * * *",
                storage_target=f"local:{store}",
            )
            session.add(job)
            session.commit()
            session.refresh(job)
            run = BackupRun(
                job_id=job.id or 0,
                status="verified",
                artifact_path=str(secret),
            )
            session.add(run)
            session.commit()
            session.refresh(run)
            run_id = run.id or 0
        login = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        response = client.get(f"/api/artifacts/{run_id}/download")
        assert response.status_code == 404
        assert "do-not-serve-this" not in response.text


def test_audit_search_is_parameterised(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        engine = engine_for(client)
        seed_admin(engine)
        with Session(engine) as session:
            record_audit(
                session, action="login", entity_type="user", entity_name="one"
            )
            record_audit(
                session, action="login", entity_type="user", entity_name="two"
            )
        login = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        response = client.get("/api/audit", params={"search": "' OR 1=1 --"})
        assert response.status_code == 200
        assert response.json()["total"] == 0


def test_traversal_names_are_reduced_to_a_plain_file(tmp_path: Path) -> None:
    assert safe_name("../../etc/passwd") == "passwd"
    assert safe_name("..\\..\\boot.ini") == "boot.ini"
    storage = LocalStorageAdapter(tmp_path)
    try:
        storage._artifact("../escape")  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001
        assert "plain file name" in str(exc)
    else:  # pragma: no cover - the guard must always refuse
        raise AssertionError("a traversal name was accepted")


def test_write_routes_write_audit_rows(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        engine = engine_for(client)
        seed_admin(engine)
        login = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        destination = client.post(
            "/api/destinations",
            json={"name": "local-one", "kind": "local", "path": str(tmp_path / "d")},
        )
        assert destination.status_code == 201, destination.text
        agent = client.post("/api/agents", json={"name": "agent-one"})
        assert agent.status_code == 201, agent.text
        agent_id = agent.json()["id"]
        assert client.post(
            f"/api/agents/{agent_id}/pin", json={"pin_sha256": "a" * 64}
        ).status_code == 200
        assert client.post(f"/api/agents/{agent_id}/revoke").status_code == 200
        server_id = seed_server(engine)
        with Session(engine) as session:
            job = BackupJob(
                name="nightly",
                server_id=server_id,
                schedule_cron="0 2 * * *",
                storage_target=str(tmp_path / "store"),
            )
            session.add(job)
            session.commit()
            session.refresh(job)
            run = BackupRun(job_id=job.id or 0, status="verified")
            session.add(run)
            session.commit()
            session.refresh(run)
            run_id = run.id or 0
        assert client.post(
            f"/api/artifacts/{run_id}/hold", json={"held": True}
        ).status_code == 200
        assert client.post(
            "/m/api/push/subscribe",
            json={
                "endpoint": "https://push.example.com/device-1",
                "p256dh": "B" * 20,
                "auth": "a" * 16,
                "device": "phone",
            },
        ).status_code == 200
        with Session(engine) as session:
            pairs = {
                (row.entity_type, row.action)
                for row in session.exec(select(AuditLog)).all()
            }
        assert ("storage destination", "create") in pairs
        assert ("agent", "create") in pairs
        assert ("agent", "update") in pairs
        assert ("agent", "revoke") in pairs
        assert ("job", "update") in pairs
        assert ("push subscription", "update") in pairs


def test_panel_html_gets_the_security_headers_when_it_is_served(
    tmp_path: Path, monkeypatch
) -> None:
    panel = Path(__file__).resolve().parents[1] / "web" / "dist" / "index.html"
    if not panel.is_file():
        return
    with build_client(tmp_path, monkeypatch) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert "script-src 'self'" in response.headers["content-security-policy"]
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["x-content-type-options"] == "nosniff"
