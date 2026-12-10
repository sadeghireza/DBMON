"""Request and response schemas for the settings API.

A secret is accepted in a request but never returned. Responses carry a
boolean ``password_set`` or ``secret_set`` instead.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field
from sqlmodel import SQLModel


class ServerRead(SQLModel):
    id: int
    name: str
    engine: str
    version: str
    host: str
    port: int
    database: str
    username: str = ""
    tool_path: str | None = None
    sslmode: str | None = None
    is_scratch: bool
    enabled: bool
    password_set: bool = False
    created_at: datetime


class RunRead(SQLModel):
    id: int
    job_id: int
    job_name: str = ""
    status: str
    started_at: datetime
    finished_at: datetime | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    artifact_path: str | None = None
    remote_status: str = "not_set"
    restore_test_status: str | None = None
    restore_tested_at: datetime | None = None
    log_path: str | None = None
    error: str | None = None


class ServerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    engine: str = Field(pattern="^(postgresql|oracle)$")
    version: str = Field(min_length=1, max_length=20)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    database: str = Field(min_length=1, max_length=200)
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=500)
    tool_path: str | None = Field(default=None, max_length=500)
    sslmode: str | None = Field(default=None, max_length=50)
    is_scratch: bool = False
    enabled: bool = True


class ServerUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    engine: str = Field(pattern="^(postgresql|oracle)$")
    version: str = Field(min_length=1, max_length=20)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    database: str = Field(min_length=1, max_length=200)
    username: str = Field(min_length=1, max_length=100)
    password: str | None = Field(default=None, max_length=500)
    tool_path: str | None = Field(default=None, max_length=500)
    sslmode: str | None = Field(default=None, max_length=50)
    is_scratch: bool = False
    enabled: bool = True


class DestinationRead(SQLModel):
    id: int
    name: str
    kind: str
    path: str
    host: str
    port: int
    username: str
    key_file: str
    host_key_fingerprint: str
    bucket: str
    endpoint_url: str
    region: str
    path_style: bool
    enabled: bool
    secret_set: bool = False
    created_at: datetime


class DestinationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: str = Field(pattern="^(local|sftp|s3)$")
    path: str = Field(default="", max_length=1000)
    host: str = Field(default="", max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="", max_length=100)
    key_file: str = Field(default="", max_length=500)
    host_key_fingerprint: str = Field(default="", max_length=200)
    bucket: str = Field(default="", max_length=255)
    endpoint_url: str = Field(default="", max_length=500)
    region: str = Field(default="", max_length=100)
    path_style: bool = False
    secret: str | None = Field(default=None, max_length=1000)
    enabled: bool = True


class DestinationUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: str = Field(pattern="^(local|sftp|s3)$")
    path: str = Field(default="", max_length=1000)
    host: str = Field(default="", max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="", max_length=100)
    key_file: str = Field(default="", max_length=500)
    host_key_fingerprint: str = Field(default="", max_length=200)
    bucket: str = Field(default="", max_length=255)
    endpoint_url: str = Field(default="", max_length=500)
    region: str = Field(default="", max_length=100)
    path_style: bool = False
    secret: str | None = Field(default=None, max_length=1000)
    enabled: bool = True


class TestResult(BaseModel):
    ok: bool
    message: str


class JobRead(SQLModel):
    id: int
    name: str
    server_id: int
    server_name: str = ""
    server_database: str = ""
    schedule_cron: str = ""
    timezone: str = "Asia/Tehran"
    storage_target: str = ""
    remote_destination_id: int | None = None
    retention_days: int = 30
    retention_copies: int = 7
    keep_daily: int = 7
    keep_weekly: int = 4
    keep_monthly: int = 12
    enabled: bool = True
    created_at: datetime | None = None


class JobWrite(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    server_id: int = Field(ge=1)
    schedule_cron: str = Field(min_length=1, max_length=100)
    timezone: str = Field(default="Asia/Tehran", max_length=100)
    storage_target: str = Field(min_length=1, max_length=1000)
    remote_destination_id: int | None = None
    retention_days: int = Field(default=30, ge=0, le=3650)
    retention_copies: int = Field(default=7, ge=1, le=1000)
    keep_daily: int = Field(default=7, ge=0, le=1000)
    keep_weekly: int = Field(default=4, ge=0, le=1000)
    keep_monthly: int = Field(default=12, ge=0, le=1000)
    enabled: bool = True


class JobCreate(JobWrite):
    pass


class JobUpdate(JobWrite):
    pass


class JobRemoteUpdate(BaseModel):
    remote_destination_id: int | None = None


class SchedulePreview(BaseModel):
    next_runs: list[datetime] = Field(default_factory=list)
    timezone: str = "UTC"


class ManifestSummary(BaseModel):
    artifact_name: str
    engine: str
    engine_version: str
    tool_version: str
    size_bytes: int
    sha256: str
    destination: str
    started_at: datetime
    finished_at: datetime
    fingerprint_tables: int | None = None
    restore_test_status: str | None = None


class RunDetailRead(RunRead):
    manifest: ManifestSummary | None = None
    manifest_error: str | None = None


class RestoreTestRead(BaseModel):
    status: str
    detail: str
    tables_checked: int = 0
    problems: list[str] = Field(default_factory=list)


class EmailRead(BaseModel):
    configured: bool
    enabled: bool = True
    host: str = ""
    port: int = 587
    username: str = ""
    from_address: str = ""
    to_address: str = ""
    use_tls: bool = True
    password_set: bool = False


class EmailUpdate(BaseModel):
    host: str = Field(default="", max_length=255)
    port: int = Field(default=587, ge=1, le=65535)
    username: str = Field(default="", max_length=200)
    password: str | None = Field(default=None, max_length=500)
    from_address: str = Field(default="", max_length=255)
    to_address: str = Field(default="", max_length=255)
    use_tls: bool = True
    enabled: bool = True


class WebhookRead(BaseModel):
    configured: bool
    enabled: bool = True
    url: str = ""
    secret_set: bool = False


class WebhookUpdate(BaseModel):
    url: str = Field(default="", max_length=1000)
    secret: str | None = Field(default=None, max_length=500)
    enabled: bool = True


class SmsRead(BaseModel):
    configured: bool = False
    enabled: bool = True
    provider: str = ""
    account_id: str = ""
    from_number: str = ""
    secret_set: bool = False


class SmsUpdate(BaseModel):
    provider: str = Field(default="", max_length=100)
    account_id: str = Field(default="", max_length=200)
    from_number: str = Field(default="", max_length=50)
    password: str | None = Field(default=None, max_length=500)
    enabled: bool = True


class TelegramRead(BaseModel):
    configured: bool
    enabled: bool


class TelegramUpdate(BaseModel):
    bot_token: str | None = Field(default=None, max_length=200)
    chat_id: str | None = Field(default=None, max_length=100)
    enabled: bool = True


class RunHealthRead(BaseModel):
    run_id: int
    local: str
    remote: str
    manifest: str
    detail: str = ""
