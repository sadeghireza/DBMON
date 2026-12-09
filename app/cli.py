"""Command-line entry points.

Examples::

    dbmon servers add --name pg01 --engine postgresql --version 16 \\
        --host 127.0.0.1 --database app --username backup --password-stdin
    dbmon backup run nightly-pg01
"""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session, select

from app.adapters.oracle import OracleAdapter
from app.adapters.postgres import PostgresAdapter
from app.adapters.process import SubprocessCommandRunner
from app.adapters.storage.local import LocalStorageAdapter
from app.adapters.storage.s3 import S3StorageAdapter
from app.adapters.storage.sftp import SftpStorageAdapter
from app.config import Settings, get_settings
from app.core.domain import DatabaseCredential
from app.core.enums import Engine, RunStatus
from app.core.errors import DbmonError
from app.db import create_db_engine, create_tables
from app.models import BackupJob, BackupRun, Server
from app.services.backup import run_backup
from app.services.records import server_to_domain
from app.services.secrets import SecretCipher, SecretKeyError, load_credential, save_credential

DEFAULT_PORTS = {Engine.POSTGRESQL.value: 5432, Engine.ORACLE.value: 1521}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dbmon", description="DBMON database backup manager")
    sub = parser.add_subparsers(dest="command", required=True)

    servers = sub.add_parser("servers", help="Manage registered database servers")
    servers_sub = servers.add_subparsers(dest="servers_command", required=True)
    add = servers_sub.add_parser("add", help="Register a database server")
    add.add_argument("--name", required=True)
    add.add_argument("--engine", required=True, choices=[e.value for e in Engine])
    add.add_argument("--version", required=True, help="Major version, for example 16 or 19c")
    add.add_argument("--host", default="127.0.0.1")
    add.add_argument("--port", type=int)
    add.add_argument("--database", required=True)
    add.add_argument("--username", required=True)
    add.add_argument("--password-stdin", action="store_true", help="Read the password from stdin")
    add.add_argument("--scratch", action="store_true", help="Mark as a restore test target")
    add.add_argument("--database-url")
    add.add_argument("--pg-sslmode")

    backup = sub.add_parser("backup", help="Run backups")
    backup_sub = backup.add_subparsers(dest="backup_command", required=True)
    run = backup_sub.add_parser("run", help="Run one backup job now")
    run.add_argument("job", help="Job name or numeric id")
    run.add_argument("--database-url")
    run.add_argument("--storage-dir", help="Override the job storage target for local storage")
    run.add_argument("--workdir")
    run.add_argument("--log-dir")

    return parser


def _read_password(password_stdin: bool) -> str:
    if password_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass("Database password: ")
    if not password:
        raise ValueError("A database password is required.")
    return password


def _resolve_port(engine: str, port: int | None) -> int:
    return port if port is not None else DEFAULT_PORTS.get(engine, 0)


