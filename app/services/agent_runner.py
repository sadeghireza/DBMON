"""Run assigned jobs on the database server and report the result."""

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
from app.services.agent_client import AgentClient
from app.services.backup import BackupOutcome, run_backup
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


def validate_job(data: dict) -> AgentJob:
    """Validate one job payload before it is used."""
    missing = [name for name in REQUIRED_FIELDS if name not in data]
    if missing:
        raise ValueError(f"Job payload is missing: {', '.join(missing)}")
    job_id = data["job_id"]
    port = data["port"]
    if not isinstance(job_id, int) or job_id < 1:
        raise ValueError("job_id must be a positive integer.")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535.")
    for name in ("name", "storage_target", "engine", "host", "database", "username"):
        if not isinstance(data[name], str) or not data[name]:
            raise ValueError(f"{name} must be a non-empty string.")
    return AgentJob(
        job_id=job_id,
        name=str(data["name"]),
        storage_target=str(data["storage_target"]),
        engine=str(data["engine"]),
        engine_version=str(data["engine_version"]),
        host=str(data["host"]),
        port=port,
        database=str(data["database"]),
        username=str(data["username"]),
        password=str(data["password"]),
        backup_kind=str(data.get("backup_kind", "full")),
        schema_only=bool(data.get("schema_only", False)),
        dump_format=str(data.get("dump_format", "custom")),
        parallel_jobs=int(data.get("parallel_jobs", 1)),
    )


def run_assigned_job(
    client: AgentClient,
    raw: dict,
    settings: Settings,
) -> None:
    """Run one job locally and report its outcome."""
    job = validate_job(raw)
    run_id = client.start_run(job.job_id)
    started = datetime.now(UTC)
    log_path = log_path_for(Path(settings.log_dir), job.name, started)
    manifest: dict[str, object] | None = None
    storage = None
    outcome: BackupOutcome
    try:
        server = Server(
            name=job.name,
            engine=job.engine,
            version=job.engine_version,
            host=job.host,
            port=job.port,
            database=job.database,
        )
        adapter = build_adapter(server, settings)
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
                enabled=True,
            ),
            server=DatabaseServer(
                name=job.name,
                engine=Engine(job.engine),
                version=job.engine_version,
                host=job.host,
                port=job.port,
                database=job.database,
            ),
            credential=DatabaseCredential(username=job.username, password=job.password),
            adapter=adapter,
            storage=storage,
            workdir=Path(settings.workdir) / job.name,
            log_path=log_path,
            run_id=run_id,
            job_id=job.job_id,
        )
        if outcome.artifact_path:
            try:
                manifest = storage.read_manifest(Path(outcome.artifact_path).name).to_dict()
            except Exception:
                manifest = None
    except Exception as exc:
        logger.exception("Agent job %s failed before a dump", job.name)
        outcome = BackupOutcome(
            status=RunStatus.FAILED,
            started_at=started,
            finished_at=datetime.now(UTC),
            error=f"{type(exc).__name__}: {exc}",
        )
    answer = client.report(
        {
            "run_id": run_id,
            "status": outcome.status.value,
            "size_bytes": outcome.size_bytes,
            "sha256": outcome.sha256,
            "artifact_path": outcome.artifact_path,
            "manifest_path": outcome.manifest_path,
            "log_path": str(log_path),
            "error": outcome.error,
            "manifest": manifest,
        }
    )
    deleted: list[int] = []
    if storage is not None and isinstance(answer.get("cleanup"), list):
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
    logger.info("Agent job %s finished with status %s", job.name, outcome.status.value)


def run_agent_once(client: AgentClient, settings: Settings) -> int:
    """Poll once and run every assigned job, one at a time."""
    jobs = client.jobs()
    for raw in jobs:
        try:
            run_assigned_job(client, raw, settings)
        except DbmonError as exc:
            logger.error("Agent job failed: %s", exc)
    return len(jobs)


__all__ = ["AgentJob", "run_agent_once", "run_assigned_job", "validate_job"]
