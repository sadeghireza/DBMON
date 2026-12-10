"""Email, webhook, SMS and the shared delivery path."""

from __future__ import annotations

import hashlib
import hmac
import smtplib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.api.app import create_app
from app.config import Settings
from app.db import create_db_engine, create_tables
from app.models import AlertDelivery, BackupJob, BackupRun, Server
from app.services.alerts import (
    AlertChannel,
    AlertEvent,
    deliver,
    webhook_payload,
)
from app.services.email_alert import (
    EmailConfig,
    EmailError,
    send_email,
)
from app.services.email_alert import (
    load_config as load_email_config,
)
from app.services.email_alert import (
    save_config as save_email_config,
)
from app.services.secrets import SecretCipher
from app.services.sms_alert import (
    SmsNotConfigured,
    UnconfiguredSmsProvider,
)
from app.services.sms_alert import (
    load_config as load_sms_config,
)
from app.services.sms_alert import (
    save_config as save_sms_config,
)
from app.services.webhook_alert import (
    WebhookError,
    post_webhook,
    signature_for,
)
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.conftest import login, seed_admin

EVENT = AlertEvent(
    kind="backup_failed",
    run_id=1,
    job_name="nightly",
    status="failed",
    detail="exit code 1",
    occurred_at=datetime(2026, 1, 1, 2, 0, tzinfo=UTC),
)


@pytest.fixture
def db(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'notify.db'}")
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
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        run = BackupRun(job_id=job.id or 0, status="failed", error="exit code 1")
        session.add(run)
        session.commit()
    return engine


def test_email_config_round_trip_hides_password(db) -> None:
    with Session(db) as session:
        save_email_config(
            session,
            host="smtp.example.com",
            port=587,
            username="mailer",
            password="smtp-secret",
            from_address="dbmon@example.com",
            to_address="ops@example.com",
            use_tls=True,
            enabled=True,
        )
        config = load_email_config(session)
    assert config is not None
    assert config.password == "smtp-secret"
    assert "smtp-secret" not in repr(config)


class FakeSMTP:
    messages: list[object] = []
    started_tls = False
    logged_in: tuple[str, str] | None = None

    def __init__(self, host: str, port: int, timeout: int = 10) -> None:
        self.host = host
        self.port = port

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None

    def starttls(self) -> None:
        FakeSMTP.started_tls = True

    def login(self, username: str, password: str) -> None:
        FakeSMTP.logged_in = (username, password)

    def send_message(self, message) -> None:
        FakeSMTP.messages.append(message)


def test_email_happy_path_and_failure() -> None:
    FakeSMTP.messages = []
    FakeSMTP.started_tls = False
    FakeSMTP.logged_in = None
    config = EmailConfig(
        host="smtp.example.com",
        port=587,
        username="mailer",
        password="smtp-secret",
        from_address="dbmon@example.com",
        to_address="ops@example.com",
        use_tls=True,
    )
    send_email(config, "DBMON: Backup failed", "body", smtp_factory=FakeSMTP)
    assert len(FakeSMTP.messages) == 1
    assert FakeSMTP.started_tls is True
    assert FakeSMTP.logged_in == ("mailer", "smtp-secret")

    class BrokenSMTP(FakeSMTP):
        def __init__(self, *args, **kwargs) -> None:
            raise smtplib.SMTPException("refused")

    with pytest.raises(EmailError):
        send_email(config, "subject", "body", smtp_factory=BrokenSMTP)


def test_webhook_signature_covers_the_body() -> None:
    captured = {}
    payload = webhook_payload(EVENT)

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def read(self) -> bytes:
            return b"ok"

    def opener(request, timeout: int = 10):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response()

    post_webhook("https://hooks.example.com/dbmon", payload, "shared-secret", opener=opener)
    request = captured["request"]
    expected = hmac.new(b"shared-secret", payload, hashlib.sha256).hexdigest()
    assert request.get_header("X-dbmon-signature") == f"sha256={expected}"
    assert request.data == payload
    assert captured["timeout"] == 10


def test_webhook_retries_once_then_fails() -> None:
    calls = {"count": 0}

    def opener(request, timeout: int = 10):
        calls["count"] += 1
        raise OSError("no route to host")

    with pytest.raises(WebhookError):
        post_webhook("https://hooks.example.com/dbmon", b"{}", opener=opener)
    assert calls["count"] == 2


def test_webhook_signature_helper_is_stable() -> None:
    assert signature_for("s", b"{}") == signature_for("s", b"{}")
    assert signature_for("s", b"{}") != signature_for("t", b"{}")


class GoodChannel(AlertChannel):
    name = "good"

    def __init__(self) -> None:
        self.sent = 0

    def available(self, session: Session) -> bool:
        return True

    def send(self, session: Session, event: AlertEvent) -> None:
        self.sent += 1


