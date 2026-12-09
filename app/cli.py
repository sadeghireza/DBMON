"""Command-line entry points.

Examples::

    dbmon servers add --name pg01 --engine postgresql --version 16 \\
        --host 127.0.0.1 --database app --username backup --password-stdin
    dbmon backup run nightly-pg01
    dbmon retention apply nightly-pg01 --dry-run
"""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session, select

from app.config import Settings, get_settings
from app.core.domain import DatabaseCredential
from app.core.enums import Engine, RunStatus
from app.core.errors import DbmonError
from app.db import create_db_engine, create_tables
from app.models import BackupJob, Server
from app.services.audit import record_event
from app.services.backup import run_backup
from app.services.notifier import NotifierRegistry, outcome_event
from app.services.retention import RetentionReport, apply_retention
from app.services.runs import finish_run, log_path_for, start_run
from app.services.runtime import build_storage, load_execution
from app.services.secrets import SecretCipher, SecretKeyError, save_credential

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

    retention = sub.add_parser("retention", help="Apply or preview retention")
    retention_sub = retention.add_subparsers(dest="retention_command", required=True)
    apply = retention_sub.add_parser("apply", help="Delete expired artifacts for one job")
    apply.add_argument("job", help="Job name or numeric id")
    apply.add_argument("--dry-run", action="store_true", help="Print planned deletions only")
    apply.add_argument("--database-url")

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
        if not job.enabled:
            raise DbmonError(f"Job '{job.name}' is disabled.")
        execution = load_execution(session, job, settings)
        if args.storage_dir:
            execution = replace(
                execution,
                storage=build_storage(args.storage_dir, settings.min_artifact_bytes),
            )
        log_dir = Path(args.log_dir or settings.log_dir)
        workdir = Path(args.workdir or settings.workdir) / job.name
        started = datetime.now(UTC)
        log_path = log_path_for(log_dir, job.name, started)
        run = start_run(session, job, log_path=log_path, started_at=started)
        outcome = run_backup(
            job=execution.job,
            server=execution.server,
            credential=execution.credential,
            adapter=execution.adapter,
            storage=execution.storage,
            workdir=workdir,
            log_path=log_path,
        )
        run = finish_run(session, run, outcome)
        record_event(
            session,
            kind=f"backup_{outcome.status.value}",
            actor="cli",
            message=f"Job {job.name} finished with status {outcome.status.value}",
            job_id=job.id,
            run_id=run.id,
            details={"size_bytes": outcome.size_bytes, "sha256": outcome.sha256},
        )
        NotifierRegistry().notify(
            outcome_event(
                job.name,
                outcome.status.value,
                error=outcome.error,
                size_bytes=outcome.size_bytes,
            )
        )
        retention_report: RetentionReport | None = None
        if outcome.status is RunStatus.VERIFIED:
            retention_report = apply_retention(session, job, actor="cli")
        run_id = run.id
        run_status = run.status
        artifact_path = run.artifact_path
        run_error = run.error

    print(f"Run {run_id} finished with status {run_status}.")
    if artifact_path:
        print(f"Artifact: {artifact_path}")
    if retention_report is not None and retention_report.deleted:
        print(f"Retention deleted {len(retention_report.deleted)} old artifact(s).")
    if run_error:
        print(f"Error: {run_error}", file=sys.stderr)
    return 0 if run_status in {RunStatus.SUCCEEDED.value, RunStatus.VERIFIED.value} else 1


def apply_retention_job(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        job = _find_job(session, args.job)
        job_name = job.name
        report = apply_retention(session, job, actor="cli", dry_run=args.dry_run)
    actions = report.planned if report.dry_run else report.deleted
    label = "Would delete" if report.dry_run else "Deleted"
    for action in actions:
        print(f"{label}: {action.artifact_path} (run {action.run_id})")
    for skipped in report.skipped:
        print(f"Skipped: {skipped}", file=sys.stderr)
    if not actions:
        print("No artifacts to delete.")
    print(
        f"Retention job={job_name} planned={len(report.planned)} "
        f"deleted={len(report.deleted)} skipped={len(report.skipped)}"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    try:
        if args.command == "servers" and args.servers_command == "add":
            return add_server(args, settings)
        if args.command == "backup" and args.backup_command == "run":
            return run_backup_job(args, settings)
        if args.command == "retention" and args.retention_command == "apply":
            return apply_retention_job(args, settings)
    except (DbmonError, SecretKeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
