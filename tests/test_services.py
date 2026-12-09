"""Backup service, verifier, restorer and notifier tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.adapters.postgres import PostgresAdapter
from app.adapters.storage.local import LocalStorageAdapter
from app.core.domain import (
    BackupJobSpec,
    DatabaseCredential,
    DatabaseServer,
    RestoreRequestSpec,
    RestoreTarget,
)
from app.core.enums import ApprovalState, RestoreStatus, RunStatus
from app.core.errors import RestoreNotAllowed
from app.core.health import HealthIssue, HealthReport
from app.services.backup import run_backup
from app.services.notifier import NotificationEvent, NotifierRegistry
from app.services.restorer import approve, ensure_allowed, execute, reject
from app.services.verifier import status_for

from tests.conftest import FakeCommandRunner


def job() -> BackupJobSpec:
    return BackupJobSpec(
        name="nightly",
        server_id=1,
        schedule_cron="0 2 * * *",
        storage_target="./backups",
    )


def adapter(runner: FakeCommandRunner) -> PostgresAdapter:
    return PostgresAdapter(
        runner,
        dump_path="/opt/pg16/bin/pg_dump",
        restore_path="/opt/pg16/bin/pg_restore",
        version="16",
        min_artifact_bytes=100,
    )


def test_run_backup_stores_and_verifies(
    runner: FakeCommandRunner,
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    storage = LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)
    log_path = tmp_path / "logs" / "run.log"
    outcome = run_backup(
        job(),
        pg_server,
        credential,
        adapter(runner),
        storage,
        tmp_path / "work",
        log_path,
    )
    assert outcome.status is RunStatus.VERIFIED
    assert outcome.artifact_path is not None
    assert Path(outcome.artifact_path).is_file()
    assert outcome.sha256 == runner_progress_sha(outcome)
    assert "verified sha256=" in log_path.read_text()
    assert "not-a-real-password" not in log_path.read_text()


def runner_progress_sha(outcome) -> str:
    from app.adapters.hashing import sha256_file

    return sha256_file(Path(outcome.artifact_path))


def test_run_backup_records_timeout(
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(timeout=True, partial_on_timeout=b"partial")
    outcome = run_backup(
        job(),
        pg_server,
        credential,
        adapter(runner),
        LocalStorageAdapter(tmp_path / "backups", min_size_bytes=10),
        tmp_path / "work",
        tmp_path / "run.log",
    )
    assert outcome.status is RunStatus.TIMED_OUT
    assert outcome.error is not None


def test_run_backup_records_non_zero_exit(
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(exit_code=1, stderr="dump failed")
    outcome = run_backup(
        job(),
        pg_server,
        credential,
        adapter(runner),
        LocalStorageAdapter(tmp_path / "backups", min_size_bytes=10),
        tmp_path / "work",
        tmp_path / "run.log",
    )
    assert outcome.status is RunStatus.FAILED
    assert outcome.error is not None and "exit code 1" in outcome.error


def test_verifier_maps_health_to_status() -> None:
    healthy = HealthReport(size_bytes=2048, sha256="a" * 64)
    broken = HealthReport(
        size_bytes=10,
        sha256=None,
        issues=(HealthIssue(code="artifact_too_small", message="small"),),
    )
    assert status_for(healthy) is RunStatus.VERIFIED
    assert status_for(broken) is RunStatus.FAILED


def request() -> RestoreRequestSpec:
    return RestoreRequestSpec(
        run_id=1,
        requested_by="alice",
        target_server_id=2,
        reason="monthly restore test",
    )


def test_requester_cannot_approve_own_restore() -> None:
    with pytest.raises(RestoreNotAllowed):
        approve(request(), "alice")


def test_approval_records_the_approver() -> None:
    approved = approve(request(), "bob", datetime(2026, 1, 1, tzinfo=UTC))
    assert approved.approval is ApprovalState.APPROVED
    assert approved.approved_by == "bob"


def test_rejected_request_cannot_run() -> None:
    rejected = reject(request(), "bob")
    with pytest.raises(RestoreNotAllowed):
        ensure_allowed(rejected, RestoreTarget(2, "scratch", True))


def test_restore_requires_a_scratch_target() -> None:
    approved = approve(request(), "bob")
    with pytest.raises(RestoreNotAllowed):
        ensure_allowed(approved, RestoreTarget(2, "prod", False))


def test_restore_requires_approved_state() -> None:
    with pytest.raises(RestoreNotAllowed):
        ensure_allowed(request(), RestoreTarget(2, "scratch", True))


def test_execute_returns_failed_for_stub_adapter() -> None:
    approved = approve(request(), "bob")

    class StubAdapter:
        def restore(self, *args, **kwargs):
            raise NotImplementedError("restore later")

    status, outcome, error = execute(
        approved,
        RestoreTarget(2, "scratch", True),
        Path("/tmp/dump"),
        StubAdapter(),  # type: ignore[arg-type]
        DatabaseCredential("u", "p"),
        None,  # type: ignore[arg-type]
    )
    assert status is RestoreStatus.FAILED
    assert outcome is None
    assert error == "restore later"


def test_notifier_fans_out_and_reports_failures() -> None:
    sent: list[NotificationEvent] = []

    class Good:
        name = "good"

        def send(self, event: NotificationEvent) -> None:
            sent.append(event)

    class Bad:
        name = "bad"

        def send(self, event: NotificationEvent) -> None:
            raise RuntimeError("boom")

    registry = NotifierRegistry([Good(), Bad()])
    failed = registry.notify(NotificationEvent(kind="run", subject="done", body="ok"))
    assert failed == ["bad"]
    assert len(sent) == 1


def test_approval_cannot_be_repeated() -> None:
    approved = approve(request(), "bob")
    with pytest.raises(RestoreNotAllowed):
        approve(approved, "carol")


def test_ensure_allowed_accepts_matching_scratch_target() -> None:
    approved = approve(replace(request()), "bob")
    ensure_allowed(approved, RestoreTarget(2, "scratch", True))
