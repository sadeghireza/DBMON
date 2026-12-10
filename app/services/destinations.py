"""Build storage adapters from saved destination rows.

The panel stores non-secret values in the ``destinations`` table and the
password or secret key in the ``secrets`` table. This module joins them at
run time and never writes a secret to a log or a response.
"""

from __future__ import annotations

import secrets as random_tokens
import tempfile
from pathlib import Path

from sqlmodel import Session

from app.adapters.base import StorageAdapter
from app.adapters.storage.factory import build_storage
from app.adapters.storage.local import LocalStorageAdapter
from app.adapters.storage.s3 import S3StorageAdapter
from app.adapters.storage.sftp import SftpStorageAdapter
from app.config import Settings
from app.core.domain import DatabaseCredential
from app.core.errors import DbmonError, StorageError
from app.models import BackupJob, Destination
from app.services.secrets import SecretCipher, load_credential, save_credential

DEFAULT_SFTP_PORT = 22
PROBE_PREFIX = "dbmon-probe-"


def destination_secret(session: Session, row: Destination) -> str | None:
    """Return the stored secret, or None when the destination has none."""
    if row.credential_ref is None:
        return None
    credential = load_credential(session, SecretCipher.from_environment(), row.credential_ref)
    return credential.password


def save_destination_secret(
    session: Session,
    row: Destination,
    secret: str,
    username: str = "",
) -> None:
    """Encrypt and store a destination secret, then link the row to it."""
    cipher = SecretCipher.from_environment()
    stored = save_credential(
        session,
        cipher,
        f"destination:{row.name}",
        DatabaseCredential(username=username or "dbmon", password=secret),
    )
    row.credential_ref = stored.id
    session.add(row)
    session.commit()
    session.refresh(row)


def destination_target(row: Destination) -> str:
    """Return a display string for a saved destination. No secret is included."""
    if row.kind == "sftp":
        user = f"{row.username}@" if row.username else ""
        return f"sftp://{user}{row.host}:{row.port}{row.path or '.'}"
    if row.kind == "s3":
        prefix = f"/{row.path.strip('/')}" if row.path.strip("/") else ""
        return f"s3://{row.bucket}{prefix}"
    return f"local:{row.path}"


def build_destination_storage(
    row: Destination,
    secret: str | None,
    settings: Settings,
) -> StorageAdapter:
    """Create the adapter for a saved destination."""
    minimum = settings.min_artifact_bytes
    if row.kind == "local":
        return LocalStorageAdapter(Path(row.path), min_size_bytes=minimum)
    if row.kind == "sftp":
        return SftpStorageAdapter(
            host=row.host,
            port=row.port or DEFAULT_SFTP_PORT,
            remote_path=row.path or ".",
            username=row.username or None,
            password=secret or None,
            key_filename=row.key_file or None,
            host_key_fingerprint=row.host_key_fingerprint or None,
            min_size_bytes=minimum,
        )
    if row.kind == "s3":
        return S3StorageAdapter(
            bucket=row.bucket,
            prefix=row.path,
            endpoint_url=row.endpoint_url or None,
            region=row.region or None,
            access_key_id=row.username or None,
            secret_access_key=secret or None,
            path_style=row.path_style,
            min_size_bytes=minimum,
        )
    raise DbmonError(f"Unsupported destination kind: {row.kind}")


def load_destination_storage(
    session: Session,
    row: Destination,
    settings: Settings,
) -> StorageAdapter:
    """Build the adapter and decrypt its secret, if it has one."""
    return build_destination_storage(row, destination_secret(session, row), settings)


def job_remote_storage(
    session: Session,
    job_row: BackupJob,
    settings: Settings,
) -> StorageAdapter | None:
    """Return the remote destination for a job, when one is configured."""
    if job_row.remote_destination_id:
        row = session.get(Destination, job_row.remote_destination_id)
        if row is None:
            raise DbmonError(
                f"Destination {job_row.remote_destination_id} for job "
                f"'{job_row.name}' was not found."
            )
        return load_destination_storage(session, row, settings)
    if job_row.remote_target:
        return build_storage(job_row.remote_target, settings)
    return None


def probe_destination(storage: StorageAdapter) -> tuple[bool, str]:
    """Write one probe file, read it back, compare the bytes and delete it.

    Returns a one-line result. The probe name is random but not a secret.
    """
    name = f"{PROBE_PREFIX}{random_tokens.token_hex(6)}.txt"
    payload = f"dbmon probe {name}\n".encode()
    created = False
    issues: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="dbmon-probe-") as raw:
            folder = Path(raw)
            source = folder / name
            source.write_bytes(payload)
            storage.put(source, name)
            created = True
            back = storage.get(name, folder / "readback")
            if back.read_bytes() != payload:
                issues.append("read back different bytes")
            elif storage.stat(name).size_bytes != len(payload):
                issues.append("size changed")
    except (DbmonError, OSError) as exc:
        issues.append(type(exc).__name__)
    finally:
        if created:
            try:
                storage.delete(name)
            except (DbmonError, OSError) as exc:
                issues.append(f"cleanup {type(exc).__name__}")
    if issues:
        return False, f"Probe failed: {', '.join(issues)}."
    return True, f"Wrote, read and deleted {name} ({len(payload)} bytes)."


def check_destination_target(row: Destination) -> str:
    """Return the storage target used in audit details."""
    try:
        return destination_target(row)
    except (DbmonError, StorageError):  # pragma: no cover - defensive
        return f"destination:{row.id}"


__all__ = [
    "build_destination_storage",
    "check_destination_target",
    "destination_secret",
    "destination_target",
    "job_remote_storage",
    "load_destination_storage",
    "probe_destination",
    "save_destination_secret",
]
