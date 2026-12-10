"""Shared fixtures and a fake command runner."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.base import StorageAdapter
from app.adapters.process import CommandResult, ProgressCallback
from app.core.artifact_manifest import ArtifactManifest
from app.core.domain import (
    BackupArtifact,
    DatabaseCredential,
    DatabaseServer,
)
from app.core.enums import Engine
from app.core.errors import BackupTimeout
from app.services.auth import create_admin
from app.services.manifests import write_manifest


@dataclass
class FakeCommandRunner:
    """Deterministic stand-in for SubprocessCommandRunner."""

    payload: bytes = b"PGDMP" + b"x" * 4096
    exit_code: int = 0
    stderr: str = ""
    version_output: str = "pg_dump (PostgreSQL) 16.3\n"
    timeout: bool = False
    partial_on_timeout: bytes = b""
    chunk_size: int = 1024
    calls: list[list[str]] = field(default_factory=list)
    envs: list[Mapping[str, str] | None] = field(default_factory=list)
    progress_values: list[int] = field(default_factory=list)

    def run(
        self,
        argv: Sequence[str],
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        self.calls.append(list(argv))
        self.envs.append(env)
        if self.timeout:
            raise BackupTimeout(timeout_seconds)
        return CommandResult(
            argv=tuple(argv),
            exit_code=self.exit_code,
            stdout=self.version_output,
            stderr=self.stderr,
            duration_seconds=0.01,
        )

    def run_streaming(
        self,
        argv: Sequence[str],
        stdout_path: Path,
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> CommandResult:
        self.calls.append(list(argv))
        self.envs.append(env)
        stdout_path.parent.mkdir(parents=True, exist_ok=True)
        if self.timeout:
            stdout_path.write_bytes(self.partial_on_timeout)
            if on_progress and self.partial_on_timeout:
                on_progress(len(self.partial_on_timeout))
            raise BackupTimeout(timeout_seconds)
        with stdout_path.open("wb") as handle:
            for start in range(0, len(self.payload), self.chunk_size):
                chunk = self.payload[start : start + self.chunk_size]
                handle.write(chunk)
                handle.flush()
                if on_progress:
                    on_progress(handle.tell())
        if self.stderr:
            stdout_path.with_suffix(stdout_path.suffix + ".stderr").write_text(
                self.stderr, encoding="utf-8"
            )
        return CommandResult(
            argv=tuple(argv),
            exit_code=self.exit_code,
            stdout="",
            stderr=self.stderr,
            duration_seconds=0.01,
        )


@pytest.fixture
def runner() -> FakeCommandRunner:
    return FakeCommandRunner()


@pytest.fixture
def pg_server() -> DatabaseServer:
    return DatabaseServer(
        name="pg-test",
        engine=Engine.POSTGRESQL,
        version="16",
        host="127.0.0.1",
        port=5432,
        database="appdb",
    )


@pytest.fixture
def credential() -> DatabaseCredential:
    return DatabaseCredential(username="backup_user", password="not-a-real-password")


@pytest.fixture
def sample_artifact(tmp_path: Path) -> BackupArtifact:
    data = b"PGDMP" + b"z" * 8192
    path = tmp_path / "appdb_20260101T000000Z.dump"
    path.write_bytes(data)
    from hashlib import sha256

    return BackupArtifact(
        path=path,
        size_bytes=len(data),
        sha256=sha256(data).hexdigest(),
        engine=Engine.POSTGRESQL,
        database="appdb",
        created_at=datetime.now(UTC),
    )


ADMIN_USERNAME = "operator"
ADMIN_PASSWORD = "correct-horse-battery"


def seed_admin(engine) -> None:
    """Create the admin account for an API test."""
    from sqlmodel import Session

    with Session(engine) as session:
        create_admin(session, ADMIN_USERNAME, ADMIN_PASSWORD)


def login(client) -> str:
    """Log in through the API and return the CSRF token."""
    response = client.post(
        "/api/auth/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 200, response.text
    csrf = response.json()["csrf_token"]
    client.headers["X-CSRF-Token"] = csrf
    return csrf


def write_test_manifest(
    storage: StorageAdapter,
    artifact_name: str,
    *,
    size_bytes: int,
    sha256: str,
    job_id: int = 1,
    run_id: int = 1,
) -> ArtifactManifest:
    """Write a valid manifest for a test artifact."""
    moment = datetime.now(UTC)
    manifest = ArtifactManifest(
        artifact_name=artifact_name,
        engine="postgresql",
        engine_version="16",
        server_id=1,
        job_id=job_id,
        run_id=run_id,
        started_at=moment,
        finished_at=moment,
        size_bytes=size_bytes,
        sha256=sha256,
        destination=storage.target,
        tool_version="16.3",
    )
    write_manifest(storage, manifest)
    return manifest
