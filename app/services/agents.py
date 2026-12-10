"""Create agents, pair them once and authenticate their polls."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from sqlmodel import Session, select

from app.core.errors import DbmonError
from app.models import Agent

PAIRING_PREFIX = "dbmon_pair_"
PAIRING_TTL_HOURS = 1


class AgentError(DbmonError):
    code = "agent_error"


class InvalidPairing(AgentError):
    code = "invalid_pairing"


def hash_token(token: str) -> str:
    """Return the stored hash for a pairing or credential token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_agent(session: Session, name: str) -> tuple[Agent, str]:
    """Create one agent and return its one-time pairing token."""
    token = PAIRING_PREFIX + secrets.token_urlsafe(32)
    agent = Agent(
        name=name,
        pairing_hash=hash_token(token),
        pairing_expires_at=datetime.now(UTC) + timedelta(hours=PAIRING_TTL_HOURS),
    )
    session.add(agent)
    session.commit()
    session.refresh(agent)
    return agent, token


def pair_agent(session: Session, token: str, version: str) -> tuple[Agent, str]:
    """Exchange a valid pairing token for one agent credential."""
    digest = hash_token(token.strip())
    agent = session.exec(select(Agent).where(Agent.pairing_hash == digest)).first()
    now = datetime.now(UTC)
    if agent is None or agent.revoked or agent.pairing_used_at is not None:
        raise InvalidPairing("The pairing token is not valid.")
    expires = agent.pairing_expires_at
    if expires is None or expires.replace(tzinfo=expires.tzinfo or UTC) < now:
        raise InvalidPairing("The pairing token has expired.")
    credential = secrets.token_urlsafe(32)
    agent.credential_hash = hash_token(credential)
    agent.pairing_used_at = now
    agent.pairing_hash = ""
    agent.version = version[:50]
    session.add(agent)
    session.commit()
    session.refresh(agent)
    return agent, credential


def authenticate(session: Session, token: str) -> Agent | None:
    """Return the live agent for a bearer token, or None."""
    if not token:
        return None
    digest = hash_token(token)
    agent = session.exec(select(Agent).where(Agent.credential_hash == digest)).first()
    if agent is None or agent.revoked:
        return None
    if not hmac.compare_digest(agent.credential_hash or "", digest):
        return None
    agent.last_seen_at = datetime.now(UTC)
    session.add(agent)
    session.commit()
    return agent


def revoke_agent(session: Session, agent: Agent) -> Agent:
    """Revoke one agent and drop its credential hash."""
    agent.revoked = True
    agent.credential_hash = None
    agent.pairing_hash = ""
    session.add(agent)
    session.commit()
    session.refresh(agent)
    return agent


__all__ = [
    "AgentError",
    "InvalidPairing",
    "authenticate",
    "create_agent",
    "hash_token",
    "pair_agent",
    "revoke_agent",
]
