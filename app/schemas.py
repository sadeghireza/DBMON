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
    version_family: str = ""
    version_label: str = ""
    detected_version: str | None = None
    write_support: bool = True
    unsupported: list[str] = Field(default_factory=list)
    min_privileges: list[str] = Field(default_factory=list)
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
    details: str | None = None
    held: bool = False
    held_by: str = ""
    held_at: datetime | None = None
    agent_cleanup: str = ""


class ServerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    engine: str = Field(pattern="^(postgresql|oracle|sqlserver|mysql|mariadb|mongodb)$")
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
    engine: str = Field(pattern="^(postgresql|oracle|sqlserver|mysql|mariadb|mongodb)$")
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
    min_free_percent: int = 0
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
    min_free_percent: int = Field(default=0, ge=0, le=100)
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
    min_free_percent: int = Field(default=0, ge=0, le=100)
    secret: str | None = Field(default=None, max_length=1000)
    enabled: bool = True


class TestResult(BaseModel):
    ok: bool
    message: str


class LocationCheckRequest(BaseModel):
    server_id: int = Field(ge=1)
    directory: str = Field(default="", max_length=128)
    prefix: str = Field(default="", max_length=64)


class LocationCheckRead(BaseModel):
    ok: bool
    message: str
    path: str = ""
    free_bytes: int | None = None


class JobRead(SQLModel):
    id: int
    name: str
    server_id: int
    server_name: str = ""
    agent_id: int | None = None
    agent_name: str = ""
    server_database: str = ""
    backup_kind: str = "full"
    kind_label: str = ""
    parent_job_id: int | None = None
    parent_name: str = ""
    runnable: bool = True
    chain_reason: str = ""
    schema_only: bool = False
    dump_format: str = "custom"
    parallel_jobs: int = 1
    schedule_cron: str = ""
    timezone: str = "Asia/Tehran"
    storage_target: str = ""
    remote_destination_id: int | None = None
    retention_days: int = 30
    retention_copies: int = 7
    keep_daily: int = 7
    keep_weekly: int = 4
    keep_monthly: int = 12
    keep_yearly: int = 4
    size_cap_gb: float = 0.0
    remote_retention_days: int = 30
    remote_retention_copies: int = 7
    remote_keep_daily: int = 7
    remote_keep_weekly: int = 4
    remote_keep_monthly: int = 12
    remote_keep_yearly: int = 4
    oracle_remap_schema: str | None = None
    oracle_remap_tablespace: str | None = None
    oracle_directory: str | None = None
    oracle_file_prefix: str | None = None
    agent_delivery: str = "local"
    retention_summary: str = ""
    enabled: bool = True
    created_at: datetime | None = None


