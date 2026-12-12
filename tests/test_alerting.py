"""Alerting tests: Telegram retries, the SMS HTTP driver and the audit trail."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.api.app import create_app
from app.config import Settings
from app.db import create_db_engine, create_tables
from app.models import AuditLog, BackupJob, BackupRun, Server, SmsSetting
from app.services.alerts import (
    BACKUP_FAILED,
    event_from_run,
    format_event_text,
    notify_schedule_missed,
)
from app.services.secrets import MASK, SecretCipher
from app.services.sms_alert import (
    GENERIC_HTTP,
    GenericHttpSmsDriver,
    SmsConfig,
    SmsError,
)
from app.services.sms_alert import load_config as load_sms_config
from app.services.sms_alert import save_config as save_sms_config
from app.services.telegram import TelegramError, load_config, save_config, send_message
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import login, seed_admin


class Response:
    def __init__(self, status: int = 200, body: str = "{}") -> None:
        self.status = status
        self.body = body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None

    def read(self) -> bytes:
        return self.body


def http_error(code: int, headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://api.telegram.org",
        code,
        "error",
        headers or {},
        io.BytesIO(b"{}"),
    )


def test_telegram_payload_has_the_required_event_fields(monkeypatch) -> None:
    monkeypatch.setenv("DBMON_PANEL_URL", "https://dbmon.example.com")
    captured: dict[str, object] = {}

    def opener(request, timeout: int = 10):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response()

    send_message("123:token", "-1001", "hello", opener=opener)
    request = captured["request"]
    assert request.full_url.endswith("/bot123:token/sendMessage")
    assert captured["timeout"] == 10
    body = json.loads(request.data)
    assert body["chat_id"] == "-1001"
    assert body["text"] == "hello"
    assert body["disable_web_page_preview"] is True


def test_telegram_retries_429_and_5xx_with_backoff() -> None:
    calls = {"count": 0}
    sleeps: list[float] = []

    def opener(request, timeout: int = 10):
        calls["count"] += 1
        if calls["count"] == 1:
            raise http_error(429, {"Retry-After": "2"})
        if calls["count"] == 2:
            raise http_error(503)
        return Response()

    send_message("t", "c", "hello", opener=opener, sleep=sleeps.append)
    assert calls["count"] == 3
    assert sleeps == [2.0, 2.0]


def test_telegram_does_not_retry_a_4xx() -> None:
    calls = {"count": 0}

    def opener(request, timeout: int = 10):
        calls["count"] += 1
        raise http_error(400)

    with pytest.raises(TelegramError):
        send_message("t", "c", "hello", opener=opener, sleep=lambda _: None)
    assert calls["count"] == 1


def test_telegram_message_has_database_status_local_time_and_link(monkeypatch) -> None:
    monkeypatch.setenv("DBMON_PANEL_URL", "https://dbmon.example.com")
    job = BackupJob(
        id=4,
        name="nightly",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target="./backups",
        timezone="Asia/Tehran",
    )
    run = BackupRun(
        id=9,
        job_id=4,
        status="failed",
        finished_at=datetime(2026, 1, 1, 23, 30, tzinfo=UTC),
    )
    event = event_from_run(BACKUP_FAILED, run, job, "exit code 1", database="appdb")
    text = format_event_text(event)
    assert "Job: nightly" in text
    assert "Database: appdb" in text
    assert "Status: failed" in text
    assert "Time: 2026-01-02 03:00 +0330" in text
    assert "Link: https://dbmon.example.com/app/" in text


def test_sms_generic_driver_posts_parameters_and_checks_success() -> None:
    captured: dict[str, object] = {}

    def opener(request, timeout: int = 10):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response(body='{"status":"ok"}')

    driver = GenericHttpSmsDriver(opener=opener)
    driver.send(
        SmsConfig(
            GENERIC_HTTP,
            {
                "url": "https://sms.example.com/send",
                "method": "POST",
                "params": {
                    "api_key": "key-1",
                    "sender": "1000",
                    "receptor": "09120000000",
                    "message": "{message}",
                },
                "success_json_path": "status",
                "success_value": "ok",
            },
        ),
        "DBMON alert",
    )
    request = captured["request"]
    assert request.full_url == "https://sms.example.com/send"
    assert request.get_method() == "POST"
    assert urllib.parse.parse_qs(request.data.decode()) == {
        "api_key": ["key-1"],
        "sender": ["1000"],
        "receptor": ["09120000000"],
        "message": ["DBMON alert"],
    }
    assert captured["timeout"] == 10


def test_sms_generic_driver_reports_a_bad_success_check() -> None:
    class BadResponse(Response):
        def __init__(self) -> None:
            super().__init__(body='{"status":"failed"}')

    driver = GenericHttpSmsDriver(opener=lambda request, timeout=10: BadResponse())
    with pytest.raises(SmsError):
        driver.send(
            SmsConfig(
                GENERIC_HTTP,
                {
                    "url": "https://sms.example.com/send",
                    "success_json_path": "status",
                    "success_value": "ok",
                },
            ),
            "message",
        )


@pytest.fixture
def db(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'alerting.db'}")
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
        job = BackupJob(
            name="nightly",
            server_id=server.id or 0,
            schedule_cron="0 2 * * *",
            storage_target="./backups",
            timezone="Asia/Tehran",
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        job_id = job.id or 0
    return engine, job_id


def test_sms_credentials_are_one_encrypted_json_blob(db) -> None:
    engine, _ = db
    with Session(engine) as session:
        save_sms_config(
            session,
            driver=GENERIC_HTTP,
            credentials={"api_key": "key-secret", "sender": "1000"},
            enabled=True,
        )
        config = load_sms_config(session)
        assert config is not None
        assert config.options["api_key"] == "key-secret"
        assert "key-secret" not in repr(config)
        row = session.get(SmsSetting, 1)
        assert row is not None and row.credential_ref is not None
        from app.models import Secret

        secret = session.get(Secret, row.credential_ref)
        assert secret is not None and "key-secret" not in secret.ciphertext


def test_missed_schedule_uses_the_telegram_channel(db) -> None:
    engine, job_id = db
    sent: list[str] = []

    with Session(engine) as session:
        save_config(session, token="123:token", chat_id="-1001", enabled=True)
        job = session.get(BackupJob, job_id)
        assert job is not None

        def sender(token: str, chat_id: str, text: str) -> None:
            sent.append(text)

        assert notify_schedule_missed(
            session,
            job=job,
            occurred_at=datetime(2026, 1, 1, 22, 0, tzinfo=UTC),
            sender=sender,
        )
        assert len(sent) == 1
        assert "Backup missed" in sent[0]
        assert "Database: appdb" in sent[0]
        assert "Status: missed" in sent[0]
        assert "Link: " in sent[0]


def test_a_missed_schedule_alert_failure_does_not_raise(db) -> None:
    engine, job_id = db
    with Session(engine) as session:
        save_config(session, token="123:token", chat_id="-1001", enabled=True)
        job = session.get(BackupJob, job_id)
        assert job is not None

        def sender(token: str, chat_id: str, text: str) -> None:
            raise OSError("network down")

        assert (
            notify_schedule_missed(
                session,
                job=job,
                occurred_at=datetime(2026, 1, 1, 22, 0, tzinfo=UTC),
                sender=sender,
            )
            is False
        )


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'alerting-api.db'}",
        secret_key=key,
        _env_file=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        seed_admin(create_db_engine(settings.database_url))
        login(test_client)
        yield test_client


def test_sms_api_hides_credentials_and_writes_a_masked_audit(client: TestClient) -> None:
    payload = {
        "driver": GENERIC_HTTP,
        "credentials": {"api_key": "api-secret-value", "sender": "1000"},
        "enabled": True,
    }
    response = client.put("/api/settings/sms", json=payload)
    assert response.status_code == 200, response.text
    assert "api-secret-value" not in response.text
    assert response.json()["configured"] is True
    assert response.json()["driver"] == GENERIC_HTTP
    assert "api-secret-value" not in client.get("/api/settings/sms").text

    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        rows = session.exec(
            select(AuditLog).where(AuditLog.entity_name == "sms")
        ).all()
        credential_rows = [row for row in rows if row.field_name == "credentials"]
        assert credential_rows
        assert all(row.old_value in (None, "", MASK) for row in credential_rows)
        assert all(row.new_value in (None, "", MASK) for row in credential_rows)
        assert all("api-secret-value" not in (row.old_value or "") for row in rows)
        assert all("api-secret-value" not in (row.new_value or "") for row in rows)
        assert all(row.username == "operator" for row in rows if row.username)
        assert all(row.occurred_at is not None and row.local_time is not None for row in rows)


def test_telegram_api_never_returns_the_token_and_audits_it_masked(
    client: TestClient,
) -> None:
    response = client.put(
        "/api/settings/telegram",
        json={"bot_token": "123:bot-secret", "chat_id": "-1001", "enabled": True},
    )
    assert response.status_code == 200, response.text
    assert "bot-secret" not in response.text
    assert "-1001" not in response.text
    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        config = load_config(session)
        assert config is not None and config.token == "123:bot-secret"
        rows = session.exec(
            select(AuditLog).where(AuditLog.entity_name == "telegram")
        ).all()
        token_rows = [row for row in rows if row.field_name == "bot_token"]
        assert token_rows
        assert all(row.new_value == MASK for row in token_rows)
        assert all("bot-secret" not in (row.new_value or "") for row in rows)


def test_disabled_telegram_is_saved_but_not_available(db) -> None:
    engine, _ = db
    from app.services.alerts import TelegramChannel

    with Session(engine) as session:
        save_config(session, token="t", chat_id="c", enabled=False)
        assert load_config(session) is not None
        assert TelegramChannel().available(session) is False
