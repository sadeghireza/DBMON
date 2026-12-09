"""Restore safety rules and execution.

A restore is allowed only when:
1. the request is approved,
2. the approver is not the requester,
3. the target is a registered server with ``is_scratch`` set.

The adapter enforces the last rule again, because a bug in the service must
not become a production restore.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.base import EngineAdapter, RestoreOutcome
from app.core.domain import (
    DatabaseCredential,
    RestoreRequestSpec,
    RestoreTarget,
)
from app.core.enums import ApprovalState, RestoreStatus
from app.core.errors import RestoreNotAllowed


def approve(
    request: RestoreRequestSpec,
    approver: str,
    now: datetime | None = None,
) -> RestoreRequestSpec:
    """Approve a pending request with a different person as approver."""
    if request.approval is not ApprovalState.PENDING:
        raise RestoreNotAllowed(f"Request is already {request.approval.value}.")
    if not approver or approver == request.requested_by:
        raise RestoreNotAllowed("The requester cannot approve their own restore.")
    return replace(
        request,
        approval=ApprovalState.APPROVED,
        approved_by=approver,
        approved_at=now or datetime.now(UTC),
    )


def reject(request: RestoreRequestSpec, approver: str) -> RestoreRequestSpec:
    """Reject a pending request."""
    if request.approval is not ApprovalState.PENDING:
        raise RestoreNotAllowed(f"Request is already {request.approval.value}.")
    if not approver or approver == request.requested_by:
        raise RestoreNotAllowed("The requester cannot review their own restore.")
    return replace(request, approval=ApprovalState.REJECTED, approved_by=approver)


def ensure_allowed(request: RestoreRequestSpec, target: RestoreTarget) -> None:
    """Raise when the request may not be executed against this target."""
    if request.approval is not ApprovalState.APPROVED:
        raise RestoreNotAllowed("The restore request is not approved.")
    if request.status is not RestoreStatus.PENDING:
        raise RestoreNotAllowed(f"Restore is already {request.status.value}.")
    if request.target_server_id != target.server_id:
        raise RestoreNotAllowed("The target does not match the approved request.")
    if not target.is_scratch:
        raise RestoreNotAllowed("Restores are allowed only onto registered scratch servers.")


def execute(
    request: RestoreRequestSpec,
    target: RestoreTarget,
    artifact: Path,
    adapter: EngineAdapter,
    credential: DatabaseCredential,
    target_server,
) -> tuple[RestoreStatus, RestoreOutcome | None, str | None]:
    """Run an approved restore and return the outcome fields."""
    ensure_allowed(request, target)
    try:
        outcome = adapter.restore(artifact, target_server, credential)
    except (NotImplementedError, OSError) as exc:
        return RestoreStatus.FAILED, None, str(exc)
    return RestoreStatus.SUCCEEDED, outcome, None
