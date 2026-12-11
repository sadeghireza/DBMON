"""Pure domain objects.

This module has no web, database or filesystem dependencies. Values are
immutable so that services can pass them around without hidden mutation.
Timestamps are timezone-aware UTC datetimes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app.core.enums import ApprovalState, Engine, RestoreStatus, RunStatus


@dataclass(frozen=True, slots=True)
class DatabaseCredential:
    """A username and password for one database login.

    The password is excluded from ``repr`` and is never written to a log.
    """

    username: str
    password: str = field(repr=False)

    def __repr__(self) -> str:  # pragma: no cover - defensive, tested via CLI
        return f"DatabaseCredential(username={self.username!r}, password=<redacted>)"


@dataclass(frozen=True, slots=True)
class DatabaseServer:
    """A registered database server."""

    name: str
    engine: Engine
    version: str
    host: str
    port: int
    database: str
    credential_ref: int | None = None
    is_scratch: bool = False
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class BackupJobSpec:
    """A schedule plus a retention rule for one server."""

    name: str
    server_id: int
    schedule_cron: str
    storage_target: str
    remote_target: str | None = None
    timezone: str = "Asia/Tehran"
    retention_days: int = 30
    retention_copies: int = 7
    keep_daily: int = 7
    keep_weekly: int = 4
    keep_monthly: int = 12
    keep_yearly: int = 4
    size_cap_gb: float = 0.0
    backup_kind: str = "full"
    parent_job_id: int | None = None
    schema_only: bool = False
    dump_format: str = "custom"
    parallel_jobs: int = 1
    tags: tuple[str, ...] = ()
    enabled: bool = True
    oracle_remap_schema: str | None = None
    oracle_remap_tablespace: str | None = None
    oracle_directory: str | None = None
    oracle_file_prefix: str | None = None


@dataclass(frozen=True, slots=True)
class BackupOptions:
    """Per-run choices for engines that support more than one dump shape."""

    backup_kind: str = "full"
    schema_only: bool = False
    dump_format: str = "custom"
    parallel_jobs: int = 1
    target_directory: str = ""
    target_prefix: str = ""


@dataclass(frozen=True, slots=True)
class BackupArtifact:
    """One finished dump file on local disk, before the storage copy.

    ``details`` carries engine facts for the run record, for example the
    Data Pump exit status and the master table name. It never holds a secret.
    """

    path: Path
    size_bytes: int
    sha256: str
    engine: Engine
    database: str
    created_at: datetime
    duration_seconds: float = 0.0
    details: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class StorageStat:
    """Size and modified time of one stored object."""

    size_bytes: int
    modified_at: datetime


@dataclass(frozen=True, slots=True)
class StoredArtifact:
    """Where a storage adapter put one artifact and its manifest."""

    target: str
    artifact_path: str
    manifest_path: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    """The fields of a saved backup run that retention needs."""

    run_id: int
    job_id: int
    status: RunStatus
    finished_at: datetime | None
    size_bytes: int | None = None
    held: bool = False


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """Keep a backup if it is young enough or one of the newest copies.

    This is the piece 1 policy. Piece 2 jobs use
    :class:`BucketRetentionPolicy` for daily, weekly and monthly buckets.
    """

    keep_days: int = 30
    keep_copies: int = 7

    def __post_init__(self) -> None:
        if self.keep_days < 0:
            raise ValueError("keep_days must be zero or greater")
        if self.keep_copies < 1:
            raise ValueError("keep_copies must be at least one")


@dataclass(frozen=True, slots=True)
class BucketRetentionPolicy:
    """Keep the newest run in each of the newest daily, weekly and monthly buckets.

    A value of zero disables that bucket. At least one bucket must be enabled.
    Bucket boundaries use the job timezone.
    """

    keep_daily: int = 7
    keep_weekly: int = 4
    keep_monthly: int = 12
    keep_yearly: int = 0
    keep_days: int = 0
    keep_copies: int = 0
    timezone: str = "UTC"

    def __post_init__(self) -> None:
        for name in ("keep_daily", "keep_weekly", "keep_monthly"):
            value = getattr(self, name)
            if value < 0:
                raise ValueError(f"{name} must be zero or greater")
        if self.keep_daily == 0 and self.keep_weekly == 0 and self.keep_monthly == 0:
            raise ValueError("At least one retention bucket must be enabled")


@dataclass(frozen=True, slots=True)
class BackupRunRecord:
    """A backup run as stored and reported."""

    job_id: int
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    artifact_path: str | None = None
    log_path: str | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class RestoreTarget:
    """A scratch server that may receive a restore."""

    server_id: int
    name: str
    is_scratch: bool


@dataclass(frozen=True, slots=True)
class RestoreRequestSpec:
    """One restore request and its approval trail."""

    run_id: int
    requested_by: str
    target_server_id: int
    reason: str
    approval: ApprovalState = ApprovalState.PENDING
    status: RestoreStatus = RestoreStatus.PENDING
    approved_by: str | None = None
    approved_at: datetime | None = None
    result: str | None = None


@dataclass(frozen=True, slots=True)
class HealthRules:
    """Limits used when DBMON checks an artifact."""

    minimum_size_bytes: int = 1024
    require_checksum: bool = True


@dataclass(frozen=True, slots=True)
class Toolchain:
    """Resolved command-line tools for one engine version.

    Each entry maps a logical tool name (``pg_dump``, ``expdp``, ``rman``) to
    an absolute path. Version-specific paths keep several client versions
    installed side by side.
    """

    engine: Engine
    version: str
    tools: Mapping[str, str]
