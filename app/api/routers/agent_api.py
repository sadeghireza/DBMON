"""Agent-facing endpoints. Every call uses the agent bearer credential.

The agent makes only outbound calls. It polls its own jobs, claims one with a
lease, reports progress, uploads the artifact in chunks, and reports the final
status. The server never sends a command or a free-form argument.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlmodel import Session, select

from app.adapters.base import StorageAdapter
from app.adapters.storage.factory import build_storage
from app.api.deps import get_app_settings, get_session
from app.api.validation import field_error
from app.config import Settings
from app.core.artifact_manifest import ArtifactManifest
from app.core.errors import DbmonError, ManifestError
from app.models import Agent, BackupJob, BackupRun, Server
from app.schemas import (
    AgentCleanupAck,
    AgentCleanupItem,
    AgentJobRead,
    AgentPair,
    AgentPaired,
    AgentProgress,
    AgentProgressRead,
    AgentReport,
    AgentStart,
    AgentStartRead,
    AgentUploadCreate,
    AgentUploadDone,
    AgentUploadFinish,
    AgentUploadRead,
)
from app.services import agent_uploads
from app.services.agents import InvalidPairing, authenticate, pair_agent
from app.services.alerts import notify_run_failure
from app.services.audit import AuditActor, record_audit, record_event
from app.services.chains import chain_problem
from app.services.locks import JobLockManager
from app.services.manifests import write_manifest
from app.services.retention import agent_cleanup_plan
from app.services.secrets import SecretCipher, load_credential

router = APIRouter(prefix="/api/agent", tags=["agent"])


def bearer_token(request: Request) -> str:
    """Read a bearer token from the Authorization header."""
    value = request.headers.get("authorization", "")
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def get_agent(
    request: Request,
    session: Session = Depends(get_session),
    x_dbmon_agent_version: str = Header(default=""),
    x_dbmon_tls_fingerprint: str = Header(default=""),
) -> Agent:
    """Authenticate the poll, update last seen and record the certificate seen."""
    agent = authenticate(session, bearer_token(request))
    if agent is None:
        raise HTTPException(status_code=401, detail="Agent credential is not valid.")
    changed = False
    if x_dbmon_agent_version and agent.version != x_dbmon_agent_version[:50]:
        agent.version = x_dbmon_agent_version[:50]
        changed = True
    fingerprint = x_dbmon_tls_fingerprint.strip().lower()[:200]
    if fingerprint and agent.tls_fingerprint != fingerprint:
        agent.tls_fingerprint = fingerprint
        changed = True
    if changed:
        session.add(agent)
        session.commit()
    return agent


def _lease_owner(agent: Agent) -> str:
    return f"agent:{agent.id or 0}"


@router.post("/pair", response_model=AgentPaired)
def pair(
    payload: AgentPair,
    request: Request,
    session: Session = Depends(get_session),
):
    """Exchange a one-time enrolment token for an agent credential."""
    try:
        agent, credential = pair_agent(
            session, payload.token, payload.version, payload.host_name
        )
    except InvalidPairing as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_audit(
        session,
        action="create",
        entity_type="agent",
        entity_id=agent.id,
        entity_name=agent.name,
        field_name="pairing",
        new_value="paired",
        actor=AuditActor(client_ip=request.client.host if request.client else ""),
    )
    return AgentPaired(agent_id=agent.id or 0, name=agent.name, credential=credential)


@router.get("/jobs", response_model=list[AgentJobRead])
def list_jobs(
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
) -> list[AgentJobRead]:
    """Return only the jobs of this agent's site, with no command to run."""
    rows = session.exec(
        select(BackupJob).where(
            BackupJob.agent_id == agent.id,
            BackupJob.enabled == True,  # noqa: E712
        )
    ).all()
    jobs: list[AgentJobRead] = []
    for job in rows:
        server = session.get(Server, job.server_id)
        if server is None or server.credential_ref is None:
            continue
        try:
            credential = load_credential(
                session, SecretCipher.from_environment(), server.credential_ref
            )
        except DbmonError:
            continue
        if chain_problem(session, job):
            continue
        jobs.append(
            AgentJobRead(
                job_id=job.id or 0,
                name=job.name,
                backup_kind=job.backup_kind,
                schema_only=job.schema_only,
                dump_format=job.dump_format,
                parallel_jobs=job.parallel_jobs,
                schedule_cron=job.schedule_cron,
                storage_target=job.storage_target,
                engine=server.engine,
                engine_version=server.version,
                host=server.host,
                port=server.port,
                database=server.database,
                username=credential.username,
                password=credential.password,
                oracle_directory=job.oracle_directory or "",
                oracle_file_prefix=job.oracle_file_prefix or "",
                agent_delivery=job.agent_delivery,
            )
        )
    return jobs


