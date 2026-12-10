"""Telegram alert deduplication and secret handling."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.db import create_db_engine, create_tables
from app.models import AlertDelivery, BackupJob, BackupRun, Server
from app.services.alerts import (
    BACKUP_FAILED,
    REMOTE_COPY_MISSING,
    alert_text,
    already_sent,
    notify_run_failure,
    send_alert,
)
from app.services.secrets import SecretCipher
from app.services.telegram import load_config, save_config
from sqlmodel import Session, select

from tests.test_alerts_helpers import FakeSender


@pytest.fixture
def setup(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'alerts.db'}")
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
        run = BackupRun(
            job_id=job.id or 0,
            status="failed",
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            error="exit code 1",
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        save_config(session, token="123:bot-token", chat_id="98765")
        job_id = job.id or 0
        run_id = run.id or 0
    return engine, job_id, run_id


def test_telegram_secret_round_trip_hides_the_token(setup) -> None:
    engine, _, _ = setup
    with Session(engine) as session:
        config = load_config(session)
    assert config is not None
    assert config.token == "123:bot-token"
    assert config.chat_id == "98765"
    assert "bot-token" not in repr(config)


def test_one_message_per_failure(setup) -> None:
    engine, job_id, run_id = setup
    sender = FakeSender()
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run = session.get(BackupRun, run_id)
        assert job is not None and run is not None
        first = send_alert(
            session, kind=BACKUP_FAILED, run=run, job=job, detail="exit code 1", sender=sender
        )
        second = send_alert(
            session, kind=BACKUP_FAILED, run=run, job=job, detail="exit code 1", sender=sender
        )
        assert first is True
        assert second is False
        assert len(sender.messages) == 1
        assert already_sent(session, BACKUP_FAILED, run_id)
        assert str(run_id) in sender.messages[0]
        assert "nightly" in sender.messages[0]
        assert len(session.exec(select(AlertDelivery)).all()) == 1


def test_remote_missing_is_a_separate_event(setup) -> None:
    engine, job_id, run_id = setup
    sender = FakeSender()
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run = session.get(BackupRun, run_id)
        assert job is not None and run is not None
        sent = notify_run_failure(session, run=run, job=job, remote_failed=True, sender=sender)
        assert sent == 2
        assert already_sent(session, BACKUP_FAILED, run_id)
        assert already_sent(session, REMOTE_COPY_MISSING, run_id)
        again = notify_run_failure(session, run=run, job=job, remote_failed=True, sender=sender)
        assert again == 0
        assert len(sender.messages) == 2


def test_no_alert_when_telegram_is_not_configured(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'empty.db'}")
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
        run = BackupRun(job_id=job.id or 0, status="failed", error="boom")
        session.add(run)
        session.commit()
        session.refresh(run)
        sender = FakeSender()
        sent = send_alert(
            session, kind=BACKUP_FAILED, run=run, job=job, detail="x", sender=sender
        )
        assert sent is False
        assert sender.messages == []


def test_alert_text_has_run_job_detail_and_time(setup) -> None:
    engine, job_id, run_id = setup
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run = session.get(BackupRun, run_id)
        assert job is not None and run is not None
        text = alert_text(BACKUP_FAILED, run, job, "exit code 1")
    assert "Backup failed" in text
    assert f"Run: {run_id}" in text
    assert "Job: nightly" in text
    assert "Detail: exit code 1" in text
    assert "Time: " in text
