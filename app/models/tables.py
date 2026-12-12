"""SQLModel tables.

The domain objects in ``app.core`` stay independent of SQL. These tables are
the persistence shape and are converted at the service boundary.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class Secret(SQLModel, table=True):
    """An encrypted credential blob. Never stores clear-text values."""

    __tablename__ = "secrets"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    ciphertext: str
    key_id: str = Field(default="legacy", index=True)
    created_at: datetime = Field(default_factory=utcnow)


class Server(SQLModel, table=True):
    """A registered PostgreSQL or Oracle server."""

    __tablename__ = "servers"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    engine: str
    version: str
    host: str
    port: int
    database: str
    username: str = Field(default="")
    tool_path: str | None = Field(default=None)
    sslmode: str | None = Field(default=None)
    credential_ref: int | None = Field(default=None, foreign_key="secrets.id")
    detected_version: str | None = Field(default=None)
    is_scratch: bool = Field(default=False)
    enabled: bool = Field(default=True)
    created_at: datetime = Field(default_factory=utcnow)


class Agent(SQLModel, table=True):
    """A remote backup agent. Only token hashes are stored."""

    __tablename__ = "agents"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    pairing_hash: str = Field(default="", index=True)
    pairing_expires_at: datetime | None = None
    pairing_used_at: datetime | None = None
    credential_hash: str | None = Field(default=None, index=True, unique=True)
    revoked: bool = Field(default=False)
    last_seen_at: datetime | None = None
    version: str = Field(default="")
    host_name: str = Field(default="")
    tls_fingerprint: str = Field(default="")
    pin_sha256: str = Field(default="")
    created_at: datetime = Field(default_factory=utcnow)


class BackupJob(SQLModel, table=True):
    """A scheduled backup with its retention rule and storage target."""

    __tablename__ = "backup_jobs"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    server_id: int = Field(foreign_key="servers.id", index=True)
    agent_id: int | None = Field(default=None, foreign_key="agents.id", index=True)
    backup_kind: str = Field(default="full")
    parent_job_id: int | None = Field(
        default=None, foreign_key="backup_jobs.id", index=True
    )
    schema_only: bool = Field(default=False)
    dump_format: str = Field(default="custom")
    parallel_jobs: int = Field(default=1, ge=1, le=16)
    schedule_cron: str
    storage_target: str
    remote_target: str | None = Field(default=None)
    remote_destination_id: int | None = Field(
        default=None, foreign_key="destinations.id", index=True
    )
    timezone: str = Field(default="Asia/Tehran")
    retention_days: int = Field(default=0, ge=0)
    retention_copies: int = Field(default=1, ge=1)
    keep_daily: int = Field(default=7, ge=0)
    keep_weekly: int = Field(default=4, ge=0)
    keep_monthly: int = Field(default=12, ge=0)
    keep_yearly: int = Field(default=4, ge=0)
    size_cap_gb: float = Field(default=0.0, ge=0)
    remote_retention_days: int = Field(default=30, ge=0)
    remote_retention_copies: int = Field(default=7, ge=1)
    remote_keep_daily: int = Field(default=7, ge=0)
    remote_keep_weekly: int = Field(default=4, ge=0)
    remote_keep_monthly: int = Field(default=12, ge=0)
    remote_keep_yearly: int = Field(default=4, ge=0)
    tags: str = Field(default="")
    oracle_remap_schema: str | None = Field(default=None)
    oracle_remap_tablespace: str | None = Field(default=None)
    oracle_directory: str | None = Field(default=None)
    oracle_file_prefix: str | None = Field(default=None)
    agent_delivery: str = Field(default="local")
    enabled: bool = Field(default=True)
    created_at: datetime = Field(default_factory=utcnow)


class BackupRun(SQLModel, table=True):
    """One execution of a backup job."""

    __tablename__ = "backup_runs"

    id: int | None = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="backup_jobs.id", index=True)
    status: str = Field(default="pending", index=True)
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    artifact_path: str | None = None
    manifest_path: str | None = None
    remote_target: str | None = None
    remote_artifact_path: str | None = None
    remote_manifest_path: str | None = None
    remote_status: str = Field(default="not_set")
    restore_test_status: str | None = None
    restore_tested_at: datetime | None = None
    restore_test_error: str | None = None
    log_path: str | None = None
    error: str | None = None
    details: str | None = Field(default=None)
    progress_bytes: int | None = Field(default=None)
    stop_requested: str = Field(default="")
    held: bool = Field(default=False)
    held_by: str = Field(default="")
    held_at: datetime | None = Field(default=None)
    agent_cleanup: str = Field(default="")


class RestoreRequest(SQLModel, table=True):
    """A restore request with its approval trail."""

    __tablename__ = "restore_requests"

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="backup_runs.id", index=True)
    requested_by: str
    target_server_id: int = Field(foreign_key="servers.id", index=True)
    reason: str = ""
    approval_state: str = Field(default="pending", index=True)
    status: str = Field(default="pending", index=True)
    approved_by: str | None = None
    approved_at: datetime | None = None
    result: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Destination(SQLModel, table=True):
    """A saved storage destination. Secrets live in the secrets table."""

    __tablename__ = "destinations"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    kind: str
    path: str = Field(default="")
    host: str = Field(default="")
    port: int = Field(default=22)
    username: str = Field(default="")
    key_file: str = Field(default="")
    host_key_fingerprint: str = Field(default="")
    bucket: str = Field(default="")
    endpoint_url: str = Field(default="")
    region: str = Field(default="")
    path_style: bool = Field(default=False)
    min_free_percent: int = Field(default=0, ge=0, le=100)
    credential_ref: int | None = Field(default=None, foreign_key="secrets.id")
    enabled: bool = Field(default=True)
    created_at: datetime = Field(default_factory=utcnow)


class User(SQLModel, table=True):
    """One operator account with a role and an Argon2id password hash."""

    __tablename__ = "users"

    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True)
    password_hash: str
    role: str = Field(default="viewer", index=True)
    active: bool = Field(default=True, index=True)
    totp_secret: str | None = Field(default=None)
    totp_key_id: str | None = Field(default=None)
    totp_enabled: bool = Field(default=False)
    totp_last_step: int = Field(default=0)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime | None = Field(default=None)


# The old name still imports. It is the same class and the same ``users`` row.
AdminUser = User


class AuthSession(SQLModel, table=True):
    """One login session. The raw token is never stored."""

    __tablename__ = "auth_sessions"

    id: int | None = Field(default=None, primary_key=True)
    token_hash: str = Field(index=True, unique=True)
    csrf_token: str
    admin_id: int = Field(foreign_key="users.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)
    last_seen_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
    idle_expires_at: datetime
    revoked_at: datetime | None = Field(default=None)
    ip: str = Field(default="")
    user_agent: str = Field(default="")
    mobile: bool = Field(default=False)


class TelegramSetting(SQLModel, table=True):
    """Telegram alert settings. The token and chat id live in secrets."""

    __tablename__ = "telegram_settings"

    id: int = Field(default=1, primary_key=True)
    credential_ref: int | None = Field(default=None, foreign_key="secrets.id")
    enabled: bool = Field(default=True)
    updated_at: datetime = Field(default_factory=utcnow)


class AlertDelivery(SQLModel, table=True):
    """One attempt to send an event to one channel."""

    __tablename__ = "alert_deliveries"

    id: int | None = Field(default=None, primary_key=True)
    channel: str = Field(default="telegram", index=True)
    kind: str = Field(index=True)
    run_id: int = Field(foreign_key="backup_runs.id", index=True)
    detail: str = Field(default="")
    status: str = Field(default="sent", index=True)
    error: str = Field(default="")
    sent_at: datetime = Field(default_factory=utcnow)


class EmailSetting(SQLModel, table=True):
    """SMTP alert settings. The password lives in secrets."""

    __tablename__ = "email_settings"

    id: int = Field(default=1, primary_key=True)
    host: str = Field(default="")
    port: int = Field(default=587)
    username: str = Field(default="")
    from_address: str = Field(default="")
    to_address: str = Field(default="")
    use_tls: bool = Field(default=True)
    enabled: bool = Field(default=True)
    credential_ref: int | None = Field(default=None, foreign_key="secrets.id")
    updated_at: datetime = Field(default_factory=utcnow)


class WebhookSetting(SQLModel, table=True):
    """Webhook alert settings. The shared secret lives in secrets."""

    __tablename__ = "webhook_settings"

    id: int = Field(default=1, primary_key=True)
    url: str = Field(default="")
    enabled: bool = Field(default=True)
    credential_ref: int | None = Field(default=None, foreign_key="secrets.id")
    updated_at: datetime = Field(default_factory=utcnow)


class SmsSetting(SQLModel, table=True):
    """SMS alert settings. No provider account is configured by default."""

    __tablename__ = "sms_settings"

    id: int = Field(default=1, primary_key=True)
    provider: str = Field(default="")
    account_id: str = Field(default="")
    from_number: str = Field(default="")
    enabled: bool = Field(default=False)
    credential_ref: int | None = Field(default=None, foreign_key="secrets.id")
    updated_at: datetime = Field(default_factory=utcnow)


class LoginAttempt(SQLModel, table=True):
    """One login try, for the failure rate limit."""

    __tablename__ = "login_attempts"

    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(index=True)
    ip: str = Field(default="", index=True)
    success: bool = Field(default=False)
    attempted_at: datetime = Field(default_factory=utcnow, index=True)


class JobLock(SQLModel, table=True):
    """One row per running job. The primary key prevents a second run."""

    __tablename__ = "job_locks"

    job_id: int = Field(foreign_key="backup_jobs.id", primary_key=True)
    owner: str
    acquired_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime


class JobSchedule(SQLModel, table=True):
    """The last scheduled occurrence that the scheduler handled."""

    __tablename__ = "job_schedules"

    job_id: int = Field(foreign_key="backup_jobs.id", primary_key=True)
    last_due_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class AuditLog(SQLModel, table=True):
    """Append-only field-level audit records for every admin write."""

    __tablename__ = "audit_log"

    id: int | None = Field(default=None, primary_key=True)
    occurred_at: datetime = Field(default_factory=utcnow, index=True)
    local_time: datetime = Field(default_factory=utcnow)
    timezone: str = Field(default="UTC")
    user_id: int | None = Field(default=None, index=True)
    username: str = Field(default="", index=True)
    client_ip: str = Field(default="")
    action: str = Field(default="", index=True)
    entity_type: str = Field(default="", index=True)
    entity_id: int | None = Field(default=None, index=True)
    entity_name: str = Field(default="", index=True)
    field_name: str = Field(default="")
    old_value: str | None = None
    new_value: str | None = None


class PushSubscription(SQLModel, table=True):
    """One phone that asked for Web Push alerts."""

    __tablename__ = "push_subscriptions"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    device: str = Field(default="")
    endpoint: str = Field(index=True, unique=True)
    p256dh: str
    auth: str
    kinds: str = Field(default="")
    failures: int = Field(default=0)
    disabled: bool = Field(default=False, index=True)
    last_success_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class AuditEvent(SQLModel, table=True):
    """An append-only record of a scheduler, backup or retention action."""

    __tablename__ = "audit_events"

    id: int | None = Field(default=None, primary_key=True)
    kind: str = Field(index=True)
    job_id: int | None = Field(default=None, foreign_key="backup_jobs.id", index=True)
    run_id: int | None = Field(default=None, foreign_key="backup_runs.id", index=True)
    actor: str
    message: str
    details: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
