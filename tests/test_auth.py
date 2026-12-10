"""Password, session, CSRF, TOTP, rate limit and header tests."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyotp
import pytest
from app.api.app import create_app
from app.config import Settings
from app.db import create_db_engine
from app.services.auth import (
    check_rate_limit,
    create_session,
    find_session,
    first_admin,
    hash_password,
    revoke_session,
    session_is_live,
    verify_password,
    verify_totp,
)
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.conftest import ADMIN_PASSWORD, ADMIN_USERNAME, login, seed_admin

KEY = SecretCipher.generate_key()


def build_client(tmp_path: Path, monkeypatch, *, require_totp: bool = False) -> TestClient:
    monkeypatch.setenv("DBMON_SECRET_KEY", KEY)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'auth.db'}",
        secret_key=KEY,
        require_totp=require_totp,
        _env_file=None,
    )
    return TestClient(create_app(settings))


def enable_totp(engine, secret: str) -> None:
    cipher = SecretCipher(KEY)
    with Session(engine) as session:
        admin = first_admin(session)
        assert admin is not None
        admin.totp_secret = cipher.encrypt_text(secret)
        admin.totp_enabled = True
        admin.totp_last_step = 0
        session.add(admin)
        session.commit()


def test_password_hash_and_verify() -> None:
    hashed = hash_password("a-long-password")
    assert hashed.startswith("$argon2id$")
    assert "a-long-password" not in hashed
    assert verify_password(hashed, "a-long-password") is True
    assert verify_password(hashed, "wrong-password") is False


def test_session_create_expire_and_revoke(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'session.db'}")
    from app.db import create_tables

    create_tables(engine)
    moment = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    with Session(engine) as session:
        seed_admin(engine)
        admin = first_admin(session)
        assert admin is not None
        token, row = create_session(session, admin, now=moment)
        found = find_session(session, token)
        assert found is not None
        assert found.csrf_token
        assert session_is_live(found, moment + timedelta(minutes=30))
        assert not session_is_live(found, moment + timedelta(hours=13))
        revoke_session(session, found, now=moment)
        assert not session_is_live(found, moment)


def test_login_sets_httponly_lax_cookie_and_enforces_session(
    tmp_path: Path, monkeypatch
) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        seed_admin(create_db_engine(client.app.state.settings.database_url))
        response = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        assert response.status_code == 200
        assert response.json()["csrf_token"]
        cookie = response.headers["set-cookie"].lower()
        assert "dbmon_session=" in cookie
        assert "httponly" in cookie
        assert "samesite=lax" in cookie
        assert client.get("/api/auth/session").status_code == 200

    with build_client(tmp_path, monkeypatch) as anonymous:
        assert anonymous.get("/api/servers").status_code == 401
        assert anonymous.get("/api/health").status_code == 200


def test_csrf_is_required_for_state_changes(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        seed_admin(create_db_engine(client.app.state.settings.database_url))
        login(client)
        client.headers.pop("X-CSRF-Token")
        rejected = client.post("/api/servers", json={})
        assert rejected.status_code == 403
        assert "CSRF" in rejected.json()["detail"]

        client.headers["X-CSRF-Token"] = "wrong-token"
        assert client.post("/api/servers", json={}).status_code == 403

        client.headers["X-CSRF-Token"] = login(client)
        payload = {
            "name": "pg-main",
            "engine": "postgresql",
            "version": "16",
            "host": "db.example.com",
            "port": 5432,
            "database": "appdb",
            "username": "backup",
            "password": "not-a-real-password",
        }
        assert client.post("/api/servers", json=payload).status_code == 201


def test_totp_correct_wrong_and_replay(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'totp.db'}")
    from app.db import create_tables

    create_tables(engine)
    secret = pyotp.random_base32()
    cipher = SecretCipher(KEY)
    with Session(engine) as session:
        seed_admin(engine)
        enable_totp(engine, secret)
        admin = first_admin(session)
        assert admin is not None
        moment = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
        code = pyotp.TOTP(secret).at(moment.timestamp())
        assert verify_totp(admin, code, now=moment, cipher=cipher) is True
        session.add(admin)
        session.commit()
        assert verify_totp(admin, code, now=moment, cipher=cipher) is False

    with Session(engine) as session:
        admin = first_admin(session)
        assert admin is not None
        earlier = datetime(2026, 2, 1, 11, 0, tzinfo=UTC)
        assert verify_totp(admin, "000000", now=earlier, cipher=cipher) is False


def test_totp_login_asks_for_the_code(tmp_path: Path, monkeypatch) -> None:
    secret = pyotp.random_base32()
    with build_client(tmp_path, monkeypatch) as client:
        engine = create_db_engine(client.app.state.settings.database_url)
        seed_admin(engine)
        enable_totp(engine, secret)
        first = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        assert first.status_code == 200
        assert first.json()["totp_required"] is True
        assert "dbmon_session" not in first.headers.get("set-cookie", "")

        code = pyotp.TOTP(secret).now()
        second = client.post(
            "/api/auth/login",
            json={
                "username": ADMIN_USERNAME,
                "password": ADMIN_PASSWORD,
                "totp_code": code,
            },
        )
        assert second.status_code == 200
        assert second.json()["username"] == ADMIN_USERNAME


def test_required_totp_refuses_an_admin_without_it(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch, require_totp=True) as client:
        seed_admin(create_db_engine(client.app.state.settings.database_url))
        response = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        assert response.status_code == 403
        assert "Two-factor" in response.json()["detail"]


def test_rate_limit_locks_and_releases(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        seed_admin(create_db_engine(client.app.state.settings.database_url))
        for _ in range(5):
            response = client.post(
                "/api/auth/login",
                json={"username": ADMIN_USERNAME, "password": "wrong-password"},
            )
            assert response.status_code == 401
        locked = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        assert locked.status_code == 429
        assert locked.json()["retry_after"] > 0
        assert int(locked.headers["retry-after"]) > 0

        engine = create_db_engine(client.app.state.settings.database_url)
        with Session(engine) as session:
            moment = datetime.now(UTC) + timedelta(minutes=16)
            assert check_rate_limit(
                session, username=ADMIN_USERNAME, ip="testclient", now=moment
            ).allowed


def test_missing_or_short_secret_key_fails_startup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DBMON_SECRET_KEY", raising=False)
    for key in ("", "too-short"):
        settings = Settings(
            database_url=f"sqlite:///{tmp_path / 'nokey.db'}",
            secret_key=key,
            _env_file=None,
        )
        with pytest.raises(RuntimeError), TestClient(create_app(settings)):
            pass


def test_security_headers_are_present(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        headers = client.get("/api/health").headers
        assert "default-src 'self'" in headers["content-security-policy"]
        assert "script-src 'self'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "same-origin"
        assert headers["x-frame-options"] == "DENY"


def test_hsts_only_behind_https(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        assert "strict-transport-security" not in client.get("/api/health").headers
        secure = client.get("/api/health", headers={"X-Forwarded-Proto": "https"})
        assert "strict-transport-security" in secure.headers


def test_no_password_or_token_in_logs(
    tmp_path: Path, monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG), build_client(tmp_path, monkeypatch) as client:
        seed_admin(create_db_engine(client.app.state.settings.database_url))
        client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": "wrong-password"},
        )
        csrf = login(client)
    assert ADMIN_PASSWORD not in caplog.text
    assert "wrong-password" not in caplog.text
    assert csrf not in caplog.text
    assert "dbmon_session" not in caplog.text


def test_logout_revokes_the_session(tmp_path: Path, monkeypatch) -> None:
    with build_client(tmp_path, monkeypatch) as client:
        seed_admin(create_db_engine(client.app.state.settings.database_url))
        login(client)
        assert client.get("/api/servers").status_code == 200
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/servers").status_code == 401
