"""Admin agent endpoints: list, create and revoke."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.api.deps import get_session
from app.api.validation import field_error
from app.models import Agent, BackupJob
from app.schemas import AgentCreate, AgentCreated, AgentRead
from app.services.agents import create_agent, revoke_agent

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
    session: Session = Depends(get_session),
):
    """Create an agent and show its pairing token once."""
    name = payload.name.strip()
    existing = session.exec(select(Agent).where(Agent.name == name)).first()
    if existing is not None:
        return field_error(409, "name", "An agent with this name already exists.")
    agent, token = create_agent(session, name)
    return AgentCreated(
        **to_read(session, agent).model_dump(),
        token=token,
        pairing_expires_at=agent.pairing_expires_at,
    )


@router.post("/{agent_id}/revoke", response_model=AgentRead)
def revoke(agent_id: int, session: Session = Depends(get_session)):
    """Revoke an agent. Its next poll is refused."""
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    return to_read(session, revoke_agent(session, agent))
