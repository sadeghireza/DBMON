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

from app.adapters.storage.factory import build_storage
from app.config import Settings, get_settings
from app.core.domain import DatabaseCredential
from app.core.enums import Engine, RunStatus
from app.core.errors import DbmonError
from app.db import create_db_engine, create_tables
from app.models import BackupJob, BackupRun, Server
from app.services.alerts import notify_run_failure
from app.services.audit import AuditActor, record_event
from app.services.auth import (
    AuthError,
    create_admin,
    find_admin,
    first_admin,
    totp_uri,
)
from app.services.backup import resolve_tool_version, run_backup
from app.services.integrity import IntegrityReport, check_destination
from app.services.notifier import NotifierRegistry, outcome_event
from app.services.restore_test import run_restore_test
from app.services.retention import RetentionReport, apply_retention
from app.services.runs import finish_run, log_path_for, start_run
from app.services.runtime import load_execution
from app.services.secrets import (
    SecretCipher,
    SecretKeyError,
    rotate_from_environment,
    save_credential,
)
from app.services.users import (
    UserError,
    create_user,
    disable_totp,
    list_users,
    reset_password,
    set_role,
)
from app.services.verify_runs import DestinationCheck, check_run, destinations_for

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
    run.add_argument("--remote", help="Second destination, for example sftp://host/path")

    admin = sub.add_parser("admin", help="Manage the single admin account")
    admin_sub = admin.add_subparsers(dest="admin_command", required=True)
    admin_create = admin_sub.add_parser("create", help="Create the admin account")
    admin_create.add_argument("--username", required=True)
    admin_create.add_argument("--password-stdin", action="store_true")
    admin_create.add_argument("--database-url")
    admin_totp = admin_sub.add_parser("totp", help="Enroll or disable a TOTP second factor")
    admin_totp.add_argument("--username")
    admin_totp.add_argument("--disable", action="store_true")
    admin_totp.add_argument("--database-url")

    users = sub.add_parser("users", help="Manage users, roles and passwords")
    users_sub = users.add_subparsers(dest="users_command", required=True)
    users_add = users_sub.add_parser("add", help="Create a user")
    users_add.add_argument("--username", required=True)
    users_add.add_argument(
        "--role",
        required=True,
        choices=["viewer", "operator", "admin", "superadmin"],
    )
    users_add.add_argument("--password-stdin", action="store_true")
    users_add.add_argument("--database-url")
    users_role = users_sub.add_parser("set-role", help="Change one user role")
    users_role.add_argument("--username", required=True)
    users_role.add_argument(
        "--role",
        required=True,
        choices=["viewer", "operator", "admin", "superadmin"],
    )
    users_role.add_argument("--database-url")
    users_password = users_sub.add_parser("reset-password", help="Set a new password")
    users_password.add_argument("--username", required=True)
    users_password.add_argument("--password-stdin", action="store_true")
    users_password.add_argument("--database-url")
    users_totp = users_sub.add_parser("disable-2fa", help="Turn off 2FA for one user")
    users_totp.add_argument("--username", required=True)
    users_totp.add_argument("--database-url")
    users_list = users_sub.add_parser("list", help="List users and roles")
    users_list.add_argument("--database-url")

    secrets_parser = sub.add_parser("secrets", help="Rotate encrypted secret values")
    secrets_sub = secrets_parser.add_subparsers(dest="secrets_command", required=True)
    rotate = secrets_sub.add_parser(
        "rotate", help="Re-encrypt rows with the new DBMON_FIELD_KEY"
    )
    rotate.add_argument("--database-url")

    retention = sub.add_parser("retention", help="Apply or preview retention")
    retention_sub = retention.add_subparsers(dest="retention_command", required=True)
    apply = retention_sub.add_parser("apply", help="Delete expired artifacts for one job")
    apply.add_argument("job", help="Job name or numeric id")
    apply.add_argument("--dry-run", action="store_true", help="Print planned deletions only")
    apply.add_argument("--database-url")

    restore_test = sub.add_parser("restore-test", help="Restore one run into a scratch database")
    restore_test.add_argument("run_id", type=int)
    restore_test.add_argument("--database-url")
    restore_test.add_argument("--workdir")

    verify = sub.add_parser("verify", help="Check one run on every destination")
    verify.add_argument("run_id", type=int, help="Backup run id")
    verify.add_argument("--database-url")

    integrity = sub.add_parser("integrity", help="Check every artifact in a destination")
    integrity.add_argument("destination", help="Storage destination string")
    integrity.add_argument("--database-url")

    scheduler = sub.add_parser("scheduler", help="Run the backup scheduler")
    scheduler_sub = scheduler.add_subparsers(dest="scheduler_command", required=True)
    scheduler_run = scheduler_sub.add_parser("run", help="Start the long-running scheduler")
    scheduler_run.add_argument("--once", action="store_true", help="Run one tick and exit")
    scheduler_run.add_argument("--interval", type=int, help="Seconds between ticks")
    scheduler_run.add_argument("--owner", help="Lock owner label")
    scheduler_run.add_argument("--database-url")

    push = sub.add_parser("push", help="Web Push keys for the phone app")
    push_sub = push.add_subparsers(dest="push_command", required=True)
    push_sub.add_parser("keys", help="Print one new VAPID key pair for the env file")

    agent = sub.add_parser("agent", help="Run the outbound-only backup agent")
    agent_sub = agent.add_subparsers(dest="agent_command", required=True)
    agent_run = agent_sub.add_parser("run", help="Pair if needed, then poll for jobs")
    agent_run.add_argument("--server-url", help="DBMON base URL, for example https://dbmon.example.com")
    agent_run.add_argument("--token-file", help="Pairing token or saved credential file")
    agent_run.add_argument("--pin-sha256", help="Expected server certificate SHA-256")
    agent_run.add_argument("--interval", type=int, help="Seconds between polls")
    agent_run.add_argument("--once", action="store_true", help="Poll once and exit")
    agent_run.add_argument("--workdir")
    agent_run.add_argument("--log-dir")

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
        execution = load_execution(session, job, settings, remote_target=args.remote)
        if args.storage_dir:
            execution = replace(
                execution,
                storage=build_storage(args.storage_dir, settings),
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
            run_id=run.id or 0,
            job_id=job.id or 0,
            remote=execution.remote,
            tool_version=resolve_tool_version(execution.adapter, execution.server.version),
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
        notify_run_failure(
            session,
            run=run,
            job=job,
            remote_failed=outcome.remote_status == "failed",
        )
        retention_report: RetentionReport | None = None
        if outcome.status in {RunStatus.VERIFIED, RunStatus.VERIFIED_REMOTE}:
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
    good = {RunStatus.SUCCEEDED.value, RunStatus.VERIFIED.value, RunStatus.VERIFIED_REMOTE.value}
    return 0 if run_status in good else 1


def apply_retention_job(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        job = _find_job(session, args.job)
        job_name = job.name
        report = apply_retention(
        session, job, actor="cli", dry_run=args.dry_run, settings=settings
    )
    actions = report.planned if report.dry_run else report.deleted
    label = "Would delete" if report.dry_run else "Deleted"
    for action in actions:
        print(f"{label}: {action.artifact_path} (run {action.run_id})")
    remote_actions = report.remote_planned if report.dry_run else report.remote_deleted
    for action in remote_actions:
        print(f"{label} remote: {action.split(':', 1)[1]} ({action.split(':', 1)[0]})")
    for skipped in report.skipped:
        print(f"Skipped: {skipped}", file=sys.stderr)
    if not actions:
        print("No artifacts to delete.")
    print(
        f"Retention job={job_name} planned={len(report.planned)} "
        f"deleted={len(report.deleted)} skipped={len(report.skipped)}"
    )
    return 0


def _print_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    print("  ".join(header.ljust(widths[i]) for i, header in enumerate(headers)))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))