def _own_job(session: Session, agent: Agent, job_id: int) -> BackupJob:
    job = session.get(BackupJob, job_id)
    if job is None or job.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="Job not found for this agent.")
    return job


def _own_run(session: Session, agent: Agent, run_id: int) -> tuple[BackupRun, BackupJob]:
    run = session.get(BackupRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    return run, _own_job(session, agent, run.job_id)


@router.post("/runs", response_model=AgentStartRead)
def start_agent_run(
    payload: AgentStart,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> AgentStartRead:
    """Claim one job with a lease, then create its running run row."""
    job = _own_job(session, agent, payload.job_id)
    problem = chain_problem(session, job)
    if problem:
        return field_error(409, "job", problem)
    lease_seconds = settings.command_timeout_seconds + 600
    lock = JobLockManager(session, lease_seconds)
    if not lock.acquire(job.id or 0, _lease_owner(agent)):
        return field_error(
            409,
            "job",
            "This job already has a live lease, so the agent must not start it twice.",
        )
    run = BackupRun(
        job_id=job.id or 0,
        status="running",
        started_at=datetime.now(UTC),
        progress_bytes=0,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return AgentStartRead(run_id=run.id or 0, lease_seconds=lease_seconds)


@router.post("/progress", response_model=AgentProgressRead)
def progress(
    payload: AgentProgress,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
) -> AgentProgressRead:
    """Store byte progress and tell the agent about a stop or kill request."""
    run, _job = _own_run(session, agent, payload.run_id)
    run.progress_bytes = payload.bytes_written
    session.add(run)
    session.commit()
    return AgentProgressRead(
        run_id=run.id or 0,
        progress_bytes=payload.bytes_written,
        stop_requested=run.stop_requested,
    )


@router.post("/report", response_model=AgentStartRead)
def report(
    payload: AgentReport,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
) -> AgentStartRead:
    """Update one run with the agent result and validate its manifest."""
    run, job = _own_run(session, agent, payload.run_id)
    manifest = None
    if payload.manifest is not None:
        try:
            manifest = ArtifactManifest.from_dict(payload.manifest)
        except ManifestError as exc:
            return field_error(400, "manifest", str(exc))
        if manifest.job_id != (job.id or 0) or manifest.run_id != (run.id or 0):
            return field_error(400, "manifest", "The manifest names a different job or run.")
    run.status = payload.status
    run.finished_at = datetime.now(UTC)
    run.size_bytes = payload.size_bytes
    run.sha256 = payload.sha256
    run.artifact_path = payload.artifact_path
    run.manifest_path = payload.manifest_path or (
        str(payload.artifact_path) + ".dbmon.json" if payload.artifact_path else None
    )
    run.log_path = payload.log_path
    run.error = payload.error
    run.remote_status = "not_set"
    if run.status in {"verified", "verified_remote"}:
        run.progress_bytes = run.size_bytes or run.progress_bytes
    session.add(run)
    session.commit()
    session.refresh(run)
    JobLockManager(session).release(job.id or 0, _lease_owner(agent))
    if run.status in {"failed", "timed_out"}:
        notify_run_failure(session, run=run, job=job, remote_failed=False)
    cleanup: list[AgentCleanupItem] = []
    if run.status in {"succeeded", "verified", "verified_remote"}:
        cleanup = [
            AgentCleanupItem(run_id=cleanup_id, artifact_name=name)
            for cleanup_id, name in agent_cleanup_plan(session, job)
            if cleanup_id != run.id
        ]
    return AgentStartRead(run_id=run.id or 0, cleanup=cleanup)


@router.post("/cleanup", response_model=AgentStartRead)
def cleanup_report(
    payload: AgentCleanupAck,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
) -> AgentStartRead:
    """Mark runs whose files the agent host deleted as expired."""
    expired = 0
    for run_id in payload.run_ids:
        run = session.get(BackupRun, run_id)
        if run is None:
            continue
        job = session.get(BackupJob, run.job_id)
        if job is None or job.agent_id != agent.id:
            continue
        if run.status in {"expired", "failed", "timed_out"}:
            continue
        run.status = "expired"
        session.add(run)
        expired += 1
    session.commit()
    if expired:
        record_event(
            session,
            kind="retention_applied",
            actor=f"agent:{agent.name}",
            message=f"Agent host cleanup removed {expired} files",
        )
    return AgentStartRead(run_id=0)


# -- chunked upload --------------------------------------------------------


@router.post("/uploads", response_model=AgentUploadRead)
def create_upload(
    payload: AgentUploadCreate,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> AgentUploadRead:
    """Reserve one resumable upload for a run of this agent."""
    _run, _job = _own_run(session, agent, payload.run_id)
    try:
        state = agent_uploads.create(
            settings.workdir,
            run_id=payload.run_id,
            artifact_name=payload.artifact_name,
            size_bytes=payload.size_bytes,
            sha256=payload.sha256,
        )
    except agent_uploads.AgentUploadError as exc:
        return field_error(400, "upload", str(exc))
    return AgentUploadRead(
        upload_id=state.upload_id, offset=state.offset, size_bytes=state.size_bytes
    )


@router.put("/uploads/{upload_id}", response_model=AgentUploadRead)
async def append_upload(
    upload_id: str,
    request: Request,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
    x_dbmon_offset: int = Header(default=0),
) -> AgentUploadRead:
    """Append one chunk at the given offset, or say where to resume."""
    state = _own_upload(session, agent, settings, upload_id)
    body = await request.body()
    try:
        state = agent_uploads.append(settings.workdir, upload_id, x_dbmon_offset, body)
    except agent_uploads.UploadOffset as exc:
        return field_error(409, "offset", str(exc))
    except agent_uploads.AgentUploadError as exc:
        return field_error(400, "chunk", str(exc))
    return AgentUploadRead(
        upload_id=state.upload_id, offset=state.offset, size_bytes=state.size_bytes
    )


@router.get("/uploads/{upload_id}", response_model=AgentUploadRead)
def upload_status(
    upload_id: str,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> AgentUploadRead:
    """Return the offset to resume from."""
    state = _own_upload(session, agent, settings, upload_id)
    return AgentUploadRead(
        upload_id=state.upload_id, offset=state.offset, size_bytes=state.size_bytes
    )


@router.post("/uploads/{upload_id}/complete", response_model=AgentUploadDone)
def complete_upload(
    upload_id: str,
    payload: AgentUploadFinish,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> AgentUploadDone:
    """Check the checksum, store the artifact and write its manifest."""
    state = _own_upload(session, agent, settings, upload_id)
    run, job = _own_run(session, agent, state.run_id)
    storage: StorageAdapter = build_storage(job.storage_target, settings)
    try:
        stored = agent_uploads.complete(settings.workdir, upload_id, storage)
    except agent_uploads.AgentUploadError as exc:
        return field_error(400, "complete", str(exc))
    if payload.manifest is not None:
        try:
            manifest = ArtifactManifest.from_dict(payload.manifest)
        except ManifestError as exc:
            return field_error(400, "manifest", str(exc))
        if manifest.job_id != (job.id or 0) or manifest.run_id != (run.id or 0):
            return field_error(400, "manifest", "The manifest names a different job or run.")
        write_manifest(storage, manifest, overwrite=True)
    return AgentUploadDone(
        artifact_name=state.artifact_name,
        artifact_path=stored.artifact_path,
        manifest_path=stored.manifest_path,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
    )


def _own_upload(
    session: Session, agent: Agent, settings: Settings, upload_id: str
) -> agent_uploads.UploadState:
    try:
        state = agent_uploads.state(settings.workdir, upload_id)
    except agent_uploads.AgentUploadError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    _own_run(session, agent, state.run_id)
    return state


__all__ = ["bearer_token", "get_agent", "router"]
