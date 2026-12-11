"""Retention service ownership, dry-run and deletion tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.hashing import sha256_file
from app.adapters.storage.local import LocalStorageAdapter
from app.core.domain import BackupArtifact
from app.core.enums import Engine as DbEngine
from app.core.enums import RunStatus
from app.db import create_db_engine, create_tables
from app.models import AuditEvent, BackupJob, BackupRun, Server
from app.services.retention import apply_retention
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from tests.conftest import write_test_manifest


def utc(day: int) -> datetime:
    return datetime(2026, 1, day, 12, 0, tzinfo=UTC)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'retention.db'}")
    create_tables(engine)
    return engine


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorageAdapter:
    return LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)


def add_job(
    engine: Engine,
    storage: LocalStorageAdapter,
    *,
    keep_daily: int = 2,
    storage_target: str | None = None,
) -> tuple[int, Path]:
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
            storage_target=storage_target or str(storage.root),
            timezone="UTC",
            keep_daily=keep_daily,
            keep_weekly=0,
            keep_monthly=0,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        return job.id or 0, storage.root


def add_run(
    engine: Engine,
    storage: LocalStorageAdapter,
    job_id: int,
    day: int,
    *,
    outside: Path | None = None,
) -> tuple[int, Path, Path]:
    data = b"PGDMP" + bytes([day]) * 4096
    source = storage.root.parent / f"source-{day}.dump"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(data)
    artifact = BackupArtifact(
        path=source,
        size_bytes=len(data),
        sha256=sha256_file(source),
        engine=DbEngine.POSTGRESQL,
        database="appdb",
        created_at=utc(day),
    )
    stored = storage.store(artifact, f"day-{day}.dump")
    write_test_manifest(
        storage,
        f"day-{day}.dump",
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
    )
    with Session(engine) as session:
        artifact_path = Path(stored.artifact_path) if outside is None else outside
        run = BackupRun(
            job_id=job_id,
            status=RunStatus.VERIFIED.value,
            started_at=utc(day),
            finished_at=utc(day),
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            artifact_path=str(artifact_path),
            manifest_path=stored.manifest_path,
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        return run.id or 0, artifact_path, Path(stored.manifest_path)


def test_dry_run_plans_deletes_but_changes_nothing(
    engine: Engine, storage: LocalStorageAdapter
) -> None:
    job_id, _ = add_job(engine, storage, keep_daily=1)
    _, old_artifact, old_manifest = add_run(engine, storage, job_id, 1)
    add_run(engine, storage, job_id, 2)
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        assert job is not None
        report = apply_retention(session, job, dry_run=True)
        assert len(report.planned) == 1
        assert report.deleted == ()
    assert old_artifact.exists()
    assert old_manifest.exists()
    with Session(engine) as session:
        statuses = {run.status for run in session.exec(select(BackupRun)).all()}
        assert statuses == {RunStatus.VERIFIED.value}
        # A preview changes nothing, so it writes no audit row either.
        assert session.exec(select(AuditEvent)).all() == []


def test_apply_deletes_manifest_and_artifact(
    engine: Engine, storage: LocalStorageAdapter
) -> None:
    job_id, _ = add_job(engine, storage, keep_daily=1)
    old_run_id, old_artifact, old_manifest = add_run(engine, storage, job_id, 1)
    add_run(engine, storage, job_id, 2)
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        assert job is not None
        report = apply_retention(session, job)
        assert [action.run_id for action in report.deleted] == [old_run_id]
    assert not old_artifact.exists()
    assert not old_manifest.exists()
    with Session(engine) as session:
        run = session.get(BackupRun, old_run_id)
        assert run is not None and run.status == RunStatus.EXPIRED.value
        kinds = [event.kind for event in session.exec(select(AuditEvent)).all()]
        assert "retention_applied" in kinds


def test_a_missing_manifest_protects_the_artifact(
    engine: Engine, storage: LocalStorageAdapter
) -> None:
    job_id, _ = add_job(engine, storage, keep_daily=1)
    _, old_artifact, old_manifest = add_run(engine, storage, job_id, 1)
    add_run(engine, storage, job_id, 2)
    old_manifest.unlink()
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        assert job is not None
        report = apply_retention(session, job)
        assert report.planned == ()
        assert any("manifest is missing" in item for item in report.skipped)
    assert old_artifact.exists()


def test_a_file_outside_the_storage_root_is_never_deleted(
    engine: Engine, storage: LocalStorageAdapter, tmp_path: Path
) -> None:
    job_id, _ = add_job(engine, storage, keep_daily=1)
    outside = tmp_path / "not-dbmon.dump"
    outside.write_bytes(b"important data")
    add_run(engine, storage, job_id, 1, outside=outside)
    add_run(engine, storage, job_id, 2)
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        assert job is not None
        report = apply_retention(session, job)
        assert report.deleted == ()
        assert any("outside the storage root" in item for item in report.skipped)
    assert outside.exists()


def test_remote_storage_target_is_skipped(engine: Engine, storage: LocalStorageAdapter) -> None:
    job_id, _ = add_job(engine, storage, keep_daily=1, storage_target="sftp:backup.example.com:/x")
    add_run(engine, storage, job_id, 1)
    add_run(engine, storage, job_id, 2)
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        assert job is not None
        report = apply_retention(session, job)
        assert report.skipped == ("job storage target is not local; no files were deleted",)


def test_dry_run_cli_prints_planned_paths(
    monkeypatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.cli import main
    from app.services.secrets import SecretCipher

    monkeypatch.setenv("DBMON_DATABASE_URL", f"sqlite:///{tmp_path / 'retention.db'}")
    monkeypatch.setenv("DBMON_SECRET_KEY", SecretCipher.generate_key())
    engine = create_db_engine(f"sqlite:///{tmp_path / 'retention.db'}")
    create_tables(engine)
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    job_id, _ = add_job(engine, storage, keep_daily=1)
    _, old_artifact, _ = add_run(engine, storage, job_id, 1)
    add_run(engine, storage, job_id, 2)
    code = main(["retention", "apply", "nightly", "--dry-run"])
    output = capsys.readouterr().out
    assert code == 0
    assert "Would delete" in output
    assert old_artifact.exists()
