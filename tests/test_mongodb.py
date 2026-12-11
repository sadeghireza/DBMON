"""MongoDB adapter tests with fake client tools.

No MongoDB server and no tools are needed: the fake runner answers each shell
script and writes the archive files that the real tools would write. The
password must stay inside one --uri argument, and never reach an artifact or
an error message.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import quote

import pytest
from app.adapters.mongo import (
    DIFFERENTIAL_REFUSAL,
    OPLOG_OFF,
    MongoAdapter,
)
from app.adapters.mongo_location import folder_report, normalize_folder
from app.adapters.storage.local import LocalStorageAdapter
from app.core.domain import BackupJobSpec, BackupOptions, DatabaseCredential, DatabaseServer
from app.core.enums import Engine, RunStatus
from app.core.errors import DbmonError, MongoFailed, MongoToolMissing
from app.core.health import HealthRules
from app.services.backup import run_backup

PASSWORD = "S3cret!pass"
FOLDER = "/var/backups/dbmon"
VERSION = ".".join(["7", "0", "4"])


class FakeMongo:
    """Answers the shell scripts and writes the archives the tools write."""

    def __init__(
        self,
        *,
        version: str = VERSION,
        replica_set: str = "rs0",
        term: int = 5,
        collections: tuple[tuple[str, int], ...] = (("orders", 3), ("notes", 5)),
        dump_exit: int = 0,
        restore_exit: int = 0,
        drop_exit: int = 0,
        stderr: str = "",
        payload: bytes = b"\x1f\x8b" + b"a" * 4096,
        write_dump: bool = True,
        write_restore: bool = True,
        oplog_last: int = 100,
        oplog_first: int = 90,
    ) -> None:
        self.version = version
        self.replica_set = replica_set
        self.term = term
        self.collections = collections
        self.dump_exit = dump_exit
        self.restore_exit = restore_exit
        self.drop_exit = drop_exit
        self.stderr = stderr
        self.payload = payload
        self.write_dump = write_dump
        self.write_restore = write_restore
        self.oplog_last = oplog_last
        self.oplog_first = oplog_first
        self.calls: list[list[str]] = []

    def run(
        self,
        argv: Sequence[str],
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
    ) -> CommandResultLike:
        self.calls.append(list(argv))
        name = Path(argv[0]).name
        if name == "mongodump":
            return self.answer_dump(argv)
        if name == "mongorestore":
            return self.answer_restore(argv)
        return self.answer_shell(str(argv[-1]))

    def run_streaming(self, *args, **kwargs):  # pragma: no cover - not used
        raise AssertionError("the MongoDB tools do not stream")

    def answer_dump(self, argv: Sequence[str]) -> CommandResultLike:
        match = next(
            (item for item in argv if str(item).startswith("--archive=")), ""
        )
        target = Path(str(match).split("=", 1)[1]) if match else Path("dump.archive")
        if self.dump_exit == 0 and self.write_dump:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.payload)
        return result(self.dump_exit, "", self.stderr if self.dump_exit else "")

    def answer_restore(self, argv: Sequence[str]) -> CommandResultLike:
        return result(self.restore_exit, "", self.stderr if self.restore_exit else "")

    def answer_shell(self, script: str) -> CommandResultLike:
        if "db.version()" in script:
            return result(0, self.version + "\n", "")
        if "hello" in script or "isMaster" in script:
            hello = {"isWritablePrimary": True, "term": self.term}
            if self.replica_set:
                hello["setName"] = self.replica_set
            return result(0, json.dumps(hello) + "\n", "")
        if "oplog.rs" in script:
            if self.oplog_last is None:
                return result(0, json.dumps({"last": None, "first": None}) + "\n", "")
            window = {
                "last": {"$timestamp": {"t": self.oplog_last, "i": 1}},
                "first": {"$timestamp": {"t": self.oplog_first, "i": 1}},
            }
            return result(0, json.dumps(window) + "\n", "")
        if "getCollectionNames" in script:
            pairs = [[name, count] for name, count in self.collections]
            return result(0, json.dumps(pairs) + "\n", "")
        if "dropDatabase" in script:
            return result(self.drop_exit, "", self.stderr if self.drop_exit else "")
        return result(0, "", "")


class CommandResultLike:
    """The shape the adapter reads from ``CommandRunner.run``."""

    def __init__(
        self, argv: tuple[str, ...], exit_code: int, stdout: str, stderr: str
    ) -> None:
        self.argv = argv
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.duration_seconds = 0.1


def result(exit_code: int, stdout: str, stderr: str) -> CommandResultLike:
    return CommandResultLike((), exit_code, stdout, stderr)


def make_adapter(
    tmp_path: Path,
    fake: FakeMongo,
    *,
    version: str = "7.0",
    paths: bool = True,
) -> MongoAdapter:
    folder = tmp_path / "dumps"
    folder.mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin"}
    adapter = MongoAdapter(
        fake,  # type: ignore[arg-type]
        str(folder / "mongosh") if paths else "",
        dump=str(folder / "mongodump") if paths else "",
        restore=str(folder / "mongorestore") if paths else "",
        version=version,
        min_artifact_bytes=1,
        min_free_bytes=1,
        environ=env,
    )
    adapter.default_folder = str(folder)
    return adapter


def server(version: str = "7.0") -> DatabaseServer:
    return DatabaseServer(
        name="mongo-main",
        engine=Engine.MONGODB,
        version=version,
        host="mongo.example.com",
        port=27017,
        database="app",
    )


def credential() -> DatabaseCredential:
    return DatabaseCredential(username="dbmon_backup", password=PASSWORD)


def backup(adapter: MongoAdapter, tmp_path: Path, kind: str = "full"):
    return adapter.backup_with_options(
        server(),
        credential(),
        tmp_path / "work",
        options=BackupOptions(backup_kind=kind, target_prefix="nightly"),
    )


def uri_index(adapter: MongoAdapter, fake: FakeMongo) -> int:
    call = next(call for call in fake.calls if "--uri" in call)
    return call.index("--uri") + 1


def test_connect_test_shows_the_version_and_the_family(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMongo())
    message = adapter.connect_test(server(), credential())
    assert VERSION in message
    assert "family 7.0" in message
    assert "supported" in message
    assert adapter.detected_version == VERSION
    assert PASSWORD not in message


def test_kinds_are_full_differential_and_oplog(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMongo())
    keys = [kind.key for kind in adapter.backup_kinds()]
    assert keys == ["full", "differential", "transaction_log"]
    refusal = next(kind for kind in adapter.backup_kinds() if kind.key == "differential")
    assert refusal.implemented is False
    assert "no differential backup" in refusal.refused_reason


def test_full_dump_on_a_standalone_uses_db_and_no_oplog(tmp_path) -> None:
    fake = FakeMongo(replica_set="")
    adapter = make_adapter(tmp_path, fake)
    artifact = backup(adapter, tmp_path)
    call = next(call for call in fake.calls if Path(call[0]).name == "mongodump")
    assert "--gzip" in call
    assert any(str(item).startswith("--archive=") for item in call)
    assert "--oplog" not in call
    assert "--db" in call and call[call.index("--db") + 1] == "app"
    assert artifact.path.suffix == ".archive"
    assert artifact.engine is Engine.MONGODB
    assert artifact.details is not None
    assert artifact.details["oplog"] is False
    assert artifact.details["scope"] == "database"
    assert PASSWORD.encode() not in artifact.path.read_bytes()


def test_full_dump_on_a_replica_set_uses_oplog_and_writes_a_marker(tmp_path) -> None:
    fake = FakeMongo()
    adapter = make_adapter(tmp_path, fake)
    artifact = backup(adapter, tmp_path)
    call = next(call for call in fake.calls if Path(call[0]).name == "mongodump")
    assert "--oplog" in call
    assert "--db" not in call
    assert artifact.details is not None
    assert artifact.details["replica_set"] == "rs0"
    assert artifact.details["scope"] == "instance"
    assert artifact.details["term"] == 5
    markers = list((tmp_path / "dumps").glob("*.archive.oplog.json"))
    assert len(markers) == 1
    payload = json.loads(markers[0].read_text())
    assert payload["oplog_ts"] == {"$timestamp": {"t": 100, "i": 1}}
    assert markers[0].stat().st_mode & 0o777 == 0o600


def test_differential_is_refused_with_the_oplog_sentence(tmp_path) -> None:
    fake = FakeMongo()
    adapter = make_adapter(tmp_path, fake)
    with pytest.raises(DbmonError) as caught:
        backup(adapter, tmp_path, kind="differential")
    assert str(caught.value) == DIFFERENTIAL_REFUSAL
    assert "oplog" in str(caught.value)
    assert fake.calls == []


def test_a_standalone_refuses_the_oplog_kind_and_names_the_setting(tmp_path) -> None:
    fake = FakeMongo(replica_set="")
    adapter = make_adapter(tmp_path, fake)
    with pytest.raises(DbmonError) as caught:
        backup(adapter, tmp_path, kind="transaction_log")
    assert str(caught.value) == OPLOG_OFF
    assert "replSetName" in str(caught.value)
    assert not any(Path(call[0]).name == "mongodump" for call in fake.calls)


def test_oplog_run_starts_at_the_newest_full_dump(tmp_path) -> None:
    fake = FakeMongo()
    adapter = make_adapter(tmp_path, fake)
    backup(adapter, tmp_path)
    marker = next((tmp_path / "dumps").glob("*.archive.oplog.json"))
    start = json.loads(marker.read_text())["oplog_ts"]
    artifact = backup(adapter, tmp_path, kind="transaction_log")
    call = next(
        call
        for call in fake.calls
        if Path(call[0]).name == "mongodump" and "oplog.rs" in call
    )
    query = call[call.index("--query") + 1]
    assert json.loads(query)["ts"]["$gt"] == start
    assert "--db" in call and call[call.index("--db") + 1] == "local"
    assert "--collection" in call and call[call.index("--collection") + 1] == "oplog.rs"
    assert artifact.details is not None
    assert artifact.details["kind"] == "transaction_log"
    assert artifact.details["start_source"] == "newest full dump"
    assert artifact.details["oplog_end"] == {"$timestamp": {"t": 100, "i": 1}}
    assert artifact.details["term"] == 5


def test_oplog_run_falls_back_to_the_oldest_entry(tmp_path) -> None:
    fake = FakeMongo()
    adapter = make_adapter(tmp_path, fake)
    artifact = backup(adapter, tmp_path, kind="transaction_log")
    assert artifact.details is not None
    assert artifact.details["start_source"] == "oldest oplog entry"
    assert artifact.details["oplog_start"] == {"$timestamp": {"t": 90, "i": 1}}


def test_a_failed_dump_reports_the_error_without_the_password(tmp_path) -> None:
    encoded = quote(PASSWORD, safe="")
    fake = FakeMongo(
        dump_exit=2,
        stderr=f"Failed: authentication failed for {PASSWORD} ({encoded})",
    )
    adapter = make_adapter(tmp_path, fake)
    with pytest.raises(MongoFailed) as caught:
        backup(adapter, tmp_path)
    assert "authentication failed" in str(caught.value)
    assert PASSWORD not in str(caught.value)
    assert encoded not in str(caught.value)


def test_a_missing_tool_names_the_binary_and_the_setting(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMongo(), paths=False)
    with pytest.raises(MongoToolMissing) as caught:
        adapter.connect_test(server(), credential())
    message = str(caught.value)
    assert "'mongosh'" in message
    assert "DBMON_MONGO_SHELL_PATH" in message
    assert PASSWORD not in message


def test_the_password_is_only_inside_one_uri_argument(tmp_path) -> None:
    fake = FakeMongo()
    adapter = make_adapter(tmp_path, fake)
    artifact = backup(adapter, tmp_path)
    adapter.fingerprint(server(), credential())
    adapter.check_location(server(), credential(), str(tmp_path))
    encoded = quote(PASSWORD, safe="")
    for call in fake.calls:
        assert PASSWORD not in " ".join(call)
        holders = [item for item in call if encoded in item]
        assert len(holders) <= 1
        for item in holders:
            assert item.startswith("mongodb://")
    assert PASSWORD.encode() not in artifact.path.read_bytes()
    assert encoded.encode() not in artifact.path.read_bytes()


def test_folder_check_ok(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMongo())
    report = adapter.check_location(server(), credential(), str(tmp_path))
    assert report.ok, report.message
    assert "can write to it" in report.message


def test_folder_check_missing_folder(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMongo())
    report = adapter.check_location(server(), credential(), str(tmp_path / "not-there"))
    assert report.ok is False
    assert "does not exist on the DBMON host" in report.message


def test_folder_check_not_a_folder(tmp_path) -> None:
    file_path = tmp_path / "a-file"
    file_path.write_text("x")
    report = folder_report(str(file_path), min_free_bytes=1)
    assert report.ok is False
    assert "is a file, not a folder" in report.message


def test_folder_check_low_space(tmp_path) -> None:
    report = folder_report(str(tmp_path), min_free_bytes=10**18)
    assert report.ok is False
    assert "free, so free some space" in report.message


def test_folder_check_needs_an_absolute_path(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMongo())
    report = adapter.check_location(server(), credential(), "backups/mongo")
    assert report.ok is False
    assert "not an absolute path" in report.message
    assert adapter._runner.calls == []  # type: ignore[attr-defined]


def test_folder_helpers() -> None:
    folder, problem = normalize_folder("/var/backups/dbmon/")
    assert folder == "/var/backups/dbmon" and problem == ""
    assert normalize_folder("")[1]


def test_fingerprint_reads_collections_and_counts(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMongo())
    fingerprint = adapter.fingerprint(server(), credential())
    assert [table.table for table in fingerprint.tables] == ["app.orders", "app.notes"]
    assert fingerprint.tables[0].row_count == 3
    assert fingerprint.objects[0].count == 2


def test_verify_reports_size_and_hash(tmp_path) -> None:
    adapter = make_adapter(tmp_path, FakeMongo())
    artifact = backup(adapter, tmp_path)
    report = adapter.verify(artifact.path, HealthRules(minimum_size_bytes=1))
    assert report.size_bytes == artifact.size_bytes
    assert report.sha256 == artifact.sha256


def test_restore_uses_ns_from_and_ns_to(tmp_path) -> None:
    fake = FakeMongo()
    adapter = make_adapter(tmp_path, fake)
    artifact = backup(adapter, tmp_path)
    target = DatabaseServer(
        name="mongo-main",
        engine=Engine.MONGODB,
        version="7.0",
        host="mongo.example.com",
        port=27017,
        database="dbmon_verify_abc123",
        is_scratch=True,
    )
    adapter.restore_source = "app"
    outcome = adapter.restore(artifact.path, target, credential())
    call = next(call for call in fake.calls if Path(call[0]).name == "mongorestore")
    assert "--nsFrom" in call and call[call.index("--nsFrom") + 1] == "app.*"
    assert "--nsTo" in call
    assert call[call.index("--nsTo") + 1] == "dbmon_verify_abc123.*"
    assert outcome.database == "dbmon_verify_abc123"
    with pytest.raises(DbmonError, match="scratch"):
        adapter.restore(artifact.path, server(), credential())


def test_drop_scratch_database_returns_a_result(tmp_path) -> None:
    fake = FakeMongo(drop_exit=1, stderr="not authorized")
    adapter = make_adapter(tmp_path, fake)
    ok, note = adapter.drop_scratch_database(server(), credential(), "dbmon_verify_abc")
    assert ok is False
    assert "not authorized" in note
    ok, note = adapter.drop_scratch_database(server(), credential(), "app")
    assert ok is False and "dbmon_verify_" in note


def test_run_backup_refuses_before_the_dump_when_the_folder_is_missing(tmp_path) -> None:
    fake = FakeMongo()
    adapter = make_adapter(tmp_path, fake)
    job = BackupJobSpec(
        name="nightly-mongo",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target=str(tmp_path / "backups"),
        oracle_directory=str(tmp_path / "not-there"),
    )
    outcome = run_backup(
        job,
        server(),
        credential(),
        adapter,
        LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1),
        tmp_path / "work",
        tmp_path / "run.log",
    )
    assert outcome.status is RunStatus.FAILED
    assert outcome.error is not None
    assert "does not exist on the DBMON host" in outcome.error
    assert not any(Path(call[0]).name == "mongodump" for call in fake.calls)


def test_run_backup_stores_the_archive(tmp_path) -> None:
    fake = FakeMongo()
    adapter = make_adapter(tmp_path, fake)
    job = BackupJobSpec(
        name="nightly-mongo",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target=str(tmp_path / "backups"),
        oracle_directory=str(tmp_path / "dumps"),
        oracle_file_prefix="nightly",
    )
    outcome = run_backup(
        job,
        server(),
        credential(),
        adapter,
        LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1),
        tmp_path / "work",
        tmp_path / "run.log",
    )
    assert outcome.status is RunStatus.VERIFIED, outcome.error


# --- API ------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    from app.adapters.base import LocationReport
    from app.api.app import create_app
    from app.api.routers import jobs as jobs_router
    from app.config import Settings
    from app.db import create_db_engine
    from app.services.secrets import SecretCipher
    from fastapi.testclient import TestClient

    from tests.conftest import login, seed_admin

    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'mongo.db'}",
        secret_key=key,
        field_key=key,
        min_artifact_bytes=1,
        _env_file=None,
    )
    app = create_app(settings)
    folder = str(tmp_path / "dumps")
    monkeypatch.setattr(
        jobs_router,
        "build_adapter",
        lambda _row, _settings: type(
            "Stub",
            (),
            {
                "check_location": lambda self, _server, _credential, _folder: LocationReport(
                    ok=True,
                    message=f"The folder {_folder} exists and DBMON can write to it.",
                    path=_folder,
                    free_bytes=1024,
                )
            },
        )(),
    )
    with TestClient(app) as test_client:
        seed_admin(create_db_engine(settings.database_url))
        login(test_client)
        yield test_client, folder


def add_server(client) -> int:
    response = client.post(
        "/api/servers",
        json={
            "name": "mongo-main",
            "engine": "mongodb",
            "version": "7.0",
            "host": "mongo.example.com",
            "port": 27017,
            "database": "app",
            "username": "dbmon_backup",
            "password": "not-a-real-password",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["engine"] == "mongodb"
    assert body["version_label"] == "MongoDB 7.0"
    assert "backup" in body["min_privileges"][0]
    return body["id"]


def test_a_mongodb_job_needs_the_dump_folder(client) -> None:
    test_client, folder = client
    server_id = add_server(test_client)
    payload = {
        "name": "nightly-mongo",
        "server_id": server_id,
        "backup_kind": "full",
        "schedule_cron": "0 2 * * *",
        "timezone": "UTC",
        "storage_target": "/tmp/mongo-backups",
    }
    missing = test_client.post("/api/jobs", json=payload)
    assert missing.status_code == 400
    assert "dump files" in missing.json()["errors"]["oracle_directory"]
    relative = test_client.post(
        "/api/jobs", json=payload | {"oracle_directory": "backups/mongo"}
    )
    assert relative.status_code == 400
    good = test_client.post("/api/jobs", json=payload | {"oracle_directory": folder})
    assert good.status_code == 201, good.text


def test_kinds_and_the_compatibility_table(client) -> None:
    test_client, _folder = client
    kinds = test_client.get("/api/jobs/kinds?engine=mongodb").json()
    assert [item["key"] for item in kinds] == ["full", "differential", "transaction_log"]
    refusal = next(item for item in kinds if item["key"] == "differential")
    assert refusal["implemented"] is False
    assert "no differential backup" in refusal["refused_reason"]
    rows = test_client.get("/api/mongodb/compatibility").json()
    assert [row["family"] for row in rows] == ["8.0", "7.0", "6.0", "5.0", "4.4", "4.2"]
    assert "clusterMonitor" in " ".join(rows[0]["min_privileges"])
    assert "Differential backup" in " ".join(rows[0]["not_supported"])


def test_a_differential_mongodb_job_is_refused_by_the_chain(client, tmp_path) -> None:
    from datetime import UTC, datetime

    from app.db import create_db_engine, create_tables
    from app.models import BackupJob, BackupRun, Server
    from app.services.chains import chain_problem
    from sqlmodel import Session

    engine = create_db_engine(f"sqlite:///{tmp_path / 'mongo-chain.db'}")
    create_tables(engine)
    with Session(engine) as session:
        server_row = Server(
            name="mongo-main",
            engine="mongodb",
            version="7.0",
            host="h",
            port=27017,
            database="app",
        )
        session.add(server_row)
        session.commit()
        session.refresh(server_row)
        full = BackupJob(
            name="full",
            server_id=server_row.id or 0,
            schedule_cron="0 2 * * *",
            storage_target="/tmp/x",
        )
        session.add(full)
        session.commit()
        session.refresh(full)
        session.add(
            BackupRun(
                job_id=full.id or 0,
                status=RunStatus.VERIFIED.value,
                started_at=datetime.now(UTC),
            )
        )
        diff = BackupJob(
            name="diff",
            server_id=server_row.id or 0,
            backup_kind="differential",
            parent_job_id=full.id,
            schedule_cron="0 3 * * *",
            storage_target="/tmp/x",
        )
        session.add(diff)
        session.commit()
        session.refresh(diff)
        problem = chain_problem(session, diff)
    assert problem == DIFFERENTIAL_REFUSAL


# --- restore test service --------------------------------------------------


class FakeServiceAdapter:
    """A MongoDB adapter with no server behind it, for the restore test."""

    engine = "mongodb"

    def __init__(self, *, drop_ok: bool = True) -> None:
        self.drop_ok = drop_ok
        self.restore_source = ""
        self.restored: tuple[str, bool, str] | None = None
        self.dropped: list[str] = []

    def restore(self, artifact, target, credential):
        self.restored = (target.database, target.is_scratch, Path(artifact).name)

    def fingerprint(self, server, credential, *, database=None):
        from app.core.fingerprint import SourceFingerprint, TableFingerprint

        return SourceFingerprint(tables=(TableFingerprint("app.orders", 3, ""),))

    def drop_scratch_database(self, server, credential, name):
        self.dropped.append(name)
        return self.drop_ok, "" if self.drop_ok else "not authorized on app"


@pytest.fixture
def restore_env(tmp_path: Path, monkeypatch):
    from datetime import UTC, datetime

    from app.config import Settings
    from app.core.fingerprint import SourceFingerprint, TableFingerprint
    from app.db import create_db_engine, create_tables
    from app.models import BackupJob, BackupRun, Server
    from app.services.manifests import build_manifest, write_manifest
    from app.services.runtime import JobExecution
    from app.services.secrets import SecretCipher
    from sqlmodel import Session

    key = SecretCipher.generate_key()
    monkeypatch.setenv("DBMON_SECRET_KEY", key)
    monkeypatch.setenv("DBMON_FIELD_KEY", key)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'mongo-restore.db'}",
        secret_key=key,
        field_key=key,
        workdir=str(tmp_path / "work"),
        min_artifact_bytes=1,
        _env_file=None,
    )
    engine = create_db_engine(settings.database_url)
    create_tables(engine)
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=1)
    source_file = tmp_path / "nightly.archive"
    source_file.write_bytes(b"\x1f\x8b" + b"m" * 2048)
    stored = storage.put(source_file, "nightly.archive")
    now = datetime.now(UTC)
    source = SourceFingerprint(tables=(TableFingerprint("app.orders", 3, ""),))
    with Session(engine) as session:
        server_row = Server(
            name="mongo-main",
            engine="mongodb",
            version="7.0",
            host="mongo.example.com",
            port=27017,
            database="app",
        )
        session.add(server_row)
        session.commit()
        session.refresh(server_row)
        job = BackupJob(
            name="nightly-mongo",
            server_id=server_row.id or 0,
            schedule_cron="0 2 * * *",
            storage_target=str(storage.root),
            oracle_directory=FOLDER,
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
        artifact_name="nightly.archive",
        engine="mongodb",
        engine_version="7.0",
        server_id=1,
        job_id=job_id,
        run_id=run_id,
        started_at=now,
        finished_at=now,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        destination=storage.target,
        tool_version=VERSION,
        fingerprint=source,
    )
    write_manifest(storage, manifest)
    execution = JobExecution(
        job=BackupJobSpec(
            name="nightly-mongo",
            server_id=1,
            schedule_cron="0 2 * * *",
            storage_target=storage.target,
            oracle_directory=FOLDER,
        ),
        server=DatabaseServer(
            name="mongo-main",
            engine=Engine.MONGODB,
            version="7.0",
            host="mongo.example.com",
            port=27017,
            database="app",
        ),
        credential=DatabaseCredential("dbmon_backup", PASSWORD),
        adapter=None,  # type: ignore[arg-type]
        storage=storage,
        remote=None,
    )
    return settings, engine, job_id, run_id, execution


def _with_adapter(execution, adapter):
    return type(execution)(
        job=execution.job,
        server=execution.server,
        credential=execution.credential,
        adapter=adapter,  # type: ignore[arg-type]
        storage=execution.storage,
        remote=None,
    )


def test_restore_test_restores_and_drops_the_scratch_database(restore_env) -> None:
    from app.models import BackupJob, BackupRun
    from app.services.restore_test import run_restore_test
    from sqlmodel import Session

    settings, engine, job_id, run_id, execution = restore_env
    adapter = FakeServiceAdapter()
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run_row = session.get(BackupRun, run_id)
        assert job is not None and run_row is not None
        outcome = run_restore_test(
            session=session,
            run=run_row,
            job=job,
            execution=_with_adapter(execution, adapter),
            settings=settings,
        )
    assert outcome.status == "passed", outcome.detail
    assert adapter.restore_source == "app"
    assert adapter.restored is not None
    assert adapter.restored[0].startswith("dbmon_verify_")
    assert adapter.restored[1] is True
    assert adapter.dropped == [adapter.restored[0]]


def test_a_failed_drop_is_loud_in_the_run_record(restore_env) -> None:
    from app.models import BackupJob, BackupRun
    from app.services.restore_test import run_restore_test
    from sqlmodel import Session

    settings, engine, job_id, run_id, execution = restore_env
    adapter = FakeServiceAdapter(drop_ok=False)
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run_row = session.get(BackupRun, run_id)
        assert job is not None and run_row is not None
        outcome = run_restore_test(
            session=session,
            run=run_row,
            job=job,
            execution=_with_adapter(execution, adapter),
            settings=settings,
        )
        assert outcome.status == "failed"
        assert outcome.detail.startswith("CLEANUP FAILED")
        assert run_row.restore_test_error is not None
        assert "CLEANUP FAILED" in run_row.restore_test_error


def test_an_oplog_run_is_not_restored_on_its_own(restore_env) -> None:
    from app.models import BackupJob, BackupRun
    from app.services.restore_test import run_restore_test
    from sqlmodel import Session

    settings, engine, job_id, run_id, execution = restore_env
    adapter = FakeServiceAdapter()
    with Session(engine) as session:
        job = session.get(BackupJob, job_id)
        run_row = session.get(BackupRun, run_id)
        assert job is not None and run_row is not None
        job.backup_kind = "transaction_log"
        session.add(job)
        session.commit()
        outcome = run_restore_test(
            session=session,
            run=run_row,
            job=job,
            execution=_with_adapter(execution, adapter),
            settings=settings,
        )
    assert outcome.status == "refused"
    assert "oplog" in outcome.detail
    assert adapter.restored is None
