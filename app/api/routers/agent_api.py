"""Agent-facing endpoints. Every call uses the agent bearer credential."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlmodel import Session, select

from app.api.deps import get_session
from app.api.validation import field_error
from app.core.artifact_manifest import ArtifactManifest
from app.core.errors import DbmonError, ManifestError
from app.models import Agent, BackupJob, BackupRun, Server
from app.schemas import (
    AgentJobRead,
    AgentPair,
    AgentPaired,
    AgentReport,
    AgentStart,
    AgentStartRead,
)
from app.services.agents import InvalidPairing, authenticate, pair_agent
from app.services.alerts import notify_run_failure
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
) -> Agent:
    """Authenticate the poll and update last seen."""
    agent = authenticate(session, bearer_token(request))
    if agent is None:
        raise HTTPException(status_code=401, detail="Agent credential is not valid.")
    if x_dbmon_agent_version:
        agent.version = x_dbmon_agent_version[:50]
        session.add(agent)
        session.commit()
    return agent


@router.post("/pair", response_model=AgentPaired)
def pair(payload: AgentPair, session: Session = Depends(get_session)):
    """Exchange a one-time pairing token for an agent credential."""
    try:
        agent, credential = pair_agent(session, payload.token, payload.version)
    except InvalidPairing as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AgentPaired(agent_id=agent.id or 0, name=agent.name, credential=credential)


@router.get("/jobs", response_model=list[AgentJobRead])
def list_jobs(
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
) -> list[AgentJobRead]:
    """Return only the jobs that belong to this agent."""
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
        jobs.append(
            AgentJobRead(
                job_id=job.id or 0,
                name=job.name,
                schedule_cron=job.schedule_cron,
                storage_target=job.storage_target,
                engine=server.engine,
                engine_version=server.version,
                host=server.host,
                port=server.port,
                database=server.database,
                username=credential.username,
                password=credential.password,
            )
        )
    return jobs


def _own_job(session: Session, agent: Agent, job_id: int) -> BackupJob:
    job = session.get(BackupJob, job_id)
    if job is None or job.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="Job not found for this agent.")
    return job


@router.post("/runs", response_model=AgentStartRead)
def start_agent_run(
    payload: AgentStart,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
) -> AgentStartRead:
    """Create one running run row before the agent starts the dump."""
    job = _own_job(session, agent, payload.job_id)
    run = BackupRun(
        job_id=job.id or 0,
        status="running",
        started_at=datetime.now(UTC),
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return AgentStartRead(run_id=run.id or 0)


@router.post("/report", response_model=AgentStartRead)
def report(
    payload: AgentReport,
    agent: Agent = Depends(get_agent),
    session: Session = Depends(get_session),
):
    """Update one run with the agent result and validate its manifest."""
    run = session.get(BackupRun, payload.run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    job = _own_job(session, agent, run.job_id)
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
    session.add(run)
    session.commit()
    session.refresh(run)
    if run.status in {"failed", "timed_out"}:
        notify_run_failure(session, run=run, job=job, remote_failed=False)
    return AgentStartRead(run_id=run.id or 0)


__all__ = ["bearer_token", "get_agent", "router"]
