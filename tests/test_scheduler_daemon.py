"""Scheduler decisions, locking, catch-up and daemon tick tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.hashing import sha256_file
from app.adapters.postgres import PostgresAdapter
from app.adapters.storage.local import LocalStorageAdapter
from app.config import Settings
from app.core.domain import BackupArtifact, DatabaseCredential, DatabaseServer
from app.core.enums import Engine as DbEngine
from app.core.enums import RunStatus
from app.db import create_db_engine, create_tables, session_factory
from app.models import AuditEvent, BackupJob, BackupRun, JobLock, JobSchedule, Server
from app.services.notifier import NotificationChannel, NotificationEvent, NotifierRegistry
from app.services.records import job_to_domain
from app.services.runtime import JobExecution
from app.services.scheduler import (
    SchedulerDaemon,
    SchedulerOptions,
    decide_job_run,
)
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from tests.conftest import FakeCommandRunner, write_test_manifest

TEHRAN = "Asia/Tehran"


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_due_run_uses_job_timezone() -> None:
    now = utc(2026, 1, 1, 22, 30, 10)  # 02:00:10 on 2 January in Tehran
    decision = decide_job_run(
        cron="0 2 * * *",
        timezone_name=TEHRAN,
        last_due_at=None,
        created_at=utc(2025, 12, 31),
        now=now,
    )
    assert decision.should_run
    assert decision.occurrence == utc(2026, 1, 1, 22, 30)


def test_job_is_not_due_when_the_occurrence_was_already_handled() -> None:
    occurrence = utc(2026, 1, 1, 22, 30)
    decision = decide_job_run(
        cron="0 2 * * *",
        timezone_name=TEHRAN,
        last_due_at=occurrence,
        created_at=utc(2025, 12, 31),
        now=utc(2026, 1, 1, 23, 0),
    )
    assert decision.kind == "not_due"


def test_miss_under_six_hours_is_a_catch_up_run() -> None:
    now = utc(2026, 1, 1, 10, 30)  # 14:00 Tehran, cron fired 13:00 Tehran
    decision = decide_job_run(
        cron="0 13 * * *",
        timezone_name=TEHRAN,
        last_due_at=utc(2026, 1, 1, 9, 0),
        created_at=utc(2025, 12, 1),
        now=now,
    )
    assert decision.should_run
    assert 3000 < decision.age_seconds < 4000


def test_miss_over_six_hours_is_recorded_not_run() -> None:
    now = utc(2026, 1, 1, 12, 0)  # 15:30 Tehran
    decision = decide_job_run(
        cron="0 2 * * *",
        timezone_name=TEHRAN,
        last_due_at=None,
        created_at=utc(2025, 12, 1),
        now=now,
    )
    assert decision.kind == "missed"
    assert decision.age_seconds > 6 * 3600


def test_a_new_job_does_not_run_for_a_time_before_it_existed() -> None:
    decision = decide_job_run(
        cron="0 2 * * *",
        timezone_name=TEHRAN,
        last_due_at=None,
        created_at=utc(2026, 1, 1, 12, 0),
        now=utc(2026, 1, 1, 13, 0),
    )
    assert decision.kind == "not_due"


class CaptureChannel(NotificationChannel):
    name = "capture"

    def __init__(self) -> None:
        self.events: list[NotificationEvent] = []

    def send(self, event: NotificationEvent) -> None:
        self.events.append(event)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'scheduler.db'}")
    create_tables(engine)
    return engine


def add_job(
    engine: Engine,
    *,
    cron: str = "0 2 * * *",
    created_at: datetime,
    storage_root: Path,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    keep_monthly: int = 12,
) -> int:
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
            schedule_cron=cron,
            storage_target=str(storage_root),
            timezone=TEHRAN,
            created_at=created_at,
            keep_daily=keep_daily,
            keep_weekly=keep_weekly,
            keep_monthly=keep_monthly,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        return job.id or 0


def make_daemon(
    engine: Engine,
    tmp_path: Path,
    storage: LocalStorageAdapter,
    *,
    exit_code: int = 0,
    now: datetime,
) -> tuple[SchedulerDaemon, CaptureChannel, PostgresAdapter]:
    settings = Settings(
        _env_file=None,
        database_url=str(engine.url),
        workdir=str(tmp_path / "work"),
        log_dir=str(tmp_path / "logs"),
        min_artifact_bytes=100,
        command_timeout_seconds=60,
    )
    runner = FakeCommandRunner(payload=b"PGDMP" + b"x" * 4096, exit_code=exit_code)
    adapter = PostgresAdapter(
        runner,
        dump_path="/opt/pg16/bin/pg_dump",
        restore_path="/opt/pg16/bin/pg_restore",
        version="16",
        min_artifact_bytes=100,
    )

    def execution_factory(session: Session, job_row: BackupJob, _settings: Settings):
        return JobExecution(
            job=job_to_domain(job_row),
            server=DatabaseServer(
                name="pg-test",
                engine=DbEngine.POSTGRESQL,
                version="16",
                host="127.0.0.1",
                port=5432,
                database="appdb",
            ),
            credential=DatabaseCredential("backup", "pw"),
            adapter=adapter,
            storage=storage,
        )

    capture = CaptureChannel()
    daemon = SchedulerDaemon(
        session_factory(engine),
        settings,
        options=SchedulerOptions(owner="test-owner", interval_seconds=30),
        notifier=NotifierRegistry([capture]),
        execution_factory=execution_factory,
        clock=lambda: now,
    )
    return daemon, capture, adapter


def test_daemon_runs_a_due_job_and_releases_the_lock(
    engine: Engine, tmp_path: Path
) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    now = utc(2026, 1, 1, 22, 30, 10)
    add_job(engine, created_at=utc(2025, 12, 31), storage_root=storage.root)
    daemon, capture, _ = make_daemon(engine, tmp_path, storage, now=now)

    report = daemon.tick(now)

    assert report.runs == ["nightly"]
    with Session(engine) as session:
        run = session.exec(select(BackupRun)).one()
        assert run.status == RunStatus.VERIFIED.value
        assert session.exec(select(JobLock)).first() is None
        state = session.exec(select(JobSchedule)).one()
        assert state.last_due_at is not None
        kinds = [event.kind for event in session.exec(select(AuditEvent)).all()]
        assert "backup_verified" in kinds
    assert capture.events and capture.events[0].severity == "info"


def test_a_second_tick_does_not_repeat_the_same_occurrence(
    engine: Engine, tmp_path: Path
) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    now = utc(2026, 1, 1, 22, 30, 10)
    add_job(engine, created_at=utc(2025, 12, 31), storage_root=storage.root)
    daemon, _, _ = make_daemon(engine, tmp_path, storage, now=now)

    assert daemon.tick(now).runs == ["nightly"]
    assert daemon.tick(now).runs == []
    with Session(engine) as session:
        assert len(session.exec(select(BackupRun)).all()) == 1


def test_a_held_lock_prevents_a_second_run(engine: Engine, tmp_path: Path) -> None:
    from app.services.locks import JobLockManager

    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    now = utc(2026, 1, 1, 22, 30, 10)
    job_id = add_job(engine, created_at=utc(2025, 12, 31), storage_root=storage.root)
    with Session(engine) as other_session:
        assert JobLockManager(other_session).acquire(job_id, "other-process", now)
    daemon, _, _ = make_daemon(engine, tmp_path, storage, now=now)

    report = daemon.tick(now)

    assert report.locked == ["nightly"]
    with Session(engine) as session:
        assert session.exec(select(BackupRun)).first() is None


def test_catch_up_under_six_hours_runs_once_and_is_audited(
    engine: Engine, tmp_path: Path
) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    now = utc(2026, 1, 1, 10, 30)  # two hours after the 08:00 UTC occurrence
    add_job(engine, cron="0 13 * * *", created_at=utc(2025, 12, 1), storage_root=storage.root)
    with Session(engine) as session:
        job = session.exec(select(BackupJob)).one()
        session.add(
            JobSchedule(job_id=job.id or 0, last_due_at=utc(2026, 1, 1, 9, 0))
        )
        session.commit()
    daemon, _, _ = make_daemon(engine, tmp_path, storage, now=now)

    report = daemon.tick(now)

    assert report.runs == ["nightly"]
    with Session(engine) as session:
        kinds = [event.kind for event in session.exec(select(AuditEvent)).all()]
        assert "catch_up" in kinds
        assert len(session.exec(select(BackupRun)).all()) == 1


def test_miss_over_six_hours_does_not_start_a_backlog(
    engine: Engine, tmp_path: Path
) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    now = utc(2026, 1, 1, 12, 0)
    add_job(engine, created_at=utc(2025, 12, 1), storage_root=storage.root)
    daemon, capture, _ = make_daemon(engine, tmp_path, storage, now=now)

    report = daemon.tick(now)

    assert report.missed == ["nightly"]
    assert report.runs == []
    with Session(engine) as session:
        assert session.exec(select(BackupRun)).first() is None
        kinds = [event.kind for event in session.exec(select(AuditEvent)).all()]
        assert "missed_run" in kinds
    assert capture.events and capture.events[0].kind == "backup_missed"


def test_failed_backup_does_not_delete_old_artifacts(
    engine: Engine, tmp_path: Path
) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    now = utc(2026, 1, 1, 22, 30, 10)
    job_id = add_job(
        engine,
        created_at=utc(2025, 12, 31),
        storage_root=storage.root,
        keep_daily=1,
        keep_weekly=0,
        keep_monthly=0,
    )
    old_paths: list[Path] = []
    with Session(engine) as session:
        for offset, created in ((2, utc(2025, 12, 30, 22, 30)), (1, utc(2025, 12, 31, 22, 30))):
            data = b"PGDMP" + bytes([offset]) * 4096
            source = tmp_path / f"source-{offset}.dump"
            source.write_bytes(data)
            artifact = BackupArtifact(
                path=source,
                size_bytes=len(data),
                sha256=sha256_file(source),
                engine=DbEngine.POSTGRESQL,
                database="appdb",
                created_at=created,
            )
            stored = storage.store(artifact, f"old-{offset}.dump")
            write_test_manifest(
                storage,
                f"old-{offset}.dump",
                size_bytes=stored.size_bytes,
                sha256=stored.sha256,
            )
            session.add(
                BackupRun(
                    job_id=job_id,
                    status=RunStatus.VERIFIED.value,
                    started_at=created,
                    finished_at=created,
                    size_bytes=stored.size_bytes,
                    sha256=stored.sha256,
                    artifact_path=stored.artifact_path,
                    manifest_path=stored.manifest_path,
                )
            )
            old_paths.append(Path(stored.artifact_path))
            old_paths.append(Path(stored.manifest_path))
        session.commit()

    daemon, _, _ = make_daemon(engine, tmp_path, storage, exit_code=1, now=now)
    report = daemon.tick(now)

    assert report.runs == ["nightly"]
    for path in old_paths:
        assert path.exists(), f"failed backup removed {path}"
    with Session(engine) as session:
        statuses = {run.status for run in session.exec(select(BackupRun)).all()}
        assert RunStatus.EXPIRED.value not in statuses


def test_daemon_does_not_run_a_job_that_is_not_due(engine: Engine, tmp_path: Path) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    now = utc(2026, 1, 1, 20, 0)  # 23:30 Tehran, before the 02:00 cron
    add_job(engine, created_at=utc(2025, 12, 31), storage_root=storage.root)
    daemon, _, _ = make_daemon(engine, tmp_path, storage, now=now)

    report = daemon.tick(now)

    assert report.runs == []
    with Session(engine) as session:
        assert session.exec(select(BackupRun)).first() is None
