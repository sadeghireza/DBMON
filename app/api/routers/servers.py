"""Server settings endpoints: list, add, edit and delete.

A password is accepted on write and never returned. Responses say only
whether a password is set.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

from app.adapters.mongo_compat import family_for_version as mongo_family
from app.adapters.mysql_compat import family_for_version as mysql_family
from app.adapters.oracle_compat import family_for_version
from app.adapters.sqlserver_compat import family_for_version as sqlserver_family
from app.api.deps import enforce_route_permission, get_app_settings, get_session
from app.api.validation import field_error
from app.config import Settings
from app.core.domain import DatabaseCredential
from app.core.enums import Engine
from app.core.errors import DbmonError
from app.models import BackupJob, Server
from app.schemas import ServerCreate, ServerRead, ServerUpdate, TestResult
from app.services.audit import actor_from_request, audit_changes, model_values, record_audit
from app.services.records import server_to_domain
from app.services.runtime import build_adapter
from app.services.secrets import (
    SecretCipher,
    SecretKeyError,
    load_credential,
    save_credential,
)

router = APIRouter(
    prefix="/api/servers",
    tags=["servers"],
    dependencies=[Depends(enforce_route_permission)],
)
SERVER_FIELDS = (
    "name", "engine", "version", "host", "port", "database", "username",
    "tool_path", "sslmode", "is_scratch", "enabled",
)


def _compatibility(row: Server) -> dict[str, object]:
    """Return the family row that the panel shows for one server."""
    if row.engine == Engine.ORACLE.value:
        family = family_for_version(row.version)
        return {
            "version_family": family.family,
            "version_label": family.label,
            "write_support": family.write_support,
            "unsupported": list(family.not_supported),
            "min_privileges": list(family.min_privileges),
        }
    if row.engine == Engine.MONGODB.value:
        family = mongo_family(row.version)
        return {
            "version_family": family.family,
            "version_label": family.label,
            "write_support": family.write_support,
            "unsupported": list(family.not_supported),
            "min_privileges": list(family.min_privileges),
        }
    if row.engine in (Engine.MYSQL.value, Engine.MARIADB.value):
        family = mysql_family(row.engine, row.version)
        return {
            "version_family": family.family,
            "version_label": family.label,
            "write_support": family.write_support,
            "unsupported": list(family.not_supported),
            "min_privileges": list(family.min_privileges),
        }
    if row.engine == Engine.SQLSERVER.value:
        family = sqlserver_family(row.version)
        return {
            "version_family": family.family,
            "version_label": family.label,
            "write_support": family.write_support,
            "unsupported": list(family.not_supported),
            "min_privileges": list(family.min_privileges),
        }
    return {
        "version_family": row.version,
        "version_label": f"PostgreSQL {row.version}",
        "write_support": True,
        "unsupported": [],
        "min_privileges": [],
    }


def to_read(row: Server) -> ServerRead:
    """Convert a row without any secret value."""
    return ServerRead(
        **_compatibility(row),
        id=row.id or 0,
        name=row.name,
        engine=row.engine,
        version=row.version,
        detected_version=row.detected_version,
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


@router.post("/{server_id}/test", response_model=TestResult)
def test_server(
    server_id: int,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> TestResult:
    """Connect with the stored credential and show the server banner.

    For Oracle this also stores the version the server reported, so the
    panel can show the detected version beside the configured family.
    """
    row = session.get(Server, server_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Server not found.")
    if row.credential_ref is None:
        return TestResult(ok=False, message="No password is stored for this server.")
    credential = load_credential(session, _cipher(), row.credential_ref)
    adapter = build_adapter(row, settings)
    try:
        banner = adapter.connect_test(server_to_domain(row), credential)
    except (DbmonError, OSError, ValueError) as exc:
        message = str(exc)
        record_audit(
            session,
            action="test",
            entity_type="server",
            entity_id=row.id,
            entity_name=row.name,
            field_name="connection",
            new_value="failed",
            actor=actor_from_request(request),
            timezone=settings.local_timezone,
        )
        return TestResult(ok=False, message=message)
    detected = getattr(adapter, "detected_version", "")
    if (
        row.engine
        in (
            Engine.ORACLE.value,
            Engine.SQLSERVER.value,
            Engine.MYSQL.value,
            Engine.MARIADB.value,
            Engine.MONGODB.value,
        )
        and detected
        and row.detected_version != detected
    ):
        row.detected_version = detected
        session.add(row)
        session.commit()
    record_audit(
        session,
        action="test",
        entity_type="server",
        entity_id=row.id,
        entity_name=row.name,
        field_name="connection",
        new_value="ok",
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return TestResult(ok=True, message=banner)


@router.post("", response_model=ServerRead, status_code=201)
def create_server(
    payload: ServerCreate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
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
    after = model_values(row, SERVER_FIELDS)
    after["password"] = payload.password
    audit_changes(
        session,
        action="create",
        entity_type="server",
        entity_id=row.id,
        entity_name=row.name,
        after=after,
        secret_fields={"password"},
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    record_audit(
        session,
        action="create",
        entity_type="credential",
        entity_id=row.id,
        entity_name=f"server:{row.name}",
        field_name="password",
        new_value="••••",
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return to_read(row)


@router.put("/{server_id}", response_model=ServerRead)
def update_server(
    server_id: int,
    payload: ServerUpdate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Edit a server. An empty password keeps the stored one."""
    row = session.get(Server, server_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Server not found.")
    before = model_values(row, SERVER_FIELDS)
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
    after = model_values(row, SERVER_FIELDS)
    if payload.password:
        after["password"] = payload.password
    audit_changes(
        session,
        action="update",
        entity_type="server",
        entity_id=row.id,
        entity_name=row.name,
        before=before,
        after=after,
        secret_fields={"password"},
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    if payload.password:
        record_audit(
            session,
            action="update",
            entity_type="credential",
            entity_id=row.id,
            entity_name=f"server:{row.name}",
            field_name="password",
            old_value="••••",
            new_value="••••",
            actor=actor_from_request(request),
            timezone=settings.local_timezone,
        )
    return to_read(row)


@router.delete("/{server_id}", status_code=204)
def delete_server(
    server_id: int,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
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
    before = model_values(row, SERVER_FIELDS)
    name = row.name
    session.delete(row)
    session.commit()
    audit_changes(
        session,
        action="delete",
        entity_type="server",
        entity_id=server_id,
        entity_name=name,
        before=before,
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return None
