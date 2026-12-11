"""Build the adapters and credentials for one job execution."""

from __future__ import annotations

from dataclasses import dataclass

from sqlmodel import Session

from app.adapters.base import EngineAdapter, StorageAdapter
from app.adapters.mongo import MongoAdapter
from app.adapters.mysql import MysqlAdapter
from app.adapters.oracle import OracleAdapter
from app.adapters.postgres import PostgresAdapter
from app.adapters.process import SubprocessCommandRunner
from app.adapters.sqlserver import SqlServerAdapter
from app.adapters.storage.factory import build_storage
from app.config import Settings
from app.core.domain import (
    BackupJobSpec,
    DatabaseCredential,
    DatabaseServer,
)
from app.core.enums import Engine
from app.core.errors import DbmonError
from app.models import BackupJob, Server
from app.services.destinations import job_remote_storage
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
    remote: StorageAdapter | None = None


def build_adapter(server: Server, settings: Settings) -> EngineAdapter:
    """Create the engine adapter for a registered server."""
    runner = SubprocessCommandRunner()
    sslmode = server.sslmode or settings.pg_sslmode
    if server.engine == Engine.POSTGRESQL.value and server.tool_path:
        return PostgresAdapter(
            runner,
            dump_path=server.tool_path,
            version=server.version,
            command_timeout_seconds=settings.command_timeout_seconds,
            min_artifact_bytes=settings.min_artifact_bytes,
            sslmode=sslmode,
        )
    if server.engine == Engine.POSTGRESQL.value:
        return PostgresAdapter.for_version(
            runner,
            server.version,
            command_timeout_seconds=settings.command_timeout_seconds,
            min_artifact_bytes=settings.min_artifact_bytes,
            sslmode=sslmode,
        )
    if server.engine == Engine.ORACLE.value:
        return OracleAdapter.for_version(
            runner,
            server.version,
            command_timeout_seconds=settings.command_timeout_seconds,
            min_artifact_bytes=settings.min_artifact_bytes,
        )
    if server.engine == Engine.SQLSERVER.value:
        mssql = {
            "command_timeout_seconds": settings.command_timeout_seconds,
            "min_artifact_bytes": settings.min_artifact_bytes,
            "local_root": settings.mssql_local_root,
            "min_free_bytes": settings.mssql_min_free_mb * 1024 * 1024,
        }
        sqlcmd = server.tool_path or settings.mssql_sqlcmd_path
        if sqlcmd:
            return SqlServerAdapter(runner, sqlcmd, version=server.version, **mssql)
        return SqlServerAdapter.for_version(runner, server.version, **mssql)
    if server.engine in (Engine.MYSQL.value, Engine.MARIADB.value):
        mysql = {
            "command_timeout_seconds": settings.command_timeout_seconds,
            "min_artifact_bytes": settings.min_artifact_bytes,
            "min_free_bytes": settings.mysql_min_free_mb * 1024 * 1024,
        }
        if server.tool_path:
            return MysqlAdapter(
                runner,
                server.tool_path,
                dump=settings.mysql_dump_path,
                binlog=settings.mysql_binlog_path,
                engine=server.engine,
                version=server.version,
                **mysql,
            )
        return MysqlAdapter.for_version(
            runner, server.version, engine=server.engine, **mysql
        )
    if server.engine == Engine.MONGODB.value:
        mongo = {
            "command_timeout_seconds": settings.command_timeout_seconds,
            "min_artifact_bytes": settings.min_artifact_bytes,
            "min_free_bytes": settings.mongo_min_free_mb * 1024 * 1024,
        }
        if server.tool_path:
            return MongoAdapter(
                runner,
                server.tool_path,
                dump=settings.mongo_dump_path,
                restore=settings.mongo_restore_path,
                version=server.version,
                **mongo,
            )
        return MongoAdapter.for_version(runner, server.version, **mongo)
    raise DbmonError(f"Unsupported engine: {server.engine}")


def load_execution(
    session: Session,
    job_row: BackupJob,
    settings: Settings,
    *,
    remote_target: str | None = None,
) -> JobExecution:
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
    remote = (
        build_storage(remote_target, settings)
        if remote_target
        else job_remote_storage(session, job_row, settings)
    )
    return JobExecution(
        job=job_to_domain(job_row),
        server=server_to_domain(server_row),
        credential=credential,
        adapter=build_adapter(server_row, settings),
        storage=build_storage(job_row.storage_target, settings),
        remote=remote,
    )


__all__ = [
    "JobExecution",
    "build_adapter",
    "build_storage",
    "load_execution",
]
