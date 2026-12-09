"""Read-only server endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.api.deps import get_session
from app.models import Server
from app.schemas import ServerRead

router = APIRouter(prefix="/api/servers", tags=["servers"])


@router.get("", response_model=list[ServerRead])
def list_servers(session: Session = Depends(get_session)) -> list[Server]:
    """List registered servers. Credential references are never returned."""
    return list(session.exec(select(Server).order_by(Server.name)).all())