def _destination_rows(checks: Sequence[DestinationCheck]) -> list[list[str]]:
    return [
        [
            check.destination,
            str(check.size_bytes) if check.size_bytes is not None else "-",
            check.sha256 or "-",
            check.health,
        ]
        for check in checks
    ]


def verify_run(args: argparse.Namespace, settings: Settings) -> int:
    """Check one run against every destination it was copied to."""
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        run = session.get(BackupRun, args.run_id)
        if run is None:
            print(f"Run {args.run_id} was not found.", file=sys.stderr)
            return 2
        job = session.get(BackupJob, run.job_id)
        if job is None:
            print(f"Job {run.job_id} for run {run.id} was not found.", file=sys.stderr)
            return 2
        storages = [build_storage(target, settings) for target in destinations_for(run, job)]
        checks = check_run(run, job, storages)
    _print_table(["destination", "size", "sha256", "health"], _destination_rows(checks))
    return 0 if all(check.ok for check in checks) else 1


def integrity_check(args: argparse.Namespace, settings: Settings) -> int:
    """Check every artifact in one destination."""
    report: IntegrityReport = check_destination(build_storage(args.destination, settings))
    rows = [
        [
            entry.name,
            "-" if entry.size_bytes is None else str(entry.size_bytes),
            ",".join(entry.issues),
        ]
        for entry in report.bad
    ]
    if rows:
        _print_table(["artifact", "size", "issues"], rows)
    print(f"Integrity target={report.target} checked={report.checked} bad={len(report.bad)}")
    return 0 if report.ok else 1


