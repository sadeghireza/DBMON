"""Build the adapters and credentials for one job execution."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlmodel import Session

from app.adapters.base import EngineAdapter, StorageAdapter
from app.adapters.oracle import OracleAdapter
from app.adapters.postgres import PostgresAdapter
from app.adapters.process import SubprocessCommandRunner
from app.adapters.storage.local import LocalStorageAdapter
from app.adapters.storage.s3 import S3StorageAdapter
from app.adapters.storage.sftp import SftpStorageAdapter
from app.config import Settings
from app.core.domain import (
    BackupJobSpec,
    DatabaseCredential,
    DatabaseServer,
)
from app.core.enums import Engine
from app.core.errors import DbmonError
from app.models import BackupJob, Server
from app.services.records import job_to_domain, server_to_domain
from app.services.secrets import SecretCipher, load_credential


@dataclass(frozen=True, slots=True)
class JobExecution:
    """Everything one backup needs, loaded from the database."""

    job: BackupJobSpec
    server: DatabaseServer
    credential: DatabaseCredential
    adapter: EngineAdapter
    storage: StorageAdapter


def build_storage(target: str, min_artifact_bytes: int) -> StorageAdapter:
    """Create the storage adapter from a job target string."""
    if target.startswith("sftp:"):
        return SftpStorageAdapter(host=target.removeprefix("sftp:"), remote_path="/")
    if target.startswith("s3:"):
        return S3StorageAdapter(bucket=target.removeprefix("s3:"))
    return LocalStorageAdapter(
        Path(target.removeprefix("local:")),
        min_size_bytes=min_artifact_bytes,
    )


def build_adapter(server: Server, settings: Settings) -> EngineAdapter:
    """Create the engine adapter for a registered server."""
    runner = SubprocessCommandRunner()
    if server.engine == Engine.POSTGRESQL.value:
        return PostgresAdapter.for_version(
            runner,
            server.version,
            command_timeout_seconds=settings.command_timeout_seconds,
            min_artifact_bytes=settings.min_artifact_bytes,
            sslmode=settings.pg_sslmode,
        )
    if server.engine == Engine.ORACLE.value:
        return OracleAdapter.for_version(runner, server.version)
    raise DbmonError(f"Unsupported engine: {server.engine}")


def load_execution(session: Session, job_row: BackupJob, settings: Settings) -> JobExecution:
    """Load the server, credential and adapters for a job."""
    if job_row.id is None:
        raise DbmonError("The job has no database id.")
    server_row = session.get(Server, job_row.server_id)
    if server_row is None:
        raise DbmonError(f"Server {job_row.server_id} for job '{job_row.name}' was not found.")
    if not server_row.enabled:
        raise DbmonError(f"Server '{server_row.name}' is disabled.")
    if server_row.credential_ref is None:
        raise DbmonError(f"Server '{server_row.name}' has no stored credential.")
    cipher = SecretCipher.from_environment()
    credential = load_credential(session, cipher, server_row.credential_ref)
    return JobExecution(
        job=job_to_domain(job_row),
        server=server_to_domain(server_row),
        credential=credential,
        adapter=build_adapter(server_row, settings),
        storage=build_storage(job_row.storage_target, settings.min_artifact_bytes),
    )


__all__ = [
    "JobExecution",
    "build_adapter",
    "build_storage",
    "load_execution",
]
