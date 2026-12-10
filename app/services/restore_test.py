"""Restore a run into a temporary database and compare fingerprints.

Safety rules:

- the target is always a new database named ``dbmon_verify_<random>``;
- a database that is not empty is refused;
- only a name starting with the prefix can be dropped;
- the scratch database is dropped in ``finally``, also on failure.
"""

from __future__ import annotations

import secrets as random_tokens
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session

from app.adapters.base import StorageAdapter
from app.core.artifact_manifest import ArtifactManifest
from app.core.domain import DatabaseServer
from app.core.enums import Engine, RunStatus
from app.core.errors import DbmonError
from app.core.fingerprint import compare_fingerprints
from app.models import BackupJob, BackupRun
from app.services.alerts import RESTORE_TEST_FAILED, send_alert
from app.services.audit import record_event
from app.services.manifests import write_manifest
from app.services.runtime import JobExecution
from app.services.telegram import send_message

SCRATCH_PREFIX = "dbmon_verify_"


class _Refused(Exception):
    """Internal marker: the result is already set and cleanup must run."""


SUCCESS_STATUSES = {RunStatus.VERIFIED.value, RunStatus.VERIFIED_REMOTE.value}


@dataclass(frozen=True, slots=True)
class RestoreTestResult:
    """Outcome of one restore test."""

    status: str
    detail: str
    tables_checked: int = 0
    problems: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return self.status == "passed"


def new_scratch_name() -> str:
    """Return a fresh scratch database name."""
    return f"{SCRATCH_PREFIX}{random_tokens.token_hex(4)}"


def is_scratch_name(name: str) -> bool:
    """Only these names may be created or dropped by a restore test."""
    return name.startswith(SCRATCH_PREFIX) and len(name) > len(SCRATCH_PREFIX)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _artifact_name(run: BackupRun) -> str | None:
    if not run.artifact_path:
        return None
    return Path(run.artifact_path).name


def _drop(adapter, server: DatabaseServer, credential, name: str) -> None:
    """Drop a scratch database. Never raises."""
    if not is_scratch_name(name):
        return
    sql = f"DROP DATABASE IF EXISTS {_quote(name)} WITH (FORCE)"
    try:
        adapter.psql_run(server, credential, sql)
    except (DbmonError, OSError):
        try:
            adapter.psql_run(server, credential, f"DROP DATABASE IF EXISTS {_quote(name)}")
        except (DbmonError, OSError):
            return


def _create(adapter, server: DatabaseServer, credential, name: str) -> None:
    if not is_scratch_name(name):
        raise DbmonError("Refusing to create a database without the dbmon_verify_ prefix.")
    adapter.psql_run(server, credential, f"CREATE DATABASE {_quote(name)}")


def _empty_check(adapter, server: DatabaseServer, credential, name: str) -> None:
    existing = adapter.fingerprint(server, credential, database=name)
    if existing.tables:
        raise DbmonError("The target database is not empty. Restore test refused.")


def _record_manifest(
    storage: StorageAdapter,
    manifest: ArtifactManifest,
    result: RestoreTestResult,
    moment: datetime,
) -> None:
    note = {
        "status": result.status,
        "tested_at": moment.isoformat(timespec="seconds"),
        "detail": result.detail,
    }
    try:
        write_manifest(storage, replace(manifest, restore_test=note), overwrite=True)
    except (DbmonError, OSError):
        return


def run_restore_test(
    *,
    session: Session,
    run: BackupRun,
    job: BackupJob,
    execution: JobExecution,
    settings,
    remote: StorageAdapter | None = None,
    now: datetime | None = None,
    sender=send_message,
) -> RestoreTestResult:
    """Restore one run into a scratch database, compare and clean up."""
    moment = now or datetime.now(UTC)
    server = execution.server
    credential = execution.credential
    adapter = execution.adapter
    storage = execution.storage

    name = _artifact_name(run)
    if name is None:
        return _refuse(session, run, job, moment, "the run has no artifact")
    if run.status not in SUCCESS_STATUSES:
        return _refuse(session, run, job, moment, "the run is not a verified backup")
    if not hasattr(adapter, "fingerprint") or not hasattr(adapter, "psql_run"):
        return _refuse(session, run, job, moment, "restore tests need PostgreSQL with psql")
    if server.engine is not Engine.POSTGRESQL:
        return _refuse(session, run, job, moment, "restore tests need PostgreSQL")

    try:
        manifest = storage.read_manifest(name)
    except (DbmonError, OSError) as exc:
        return _refuse(session, run, job, moment, f"manifest is not readable: {exc}")
    source = manifest.fingerprint
    if source is None or not source.tables:
        return _refuse(
            session,
            run,
            job,
            moment,
            "the manifest has no source fingerprint. Set DBMON_PSQL_PATH_<version> "
            "and run a new backup.",
        )

    scratch = new_scratch_name()
    result: RestoreTestResult
    try:
        _create(adapter, server, credential, scratch)
        try:
            _empty_check(adapter, server, credential, scratch)
        except DbmonError as exc:
            result = RestoreTestResult(status="refused", detail=str(exc))
            raise _Refused from exc
        artifact = storage.get(name, Path(settings.workdir) / "restore-test" / name)
        target = replace(server, database=scratch, is_scratch=True)
        adapter.restore(artifact, target, credential)
        restored = adapter.fingerprint(server, credential, database=scratch)
        problems = compare_fingerprints(source, restored)
        if problems:
            result = RestoreTestResult(
                status="failed",
                detail=f"{len(problems)} table difference(s)",
                tables_checked=len(source.tables),
                problems=tuple(problems),
            )
        else:
            result = RestoreTestResult(
                status="passed",
                detail=f"{len(source.tables)} table(s) match",
                tables_checked=len(source.tables),
            )
    except _Refused:
        pass
    except (DbmonError, OSError) as exc:
        result = RestoreTestResult(status="failed", detail=f"{type(exc).__name__}: {exc}")
    finally:
        _drop(adapter, server, credential, scratch)

    _save(session, run, job, manifest, result, moment, storage, remote, sender)
    return result


def _refuse(
    session: Session,
    run: BackupRun,
    job: BackupJob,
    moment: datetime,
    detail: str,
) -> RestoreTestResult:
    result = RestoreTestResult(status="refused", detail=detail)
    _save(session, run, job, None, result, moment, None, None, send_message)
    return result


def _save(
    session: Session,
    run: BackupRun,
    job: BackupJob,
    manifest: ArtifactManifest | None,
    result: RestoreTestResult,
    moment: datetime,
    storage: StorageAdapter | None,
    remote: StorageAdapter | None,
    sender,
) -> None:
    run.restore_test_status = result.status
    run.restore_tested_at = moment
    run.restore_test_error = None if result.passed else result.detail
    session.add(run)
    session.commit()
    if manifest is not None and storage is not None:
        _record_manifest(storage, manifest, result, moment)
        if remote is not None:
            _record_manifest(remote, manifest, result, moment)
    record_event(
        session,
        kind=f"restore_test_{result.status}",
        actor="restore-test",
        message=f"Restore test for run {run.id}: {result.status}",
        job_id=job.id,
        run_id=run.id,
        details={"detail": result.detail, "tables": result.tables_checked},
    )
    if not result.passed:
        send_alert(
            session,
            kind=RESTORE_TEST_FAILED,
            run=run,
            job=job,
            detail=result.detail,
            sender=sender,
        )


__all__ = [
    "SCRATCH_PREFIX",
    "RestoreTestResult",
    "is_scratch_name",
    "new_scratch_name",
    "run_restore_test",
]