class BadChannel(AlertChannel):
    name = "bad"

    def __init__(self) -> None:
        self.calls = 0

    def available(self, session: Session) -> bool:
        return True

    def send(self, session: Session, event: AlertEvent) -> None:
        self.calls += 1
        raise OSError("channel down")


def test_one_failing_channel_does_not_block_the_rest(db) -> None:
    good = GoodChannel()
    bad = BadChannel()
    with Session(db) as session:
        sent = deliver(session, EVENT, [bad, good])
        assert sent == ["good"]
        assert good.sent == 1
        assert bad.calls == 1
        rows = session.exec(select(AlertDelivery)).all()
        assert {(row.channel, row.status) for row in rows} == {
            ("bad", "failed"),
            ("good", "sent"),
        }


def test_each_channel_receives_one_copy(db) -> None:
    first = GoodChannel()
    second = GoodChannel()
    second.name = "second"
    with Session(db) as session:
        assert deliver(session, EVENT, [first, second]) == ["good", "second"]
        assert deliver(session, EVENT, [first, second]) == []
        assert (first.sent, second.sent) == (1, 1)


def test_the_same_event_is_not_sent_twice_to_a_channel(db) -> None:
    good = GoodChannel()
    with Session(db) as session:
        assert deliver(session, EVENT, [good]) == ["good"]
        assert deliver(session, EVENT, [good]) == []
        assert good.sent == 1
        assert len(session.exec(select(AlertDelivery)).all()) == 1


def test_sms_has_no_installed_provider(db) -> None:
    with Session(db) as session:
        save_sms_config(
            session,
            provider="",
            account_id="acct",
            from_number="100",
            enabled=True,
        )
        assert load_sms_config(session) is None
    with pytest.raises(SmsNotConfigured):
        UnconfiguredSmsProvider().send(None, "message")  # type: ignore[arg-type]


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'notify-api.db'}",
        secret_key=key,
        _env_file=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        seed_admin(create_db_engine(settings.database_url))
        login(test_client)
        yield test_client


def test_email_secret_is_never_returned(client: TestClient) -> None:
    response = client.put(
        "/api/settings/email",
        json={
            "host": "smtp.example.com",
            "port": 587,
            "username": "mailer",
            "password": "smtp-secret-value",
            "from_address": "dbmon@example.com",
            "to_address": "ops@example.com",
            "use_tls": True,
            "enabled": True,
        },
    )
    assert response.status_code == 200, response.text
    assert "smtp-secret-value" not in response.text
    body = response.json()
    assert body["configured"] is True
    assert body["password_set"] is True

    read = client.get("/api/settings/email")
    assert "smtp-secret-value" not in read.text
    assert read.json()["to_address"] == "ops@example.com"


def test_webhook_secret_is_never_returned(client: TestClient) -> None:
    response = client.put(
        "/api/settings/webhook",
        json={
            "url": "https://hooks.example.com/dbmon",
            "secret": "shared-secret-value",
            "enabled": True,
        },
    )
    assert response.status_code == 200, response.text
    assert "shared-secret-value" not in response.text
    assert response.json()["secret_set"] is True
    assert "shared-secret-value" not in client.get("/api/settings/webhook").text
    assert "shared-secret-value" not in client.get("/api/settings/webhook").json().__str__()


def test_sms_settings_report_not_configured(client: TestClient) -> None:
    saved = client.put(
        "/api/settings/sms",
        json={"provider": "", "account_id": "acct", "from_number": "100", "enabled": True},
    )
    assert saved.status_code == 200
    assert saved.json()["configured"] is False
    assert saved.json()["account_id"] == "acct"


def test_test_buttons_call_the_saved_settings(
    client: TestClient, monkeypatch
) -> None:
    from app.api.routers import notifications as router

    monkeypatch.setattr(router, "send_test_email", lambda session: (True, "Test email sent."))
    monkeypatch.setattr(
        router, "send_test_webhook", lambda session: (False, "Webhook send failed.")
    )
    assert client.post("/api/settings/email/test").json() == {
        "ok": True,
        "message": "Test email sent.",
    }
    assert client.post("/api/settings/webhook/test").json() == {
        "ok": False,
        "message": "Webhook send failed.",
    }


def test_email_requires_a_password_with_a_username(client: TestClient) -> None:
    response = client.put(
        "/api/settings/email",
        json={
            "host": "smtp.example.com",
            "port": 587,
            "username": "mailer",
            "from_address": "dbmon@example.com",
            "to_address": "ops@example.com",
        },
    )
    assert response.status_code == 400
    assert "password" in response.json()["errors"]


def test_webhook_url_must_be_http(client: TestClient) -> None:
    response = client.put("/api/settings/webhook", json={"url": "ftp://example.com"})
    assert response.status_code == 400
    assert "url" in response.json()["errors"]
