"""Server settings endpoints: list, add, edit and delete.

A password is accepted on write and never returned. Responses say only
whether a password is set.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.api.deps import get_session
from app.api.validation import field_error
from app.core.domain import DatabaseCredential
from app.core.errors import DbmonError
from app.models import BackupJob, Server
from app.schemas import ServerCreate, ServerRead, ServerUpdate
from app.services.secrets import (
    SecretCipher,
    SecretKeyError,
    load_credential,
    save_credential,
)

router = APIRouter(prefix="/api/servers", tags=["servers"])


def to_read(row: Server) -> ServerRead:
    """Convert a row without any secret value."""
    return ServerRead(
        id=row.id or 0,
        name=row.name,
        engine=row.engine,
        version=row.version,
        host=row.host,
        port=row.port,
        database=row.database,
        username=row.username,
        tool_path=row.tool_path,
        sslmode=row.sslmode,
        is_scratch=row.is_scratch,
        enabled=row.enabled,
        password_set=row.credential_ref is not None,
        created_at=row.created_at,
    )


def _cipher() -> SecretCipher:
    try:
        return SecretCipher.from_environment()
    except SecretKeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _name_taken(session: Session, name: str, *, exclude_id: int | None = None) -> bool:
    row = session.exec(select(Server).where(Server.name == name)).first()
    return row is not None and row.id != exclude_id


@router.get("", response_model=list[ServerRead])
def list_servers(session: Session = Depends(get_session)) -> list[ServerRead]:
    """List registered servers. Credential values are never returned."""
    rows = session.exec(select(Server).order_by(Server.name)).all()
    return [to_read(row) for row in rows]


@router.post("", response_model=ServerRead, status_code=201)
def create_server(
    payload: ServerCreate,
    session: Session = Depends(get_session),
):
    """Add a server and encrypt its password once."""
    name = payload.name.strip()
    if _name_taken(session, name):
        return field_error(409, "name", "A server with this name already exists.")
    cipher = _cipher()
    try:
        secret = save_credential(
            session,
            cipher,
            f"server:{name}",
            DatabaseCredential(username=payload.username.strip(), password=payload.password),
        )
    except (DbmonError, SecretKeyError) as exc:
        return field_error(400, "password", str(exc))
    row = Server(
        name=name,
        engine=payload.engine,
        version=payload.version.strip(),
        host=payload.host.strip(),
        port=payload.port,
        database=payload.database.strip(),
        username=payload.username.strip(),
        tool_path=(payload.tool_path or "").strip() or None,
        sslmode=(payload.sslmode or "").strip() or None,
        credential_ref=secret.id,
        is_scratch=payload.is_scratch,
        enabled=payload.enabled,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return to_read(row)


@router.put("/{server_id}", response_model=ServerRead)
def update_server(
    server_id: int,
    payload: ServerUpdate,
    session: Session = Depends(get_session),
):
    """Edit a server. An empty password keeps the stored one."""
    row = session.get(Server, server_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Server not found.")
    name = payload.name.strip()
    if _name_taken(session, name, exclude_id=server_id):
        return field_error(409, "name", "A server with this name already exists.")
    row.name = name
    row.engine = payload.engine
    row.version = payload.version.strip()
    row.host = payload.host.strip()
    row.port = payload.port
    row.database = payload.database.strip()
    old_username = row.username
    row.username = payload.username.strip()
    row.tool_path = (payload.tool_path or "").strip() or None
    row.sslmode = (payload.sslmode or "").strip() or None
    row.is_scratch = payload.is_scratch
    row.enabled = payload.enabled
    if payload.password:
        secret = save_credential(
            session,
            _cipher(),
            f"server:{row.name}",
            DatabaseCredential(username=row.username, password=payload.password),
        )
        row.credential_ref = secret.id
    elif row.credential_ref is not None and row.username != old_username:
        current = load_credential(session, _cipher(), row.credential_ref)
        secret = save_credential(
            session,
            _cipher(),
            f"server:{row.name}",
            DatabaseCredential(username=row.username, password=current.password),
        )
        row.credential_ref = secret.id
    session.add(row)
    session.commit()
    session.refresh(row)
    return to_read(row)


@router.delete("/{server_id}", status_code=204)
def delete_server(server_id: int, session: Session = Depends(get_session)):
    """Delete a server unless a backup job still uses it."""
    row = session.get(Server, server_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Server not found.")
    job = session.exec(select(BackupJob).where(BackupJob.server_id == server_id)).first()
    if job is not None:
        return field_error(
            409,
            "server",
            f"Backup job '{job.name}' uses this server. Move or delete the job first.",
        )
    session.delete(row)
    session.commit()
    return None
