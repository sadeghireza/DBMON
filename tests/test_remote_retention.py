"""Remote retention pruning with a fake SFTP client and a dry run."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.storage.sftp import SftpStorageAdapter
from app.core.enums import RunStatus
from app.db import create_db_engine, create_tables
from app.models import BackupJob, BackupRun, Server
from app.services.retention import apply_retention
from sqlmodel import Session

from tests.test_remote_adapters import FakeSftp


def utc(day: int) -> datetime:
    return datetime(2026, 1, day, 12, 0, tzinfo=UTC)


@pytest.fixture
def setup(tmp_path: Path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'remote-retention.db'}")
    create_tables(engine)
    client = FakeSftp()
    adapter = SftpStorageAdapter(
        host="backup.example.com",
        remote_path="/var/backups/dbmon",
        client_factory=lambda: client,
        min_size_bytes=1,
    )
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
            storage_target=str(tmp_path / "backups"),
            keep_daily=1,
            keep_weekly=0,
            keep_monthly=0,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        for day in (1, 2):
            name = f"nightly-day-{day}.dump"
            client.files[f"/var/backups/dbmon/{name}"] = b"x" * 100
            client.files[f"/var/backups/dbmon/{name}.dbmon.json"] = b"{}"
            session.add(
                BackupRun(
                    job_id=job.id or 0,
                    status=RunStatus.VERIFIED.value,
                    started_at=utc(day),
                    finished_at=utc(day),
                    size_bytes=100,
                    sha256="a" * 64,
                    artifact_path=str(tmp_path / "backups" / name),
                    remote_artifact_path=f"sftp://backup.example.com/var/backups/dbmon/{name}",
                    remote_manifest_path=f"sftp://backup.example.com/var/backups/dbmon/{name}.dbmon.json",
                    remote_status="ok",
                )
            )
        session.commit()
        job_id = job.id or 0
    return engine, client, adapter, job_id


def test_dry_run_lists_remote_copies_and_deletes_nothing(setup) -> None:
    engine, client, adapter, job_id = setup
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        assert job is not None
        report = apply_retention(session, job, dry_run=True, remote=adapter)
    assert len(report.remote_planned) == 1
    assert report.remote_deleted == ()
    assert "/var/backups/dbmon/nightly-day-1.dump" in client.files


def test_apply_deletes_the_expired_remote_copy(setup) -> None:
    engine, client, adapter, job_id = setup
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        assert job is not None
        report = apply_retention(session, job, remote=adapter)
    assert len(report.remote_deleted) == 1
    assert "/var/backups/dbmon/nightly-day-1.dump" not in client.files
    assert "/var/backups/dbmon/nightly-day-2.dump" in client.files
    assert "/var/backups/dbmon/nightly-day-1.dump.dbmon.json" not in client.files
