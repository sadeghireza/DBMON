"""Restore test: happy path, refusals, cleanup and fingerprint mismatch."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.base import StorageAdapter
from app.adapters.storage.local import LocalStorageAdapter
from app.config import Settings
from app.core.enums import Engine, RunStatus
from app.core.errors import BackupFailed
from app.core.fingerprint import SourceFingerprint, TableFingerprint, compare_fingerprints
from app.db import create_db_engine, create_tables
from app.models import BackupJob, BackupRun, Server
from app.services.manifests import build_manifest, write_manifest
from app.services.restore_test import (
    SCRATCH_PREFIX,
    is_scratch_name,
    new_scratch_name,
    run_restore_test,
)
from app.services.runtime import JobExecution
from app.services.secrets import SecretCipher
from sqlmodel import Session

FINGERPRINT = SourceFingerprint(
    tables=(
        TableFingerprint(table="public.orders", row_count=3, checksum="aaa"),
        TableFingerprint(table="public.users", row_count=2, checksum="bbb"),
    )
)


class StubAdapter:
    """A PostgreSQL adapter with no database behind it."""

    engine = "postgresql"

    def __init__(
        self,
        restored: SourceFingerprint | None = None,
        *,
        fail_restore: bool = False,
        filled_target: bool = False,
    ) -> None:
        self.restored = restored or FINGERPRINT
        self.fail_restore = fail_restore
        self.filled_target = filled_target
        self.created: list[str] = []
        self.dropped: list[str] = []
        self.databases: dict[str, SourceFingerprint] = {}

    def psql_run(self, server, credential, sql, *, database=None, timeout_seconds=180):
        if sql.startswith("CREATE DATABASE"):
            name = sql.split('"')[1]
            self.created.append(name)
            self.databases[name] = (
                FINGERPRINT if self.filled_target else SourceFingerprint()
            )
            return ""
        if sql.startswith("DROP DATABASE"):
            name = sql.split('"')[1]
            assert name.startswith(SCRATCH_PREFIX), name
            self.dropped.append(name)
            return ""
        raise AssertionError(f"unexpected SQL: {sql}")

    def fingerprint(self, server, credential, *, database=None):
        return self.databases.get(database or server.database, FINGERPRINT)

    def restore(self, artifact, target, credential):
        if self.fail_restore:
            raise BackupFailed(1, "pg_restore failed")
        self.databases[target.database] = self.restored


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'restore.db'}",
        secret_key=key,
        workdir=str(tmp_path / "work"),
        min_artifact_bytes=1,
        _env_file=None,
    )
    engine = create_db_engine(settings.database_url)
    create_tables(engine)
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1)
    data = b"PGDMP" + b"r" * 2048
    source = tmp_path / "appdb.dump"
    source.write_bytes(data)
    stored = storage.put(source, "nightly-appdb.dump")
    now = datetime.now(UTC)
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
            storage_target=str(storage.root),
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        run = BackupRun(
            job_id=job.id or 0,
            status=RunStatus.VERIFIED.value,
            started_at=now,
            finished_at=now,
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            artifact_path=stored.artifact_path,
            manifest_path=stored.manifest_path,
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        job_id = job.id or 0
        run_id = run.id or 0
    manifest = build_manifest(
        artifact_name="nightly-appdb.dump",
        engine="postgresql",
        engine_version="16",
        server_id=1,
        job_id=job_id,
        run_id=run_id,
        started_at=now,
        finished_at=now,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        destination=storage.target,
        tool_version="16.3",
        fingerprint=FINGERPRINT,
    )
    write_manifest(storage, manifest)
    return settings, engine, storage, job_id, run_id


def execution_for(settings, storage, adapter, job_id: int) -> JobExecution:
    from app.core.domain import BackupJobSpec, DatabaseCredential, DatabaseServer

    return JobExecution(
        job=BackupJobSpec(
            name="nightly",
            server_id=1,
            schedule_cron="0 2 * * *",
            storage_target=storage.target,
            remote_target=None,
        ),
        server=DatabaseServer(
            name="pg-main",
            engine=Engine.POSTGRESQL,
            version="16",
            host="127.0.0.1",
            port=5432,
            database="appdb",
        ),
        credential=DatabaseCredential("backup", "not-a-real-password"),
        adapter=adapter,  # type: ignore[arg-type]
        storage=storage,
        remote=None,
    )


def load(engine, job_id: int, run_id: int):
    session = Session(engine)
    job = session.get(BackupJob, job_id)
    run = session.get(BackupRun, run_id)
    assert job is not None and run is not None
    return session, job, run


def test_happy_path_and_cleanup(env) -> None:
    settings, engine, storage, job_id, run_id = env
    adapter = StubAdapter()
    session, job, run = load(engine, job_id, run_id)
    result = run_restore_test(
        session=session,
        run=run,
        job=job,
        execution=execution_for(settings, storage, adapter, job_id),
        settings=settings,
    )
    assert result.status == "passed", result.detail
    assert result.tables_checked == 2
    assert len(adapter.created) == 1
    assert adapter.created[0] == adapter.dropped[0]
    assert run.restore_test_status == "passed"
    assert run.restore_tested_at is not None
    manifest = storage.read_manifest("nightly-appdb.dump")
    assert manifest.restore_test is not None
    assert manifest.restore_test["status"] == "passed"
    session.close()


def test_scratch_name_guard() -> None:
    assert is_scratch_name(new_scratch_name())
    assert not is_scratch_name("appdb")
    assert not is_scratch_name("dbmon_verify_")


def test_refuses_a_run_that_is_not_verified(env) -> None:
    settings, engine, storage, job_id, run_id = env
    adapter = StubAdapter()
    session, job, run = load(engine, job_id, run_id)
    run.status = RunStatus.FAILED.value
    session.add(run)
    session.commit()
    result = run_restore_test(
        session=session,
        run=run,
        job=job,
        execution=execution_for(settings, storage, adapter, job_id),
        settings=settings,
    )
    assert result.status == "refused"
    assert adapter.created == []
    session.close()


def test_refuses_a_manifest_without_a_fingerprint(env) -> None:
    settings, engine, storage, job_id, run_id = env
    adapter = StubAdapter()
    manifest = storage.read_manifest("nightly-appdb.dump")
    from dataclasses import replace

    write_manifest(storage, replace(manifest, fingerprint=None), overwrite=True)
    session, job, run = load(engine, job_id, run_id)
    result = run_restore_test(
        session=session,
        run=run,
        job=job,
        execution=execution_for(settings, storage, adapter, job_id),
        settings=settings,
    )
    assert result.status == "refused"
    assert "fingerprint" in result.detail
    assert adapter.created == []
    session.close()


def test_refuses_a_target_that_is_not_empty(env) -> None:
    settings, engine, storage, job_id, run_id = env
    adapter = StubAdapter(filled_target=True)
    session, job, run = load(engine, job_id, run_id)
    result = run_restore_test(
        session=session,
        run=run,
        job=job,
        execution=execution_for(settings, storage, adapter, job_id),
        settings=settings,
    )
    assert result.status == "refused"
    assert "not empty" in result.detail
    assert adapter.dropped == adapter.created
    session.close()


def test_fingerprint_mismatch_fails_and_drops(env) -> None:
    settings, engine, storage, job_id, run_id = env
    changed = SourceFingerprint(
        tables=(TableFingerprint(table="public.orders", row_count=99, checksum="zzz"),)
    )
    adapter = StubAdapter(restored=changed)
    session, job, run = load(engine, job_id, run_id)
    result = run_restore_test(
        session=session,
        run=run,
        job=job,
        execution=execution_for(settings, storage, adapter, job_id),
        settings=settings,
    )
    assert result.status == "failed"
    assert result.problems
    assert adapter.dropped == adapter.created
    assert run.restore_test_error
    session.close()


def test_failed_restore_still_cleans_up(env) -> None:
    settings, engine, storage, job_id, run_id = env
    adapter = StubAdapter(fail_restore=True)
    session, job, run = load(engine, job_id, run_id)
    result = run_restore_test(
        session=session,
        run=run,
        job=job,
        execution=execution_for(settings, storage, adapter, job_id),
        settings=settings,
    )
    assert result.status == "failed"
    assert adapter.dropped == adapter.created
    session.close()


def test_compare_fingerprints_reports_each_kind_of_difference() -> None:
    restored = SourceFingerprint(
        tables=(
            TableFingerprint(table="public.orders", row_count=3, checksum="different"),
            TableFingerprint(table="public.extra", row_count=1, checksum="x"),
        )
    )
    problems = compare_fingerprints(FINGERPRINT, restored)
    assert any("content differs" in item for item in problems)
    assert any("missing after restore" in item for item in problems)
    assert any("not in the source fingerprint" in item for item in problems)


def test_storage_adapter_is_used_for_the_artifact(env) -> None:
    settings, engine, storage, job_id, run_id = env
    assert isinstance(storage, StorageAdapter)
    adapter = StubAdapter()
    session, job, run = load(engine, job_id, run_id)
    result = run_restore_test(
        session=session,
        run=run,
        job=job,
        execution=execution_for(settings, storage, adapter, job_id),
        settings=settings,
    )
    assert result.passed
    assert Path(storage.root / "nightly-appdb.dump").is_file()
    session.close()
