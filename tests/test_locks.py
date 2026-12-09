"""Database job lock tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.db import create_db_engine, create_tables
from app.models import BackupJob, JobLock, Server
from app.services.locks import JobLockManager
from sqlmodel import Session


def make_job(engine) -> int:
    with Session(engine) as session:
        server = Server(
            name="pg-test",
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
        return job.id or 0


def test_one_owner_holds_the_lock(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'locks.db'}")
    create_tables(engine)
    job_id = make_job(engine)
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    with Session(engine) as session:
        first = JobLockManager(session, lease_seconds=60)
        assert first.acquire(job_id, "process-a", now)
        assert not first.acquire(job_id, "process-b", now)


def test_only_the_owner_can_release(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'locks.db'}")
    create_tables(engine)
    job_id = make_job(engine)
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    with Session(engine) as session:
        manager = JobLockManager(session, lease_seconds=60)
        assert manager.acquire(job_id, "process-a", now)
        assert not manager.release(job_id, "process-b")
        assert manager.release(job_id, "process-a")
        assert session.get(JobLock, job_id) is None


def test_an_expired_lock_can_be_taken(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'locks.db'}")
    create_tables(engine)
    job_id = make_job(engine)
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    with Session(engine) as session:
        assert JobLockManager(session, lease_seconds=60).acquire(job_id, "old", now)
    with Session(engine) as session:
        later = now + timedelta(seconds=61)
        assert JobLockManager(session, lease_seconds=60).acquire(job_id, "new", later)
        lock = session.get(JobLock, job_id)
        assert lock is not None and lock.owner == "new"
