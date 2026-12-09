"""Convert database rows to pure domain objects."""

from __future__ import annotations

from app.core.domain import BackupJobSpec, DatabaseServer
from app.core.enums import Engine
from app.core.schedule import CronExpression, InvalidCron
from app.models import BackupJob, Server


def server_to_domain(row: Server) -> DatabaseServer:
    return DatabaseServer(
        name=row.name,
        engine=Engine(row.engine),
        version=row.version,
        host=row.host,
        port=row.port,
        database=row.database,
        credential_ref=row.credential_ref,
        is_scratch=row.is_scratch,
        enabled=row.enabled,
    )


def job_to_domain(row: BackupJob) -> BackupJobSpec:
    CronExpression.parse(row.schedule_cron)
    return BackupJobSpec(
        name=row.name,
        server_id=row.server_id or 0,
        schedule_cron=row.schedule_cron,
        storage_target=row.storage_target,
        timezone=row.timezone,
        retention_days=row.retention_days,
        retention_copies=row.retention_copies,
        keep_daily=row.keep_daily,
        keep_weekly=row.keep_weekly,
        keep_monthly=row.keep_monthly,
        tags=tuple(tag.strip() for tag in row.tags.split(",") if tag.strip()),
        enabled=row.enabled,
    )


__all__ = ["InvalidCron", "job_to_domain", "server_to_domain"]