def _read_admin_password(password_stdin: bool) -> str:
    """Read the admin password twice, or once from stdin."""
    if password_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass("New admin password: ")
        if not password:
            raise ValueError("A password is required.")
        repeated = getpass.getpass("Repeat the password: ")
        if password != repeated:
            raise ValueError("The two passwords do not match.")
    if len(password) < 12:
        raise ValueError("Use a password with at least 12 characters.")
    return password


def admin_create(args: argparse.Namespace, settings: Settings) -> int:
    """Create the one admin account with an Argon2id password hash."""
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    password = _read_admin_password(args.password_stdin)
    with Session(engine) as session:
        admin = create_admin(session, args.username, password)
    print(f"Created admin {admin.username}. Log in at /api/auth/login.")
    return 0


def admin_totp(args: argparse.Namespace, settings: Settings) -> int:
    """Enroll a TOTP app, or turn the second factor off."""
    import pyotp

    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        admin = find_admin(session, args.username) if args.username else first_admin(session)
        if admin is None:
            raise AuthError("No admin account exists. Run: dbmon admin create")
        if args.disable:
            admin.totp_enabled = False
            admin.totp_secret = None
            admin.totp_last_step = 0
            session.add(admin)
            session.commit()
            print(f"TOTP disabled for {admin.username}.")
            return 0
        secret = pyotp.random_base32()
        print("Add this to your authenticator app:")
        print(f"  {totp_uri(secret, admin.username)}")
        print(f"  secret: {secret}")
        code = input("Enter the 6-digit code from the app: ").strip()
        if not pyotp.TOTP(secret).verify(code, valid_window=1):
            print("The code is not valid. Nothing was changed.", file=sys.stderr)
            return 1
        cipher = SecretCipher.from_environment()
        admin.totp_secret = cipher.encrypt_text(secret)
        admin.totp_enabled = True
        admin.totp_last_step = int(datetime.now(UTC).timestamp()) // 30
        session.add(admin)
        session.commit()
    print(f"TOTP enabled for {admin.username}.")
    return 0


def _cli_user(session: Session, username: str):
    user = find_admin(session, username)
    if user is None:
        raise UserError(f"User '{username}' was not found.")
    return user


