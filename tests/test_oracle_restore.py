"""Oracle restore test: happy path, mismatch and a loud cleanup failure."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.storage.local import LocalStorageAdapter
from app.config import Settings
from app.core.domain import BackupJobSpec, DatabaseCredential, DatabaseServer
from app.core.enums import Engine, RunStatus
from app.core.fingerprint import ObjectFingerprint, SourceFingerprint, TableFingerprint
from app.db import create_db_engine, create_tables
from app.models import BackupJob, BackupRun, Server
from app.services import runtime
from app.services.manifests import build_manifest, write_manifest
from app.services.restore_test import _remap_choices, _rename_owner, run_restore_test
from app.services.runtime import JobExecution
from app.services.secrets import SecretCipher, save_credential
from sqlmodel import Session, select

SOURCE = SourceFingerprint(
    tables=(
        TableFingerprint("APP.ORDERS", 3, "aaa"),
        TableFingerprint("APP.USERS", 2, "bbb"),
    ),
    objects=(ObjectFingerprint("APP", "TABLE", 2),),
)


class FakeOracleAdapter:
    """An Oracle adapter with no database behind it."""

    engine = "oracle"

    def __init__(self, *, checksum: str = "aaa", drop_ok: bool = True) -> None:
        self.checksum = checksum
        self.drop_ok = drop_ok
        self.created: list[str] = []
        self.dropped: list[str] = []
        self.imported: tuple[str, str, str] | None = None
        self.password = ""

    def create_scratch_schema(self, server, credential, schema: str, password: str) -> None:
        self.created.append(schema)
        self.password = password

    def import_into_schema(
        self,
        artifact,
        server,
        credential,
        *,
        source_owner: str,
        schema: str,
        remap_tablespace: str = "",
    ) -> None:
        self.imported = (source_owner, schema, remap_tablespace)

    def fingerprint(self, server, credential, *, database=None, owners=None):
        owner = (owners or ("UNKNOWN",))[0]
        return SourceFingerprint(
            tables=(
                TableFingerprint(f"{owner}.ORDERS", 3, self.checksum),
                TableFingerprint(f"{owner}.USERS", 2, "bbb"),
            ),
            objects=(ObjectFingerprint(owner, "TABLE", 2),),
        )

    def drop_scratch_schema(self, server, credential, schema: str):
        self.dropped.append(schema)
        if self.drop_ok:
            return True, ""
        return False, "ORA-01940: cannot drop a user that is currently connected"


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    monkeypatch.setenv("DBMON_FIELD_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'oracle.db'}",
        secret_key=key,
        field_key=key,
        workdir=str(tmp_path / "work"),
        min_artifact_bytes=1,
        _env_file=None,
    )
    engine = create_db_engine(settings.database_url)
    create_tables(engine)
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1)
    source_file = tmp_path / "oracle.tar.gz"
    source_file.write_bytes(b"DUMP" + b"o" * 2048)
    stored = storage.put(source_file, "nightly-oracle.tar.gz")
    now = datetime.now(UTC)
    cipher = SecretCipher.from_environment()
    with Session(engine) as session:
        source_server = Server(
            name="ora-main",
            engine="oracle",
            version="19c",
            host="127.0.0.1",
            port=1521,
            database="ORCLPDB1",
        )
        session.add(source_server)
        session.commit()
        session.refresh(source_server)
        source_secret = save_credential(
            session,
            cipher,
            "server:ora-main",
            DatabaseCredential("dbmon_backup", "not-a-real-password"),
        )
        source_server.credential_ref = source_secret.id
        scratch_server = Server(
            name="ora-test",
            engine="oracle",
            version="19c",
            host="ora-test.example.com",
            port=1521,
            database="ORCLTEST",
            is_scratch=True,
        )
        session.add(scratch_server)
        session.commit()
        session.refresh(scratch_server)
        scratch_secret = save_credential(
            session,
            cipher,
            "server:ora-test",
            DatabaseCredential("dbmon_test", "another-not-a-real-password"),
        )
        scratch_server.credential_ref = scratch_secret.id
        session.add(scratch_server)
        job = BackupJob(
            name="nightly",
            server_id=source_server.id or 0,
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
        artifact_name="nightly-oracle.tar.gz",
        engine="oracle",
        engine_version="19c",
        server_id=1,
        job_id=job_id,
        run_id=run_id,
        started_at=now,
        finished_at=now,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        destination=storage.target,
        tool_version=".".join(["19", "0", "0", "0", "0"]),
        fingerprint=SOURCE,
    )
    write_manifest(storage, manifest)
    return settings, engine, storage, job_id, run_id


def execution_for(storage) -> JobExecution:
    return JobExecution(
        job=BackupJobSpec(
            name="nightly",
            server_id=1,
            schedule_cron="0 2 * * *",
            storage_target=storage.target,
        ),
        server=DatabaseServer(
            name="ora-main",
            engine=Engine.ORACLE,
            version="19c",
            host="127.0.0.1",
            port=1521,
            database="ORCLPDB1",
        ),
        credential=DatabaseCredential("dbmon_backup", "not-a-real-password"),
        adapter=FakeOracleAdapter(),  # type: ignore[arg-type]
        storage=storage,
        remote=None,
    )


def load(engine, job_id: int, run_id: int):
    session = Session(engine)
    job = session.get(BackupJob, job_id)
    run = session.get(BackupRun, run_id)
    assert job is not None and run is not None
    return session, job, run


def run(env, adapter: FakeOracleAdapter, monkeypatch):
    settings, engine, storage, job_id, run_id = env
    monkeypatch.setattr(runtime, "build_adapter", lambda _row, _settings: adapter)
    session, job, run_row = load(engine, job_id, run_id)
    result = run_restore_test(
        session=session,
        run=run_row,
        job=job,
        execution=execution_for(storage),
        settings=settings,
    )
    return session, run_row, result


def test_happy_path_into_a_scratch_schema(env, monkeypatch) -> None:
    adapter = FakeOracleAdapter()
    session, run_row, result = run(env, adapter, monkeypatch)
    assert result.status == "passed", result.detail
    assert result.tables_checked == 2
    assert adapter.created[0].startswith("DBMON_V_")
    assert adapter.dropped == adapter.created
    assert adapter.imported is not None
    assert adapter.imported[0] == "APP"
    assert adapter.imported[1] == adapter.created[0]
    assert adapter.password and adapter.password != ""
    assert run_row.restore_test_status == "passed"
    session.close()


def test_a_content_mismatch_fails_the_test(env, monkeypatch) -> None:
    adapter = FakeOracleAdapter(checksum="zzz")
    session, run_row, result = run(env, adapter, monkeypatch)
    assert result.status == "failed"
    assert any("content differs" in problem for problem in result.problems)
    assert adapter.dropped == adapter.created
    session.close()


def test_a_failed_cleanup_is_loud_in_the_run_record(env, monkeypatch) -> None:
    adapter = FakeOracleAdapter(drop_ok=False)
    session, run_row, result = run(env, adapter, monkeypatch)
    assert result.status == "failed"
    assert result.detail.startswith("CLEANUP FAILED")
    assert "ORA-01940" in result.detail
    assert run_row.restore_test_error is not None
    assert "CLEANUP FAILED" in run_row.restore_test_error
    session.close()


def test_a_missing_scratch_server_refuses_the_test(env, monkeypatch) -> None:
    settings, engine, storage, job_id, run_id = env
    with Session(engine) as session:
        row = session.exec(select(Server).where(Server.name == "ora-test")).first()
        assert row is not None
        row.is_scratch = False
        session.add(row)
        session.commit()
    adapter = FakeOracleAdapter()
    monkeypatch.setattr(runtime, "build_adapter", lambda _row, _settings: adapter)
    with Session(engine) as fresh:
        job = fresh.get(BackupJob, job_id)
        run_row = fresh.get(BackupRun, run_id)
        assert job is not None and run_row is not None
        outcome = run_restore_test(
            session=fresh,
            run=run_row,
            job=job,
            execution=execution_for(storage),
            settings=settings,
        )
    assert outcome.status == "refused"
    assert "test server" in outcome.detail
    assert adapter.created == []


def test_rename_owner_moves_only_the_restored_tables() -> None:
    renamed = _rename_owner(SOURCE, "DBMON_V_ABC", "APP")
    assert [table.table for table in renamed.tables] == ["APP.ORDERS", "APP.USERS"]
    assert renamed.tables[0].checksum == "aaa"


def test_remap_choices_accept_the_target_schema() -> None:
    class Job:
        oracle_remap_schema = "MY_RESTORE"
        oracle_remap_tablespace = "USERS:TESTDATA"

    tablespace, owner = _remap_choices(Job(), SOURCE)  # type: ignore[arg-type]
    assert owner == "APP"
    assert tablespace == "USERS:TESTDATA"
