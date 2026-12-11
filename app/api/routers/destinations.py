"""Storage destination settings endpoints.

Secrets are written once and never returned. The test endpoint writes one
small probe file, reads it back, compares the bytes and deletes it.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

from app.api.deps import enforce_route_permission, get_app_settings, get_session
from app.api.validation import field_error, field_errors, required_errors
from app.config import Settings
from app.core.errors import DbmonError
from app.models import BackupJob, Destination
from app.schemas import (
    DestinationCreate,
    DestinationRead,
    DestinationUpdate,
    TestResult,
)
from app.services.audit import actor_from_request, audit_changes, model_values
from app.services.destinations import (
    load_destination_storage,
    probe_destination,
    save_destination_secret,
)

router = APIRouter(
    prefix="/api/destinations",
    tags=["destinations"],
    dependencies=[Depends(enforce_route_permission)],
)
DESTINATION_FIELDS = (
    "name", "kind", "path", "host", "port", "username", "key_file",
    "host_key_fingerprint", "bucket", "endpoint_url", "region",
    "path_style", "min_free_percent", "enabled",
)


def to_read(row: Destination) -> DestinationRead:
    """Convert a row without any secret value."""
    return DestinationRead(
        id=row.id or 0,
        name=row.name,
        kind=row.kind,
        path=row.path,
        host=row.host,
        port=row.port,
        username=row.username,
        key_file=row.key_file,
        host_key_fingerprint=row.host_key_fingerprint,
        bucket=row.bucket,
        endpoint_url=row.endpoint_url,
        region=row.region,
        path_style=row.path_style,
        min_free_percent=row.min_free_percent,
        enabled=row.enabled,
        secret_set=row.credential_ref is not None,
        created_at=row.created_at,
    )


def validate_fields(kind: str, path: str, host: str, bucket: str) -> dict[str, str]:
    """Return field errors for the kind-specific required values."""
    return required_errors(
        {
            "path": None if kind != "local" or path else "A local destination needs a path.",
            "host": None if kind != "sftp" or host else "An SFTP destination needs a host.",
            "bucket": None if kind != "s3" or bucket else "An S3 destination needs a bucket.",
        }
    )


def build_probe_storage(session: Session, row: Destination, settings: Settings):
    """Build the adapter for a connection test. Tests replace this."""
    return load_destination_storage(session, row, settings)


def _name_taken(session: Session, name: str, *, exclude_id: int | None = None) -> bool:
    row = session.exec(select(Destination).where(Destination.name == name)).first()
    return row is not None and row.id != exclude_id


def _apply(row: Destination, payload: DestinationCreate | DestinationUpdate) -> None:
    row.name = payload.name.strip()
    row.kind = payload.kind
    row.path = payload.path.strip()
    row.host = payload.host.strip()
    row.port = payload.port
    row.username = payload.username.strip()
    row.key_file = payload.key_file.strip()
    row.host_key_fingerprint = payload.host_key_fingerprint.strip()
    row.bucket = payload.bucket.strip()
    row.endpoint_url = payload.endpoint_url.strip()
    row.region = payload.region.strip()
    row.path_style = payload.path_style
    row.min_free_percent = payload.min_free_percent
    row.enabled = payload.enabled


def _save_secret(session: Session, row: Destination, secret: str | None):
    if not secret or row.kind == "local":
        return None
    try:
        save_destination_secret(session, row, secret, username=row.username)
    except DbmonError as exc:
        return field_error(400, "secret", str(exc))
    return None


@router.get("", response_model=list[DestinationRead])
def list_destinations(session: Session = Depends(get_session)) -> list[DestinationRead]:
    """List saved destinations. Secrets are never returned."""
    rows = session.exec(select(Destination).order_by(Destination.name)).all()
    return [to_read(row) for row in rows]


@router.post("", response_model=DestinationRead, status_code=201)
def create_destination(
    payload: DestinationCreate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Save a destination. The secret is encrypted once."""
    name = payload.name.strip()
    if _name_taken(session, name):
        return field_error(409, "name", "A destination with this name already exists.")
    problems = validate_fields(
        payload.kind, payload.path.strip(), payload.host.strip(), payload.bucket.strip()
    )
    if problems:
        return field_errors(400, problems)
    row = Destination(name=name, kind=payload.kind)
    _apply(row, payload)
    if row.kind in {"sftp", "s3"} and not payload.secret:
        return field_error(400, "secret", "A password or secret key is required.")
    session.add(row)
    session.commit()
    session.refresh(row)
    failed = _save_secret(session, row, payload.secret)
    if failed is not None:
        session.delete(row)
        session.commit()
        return failed
    after = model_values(row, DESTINATION_FIELDS)
    after["secret"] = payload.secret or ""
    audit_changes(
        session,
        action="create",
        entity_type="storage destination",
        entity_id=row.id,
        entity_name=row.name,
        after=after,
        secret_fields={"secret"},
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return to_read(row)


@router.put("/{destination_id}", response_model=DestinationRead)
def update_destination(
    destination_id: int,
    payload: DestinationUpdate,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Edit a destination. An empty secret keeps the stored one."""
    row = session.get(Destination, destination_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Destination not found.")
    before = model_values(row, DESTINATION_FIELDS)
    name = payload.name.strip()
    if _name_taken(session, name, exclude_id=destination_id):
        return field_error(409, "name", "A destination with this name already exists.")
    problems = validate_fields(
        payload.kind, payload.path.strip(), payload.host.strip(), payload.bucket.strip()
    )
    if problems:
        return field_errors(400, problems)
    _apply(row, payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    if payload.secret:
        failed = _save_secret(session, row, payload.secret)
        if failed is not None:
            return failed
    after = model_values(row, DESTINATION_FIELDS)
    if payload.secret:
        after["secret"] = payload.secret
    audit_changes(
        session,
        action="update",
        entity_type="storage destination",
        entity_id=row.id,
        entity_name=row.name,
        before=before,
        after=after,
        secret_fields={"secret"},
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return to_read(row)


@router.delete("/{destination_id}", status_code=204)
def delete_destination(
    destination_id: int,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Delete a destination unless a backup job still uses it."""
    row = session.get(Destination, destination_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Destination not found.")
    job = session.exec(
        select(BackupJob).where(BackupJob.remote_destination_id == destination_id)
    ).first()
    if job is not None:
        return field_error(
            409,
            "destination",
            f"Backup job '{job.name}' uses this destination. Choose another one first.",
        )
    before = model_values(row, DESTINATION_FIELDS)
    name = row.name
    session.delete(row)
    session.commit()
    audit_changes(
        session,
        action="delete",
        entity_type="storage destination",
        entity_id=destination_id,
        entity_name=name,
        before=before,
        actor=actor_from_request(request),
        timezone=settings.local_timezone,
    )
    return None


@router.post("/{destination_id}/test", response_model=TestResult)
def test_destination(
    destination_id: int,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Write, read, compare and delete one probe file."""
    row = session.get(Destination, destination_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Destination not found.")
    try:
        storage = build_probe_storage(session, row, settings)
        ok, message = probe_destination(storage)
    except (DbmonError, OSError) as exc:
        return TestResult(ok=False, message=f"Connection failed: {type(exc).__name__}.")
    return TestResult(ok=ok, message=message)


__all__ = ["build_probe_storage", "router", "to_read"]
