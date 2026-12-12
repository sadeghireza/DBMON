"""Send one alert per event through every configured channel.

Channels: Telegram, email, webhook and SMS. Each channel records its own
delivery row, so one failure never blocks the others and the same event is
not sent twice to the same channel. A missed schedule uses the same channels
without a backup run row; the scheduler advances its state once per occurrence.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.models import (
    AlertDelivery,
    BackupJob,
    BackupRun,
    EmailSetting,
    Server,
    SmsSetting,
    TelegramSetting,
    WebhookSetting,
)
from app.services.email_alert import load_config as load_email_config
from app.services.email_alert import send_email
from app.services.push import deliver_push
from app.services.sms_alert import SmsDriver, provider_for
from app.services.sms_alert import load_config as load_sms_config
from app.services.telegram import load_config as load_telegram_config
from app.services.telegram import send_message
from app.services.webhook_alert import load_config as load_webhook_config
from app.services.webhook_alert import post_webhook

logger = logging.getLogger("dbmon.alerts")

BACKUP_FAILED = "backup_failed"
RESTORE_TEST_FAILED = "restore_test_failed"
REMOTE_COPY_MISSING = "remote_copy_missing"
MISSED_SCHEDULE = "backup_missed"

TITLES = {
    BACKUP_FAILED: "Backup failed",
    RESTORE_TEST_FAILED: "Restore test failed",
    REMOTE_COPY_MISSING: "Remote copy missing",
    MISSED_SCHEDULE: "Backup missed",
}
DEFAULT_PANEL_URL = "http://127.0.0.1:5453"


@dataclass(frozen=True, slots=True)
class AlertEvent:
    """One event that every channel receives."""

    kind: str
    run_id: int
    job_name: str
    status: str
    detail: str
    occurred_at: datetime
    database: str = ""
    local_time: str = ""
    link: str = ""

    @property
    def title(self) -> str:
        return TITLES.get(self.kind, "DBMON alert")


def panel_url() -> str:
    """Return the public panel base URL used in alert links."""
    try:
        from app.config import get_settings

        configured = get_settings().panel_url.strip()
    except Exception:  # noqa: BLE001 - a missing .env must not block an alert
        configured = os.environ.get("DBMON_PANEL_URL", "").strip()
    return (configured or DEFAULT_PANEL_URL).rstrip("/")


def _local_time(moment: datetime, timezone: str) -> str:
    try:
        zone = ZoneInfo(timezone or "UTC")
    except Exception:  # noqa: BLE001 - keep the alert on a bad saved timezone
        zone = UTC
    utc_moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    return utc_moment.astimezone(zone).strftime("%Y-%m-%d %H:%M %Z")


def _database_for_job(session: Session, job: BackupJob | None) -> str:
    if job is None or job.server_id is None:
        return ""
    server = session.get(Server, job.server_id)
    return server.database if server is not None else ""


def event_from_run(
    kind: str,
    run: BackupRun,
    job: BackupJob | None,
    detail: str,
    *,
    database: str = "",
) -> AlertEvent:
    """Build one event from a run row."""
    moment = (run.finished_at or run.started_at or datetime.now(UTC)).astimezone(UTC)
    timezone = job.timezone if job is not None else "UTC"
    return AlertEvent(
        kind=kind,
        run_id=run.id or 0,
        job_name=job.name if job is not None else f"job {run.job_id}",
        status=run.status,
        detail=detail,
        occurred_at=moment,
        database=database,
        local_time=_local_time(moment, timezone),
        link=f"{panel_url()}/app/",
    )


def format_event_text(event: AlertEvent) -> str:
    """Return the plain message body used by Telegram, email and SMS."""
    lines = [
        f"DBMON: {event.title}",
        f"Run: {event.run_id}",
        f"Job: {event.job_name}",
        f"Database: {event.database or 'unknown'}",
        f"Status: {event.status}",
        f"Detail: {event.detail}",
        f"Time: {event.local_time or event.occurred_at.isoformat(timespec='seconds')}",
    ]
    if event.link:
        lines.append(f"Link: {event.link}")
    return "\n".join(lines)


def alert_text(kind: str, run: BackupRun, job: BackupJob | None, detail: str) -> str:
    """Build the one plain message body."""
    return format_event_text(event_from_run(kind, run, job, detail))


def webhook_payload(event: AlertEvent) -> bytes:
    """Return the compact JSON body for one webhook event."""
    body = {
        "event": event.kind,
        "run_id": event.run_id,
        "job_name": event.job_name,
        "database": event.database,
        "status": event.status,
        "detail": event.detail,
        "time": event.local_time or event.occurred_at.isoformat(timespec="seconds"),
        "link": event.link,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


class AlertChannel(Protocol):
    name: str

    def available(self, session: Session) -> bool: ...

    def send(self, session: Session, event: AlertEvent) -> None: ...


class TelegramChannel:
    name = "telegram"

    def __init__(self, sender=send_message) -> None:
        self._sender = sender

    def available(self, session: Session) -> bool:
        row = session.get(TelegramSetting, 1)
        return bool(row and row.enabled) and load_telegram_config(session) is not None

    def send(self, session: Session, event: AlertEvent) -> None:
        config = load_telegram_config(session)
        if config is None:
            raise RuntimeError("Telegram is not configured.")
        self._sender(config.token, config.chat_id, format_event_text(event))


class EmailChannel:
    name = "email"

    def __init__(self, sender=send_email) -> None:
        self._sender = sender

    def available(self, session: Session) -> bool:
        row = session.get(EmailSetting, 1)
        return bool(row and row.enabled) and load_email_config(session) is not None

    def send(self, session: Session, event: AlertEvent) -> None:
        config = load_email_config(session)
        if config is None:
            raise RuntimeError("Email is not configured.")
        self._sender(config, f"DBMON: {event.title}", format_event_text(event))


class WebhookChannel:
    name = "webhook"

    def __init__(self, sender=post_webhook) -> None:
        self._sender = sender

    def available(self, session: Session) -> bool:
        row = session.get(WebhookSetting, 1)
        return bool(row and row.enabled) and load_webhook_config(session) is not None

    def send(self, session: Session, event: AlertEvent) -> None:
        config = load_webhook_config(session)
        if config is None:
            raise RuntimeError("Webhook is not configured.")
        self._sender(config.url, webhook_payload(event), config.secret)


class SmsChannel:
    name = "sms"

    def __init__(self, driver: SmsDriver | None = None) -> None:
        self._driver = driver

    def available(self, session: Session) -> bool:
        row = session.get(SmsSetting, 1)
        config = load_sms_config(session)
        return (
            bool(row and row.enabled)
            and config is not None
            and provider_for(config.driver) is not None
        )

    def send(self, session: Session, event: AlertEvent) -> None:
        config = load_sms_config(session)
        driver = self._driver or (provider_for(config.driver) if config is not None else None)
        if config is None or driver is None:
            raise RuntimeError("SMS is not configured or disabled.")
        driver.send(config, format_event_text(event))


def default_channels(
    *,
    telegram_sender=send_message,
    sms_driver: SmsDriver | None = None,
) -> list[AlertChannel]:
    """Return every channel in one fixed order."""
    return [
        TelegramChannel(telegram_sender),
        EmailChannel(),
        WebhookChannel(),
        SmsChannel(sms_driver),
    ]


def already_sent(
    session: Session,
    kind: str,
    run_id: int,
    channel: str | None = None,
) -> bool:
    """Return true when this event already reached one or all channels."""
    statement = select(AlertDelivery).where(
        AlertDelivery.kind == kind,
        AlertDelivery.run_id == run_id,
        AlertDelivery.status == "sent",
    )
    if channel is not None:
        statement = statement.where(AlertDelivery.channel == channel)
    return session.exec(statement).first() is not None


def deliver(
    session: Session,
    event: AlertEvent,
    channels: list[AlertChannel] | None = None,
    *,
    record: bool = True,
) -> list[str]:
    """Send one event to every available channel. Return the names sent."""
    sent: list[str] = []
    for channel in channels if channels is not None else default_channels():
        try:
            available = channel.available(session)
        except Exception as exc:  # noqa: BLE001 - one bad setting must not block a job
            logger.warning(
                "alert channel unavailable channel=%s error=%s",
                channel.name,
                type(exc).__name__,
            )
            available = False
        if not available:
            continue
        if record and already_sent(session, event.kind, event.run_id, channel.name):
            continue
        try:
            channel.send(session, event)
        except Exception as exc:
            logger.warning(
                "alert failed channel=%s kind=%s run=%s error=%s",
                channel.name,
                event.kind,
                event.run_id,
                type(exc).__name__,
            )
            if record:
                session.add(
                    AlertDelivery(
                        channel=channel.name,
                        kind=event.kind,
                        run_id=event.run_id,
                        detail=event.detail[:300],
                        status="failed",
                        error=f"{type(exc).__name__}: {exc}"[:300],
                    )
                )
                session.commit()
            continue
        if record:
            session.add(
                AlertDelivery(
                    channel=channel.name,
                    kind=event.kind,
                    run_id=event.run_id,
                    detail=event.detail[:300],
                    status="sent",
                )
            )
            session.commit()
        sent.append(channel.name)
    try:
        if deliver_push(session, event):
            sent.append("push")
    except Exception as exc:  # noqa: BLE001 - push must not block the other channels
        logger.warning(
            "push delivery failed kind=%s run=%s error=%s",
            event.kind,
            event.run_id,
            type(exc).__name__,
        )
    return sent


def send_alert(
    session: Session,
    *,
    kind: str,
    run: BackupRun,
    job: BackupJob | None,
    detail: str,
    sender=send_message,
) -> bool:
    """Send one alert if it is configured and not already sent."""
    if run.id is None:
        return False
    if already_sent(session, kind, run.id):
        return False
    event = event_from_run(kind, run, job, detail, database=_database_for_job(session, job))
    return bool(deliver(session, event, default_channels(telegram_sender=sender)))


def notify_schedule_missed(
    session: Session,
    *,
    job: BackupJob,
    occurred_at: datetime,
    sender=send_message,
) -> bool:
    """Send the missed-schedule alert to every configured channel."""
    timezone = job.timezone or "UTC"
    event = AlertEvent(
        kind=MISSED_SCHEDULE,
        run_id=0,
        job_name=job.name,
        status="missed",
        detail=f"The scheduled time was {occurred_at.isoformat(timespec='seconds')}.",
        occurred_at=occurred_at,
        database=_database_for_job(session, job),
        local_time=_local_time(occurred_at, timezone),
        link=f"{panel_url()}/app/",
    )
    try:
        return bool(
            deliver(
                session,
                event,
                default_channels(telegram_sender=sender),
                record=False,
            )
        )
    except Exception as exc:  # noqa: BLE001 - a missed alert must not stop the scheduler
        logger.warning("missed schedule alert failed job=%s error=%s", job.name, type(exc).__name__)
        return False


def notify_run_failure(
    session: Session,
    *,
    run: BackupRun,
    job: BackupJob | None,
    remote_failed: bool = False,
    sender=send_message,
) -> int:
    """Send the backup alert and, when needed, the remote copy alert."""
    sent = 0
    channels = default_channels(telegram_sender=sender)
    database = _database_for_job(session, job)
    if run.status in {"failed", "timed_out"}:
        detail = run.error or "the run did not finish"
        sent += len(
            deliver(
                session,
                event_from_run(BACKUP_FAILED, run, job, detail, database=database),
                channels,
            )
        )
    if remote_failed:
        sent += len(
            deliver(
                session,
                event_from_run(
                    REMOTE_COPY_MISSING,
                    run,
                    job,
                    "the remote copy was not written or did not verify",
                    database=database,
                ),
                channels,
            )
        )
    return sent


__all__ = [
    "BACKUP_FAILED",
    "MISSED_SCHEDULE",
    "REMOTE_COPY_MISSING",
    "RESTORE_TEST_FAILED",
    "AlertChannel",
    "AlertEvent",
    "EmailChannel",
    "SmsChannel",
    "TelegramChannel",
    "WebhookChannel",
    "alert_text",
    "already_sent",
    "default_channels",
    "deliver",
    "event_from_run",
    "format_event_text",
    "notify_run_failure",
    "notify_schedule_missed",
    "panel_url",
    "send_alert",
    "webhook_payload",
]
