"""Per-job retention policy: selection, chain safety, preview, apply and audit."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.hashing import sha256_file
from app.adapters.storage.local import LocalStorageAdapter
from app.api.app import create_app
from app.config import Settings
from app.core.domain import BackupArtifact, BucketRetentionPolicy, RunSnapshot
from app.core.enums import Engine as DbEngine
from app.core.enums import RunStatus
from app.core.retention import select_for_bucket_deletion
from app.db import create_db_engine, create_tables
from app.models import Agent, AuditEvent, BackupJob, BackupRun, Server
from app.services.retention import apply_retention
from app.services.secrets import SecretCipher
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from tests.conftest import login, seed_admin, write_test_manifest


def moment(year: int, month: int = 1, day: int = 1) -> datetime:
    return datetime(year, month, day, 12, 0, tzinfo=UTC)


def snap(run_id: int, year: int, month: int = 1, day: int = 1) -> RunSnapshot:
    return RunSnapshot(
        run_id=run_id,
        job_id=1,
        status=RunStatus.VERIFIED,
        finished_at=moment(year, month, day),
        size_bytes=100,
    )


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'policy.db'}")
    create_tables(engine)
    return engine


def add_server(session: Session) -> int:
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
    return server.id or 0


def add_job(
    session: Session,
    root: Path,
    *,
    server_id: int,
    name: str,
    daily: int = 1,
    weekly: int = 0,
    monthly: int = 0,
    yearly: int = 0,
    days: int = 0,
    copies: int = 1,
    cap: float = 0,
    parent_id: int | None = None,
    agent_id: int | None = None,
) -> BackupJob:
    job = BackupJob(
        name=name,
        server_id=server_id,
        parent_job_id=parent_id,
        agent_id=agent_id,
        agent_delivery="upload" if agent_id else "local",
        schedule_cron="0 2 * * *",
        storage_target=str(root),
        timezone="UTC",
        keep_daily=daily,
        keep_weekly=weekly,
        keep_monthly=monthly,
        keep_yearly=yearly,
        retention_days=days,
        retention_copies=copies,
        size_cap_gb=cap,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def add_run(
    session: Session,
    root: Path,
    job_id: int,
    label: str,
    when: datetime,
    data: bytes = b"PGDMP" * 200,
) -> tuple[int, Path]:
    storage = LocalStorageAdapter(root, min_size_bytes=1)
    source = root.parent / f"src-{label}.dump"
    source.write_bytes(data)
    artifact = BackupArtifact(
        path=source,
        size_bytes=len(data),
        sha256=sha256_file(source),
        engine=DbEngine.POSTGRESQL,
        database="appdb",
        created_at=when,
    )
    stored = storage.store(artifact, f"{label}.dump")
    write_test_manifest(
        storage, f"{label}.dump", size_bytes=stored.size_bytes, sha256=stored.sha256
    )
    run = BackupRun(
        job_id=job_id,
        status=RunStatus.VERIFIED.value,
        started_at=when,
        finished_at=when,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        artifact_path=stored.artifact_path,
        manifest_path=stored.manifest_path,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run.id or 0, Path(stored.artifact_path)


# -- selection rules --------------------------------------------------------


def test_gfs_keeps_the_newest_run_per_bucket() -> None:
    runs = [
        snap(1, 2023, 12),
        snap(2, 2024, 12),
        snap(3, 2025, 12),
        snap(4, 2026, 1),
    ]
    policy = BucketRetentionPolicy(
        keep_daily=1,
        keep_weekly=0,
        keep_monthly=0,
        keep_yearly=2,
        keep_days=0,
        keep_copies=1,
        timezone="UTC",
    )
    expired = select_for_bucket_deletion(runs, policy, moment(2026, 2))
    assert [run.run_id for run in expired] == [1, 2]


def test_the_keep_window_and_copy_count_protect_recent_runs() -> None:
    runs = [snap(1, 2026, 1, 1), snap(2, 2026, 1, 2), snap(3, 2026, 1, 3)]
    policy = BucketRetentionPolicy(
        keep_daily=1,
        keep_weekly=0,
        keep_monthly=0,
        keep_yearly=0,
        keep_days=10,
        keep_copies=2,
        timezone="UTC",
    )
    expired = select_for_bucket_deletion(runs, policy, moment(2026, 1, 20))
    assert [run.run_id for run in expired] == [1]


# -- chain safety -----------------------------------------------------------


def test_a_parent_full_is_kept_while_a_retained_child_needs_it(
    engine: Engine, tmp_path: Path
) -> None:
    root = tmp_path / "backups"
    root.mkdir(parents=True)
    with Session(engine) as session:
        server_id = add_server(session)
        parent = add_job(session, root, server_id=server_id, name="full-job", daily=1)
        child = add_job(
            session,
            root,
            server_id=server_id,
            name="log-job",
            daily=1,
            parent_id=parent.id,
        )
        add_run(session, root, parent.id or 0, "full-0101", moment(2026, 1, 1))
        kept_parent_id, kept_parent = add_run(
            session, root, parent.id or 0, "full-0102", moment(2026, 1, 2)
        )
        add_run(session, root, parent.id or 0, "full-0104", moment(2026, 1, 4))
        add_run(session, root, child.id or 0, "log-0103", moment(2026, 1, 3))

        report = apply_retention(session, parent, now=moment(2026, 1, 10))
        removed = {action.run_id for action in report.deleted}
        assert kept_parent_id not in removed
        assert kept_parent.exists()
        assert any("needed by retained run" in item for item in report.skipped)


# -- preview and apply ------------------------------------------------------


def test_preview_changes_nothing_and_apply_deletes_only_the_selected_file(
    engine: Engine, tmp_path: Path
) -> None:
    root = tmp_path / "backups"
    root.mkdir(parents=True)
    with Session(engine) as session:
        server_id = add_server(session)
        job = add_job(
            session, root, server_id=server_id, name="nightly", daily=1, copies=2
        )
        old_id, old_file = add_run(
            session, root, job.id or 0, "old", moment(2026, 1, 1), b"A" * 500
        )
        _, middle_file = add_run(
            session, root, job.id or 0, "middle", moment(2026, 1, 2), b"B" * 500
        )
        _, newest_file = add_run(
            session, root, job.id or 0, "newest", moment(2026, 1, 3), b"C" * 500
        )

        preview = apply_retention(session, job, dry_run=True, now=moment(2026, 1, 10))
        assert [action.run_id for action in preview.planned] == [old_id]
        assert preview.deleted == ()
        assert old_file.exists()
        assert session.exec(select(AuditEvent)).all() == []

        applied = apply_retention(session, job, actor="operator", now=moment(2026, 1, 10))
        assert [action.run_id for action in applied.deleted] == [old_id]
        assert not old_file.exists()
        assert middle_file.exists()
        assert newest_file.exists()

        old = session.get(BackupRun, old_id)
        assert old is not None and old.status == RunStatus.EXPIRED.value
        event = session.exec(select(AuditEvent)).one()
        assert event.kind == "retention_applied"
        assert event.actor == "operator"
        details = event.details or ""
        assert '"removed_run_ids": [1]' in details
        assert '"policy_before"' in details
        assert '"policy_after"' in details
        assert '"bytes_freed"' in details


def test_a_held_run_is_never_deleted(engine: Engine, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    root.mkdir(parents=True)
    with Session(engine) as session:
        server_id = add_server(session)
        job = add_job(session, root, server_id=server_id, name="nightly", daily=1)
        held_id, held_file = add_run(session, root, job.id or 0, "held", moment(2026, 1, 1))
        add_run(session, root, job.id or 0, "new", moment(2026, 1, 2))
        run = session.get(BackupRun, held_id)
        assert run is not None
        run.held = True
        session.add(run)
        session.commit()

        report = apply_retention(session, job, now=moment(2026, 1, 10))
        assert report.deleted == ()
        assert held_file.exists()
        assert any(action.reason == "legal hold" for action in report.kept)


def test_an_agent_run_is_marked_pending_and_the_file_stays(
    engine: Engine, tmp_path: Path
) -> None:
    root = tmp_path / "backups"
    root.mkdir(parents=True)
    with Session(engine) as session:
        server_id = add_server(session)
        agent = Agent(name="site-a", revoked=False)
        session.add(agent)
        session.commit()
        session.refresh(agent)
        job = add_job(
            session,
            root,
            server_id=server_id,
            name="nightly",
            daily=1,
            agent_id=agent.id,
        )
        old_id, old_file = add_run(session, root, job.id or 0, "old", moment(2026, 1, 1))
        add_run(session, root, job.id or 0, "new", moment(2026, 1, 2))

        preview = apply_retention(session, job, dry_run=True, now=moment(2026, 1, 10))
        assert preview.agent_pending == (old_id,)
        assert old_file.exists()

        report = apply_retention(session, job, now=moment(2026, 1, 10))
        assert report.deleted == ()
        assert report.agent_pending == (old_id,)
        run = session.get(BackupRun, old_id)
        assert run is not None
        assert run.agent_cleanup == "pending"
        assert run.status == RunStatus.VERIFIED.value
        assert old_file.exists()


# -- API --------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'api.db'}",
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
            server_id = add_server(session)
        test_client.server_id = server_id  # type: ignore[attr-defined]
        seed_admin(engine)
        login(test_client)
        yield test_client


def test_the_api_previews_applies_and_lists_a_cleanup(
    client: TestClient, tmp_path: Path
) -> None:
    root = tmp_path / "backups"
    root.mkdir(parents=True)
    created = client.post(
        "/api/jobs",
        json={
            "name": "nightly",
            "server_id": client.server_id,  # type: ignore[attr-defined]
            "schedule_cron": "0 2 * * *",
            "timezone": "UTC",
            "storage_target": str(root),
            "retention_days": 0,
            "retention_copies": 1,
            "keep_daily": 1,
            "keep_weekly": 0,
            "keep_monthly": 0,
            "keep_yearly": 0,
            "size_cap_gb": 0,
            "enabled": True,
        },
    )
    assert created.status_code == 201, created.text
    job = created.json()
    assert "daily 0 days" in job["retention_summary"]

    engine = create_db_engine(client.app.state.settings.database_url)
    with Session(engine) as session:
        old_id, old_file = add_run(session, root, job["id"], "old", moment(2026, 1, 1))
        add_run(session, root, job["id"], "new", moment(2026, 1, 2))

    preview = client.post(f"/api/jobs/{job['id']}/retention-preview")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert [row["run_id"] for row in body["files"]] == [old_id]
    assert body["files"][0]["reason"]
    assert body["bytes_freed"] > 0
    assert body["kept"]
    assert old_file.exists()
    with Session(engine) as session:
        assert session.exec(select(AuditEvent)).all() == []

    applied = client.post(f"/api/jobs/{job['id']}/cleanup")
    assert applied.status_code == 200, applied.text
    assert applied.json()["removed_run_ids"] == [old_id]
    assert not old_file.exists()

    listed = client.get(f"/api/jobs/{job['id']}/cleanups")
    assert listed.status_code == 200
    rows = listed.json()
    assert len(rows) == 1
    assert rows[0]["removed_run_ids"] == [old_id]
    assert rows[0]["bytes_freed"] == applied.json()["bytes_freed"]
    assert rows[0]["policy_before"]["keep_daily"] == 1


def test_cleanup_of_an_unknown_job_is_refused(client: TestClient) -> None:
    assert client.post("/api/jobs/9999/retention-preview").status_code == 404
    assert client.post("/api/jobs/9999/cleanup").status_code == 404
    assert client.get("/api/jobs/9999/cleanups").status_code == 404
