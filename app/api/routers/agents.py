"""Admin agent endpoints: list, create and revoke."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

from app.api.deps import enforce_route_permission, get_app_settings, get_session
from app.api.validation import field_error
from app.config import Settings
from app.models import Agent, BackupJob, BackupRun
from app.schemas import (
    AgentControl,
    AgentCreate,
    AgentCreated,
    AgentPin,
    AgentRead,
)
from app.services.agents import certificate_ok, create_agent, normalize_fingerprint, revoke_agent
from app.services.audit import actor_from_request, audit_changes, model_values, record_audit

router = APIRouter(
    prefix="/api/agents",
    tags=["agents"],
    dependencies=[Depends(enforce_route_permission)],
)


def to_read(session: Session, agent: Agent) -> AgentRead:
    jobs = session.exec(select(BackupJob).where(BackupJob.agent_id == agent.id)).all()
    return AgentRead(
        id=agent.id or 0,
        name=agent.name,
        revoked=agent.revoked,
        paired=agent.credential_hash is not None,
        last_seen_at=agent.last_seen_at,
        version=agent.version,
        host_name=agent.host_name,
        tls_fingerprint=agent.tls_fingerprint,
        pin_sha256=agent.pin_sha256,
        certificate_ok=certificate_ok(agent),
        created_at=agent.created_at,
        jobs=[job.name for job in jobs],
    )


@router.get("", response_model=list[AgentRead])
def list_agents(session: Session = Depends(get_session)) -> list[AgentRead]:
    """List agents with their assigned jobs. Tokens are never returned."""
    rows = session.exec(select(Agent).order_by(Agent.name)).all()
    return [to_read(session, row) for row in rows]


@router.post("", response_model=AgentCreated, status_code=201)
def create(
    payload: AgentCreate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Create an agent and show its pairing token once."""
    name = payload.name.strip()
    existing = session.exec(select(Agent).where(Agent.name == name)).first()
    if existing is not None:
        return field_error(409, "name", "An agent with this name already exists.")
    agent, token = create_agent(session, name)
    audit_changes(
        session,
        action="create",
        entity_type="agent",
        entity_id=agent.id,
        entity_name=agent.name,
        after=model_values(agent, ("name", "revoked", "version")),
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return AgentCreated(
        **to_read(session, agent).model_dump(),
        token=token,
        pairing_expires_at=agent.pairing_expires_at,
    )


@router.post("/{agent_id}/revoke", response_model=AgentRead)
def revoke(
    agent_id: int,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Revoke an agent. Its next poll is refused."""
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    before = model_values(agent, ("revoked",))
    result = revoke_agent(session, agent)
    audit_changes(
        session,
        action="revoke",
        entity_type="agent",
        entity_id=result.id,
        entity_name=result.name,
        before=before,
        after=model_values(result, ("revoked",)),
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return to_read(session, result)


@router.post("/{agent_id}/pin", response_model=AgentRead)
def set_pin(
    agent_id: int,
    payload: AgentPin,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Set or clear the certificate fingerprint the agent must see."""
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    before = {"pin_sha256": agent.pin_sha256}
    agent.pin_sha256 = normalize_fingerprint(payload.pin_sha256)
    session.add(agent)
    session.commit()
    session.refresh(agent)
    audit_changes(
        session,
        action="update",
        entity_type="agent",
        entity_id=agent.id,
        entity_name=agent.name,
        before=before,
        after={"pin_sha256": agent.pin_sha256},
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return to_read(session, agent)


@router.post("/runs/{run_id}/control", response_model=AgentRead)
def control_run(
    run_id: int,
    payload: AgentControl,
    agent_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    """Ask an agent to stop or kill one of its runs at the next safe point."""
    agent = session.get(Agent, agent_id)
    if agent is None or agent.revoked:
        raise HTTPException(status_code=404, detail="Agent not found.")
    run = session.get(BackupRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    job = session.get(BackupJob, run.job_id)
    if job is None or job.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="Run not found for this agent.")
    before = run.stop_requested
    run.stop_requested = payload.action
    session.add(run)
    session.commit()
    if before != run.stop_requested:
        record_audit(
            session,
            action="control",
            entity_type="run",
            entity_id=run.id,
            entity_name=f"run:{run.id}",
            field_name="stop_requested",
            old_value=before or None,
            new_value=run.stop_requested,
            actor=actor_from_request(request),
        )
    return to_read(session, agent)
