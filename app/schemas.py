"""Response schemas. These never include credential values."""

from __future__ import annotations

from datetime import datetime

from sqlmodel import SQLModel


class ServerRead(SQLModel):
    id: int
    name: str
    engine: str
    version: str
    host: str
    port: int
    database: str
    is_scratch: bool
    enabled: bool
    created_at: datetime


class RunRead(SQLModel):
    id: int
    job_id: int
    status: str
    started_at: datetime
    finished_at: datetime | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    artifact_path: str | None = None
    log_path: str | None = None
    error: str | None = None
