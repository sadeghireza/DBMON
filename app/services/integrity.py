"""Check every artifact in one destination and report the bad ones.

A missing manifest, an unreadable manifest, a wrong artifact name, a size
mismatch or a hash mismatch all make an artifact unhealthy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.adapters.base import StorageAdapter
from app.core.errors import DbmonError


@dataclass(frozen=True, slots=True)
class IntegrityEntry:
    """One unhealthy artifact."""

    name: str
    size_bytes: int | None
    sha256: str | None
    issues: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    """The result of one integrity sweep over a destination."""

    target: str
    checked: int = 0
    bad: tuple[IntegrityEntry, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return not self.bad


def check_destination(storage: StorageAdapter) -> IntegrityReport:
    """Verify every artifact in a destination and collect the bad ones."""
    bad: list[IntegrityEntry] = []
    names = storage.list()
    for name in names:
        try:
            report = storage.verify(name)
        except (DbmonError, OSError) as exc:
            bad.append(IntegrityEntry(name=name, size_bytes=None, sha256=None, issues=(str(exc),)))
            continue
        if not report.ok:
            bad.append(
                IntegrityEntry(
                    name=name,
                    size_bytes=report.size_bytes,
                    sha256=report.sha256,
                    issues=report.issue_codes(),
                )
            )
    return IntegrityReport(target=storage.target, checked=len(names), bad=tuple(bad))


def entry_from_path(path: Path) -> str:
    """Return a display name for a local artifact path."""
    return path.name


__all__ = ["IntegrityEntry", "IntegrityReport", "check_destination"]