def users_add(args: argparse.Namespace, settings: Settings) -> int:
    """Create one user with a role."""
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    password = _read_admin_password(args.password_stdin)
    with Session(engine) as session:
        user = create_user(
            session,
            username=args.username,
            password=password,
            role=args.role,
            actor=AuditActor(username="cli"),
        )
    print(f"Created user {user.username} with role {user.role}.")
    return 0


def users_set_role(args: argparse.Namespace, settings: Settings) -> int:
    """Change a role, with the last-superadmin check."""
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        user = _cli_user(session, args.username)
        user = set_role(
            session,
            user=user,
            role=args.role,
            actor=AuditActor(username="cli"),
        )
    print(f"User {user.username} now has role {user.role}.")
    return 0


def users_reset_password(args: argparse.Namespace, settings: Settings) -> int:
    """Set a new password and revoke that user's sessions."""
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    password = _read_admin_password(args.password_stdin)
    with Session(engine) as session:
        user = _cli_user(session, args.username)
        reset_password(
            session,
            user=user,
            password=password,
            actor=AuditActor(username="cli"),
        )
    print(f"Password reset for {user.username}. Their sessions were revoked.")
    return 0


def users_disable_2fa(args: argparse.Namespace, settings: Settings) -> int:
    """Turn off 2FA and forget the encrypted secret."""
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        user = _cli_user(session, args.username)
        disable_totp(session, user=user, actor=AuditActor(username="cli"))
    print(f"2FA disabled for {user.username}.")
    return 0


def users_list_command(args: argparse.Namespace, settings: Settings) -> int:
    """Print the users, roles and state."""
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        rows = [
            [
                user.username,
                user.role,
                "yes" if user.active else "no",
                "yes" if user.totp_enabled else "no",
            ]
            for user in list_users(session)
        ]
    _print_table(["username", "role", "active", "2fa"], rows)
    return 0


def restore_test_run(args: argparse.Namespace, settings: Settings) -> int:
    """Restore one run into a scratch database and compare it."""
    engine = create_db_engine(args.database_url or settings.database_url)
    create_tables(engine)
    with Session(engine) as session:
        run = session.get(BackupRun, args.run_id)
        if run is None:
            print(f"Run {args.run_id} was not found.", file=sys.stderr)
            return 2
        job = session.get(BackupJob, run.job_id)
        if job is None:
            print(f"Job {run.job_id} was not found.", file=sys.stderr)
            return 2
        execution = load_execution(session, job, settings)
        result = run_restore_test(
            session=session,
            run=run,
            job=job,
            execution=execution,
            settings=(
                settings.model_copy(update={"workdir": args.workdir})
                if args.workdir
                else settings
            ),
            remote=execution.remote,
        )
    print(f"Restore test for run {args.run_id}: {result.status}")
    print(result.detail)
    for problem in result.problems:
        print(f"  - {problem}")
    return 0 if result.passed else 1


def scheduler_run_command(args: argparse.Namespace) -> int:
    """Start the scheduler in this process."""
    from app.services.scheduler import main as scheduler_main

    argv: list[str] = []
    if args.once:
        argv.append("--once")
    if args.interval:
        argv.extend(["--interval", str(args.interval)])
    if args.owner:
        argv.extend(["--owner", args.owner])
    if args.database_url:
        argv.extend(["--database-url", args.database_url])
    return scheduler_main(argv)


