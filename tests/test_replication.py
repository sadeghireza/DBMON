"""Remote copy and manifest tests: success, size failure, hash failure."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.hashing import sha256_file
from app.adapters.storage.local import LocalStorageAdapter
from app.core.artifact_manifest import ArtifactManifest, manifest_name
from app.core.domain import BackupArtifact, BackupJobSpec, DatabaseCredential, DatabaseServer
from app.core.enums import Engine, RunStatus
from app.core.errors import ManifestError, StorageError
from app.services.backup import run_backup
from app.services.manifests import write_manifest
from app.services.replication import copy_to_destination

from tests.conftest import FakeCommandRunner, write_test_manifest


def manifest_for(artifact: BackupArtifact, destination: str) -> ArtifactManifest:
    now = datetime.now(UTC)
    return ArtifactManifest(
        artifact_name=artifact.path.name,
        engine="postgresql",
        engine_version="16",
        server_id=1,
        job_id=1,
        run_id=7,
        started_at=now,
        finished_at=now,
        size_bytes=artifact.size_bytes,
        sha256=artifact.sha256,
        destination=destination,
        tool_version="16.3",
    )


def local_artifact(tmp_path: Path) -> BackupArtifact:
    data = b"PGDMP" + b"r" * 4096
    path = tmp_path / "appdb.dump"
    path.write_bytes(data)
    return BackupArtifact(
        path=path,
        size_bytes=len(data),
        sha256=sha256_file(path),
        engine=Engine.POSTGRESQL,
        database="appdb",
        created_at=datetime.now(UTC),
    )


class DamagedAdapter(LocalStorageAdapter):
    """A local adapter that damages the artifact after the upload."""

    def __init__(self, root: Path, damage) -> None:
        super().__init__(root, min_size_bytes=10)
        self._damage = damage

    def put(self, source: Path, name: str, *, overwrite: bool = False):
        stored = super().put(source, name, overwrite=overwrite)
        if not name.endswith(".dbmon.json"):
            path = Path(stored.artifact_path)
            path.write_bytes(self._damage(path.read_bytes()))
            return replace(stored, sha256=sha256_file(path))
        return stored


def test_copy_succeeds_and_verifies_the_remote_file(tmp_path: Path) -> None:
    artifact = local_artifact(tmp_path)
    remote = LocalStorageAdapter(tmp_path / "remote", min_size_bytes=10)
    report = copy_to_destination(remote, artifact.path, manifest_for(artifact, remote.target))
    assert report.ok, report.issues
    assert report.size_bytes == artifact.size_bytes
    assert report.sha256 == artifact.sha256
    assert (tmp_path / "remote" / artifact.path.name).is_file()
    assert (tmp_path / "remote" / manifest_name(artifact.path.name)).is_file()
    assert report.artifact_reference is not None


def test_copy_fails_on_size_mismatch(tmp_path: Path) -> None:
    artifact = local_artifact(tmp_path)
    remote = DamagedAdapter(tmp_path / "remote", lambda data: data[:10])
    report = copy_to_destination(remote, artifact.path, manifest_for(artifact, remote.target))
    assert not report.ok
    assert "size_mismatch" in report.issues


def test_copy_fails_on_hash_mismatch(tmp_path: Path) -> None:
    artifact = local_artifact(tmp_path)
    remote = DamagedAdapter(tmp_path / "remote", lambda data: b"X" * len(data))
    report = copy_to_destination(remote, artifact.path, manifest_for(artifact, remote.target))
    assert not report.ok
    assert "checksum_mismatch" in report.issues


def test_manifest_has_no_credential_and_round_trips(tmp_path: Path) -> None:
    artifact = local_artifact(tmp_path)
    remote = LocalStorageAdapter(tmp_path / "remote", min_size_bytes=10)
    manifest = manifest_for(artifact, remote.target)
    copy_to_destination(remote, artifact.path, manifest)
    payload = (tmp_path / "remote" / manifest_name(artifact.path.name)).read_text()
    assert "not-a-real-password" not in payload
    assert "password" not in json.loads(payload)
    assert ArtifactManifest.from_json(payload) == manifest
    assert remote.read_manifest(artifact.path.name) == manifest


def test_manifest_with_a_missing_key_is_rejected() -> None:
    try:
        ArtifactManifest.from_json("{}")
    except ManifestError as exc:
        assert "missing keys" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("an empty manifest was accepted")


def test_run_with_a_working_remote_is_verified_remote(
    tmp_path: Path, pg_server: DatabaseServer, credential: DatabaseCredential
) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    remote = LocalStorageAdapter(tmp_path / "remote", min_size_bytes=10)
    outcome = _run(tmp_path, storage, remote)
    assert outcome.status is RunStatus.VERIFIED_REMOTE
    assert outcome.remote_artifact_path is not None
    assert outcome.remote_manifest_path is not None
    assert (tmp_path / "remote" / Path(outcome.remote_artifact_path).name).is_file()
    log = (tmp_path / "logs" / "run.log").read_text()
    assert "not-a-real-password" not in log


def test_failed_copy_keeps_the_run_failed_and_keeps_files(
    tmp_path: Path,
) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)

    class BrokenRemote(LocalStorageAdapter):
        def put(self, source: Path, name: str):
            raise StorageError("remote is unreachable")

    outcome = _run(tmp_path, storage, BrokenRemote(tmp_path / "remote", min_size_bytes=10))
    assert outcome.status is RunStatus.FAILED
    assert outcome.error is not None and "Remote copy failed" in outcome.error
    assert outcome.artifact_path is not None
    assert Path(outcome.artifact_path).is_file()
    assert outcome.manifest_path is not None and Path(outcome.manifest_path).is_file()


def _run(tmp_path: Path, storage: LocalStorageAdapter, remote: LocalStorageAdapter):
    from app.adapters.postgres import PostgresAdapter

    runner = FakeCommandRunner()
    adapter = PostgresAdapter(
        runner,
        dump_path="/opt/pg16/bin/pg_dump",
        restore_path="/opt/pg16/bin/pg_restore",
        version="16",
        min_artifact_bytes=100,
    )
    job = BackupJobSpec(
        name="nightly",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target=storage.target,
    )
    server = DatabaseServer(
        name="pg-test",
        engine=Engine.POSTGRESQL,
        version="16",
        host="127.0.0.1",
        port=5432,
        database="appdb",
    )
    return run_backup(
        job,
        server,
        DatabaseCredential("backup", "not-a-real-password"),
        adapter,
        storage,
        tmp_path / "work",
        tmp_path / "logs" / "run.log",
        run_id=7,
        job_id=1,
        remote=remote,
    )


def test_local_manifest_is_written_before_health(tmp_path: Path) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    data = b"PGDMP" + b"m" * 4096
    path = tmp_path / "dump"
    path.write_bytes(data)
    artifact = BackupArtifact(
        path=path,
        size_bytes=len(data),
        sha256=sha256_file(path),
        engine=Engine.POSTGRESQL,
        database="appdb",
        created_at=datetime.now(UTC),
    )
    stored = storage.put(artifact.path, artifact.path.name)
    write_test_manifest(
        storage, artifact.path.name, size_bytes=stored.size_bytes, sha256=stored.sha256
    )
    assert storage.verify(artifact.path.name).ok
    (storage.root / manifest_name(artifact.path.name)).unlink()
    assert "manifest_missing" in storage.verify(artifact.path.name).issue_codes()
    write_manifest(storage, manifest_for(artifact, storage.target))
    assert storage.verify(artifact.path.name).ok