def add_server(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        existing = session.exec(select(Server).where(Server.name == args.name)).first()
        if existing is not None:
            print(f"Server '{args.name}' already exists.", file=sys.stderr)
            return 2
        cipher = SecretCipher.from_environment()
        credential = DatabaseCredential(
            username=args.username,
            password=_read_password(args.password_stdin),
        )
        secret = save_credential(session, cipher, f"server:{args.name}", credential)
        server = Server(
            name=args.name,
            engine=args.engine,
            version=args.version,
            host=args.host,
            port=_resolve_port(args.engine, args.port),
            database=args.database,
            credential_ref=secret.id,
            is_scratch=args.scratch,
        )
        session.add(server)
        session.commit()
        session.refresh(server)
    print(f"Registered server {server.name} (id={server.id}, engine={server.engine}).")
    return 0


def _build_storage(target: str, settings: Settings, min_bytes: int):
    if target.startswith("sftp:"):
        return SftpStorageAdapter(host=target.removeprefix("sftp:"), remote_path="/")
    if target.startswith("s3:"):
        return S3StorageAdapter(bucket=target.removeprefix("s3:"))
    path = target.removeprefix("local:")
    return LocalStorageAdapter(Path(path), min_size_bytes=min_bytes)


def _build_adapter(server: Server, settings: Settings):
    runner = SubprocessCommandRunner()
    kwargs = {
        "command_timeout_seconds": settings.command_timeout_seconds,
        "min_artifact_bytes": settings.min_artifact_bytes,
        "sslmode": settings.pg_sslmode,
    }
    if server.engine == Engine.POSTGRESQL.value:
        return PostgresAdapter.for_version(runner, server.version, **kwargs)
    if server.engine == Engine.ORACLE.value:
        return OracleAdapter.for_version(runner, server.version)
    raise DbmonError(f"Unsupported engine: {server.engine}")


def _find_job(session: Session, reference: str) -> BackupJob:
    if reference.isdigit():
        job = session.get(BackupJob, int(reference))
    else:
        job = session.exec(select(BackupJob).where(BackupJob.name == reference)).first()
    if job is None:
        raise DbmonError(f"Backup job '{reference}' was not found.")
    return job


def run_backup_job(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        job = _find_job(session, args.job)
        server_row = session.get(Server, job.server_id)
        if server_row is None:
            raise DbmonError(f"Server {job.server_id} for job '{job.name}' was not found.")
        if not job.enabled:
            raise DbmonError(f"Job '{job.name}' is disabled.")
        if server_row.credential_ref is None:
            raise DbmonError(f"Server '{server_row.name}' has no stored credential.")
        cipher = SecretCipher.from_environment()
        credential = load_credential(session, cipher, server_row.credential_ref)
        server = server_to_domain(server_row)
        adapter = _build_adapter(server_row, settings)
        storage = _build_storage(
            args.storage_dir or job.storage_target,
            settings,
            settings.min_artifact_bytes,
        )
        workdir = Path(args.workdir or settings.workdir) / job.name
        log_dir = Path(args.log_dir or settings.log_dir)
        started = datetime.now(UTC)
        run = BackupRun(
            job_id=job.id,
            status=RunStatus.RUNNING.value,
            started_at=started,
            log_path=str(log_dir / f"{job.name}-{started:%Y%m%dT%H%M%SZ}.log"),
        )
        session.add(run)
        session.commit()
        session.refresh(run)

        outcome = run_backup(
            job=job_to_domain_safe(job),
            server=server,
            credential=credential,
            adapter=adapter,
            storage=storage,
            workdir=workdir,
            log_path=Path(run.log_path or ""),
        )
        run.status = outcome.status.value
        run.finished_at = outcome.finished_at
        run.size_bytes = outcome.size_bytes
        run.sha256 = outcome.sha256
        run.artifact_path = outcome.artifact_path
        run.manifest_path = outcome.manifest_path
        run.error = outcome.error
        session.add(run)
        session.commit()
        session.refresh(run)

    print(f"Run {run.id} finished with status {run.status}.")
    if run.artifact_path:
        print(f"Artifact: {run.artifact_path}")
    if run.error:
        print(f"Error: {run.error}", file=sys.stderr)
    return 0 if run.status in {RunStatus.SUCCEEDED.value, RunStatus.VERIFIED.value} else 1


def job_to_domain_safe(job: BackupJob):
    """Convert a job row without re-validating the cron expression twice."""
    from app.core.domain import BackupJobSpec

    return BackupJobSpec(
        name=job.name,
        server_id=job.server_id or 0,
        schedule_cron=job.schedule_cron,
        storage_target=job.storage_target,
        retention_days=job.retention_days,
        retention_copies=job.retention_copies,
        tags=tuple(tag.strip() for tag in job.tags.split(",") if tag.strip()),
        enabled=job.enabled,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    try:
        if args.command == "servers" and args.servers_command == "add":
            return add_server(args, settings)
        if args.command == "backup" and args.backup_command == "run":
            return run_backup_job(args, settings)
    except (DbmonError, SecretKeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