def agent_run_command(args: argparse.Namespace, settings: Settings) -> int:
    """Pair the agent if needed, then poll with backoff and run one job."""
    import socket
    import time
    from urllib.parse import urlparse

    from app import __version__
    from app.services.agent_client import AgentClient, AgentHttpError, backoff_delay
    from app.services.agent_runner import run_agent_once
    from app.services.agents import PAIRING_PREFIX

    server_url = args.server_url or settings.agent_server_url
    if not server_url:
        print("Error: --server-url or DBMON_AGENT_SERVER_URL is required.", file=sys.stderr)
        return 2
    parsed = urlparse(server_url)
    if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "localhost"}:
        print("Error: the agent needs an https:// server URL.", file=sys.stderr)
        return 2
    token_path = Path(args.token_file or settings.agent_token_file)
    if not token_path.is_file():
        print(f"Error: token file {token_path} was not found.", file=sys.stderr)
        return 2
    token = token_path.read_text(encoding="utf-8").strip()
    pin = args.pin_sha256 or settings.agent_pin_sha256
    client = AgentClient(server_url, token, version=__version__, pin_sha256=pin)
    if token.startswith(PAIRING_PREFIX):
        try:
            credential = client.pair(token, socket.gethostname())
        except AgentHttpError as exc:
            print(f"Error: pairing failed: {exc}", file=sys.stderr)
            return 1
        token_path.write_text(credential + "\n", encoding="utf-8")
        token_path.chmod(0o600)
        client.token = credential
        print(f"Paired with {server_url}. The credential is saved in {token_path}.")
    if args.workdir:
        settings = settings.model_copy(update={"workdir": args.workdir})
    if args.log_dir:
        settings = settings.model_copy(update={"log_dir": args.log_dir})
    interval = args.interval or settings.agent_interval_seconds
    failures = 0
    while True:
        wait = interval
        try:
            count = run_agent_once(client, settings)
        except AgentHttpError as exc:
            print(f"Poll failed: {exc}", file=sys.stderr)
            if exc.status == 401:
                return 1
            failures += 1
            wait = backoff_delay(failures, base=max(1.0, interval / 6), cap=300.0)
        else:
            failures = 0
            print(f"Poll finished: jobs={count}", flush=True)
        if args.once:
            return 0
        time.sleep(wait)


def rotate_secret_values(args: argparse.Namespace, settings: Settings) -> int:
    """Re-encrypt every stored secret with the new environment key."""
    engine = create_db_engine(args.database_url or settings.database_url)
    with Session(engine) as session:
        result = rotate_from_environment(session)
    print(
        f"Rotated {result['secrets']} credential rows and {result['totp']} TOTP rows."
        " No clear value was printed."
    )
    return 0


def push_keys() -> int:
    """Print one new VAPID key pair. Put the values in the env file."""
    from app.services.push import generate_vapid_keys

    public, private = generate_vapid_keys()
    print("DBMON_VAPID_PUBLIC_KEY=" + public)
    print("DBMON_VAPID_PRIVATE_KEY=" + private)
    print("Keep the private key in /etc/dbmon/dbmon.env. Never commit it.")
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
        if args.command == "admin" and args.admin_command == "create":
            return admin_create(args, settings)
        if args.command == "admin" and args.admin_command == "totp":
            return admin_totp(args, settings)
        if args.command == "users" and args.users_command == "add":
            return users_add(args, settings)
        if args.command == "users" and args.users_command == "set-role":
            return users_set_role(args, settings)
        if args.command == "users" and args.users_command == "reset-password":
            return users_reset_password(args, settings)
        if args.command == "users" and args.users_command == "disable-2fa":
            return users_disable_2fa(args, settings)
        if args.command == "users" and args.users_command == "list":
            return users_list_command(args, settings)
        if args.command == "secrets" and args.secrets_command == "rotate":
            return rotate_secret_values(args, settings)
        if args.command == "push" and args.push_command == "keys":
            return push_keys()
        if args.command == "retention" and args.retention_command == "apply":
            return apply_retention_job(args, settings)
        if args.command == "restore-test":
            return restore_test_run(args, settings)
        if args.command == "verify":
            return verify_run(args, settings)
        if args.command == "integrity":
            return integrity_check(args, settings)
        if args.command == "scheduler" and args.scheduler_command == "run":
            return scheduler_run_command(args)
        if args.command == "agent" and args.agent_command == "run":
            return agent_run_command(args, settings)
    except (DbmonError, AuthError, SecretKeyError, UserError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
