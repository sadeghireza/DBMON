"""Run one assigned job on the client site and report the result.

The agent never accepts a command. It reads a fixed job payload, checks every
field against a known list, and runs one backup kind through the same adapter
that the server uses. One job runs at a time, and a stop or kill request stops
it at the next safe point.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.storage.factory import build_storage
from app.config import Settings
from app.core.domain import BackupJobSpec, DatabaseCredential, DatabaseServer
from app.core.enums import Engine, RunStatus
from app.core.errors import DbmonError
from app.models import Server
from app.services.agent_client import AgentClient, AgentHttpError
from app.services.backup import BackupOutcome, run_backup
from app.services.backup_kinds import kind_for
from app.services.runs import log_path_for
from app.services.runtime import build_adapter

logger = logging.getLogger("dbmon.agent")

REQUIRED_FIELDS = (
    "job_id",
    "name",
    "storage_target",
    "engine",
    "engine_version",
    "host",
    "port",
    "database",
    "username",
    "password",
)
OPTIONAL_FIELDS = (
    "backup_kind",
    "schema_only",
    "dump_format",
    "parallel_jobs",
    "oracle_directory",
    "oracle_file_prefix",
    "agent_delivery",
)
ALLOWED_FIELDS = frozenset(REQUIRED_FIELDS + OPTIONAL_FIELDS)


class Stopped(DbmonError):
    """The server asked the agent to stop at a safe point."""

    code = "agent_stopped"


@dataclass(frozen=True, slots=True)
class AgentJob:
    """One validated job payload from the server."""

    job_id: int
    name: str
    storage_target: str
    engine: str
    engine_version: str
    host: str
    port: int
    database: str
    username: str
    password: str
    backup_kind: str = "full"
    schema_only: bool = False
    dump_format: str = "custom"
    parallel_jobs: int = 1
    oracle_directory: str = ""
    oracle_file_prefix: str = ""
    agent_delivery: str = "local"


def validate_job(data: dict) -> AgentJob:
    """Validate one job payload. An unknown field or kind is refused."""
    missing = [name for name in REQUIRED_FIELDS if name not in data]
    if missing:
        raise ValueError(f"Job payload is missing: {', '.join(missing)}")
    unknown = set(data) - ALLOWED_FIELDS
    if unknown:
        raise ValueError(
            "Job payload has fields that DBMON does not send: "
            + ", ".join(sorted(unknown))
        )
    job_id = data["job_id"]
    port = data["port"]
    if not isinstance(job_id, int) or job_id < 1:
        raise ValueError("job_id must be a positive integer.")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535.")
    for name in ("name", "storage_target", "engine", "host", "database", "username"):
        if not isinstance(data[name], str) or not data[name]:
            raise ValueError(f"{name} must be a non-empty string.")
    engine = str(data["engine"])
    kind = str(data.get("backup_kind", "full"))
    spec = kind_for(engine, kind)
    if spec is None:
        raise ValueError(f"Job type {engine}/{kind} is not one that DBMON knows.")
    if not spec.implemented:
        raise ValueError(f"Job type {engine}/{kind} is not available.")
    if not isinstance(data["password"], str):
        raise ValueError("password must be a string.")
    delivery = str(data.get("agent_delivery", "local"))
    if delivery not in ("local", "upload"):
        raise ValueError("agent_delivery must be local or upload.")
    return AgentJob(
        job_id=job_id,
        name=str(data["name"]),
        storage_target=str(data["storage_target"]),
        engine=engine,
        engine_version=str(data["engine_version"]),
        host=str(data["host"]),
        port=port,
        database=str(data["database"]),
        username=str(data["username"]),
        password=str(data["password"]),
        backup_kind=kind,
        schema_only=bool(data.get("schema_only", False)),
        dump_format=str(data.get("dump_format", "custom")),
        parallel_jobs=int(data.get("parallel_jobs", 1)),
        oracle_directory=str(data.get("oracle_directory") or ""),
        oracle_file_prefix=str(data.get("oracle_file_prefix") or ""),
        agent_delivery=delivery,
    )


def run_assigned_job(
    client: AgentClient,
    raw: dict,
    settings: Settings,
) -> str:
    """Run one job locally and report its outcome. Return the status."""
    job = validate_job(raw)
    run_id = client.start_run(job.job_id)
    started = datetime.now(UTC)
    log_path = log_path_for(Path(settings.log_dir), job.name, started)
    manifest: dict[str, object] | None = None
    storage = None
    stopped = False

    def progress(bytes_written: int) -> None:
        nonlocal stopped
        decision = client.progress(run_id, bytes_written)
        if decision in ("stop", "kill"):
            stopped = True
            raise Stopped("The server asked this run to stop.")

    outcome: BackupOutcome
    try:
        server = DatabaseServer(
            name=job.name,
            engine=Engine(job.engine),
            version=job.engine_version,
            host=job.host,
            port=job.port,
            database=job.database,
        )
        adapter = build_adapter(
            Server(
                name=job.name,
                engine=job.engine,
                version=job.engine_version,
                host=job.host,
                port=job.port,
                database=job.database,
            ),
            settings,
        )
        storage = build_storage(job.storage_target, settings)
        outcome = run_backup(
            job=BackupJobSpec(
                name=job.name,
                server_id=0,
                schedule_cron="agent",
                storage_target=job.storage_target,
                backup_kind=job.backup_kind,
                schema_only=job.schema_only,
                dump_format=job.dump_format,
                parallel_jobs=job.parallel_jobs,
                oracle_directory=job.oracle_directory or None,
                oracle_file_prefix=job.oracle_file_prefix or None,
                enabled=True,
            ),
            server=server,
            credential=DatabaseCredential(username=job.username, password=job.password),
            adapter=adapter,
            storage=storage,
            workdir=Path(settings.workdir) / job.name,
            log_path=log_path,
            run_id=run_id,
            job_id=job.job_id,
            progress=progress,
        )
        if outcome.artifact_path:
            try:
                manifest = storage.read_manifest(Path(outcome.artifact_path).name).to_dict()
            except Exception:
                manifest = None
    except Stopped:
        stopped = True
        outcome = BackupOutcome(
            status=RunStatus.FAILED,
            started_at=started,
            finished_at=datetime.now(UTC),
            error="The run stopped at the request of the server.",
        )
    except Exception as exc:
        logger.exception("Agent job %s failed before a dump", job.name)
        outcome = BackupOutcome(
            status=RunStatus.FAILED,
            started_at=started,
            finished_at=datetime.now(UTC),
            error=f"{type(exc).__name__}: {exc}",
        )

    artifact_path = outcome.artifact_path
    manifest_path = outcome.manifest_path
    status = "stopped" if stopped else outcome.status.value
    if (
        not stopped
        and status in {"verified", "verified_remote"}
        and job.agent_delivery == "upload"
        and outcome.artifact_path
        and outcome.sha256
    ):
        sent = client.upload_artifact(
            run_id,
            outcome.artifact_path,
            outcome.sha256,
            manifest,
        )
        artifact_path = str(sent.get("artifact_path") or "")
        manifest_path = str(sent.get("manifest_path") or "")
    answer = client.report(
        {
            "run_id": run_id,
            "status": status,
            "size_bytes": outcome.size_bytes,
            "sha256": outcome.sha256,
            "artifact_path": artifact_path,
            "manifest_path": manifest_path,
            "log_path": str(log_path),
            "error": outcome.error,
            "manifest": manifest,
        }
    )
    deleted: list[int] = []
    if (
        job.agent_delivery == "local"
        and storage is not None
        and isinstance(answer.get("cleanup"), list)
    ):
        for item in answer["cleanup"]:
            if not isinstance(item, dict):
                continue
            name = item.get("artifact_name")
            cleanup_id = item.get("run_id")
            if not isinstance(name, str) or not isinstance(cleanup_id, int):
                continue
            try:
                storage.delete(name)
            except (DbmonError, OSError):
                logger.exception("Agent cleanup failed for %s", name)
                continue
            deleted.append(cleanup_id)
    if deleted:
        client.cleanup_done(deleted)
        logger.info("Agent cleanup removed %s old files", len(deleted))
    logger.info("Agent job %s finished with status %s", job.name, status)
    return status


def run_agent_once(client: AgentClient, settings: Settings) -> int:
    """Poll once and run at most one job. Never two jobs at once."""
    jobs = client.jobs()
    for raw in jobs:
        try:
            run_assigned_job(client, raw, settings)
        except AgentHttpError as exc:
            if exc.status == 409:
                logger.info("Agent skipped a job with a live lease")
                continue
            if exc.status == 401:
                raise
            logger.error("Agent job failed: %s", exc)
            continue
        except DbmonError as exc:
            logger.error("Agent job failed: %s", exc)
            continue
        return 1
    return 0


__all__ = ["AgentJob", "Stopped", "run_agent_once", "run_assigned_job", "validate_job"]
