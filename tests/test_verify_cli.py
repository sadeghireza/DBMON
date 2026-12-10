"""Tests for `dbmon verify` and `dbmon integrity`, plus settings repr."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.hashing import sha256_file
from app.adapters.storage.local import LocalStorageAdapter
from app.cli import main
from app.config import Settings
from app.core.artifact_manifest import manifest_name
from app.core.domain import BackupArtifact
from app.core.enums import Engine
from app.db import create_db_engine, create_tables
from app.models import BackupJob, BackupRun, Server
from sqlmodel import Session

from tests.conftest import write_test_manifest


def seed_run(tmp_path: Path, monkeypatch) -> tuple[int, LocalStorageAdapter, Path]:
    database = tmp_path / "cli.db"
    url = f"sqlite:///{database}"
    monkeypatch.setenv("DBMON_DATABASE_URL", url)
    engine = create_db_engine(url)
    create_tables(engine)
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    data = b"PGDMP" + b"v" * 4096
    source = tmp_path / "appdb.dump"
    source.write_bytes(data)
    artifact = BackupArtifact(
        path=source,
        size_bytes=len(data),
        sha256=sha256_file(source),
        engine=Engine.POSTGRESQL,
        database="appdb",
        created_at=datetime.now(UTC),
    )
    name = "nightly-appdb.dump"
    stored = storage.store(artifact, name)
    now = datetime.now(UTC)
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
            storage_target=str(storage.root),
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        run = BackupRun(
            job_id=job.id or 0,
            status="verified",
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
        run_id = run.id or 0
    write_test_manifest(
        storage,
        name,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        job_id=1,
        run_id=run_id,
    )
    return run_id, storage, Path(stored.artifact_path)


def test_verify_command_reports_a_good_run(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id, storage, _ = seed_run(tmp_path, monkeypatch)
    assert main(["verify", str(run_id)]) == 0
    output = capsys.readouterr().out
    assert "destination" in output
    assert "health" in output
    assert storage.target in output
    assert "ok" in output


def test_verify_command_reports_a_bad_run(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id, _, artifact = seed_run(tmp_path, monkeypatch)
    artifact.write_bytes(b"X" * artifact.stat().st_size)
    assert main(["verify", str(run_id)]) == 1
    output = capsys.readouterr().out
    assert "checksum_mismatch" in output


def test_integrity_command_reports_bad_artifacts(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, storage, artifact = seed_run(tmp_path, monkeypatch)
    assert main(["integrity", str(storage.root)]) == 0
    artifact.write_bytes(b"Y" * artifact.stat().st_size)
    assert main(["integrity", str(storage.root)]) == 1
    output = capsys.readouterr().out
    assert "checked=1" in output
    assert "bad=1" in output
    assert artifact.name in output


def test_integrity_reports_a_missing_manifest(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, storage, artifact = seed_run(tmp_path, monkeypatch)
    (storage.root / manifest_name(artifact.name)).unlink()
    assert main(["integrity", str(storage.root)]) == 1
    output = capsys.readouterr().out
    assert "manifest_missing" in output


def test_verification_unknown_run_returns_two(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_run(tmp_path, monkeypatch)
    assert main(["verify", "999"]) == 2
    assert "was not found" in capsys.readouterr().err


def test_manifest_matches_the_destination_adapter(tmp_path: Path) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=10)
    data = b"PGDMP" + b"w" * 100
    source = tmp_path / "dump"
    source.write_bytes(data)
    stored = storage.put(source, source.name)
    write_test_manifest(
        storage, source.name, size_bytes=stored.size_bytes, sha256=stored.sha256
    )
    assert (storage.root / manifest_name(source.name)).is_file()
    payload = json.loads((storage.root / manifest_name(source.name)).read_text())
    assert payload["destination"] == storage.target
    assert payload["sha256"] == stored.sha256


def test_settings_repr_hides_every_credential() -> None:
    settings = Settings(
        _env_file=None,
        secret_key="dbmon-secret-value",
        sftp_password="sftp-password-value",
        s3_access_key_id="access-key-value",
        s3_secret_access_key="s3-secret-value",
    )
    shown = repr(settings)
    for value in (
        "dbmon-secret-value",
        "sftp-password-value",
        "access-key-value",
        "s3-secret-value",
    ):
        assert value not in shown
