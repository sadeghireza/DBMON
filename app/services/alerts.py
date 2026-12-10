"""Send one alert per failed event, and never twice for the same run.

Kinds: ``backup_failed``, ``restore_test_failed`` and ``remote_copy_missing``.
A delivery row with the same kind and run id blocks a repeat.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlmodel import Session, select

from app.models import AlertDelivery, BackupJob, BackupRun
from app.services.telegram import load_config, send_message

logger = logging.getLogger("dbmon.alerts")

BACKUP_FAILED = "backup_failed"
RESTORE_TEST_FAILED = "restore_test_failed"
REMOTE_COPY_MISSING = "remote_copy_missing"


def already_sent(session: Session, kind: str, run_id: int) -> bool:
    """Return true when this event already produced a message."""
    row = session.exec(
        select(AlertDelivery).where(
            AlertDelivery.kind == kind,
            AlertDelivery.run_id == run_id,
        )
    ).first()
    return row is not None


def alert_text(kind: str, run: BackupRun, job: BackupJob | None, detail: str) -> str:
    """Build the one message body."""
    job_name = job.name if job is not None else f"job {run.job_id}"
    moment = (run.finished_at or run.started_at or datetime.now(UTC)).astimezone(UTC)
    titles = {
        BACKUP_FAILED: "Backup failed",
        RESTORE_TEST_FAILED: "Restore test failed",
        REMOTE_COPY_MISSING: "Remote copy missing",
    }
    title = titles.get(kind, "DBMON alert")
    return (
        f"DBMON: {title}\n"
        f"Run: {run.id}\n"
        f"Job: {job_name}\n"
        f"Detail: {detail}\n"
        f"Time: {moment.isoformat(timespec='seconds')}"
    )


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
    config = load_config(session)
    if config is None:
        return False
    try:
        sender(config.token, config.chat_id, alert_text(kind, run, job, detail))
    except Exception as exc:  # a failed alert never breaks a backup
        logger.warning("alert failed kind=%s run=%s error=%s", kind, run.id, type(exc).__name__)
        return False
    session.add(AlertDelivery(kind=kind, run_id=run.id, detail=detail[:300]))
    session.commit()
    return True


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
    if run.status in {"failed", "timed_out"}:
        detail = run.error or "the run did not finish"
        if send_alert(
            session, kind=BACKUP_FAILED, run=run, job=job, detail=detail, sender=sender
        ):
            sent += 1
    if remote_failed and send_alert(
        session,
        kind=REMOTE_COPY_MISSING,
        run=run,
        job=job,
        detail="the remote copy was not written or did not verify",
        sender=sender,
    ):
        sent += 1
    return sent


__all__ = [
    "BACKUP_FAILED",
    "REMOTE_COPY_MISSING",
    "RESTORE_TEST_FAILED",
    "alert_text",
    "already_sent",
    "notify_run_failure",
    "send_alert",
]
