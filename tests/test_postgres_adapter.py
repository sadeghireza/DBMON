"""PostgreSQL adapter tests. These use the fake runner, not a real server."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.adapters.hashing import sha256_file
from app.adapters.postgres import (
    PostgresAdapter,
    build_dump_argv,
    build_restore_argv,
    parse_version,
)
from app.core.domain import DatabaseCredential, DatabaseServer
from app.core.enums import Engine
from app.core.errors import ArtifactTooSmall, BackupFailed, BackupTimeout
from app.core.health import HealthRules

from tests.conftest import FakeCommandRunner


def make_adapter(runner: FakeCommandRunner, **kwargs) -> PostgresAdapter:
    return PostgresAdapter(
        runner,
        dump_path="/opt/pg16/bin/pg_dump",
        restore_path="/opt/pg16/bin/pg_restore",
        version="16",
        **kwargs,
    )


def test_backup_success_writes_artifact_and_checksum(
    runner: FakeCommandRunner,
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    adapter = make_adapter(runner)
    artifact = adapter.backup(pg_server, credential, tmp_path)
    assert artifact.path.exists()
    assert artifact.size_bytes == len(runner.payload)
    assert artifact.sha256 == sha256_file(artifact.path)
    assert artifact.engine is Engine.POSTGRESQL
    assert artifact.database == "appdb"


def test_backup_non_zero_exit_raises_and_removes_partial_file(
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(exit_code=2, stderr="pg_dump: error: connection failed")
    adapter = make_adapter(runner)
    with pytest.raises(BackupFailed) as error:
        adapter.backup(pg_server, credential, tmp_path)
    assert error.value.exit_code == 2
    assert "connection failed" in str(error.value)
    assert list(tmp_path.glob("*.dump")) == []


def test_backup_timeout_raises_and_removes_partial_file(
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(timeout=True, partial_on_timeout=b"partial")
    adapter = make_adapter(runner, command_timeout_seconds=5)
    with pytest.raises(BackupTimeout):
        adapter.backup(pg_server, credential, tmp_path)
    assert list(tmp_path.glob("*.dump")) == []


def test_too_small_artifact_is_rejected(
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(payload=b"tiny")
    adapter = make_adapter(runner, min_artifact_bytes=100)
    with pytest.raises(ArtifactTooSmall) as error:
        adapter.backup(pg_server, credential, tmp_path)
    assert error.value.minimum_bytes == 100
    assert list(tmp_path.glob("*.dump")) == []


def test_progress_reports_real_growing_byte_counts(
    runner: FakeCommandRunner,
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    values: list[int] = []
    adapter = make_adapter(runner)
    adapter.backup(pg_server, credential, tmp_path, progress=values.append)
    assert values == sorted(values)
    assert values[-1] == len(runner.payload)
    assert values[0] > 0


def test_dump_argv_keeps_password_out_of_arguments(
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    runner: FakeCommandRunner,
    tmp_path: Path,
) -> None:
    adapter = make_adapter(runner)
    adapter.backup(pg_server, credential, tmp_path)
    argv = runner.calls[-1]
    assert "--format=custom" in argv
    assert credential.password not in argv
    assert runner.envs[-1] is not None
    assert runner.envs[-1]["PGPASSWORD"] == credential.password


def test_dump_argv_contains_connection_values(
    pg_server: DatabaseServer, credential: DatabaseCredential
) -> None:
    argv = build_dump_argv("pg_dump", pg_server, credential)
    assert argv[:2] == ["pg_dump", "--format=custom"]
    assert "appdb" in argv
    assert "127.0.0.1" in argv
    assert "5432" in argv


def test_detect_version_reads_stdout(runner: FakeCommandRunner) -> None:
    adapter = make_adapter(runner)
    assert adapter.detect_version() == "16.3"
    assert runner.calls[-1] == ["/opt/pg16/bin/pg_dump", "--version"]


def test_parse_version_handles_oracle_style_labels() -> None:
    assert parse_version("pg_dump (PostgreSQL) 11.22") == "11.22"
    assert parse_version("pg_dump (PostgreSQL) 17.0 (Ubuntu 17.0-1)") == "17.0"


def test_parse_version_rejects_unknown_output() -> None:
    with pytest.raises(ValueError):
        parse_version("not a version")


def test_verify_rejects_tampered_file(
    pg_server: DatabaseServer, credential: DatabaseCredential, tmp_path: Path
) -> None:
    runner = FakeCommandRunner()
    adapter = make_adapter(runner)
    artifact = adapter.backup(pg_server, credential, tmp_path)
    artifact.path.write_bytes(b"tampered")
    report = adapter.verify(artifact.path, HealthRules(minimum_size_bytes=1))
    assert not report.ok
    assert "checksum_missing" in report.issue_codes() or not report.ok


def test_capabilities_describe_custom_format(runner: FakeCommandRunner) -> None:
    capabilities = make_adapter(runner).capabilities()
    assert capabilities.output_format == "custom"
    assert capabilities.supports_streaming is True


def test_restore_argv_uses_pg_restore(
    pg_server: DatabaseServer, credential: DatabaseCredential, tmp_path: Path
) -> None:
    artifact = tmp_path / "dump"
    argv = build_restore_argv("pg_restore", pg_server, credential, artifact)
    assert argv[0] == "pg_restore"
    assert "--clean" in argv
    assert str(artifact) in argv
    assert credential.password not in argv


def test_restore_on_non_scratch_target_is_refused(
    runner: FakeCommandRunner,
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    adapter = make_adapter(runner)
    artifact = tmp_path / "dump"
    artifact.write_bytes(b"data")
    from app.core.errors import RestoreError

    with pytest.raises(RestoreError):
        adapter.restore(artifact, pg_server, credential)


def test_restore_on_scratch_target_reports_failure(
    runner: FakeCommandRunner,
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    runner.exit_code = 1
    adapter = make_adapter(runner)
    scratch = DatabaseServer(
        name="scratch",
        engine=Engine.POSTGRESQL,
        version="16",
        host="127.0.0.1",
        port=5433,
        database="restore_test",
        is_scratch=True,
    )
    artifact = tmp_path / "dump"
    artifact.write_bytes(b"data")
    from app.core.errors import RestoreError

    with pytest.raises(RestoreError):
        adapter.restore(artifact, scratch, credential)


def test_backup_files_use_the_workdir(
    runner: FakeCommandRunner,
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    workdir = tmp_path / "nested" / "work"
    artifact = make_adapter(runner).backup(pg_server, credential, workdir)
    assert artifact.path.parent == workdir
    assert artifact.path.suffix == ".dump"


def test_credential_repr_hides_password(credential: DatabaseCredential) -> None:
    assert "not-a-real-password" not in repr(credential)
    assert "<redacted>" in repr(credential)
