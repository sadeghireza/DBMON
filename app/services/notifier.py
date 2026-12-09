"""Notification plugins.

Every channel implements the same interface. Piece 1 ships a log channel;
SMTP, webhook, SMS and Telegram arrive with the notification piece.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass

logger = logging.getLogger("dbmon.notifier")


@dataclass(frozen=True, slots=True)
class NotificationEvent:
    kind: str
    subject: str
    body: str
    severity: str = "info"


class NotificationChannel(ABC):
    name: str

    @abstractmethod
    def send(self, event: NotificationEvent) -> None:
        """Send one event. Raise on a delivery error."""


class LogNotifier(NotificationChannel):
    """Default channel: write the event to the application log."""

    name = "log"

    def send(self, event: NotificationEvent) -> None:
        logger.log(
            logging.ERROR if event.severity == "error" else logging.INFO,
            "%s | %s | %s",
            event.kind,
            event.subject,
            event.body,
        )


class NotifierRegistry:
    """Fan out one event to every enabled channel."""

    def __init__(self, channels: Iterable[NotificationChannel] | None = None) -> None:
        self._channels = list(channels) if channels is not None else [LogNotifier()]

    @property
    def channel_names(self) -> list[str]:
        return [channel.name for channel in self._channels]

    def notify(self, event: NotificationEvent) -> list[str]:
        """Send to all channels and return the names that failed."""
        failed: list[str] = []
        for channel in self._channels:
            try:
                channel.send(event)
            except Exception:
                logger.exception("Notification channel %s failed", channel.name)
                failed.append(channel.name)
        return failed


def outcome_event(
    job_name: str,
    status: str,
    *,
    error: str | None = None,
    size_bytes: int | None = None,
) -> NotificationEvent:
    """Build the event for one finished backup run."""
    failed = status in {"failed", "timed_out"}
    return NotificationEvent(
        kind=f"backup_{status}",
        subject=f"Backup {job_name}: {status}",
        body=error or f"Artifact size {size_bytes} bytes.",
        severity="error" if failed else "info",
    )


__all__ = [
    "LogNotifier",
    "NotificationChannel",
    "NotificationEvent",
    "NotifierRegistry",
    "outcome_event",
]
