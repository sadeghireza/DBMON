"""Chunked, resumable artifact uploads from an agent.

A chunk is appended to ``<workdir>/uploads/<upload_id>.part``. The offset is
the file size, so a dropped connection resumes where it stopped. The complete
call checks the size and the SHA-256 before the bytes enter the storage
target. A partial file never reaches the artifact store.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from app.adapters.base import StorageAdapter
from app.core.domain import StoredArtifact
from app.core.errors import DbmonError

SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")
MAX_CHUNK_BYTES = 16 * 1024 * 1024


class AgentUploadError(DbmonError):
    code = "agent_upload_error"


class UploadNotFound(AgentUploadError):
    code = "agent_upload_not_found"


class UploadOffset(AgentUploadError):
    code = "agent_upload_offset"

    def __init__(self, expected: int) -> None:
        self.expected = expected
        super().__init__(f"The upload expects offset {expected}, so resume there.")


@dataclass(frozen=True, slots=True)
class UploadState:
    upload_id: str
    run_id: int
    artifact_name: str
    size_bytes: int
    sha256: str
    offset: int


def upload_root(workdir: str) -> Path:
    return Path(workdir) / "uploads"


def safe_name(value: str) -> str:
    """Return a plain file name with no directory part."""
    name = Path(value.strip()).name
    cleaned = SAFE_NAME.sub("_", name).strip("._")
    if not cleaned:
        raise AgentUploadError("The artifact name has no usable characters.")
    return cleaned[:180]


def _meta_path(workdir: str, upload_id: str) -> Path:
    return upload_root(workdir) / f"{upload_id}.json"


def _part_path(workdir: str, upload_id: str) -> Path:
    return upload_root(workdir) / f"{upload_id}.part"


def _read_meta(workdir: str, upload_id: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{16}", upload_id):
        raise UploadNotFound("The upload id is not valid.")
    path = _meta_path(workdir, upload_id)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UploadNotFound("The upload is not known, so create it again.") from exc


def state(workdir: str, upload_id: str) -> UploadState:
    meta = _read_meta(workdir, upload_id)
    part = _part_path(workdir, upload_id)
    offset = part.stat().st_size if part.is_file() else 0
    return UploadState(
        upload_id=upload_id,
        run_id=int(meta.get("run_id", 0)),
        artifact_name=str(meta.get("artifact_name", "")),
        size_bytes=int(meta.get("size_bytes", 0)),
        sha256=str(meta.get("sha256", "")),
        offset=offset,
    )


def create(
    workdir: str,
    *,
    run_id: int,
    artifact_name: str,
    size_bytes: int,
    sha256: str,
) -> UploadState:
    name = safe_name(artifact_name)
    if size_bytes < 0:
        raise AgentUploadError("The upload size cannot be negative.")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise AgentUploadError("The upload checksum must be 64 lowercase hex digits.")
    upload_id = secrets.token_hex(8)
    root = upload_root(workdir)
    root.mkdir(parents=True, exist_ok=True)
    meta = {
        "run_id": run_id,
        "artifact_name": name,
        "size_bytes": size_bytes,
        "sha256": sha256,
    }
    _meta_path(workdir, upload_id).write_text(json.dumps(meta), encoding="utf-8")
    _part_path(workdir, upload_id).write_bytes(b"")
    return UploadState(upload_id, run_id, name, size_bytes, sha256, 0)


def append(workdir: str, upload_id: str, offset: int, payload: bytes) -> UploadState:
    current = state(workdir, upload_id)
    if offset != current.offset:
        raise UploadOffset(current.offset)
    if not payload:
        return current
    if len(payload) > MAX_CHUNK_BYTES:
        raise AgentUploadError("The chunk is larger than 16 MiB, so send a smaller one.")
    if current.offset + len(payload) > current.size_bytes:
        raise AgentUploadError("The chunk goes past the declared size, so create a new upload.")
    part = _part_path(workdir, upload_id)
    with part.open("ab") as handle:
        handle.write(payload)
        handle.flush()
        os_fsync(handle)
    return state(workdir, upload_id)


def os_fsync(handle) -> None:
    """Force the chunk to disk so a resume sees it."""
    try:
        import os

        os.fsync(handle.fileno())
    except OSError:
        return


def complete(
    workdir: str,
    upload_id: str,
    storage: StorageAdapter,
) -> StoredArtifact:
    """Check the whole file and store it. Return where it went."""
    current = state(workdir, upload_id)
    part = _part_path(workdir, upload_id)
    if current.offset != current.size_bytes:
        raise AgentUploadError(
            f"The upload holds {current.offset} of {current.size_bytes} bytes, so send "
            "the rest before the complete call."
        )
    digest = hashlib.sha256()
    with part.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    actual = digest.hexdigest()
    if actual != current.sha256:
        raise AgentUploadError(
            "The uploaded bytes do not match the checksum, so send the file again."
        )
    stored = storage.put(part, current.artifact_name)
    if stored.sha256 != current.sha256:
        raise AgentUploadError("The stored copy does not match the checksum.")
    part.unlink(missing_ok=True)
    _meta_path(workdir, upload_id).unlink(missing_ok=True)
    return stored


__all__ = [
    "AgentUploadError",
    "MAX_CHUNK_BYTES",
    "UploadOffset",
    "UploadNotFound",
    "UploadState",
    "append",
    "complete",
    "create",
    "safe_name",
    "state",
    "upload_root",
]