class JobWrite(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    server_id: int = Field(ge=1)
    agent_id: int | None = None
    backup_kind: str = Field(default="full", max_length=50)
    parent_job_id: int | None = None
    schema_only: bool = False
    dump_format: str = Field(default="custom", pattern="^(custom|directory)$")
    parallel_jobs: int = Field(default=1, ge=1, le=16)
    schedule_cron: str = Field(min_length=1, max_length=100)
    timezone: str = Field(default="Asia/Tehran", max_length=100)
    storage_target: str = Field(min_length=1, max_length=1000)
    remote_destination_id: int | None = None
    retention_days: int = Field(default=30, ge=0, le=3650)
    retention_copies: int = Field(default=7, ge=1, le=1000)
    keep_daily: int = Field(default=7, ge=0, le=1000)
    keep_weekly: int = Field(default=4, ge=0, le=1000)
    keep_monthly: int = Field(default=12, ge=0, le=1000)
    keep_yearly: int = Field(default=4, ge=0, le=1000)
    size_cap_gb: float = Field(default=0, ge=0, le=1_000_000)
    remote_retention_days: int = Field(default=30, ge=0, le=3650)
    remote_retention_copies: int = Field(default=7, ge=1, le=1000)
    remote_keep_daily: int = Field(default=7, ge=0, le=1000)
    remote_keep_weekly: int = Field(default=4, ge=0, le=1000)
    remote_keep_monthly: int = Field(default=12, ge=0, le=1000)
    remote_keep_yearly: int = Field(default=4, ge=0, le=1000)
    oracle_remap_schema: str | None = Field(default=None, max_length=128)
    oracle_remap_tablespace: str | None = Field(default=None, max_length=128)
    oracle_directory: str | None = Field(default=None, max_length=128)
    oracle_file_prefix: str | None = Field(default=None, max_length=64)
    agent_delivery: str = Field(default="local", pattern="^(local|upload)$")
    enabled: bool = True


class JobCreate(JobWrite):
    pass


class JobUpdate(JobWrite):
    pass


class JobRemoteUpdate(BaseModel):
    remote_destination_id: int | None = None


class BackupKindRead(BaseModel):
    key: str
    label: str
    description: str
    requires_full: bool = False
    implemented: bool = True
    refused_reason: str = ""


class ValidationCheck(BaseModel):
    name: str
    ok: bool
    detail: str = ""


class JobValidationRead(BaseModel):
    ok: bool
    errors: dict[str, str] = Field(default_factory=dict)
    checks: list[ValidationCheck] = Field(default_factory=list)


class RetentionPlanRead(BaseModel):
    files_kept: int = 0
    files_to_delete: int = 0
    bytes_kept: int = 0
    bytes_to_delete: int = 0
    chain_rule: str = "A full backup stays while a retained differential or log needs it."


class RetentionFileRead(BaseModel):
    run_id: int
    finished_at: datetime | None = None
    size_bytes: int | None = None
    artifact_path: str = ""
    reason: str = ""


class RetentionPreviewRead(BaseModel):
    dry_run: bool = True
    policy: str = ""
    files: list[RetentionFileRead] = Field(default_factory=list)
    kept: list[RetentionFileRead] = Field(default_factory=list)
    bytes_freed: int = 0
    bytes_kept: int = 0
    agent_pending: list[int] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)


class RetentionCleanupRead(BaseModel):
    id: int
    occurred_at: datetime
    actor: str
    message: str
    policy_before: dict[str, object] = Field(default_factory=dict)
    policy_after: dict[str, object] = Field(default_factory=dict)
    removed_run_ids: list[int] = Field(default_factory=list)
    bytes_freed: int = 0
    skipped: list[str] = Field(default_factory=list)


class RetentionCleanupResult(BaseModel):
    removed_run_ids: list[int] = Field(default_factory=list)
    bytes_freed: int = 0
    agent_pending: list[int] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)


class ArtifactRead(BaseModel):
    run_id: int
    job_id: int
    job_name: str = ""
    chain_job: str = ""
    backup_kind: str = "full"
    created_at: datetime
    size_bytes: int | None = None
    sha256: str | None = None
    state: str = "unverified"
    held: bool = False
    held_by: str = ""
    held_at: datetime | None = None
    artifact_path: str | None = None


class HoldUpdate(BaseModel):
    held: bool = True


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


class AgentRead(BaseModel):
    id: int
    name: str
    revoked: bool
    paired: bool
    last_seen_at: datetime | None = None
    version: str = ""
    host_name: str = ""
    tls_fingerprint: str = ""
    pin_sha256: str = ""
    certificate_ok: bool | None = None
    created_at: datetime
    jobs: list[str] = Field(default_factory=list)


class AgentCreated(AgentRead):
    token: str
    pairing_expires_at: datetime | None = None


class AgentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class AgentPair(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    version: str = Field(default="", max_length=50)
    host_name: str = Field(default="", max_length=200)


class AgentPin(BaseModel):
    pin_sha256: str = Field(default="", pattern="^([0-9a-f]{64})?$")


class AgentPaired(BaseModel):
    agent_id: int
    name: str
    credential: str


class DashboardKpis(BaseModel):
    runs_today: int = 0
    success_rate_7d: float | None = None
    total_size_bytes: int = 0
    archived_size_bytes: int = 0
    held_size_bytes: int = 0
    last_failure_at: datetime | None = None
    last_failure_job: str = ""


class DashboardDayRuns(BaseModel):
    date: str
    succeeded: int = 0
    failed: int = 0


class DashboardDaySize(BaseModel):
    date: str
    size_bytes: int = 0


class DashboardJob(BaseModel):
    id: int
    name: str
    enabled: bool = True
    agent_name: str = ""
    schedule_cron: str = ""
    timezone: str = "UTC"
    last_status: str = ""
    last_run_at: datetime | None = None
    last_size_bytes: int | None = None
    last_duration_seconds: int | None = None
    next_run_at: datetime | None = None


class DashboardServer(BaseModel):
    id: int
    name: str
    engine: str
    version: str
    host: str
    port: int
    database: str
    enabled: bool = True
    jobs: list[DashboardJob] = Field(default_factory=list)


class DashboardRecentRun(BaseModel):
    id: int
    job_name: str = ""
    status: str
    started_at: datetime
    size_bytes: int | None = None
    duration_seconds: int | None = None


class DashboardRead(BaseModel):
    generated_at: datetime
    kpis: DashboardKpis
    runs_series: list[DashboardDayRuns] = Field(default_factory=list)
    size_series: list[DashboardDaySize] = Field(default_factory=list)
    servers: list[DashboardServer] = Field(default_factory=list)
    recent_runs: list[DashboardRecentRun] = Field(default_factory=list)


class AgentJobRead(BaseModel):
    job_id: int
    name: str
    backup_kind: str = "full"
    schema_only: bool = False
    dump_format: str = "custom"
    parallel_jobs: int = 1
    schedule_cron: str
    storage_target: str
    engine: str
    engine_version: str
    host: str
    port: int
    database: str
    username: str
    password: str = Field(repr=False)
    oracle_directory: str = ""
    oracle_file_prefix: str = ""
    agent_delivery: str = "local"


class AgentStart(BaseModel):
    job_id: int = Field(ge=1)


class AgentCleanupItem(BaseModel):
    run_id: int
    artifact_name: str


class AgentStartRead(BaseModel):
    run_id: int
    lease_seconds: int = 0
    cleanup: list[AgentCleanupItem] = Field(default_factory=list)


class AgentProgress(BaseModel):
    run_id: int = Field(ge=1)
    bytes_written: int = Field(ge=0)


class AgentProgressRead(BaseModel):
    run_id: int
    progress_bytes: int = 0
    stop_requested: str = ""


class AgentControl(BaseModel):
    action: str = Field(pattern="^(stop|kill)$")


class AgentUploadCreate(BaseModel):
    run_id: int = Field(ge=1)
    artifact_name: str = Field(min_length=1, max_length=200)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")


class AgentUploadRead(BaseModel):
    upload_id: str
    offset: int = 0
    size_bytes: int = 0


class AgentUploadFinish(BaseModel):
    manifest: dict | None = None


class AgentUploadDone(BaseModel):
    artifact_name: str
    artifact_path: str
    manifest_path: str
    size_bytes: int
    sha256: str


class AgentCleanupAck(BaseModel):
    run_ids: list[int] = Field(default_factory=list)


class AgentReport(BaseModel):
    run_id: int = Field(ge=1)
    status: str = Field(pattern="^(verified|verified_remote|failed|timed_out|stopped)$")
    size_bytes: int | None = Field(default=None, ge=0)
    sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    artifact_path: str | None = Field(default=None, max_length=2000)
    manifest_path: str | None = Field(default=None, max_length=2000)
    log_path: str | None = Field(default=None, max_length=2000)
    error: str | None = Field(default=None, max_length=2000)
    manifest: dict[str, object] | None = None


class AuditRead(BaseModel):
    id: int
    occurred_at: datetime
    local_time: datetime
    timezone: str
    user_id: int | None = None
    username: str = ""
    client_ip: str = ""
    action: str
    entity_type: str
    entity_id: int | None = None
    entity_name: str = ""
    field_name: str = ""
    old_value: str | None = None
    new_value: str | None = None


class AuditPage(BaseModel):
    items: list[AuditRead] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 50


class AuditOptions(BaseModel):
    users: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    entity_types: list[str] = Field(default_factory=list)


class RunHealthRead(BaseModel):
    run_id: int
    local: str
    remote: str
    manifest: str
    detail: str = ""
