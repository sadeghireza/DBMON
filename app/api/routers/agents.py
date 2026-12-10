"""Admin agent endpoints: list, create and revoke."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

from app.api.deps import get_app_settings, get_session
from app.api.validation import field_error
from app.config import Settings
from app.models import Agent, BackupJob
from app.schemas import AgentCreate, AgentCreated, AgentRead
from app.services.agents import create_agent, revoke_agent
from app.services.audit import actor_from_request, audit_changes, model_values

router = APIRouter(prefix="/api/agents", tags=["agents"])


def to_read(session: Session, agent: Agent) -> AgentRead:
    jobs = session.exec(select(BackupJob).where(BackupJob.agent_id == agent.id)).all()
    return AgentRead(
        id=agent.id or 0,
        name=agent.name,
        revoked=agent.revoked,
        paired=agent.credential_hash is not None,
        last_seen_at=agent.last_seen_at,
        version=agent.version,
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
