"""Health of one saved run: local copy, manifest and remote copy."""

from __future__ import annotations

from pathlib import Path

from app.adapters.base import StorageAdapter
from app.core.errors import DbmonError


def artifact_name(run) -> str | None:
    """Return the artifact file name stored on a run."""
    if not run.artifact_path:
        return None
    return Path(run.artifact_path).name


def _state(storage: StorageAdapter, name: str | None) -> tuple[str, tuple[str, ...]]:
    if not name:
        return "no artifact", ()
    try:
        report = storage.verify(name)
    except (DbmonError, OSError) as exc:
        return "bad", (type(exc).__name__,)
    if report.ok:
        return "ok", ()
    return "bad", report.issue_codes()


def manifest_state(issues: tuple[str, ...]) -> str:
    """Map local verification issues to a manifest state."""
    if "manifest_missing" in issues:
        return "missing"
    if "manifest_unreadable" in issues or "manifest_format" in issues:
        return "bad"
    if "artifact_name_mismatch" in issues:
        return "bad"
    if "checksum_mismatch" in issues or "size_mismatch" in issues:
        return "bad"
    return "ok"


def run_health(
    run,
    local: StorageAdapter,
    remote: StorageAdapter | None,
) -> tuple[str, str, str, str]:
    """Return ``(local, remote, manifest, detail)`` for one run."""
    name = artifact_name(run)
    local_state, local_issues = _state(local, name)
    remote_state = "not set" if remote is None else _state(remote, name)[0]
    manifest = "missing" if name is None else manifest_state(local_issues)
    detail = "local: " + ",".join(local_issues) if local_issues else ""
    return local_state, remote_state, manifest, detail


__all__ = ["artifact_name", "manifest_state", "run_health"]
