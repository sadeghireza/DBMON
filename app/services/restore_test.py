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
from app.core.fingerprint import SourceFingerprint, compare_fingerprints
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
            "the manifest has no source fingerprint. Run a new backup so the "
            "fingerprint queries can fill it.",
        )
    if server.engine is Engine.ORACLE:
        return _oracle_test(
            session=session,
            run=run,
            job=job,
            execution=execution,
            manifest=manifest,
            source=source,
            settings=settings,
            storage=storage,
            remote=remote,
            moment=moment,
            sender=sender,
        )
    if server.engine is Engine.MONGODB:
        return _mongodb_test(
            session=session,
            run=run,
            job=job,
            execution=execution,
            manifest=manifest,
            source=source,
            settings=settings,
            storage=storage,
            remote=remote,
            moment=moment,
            sender=sender,
        )
    if server.engine in (Engine.MYSQL, Engine.MARIADB):
        return _mysql_test(
            session=session,
            run=run,
            job=job,
            execution=execution,
            manifest=manifest,
            source=source,
            settings=settings,
            storage=storage,
            remote=remote,
            moment=moment,
            sender=sender,
        )
    if server.engine is Engine.SQLSERVER:
        return _sqlserver_test(
            session=session,
            run=run,
            job=job,
            execution=execution,
            manifest=manifest,
            source=source,
            settings=settings,
            storage=storage,
            remote=remote,
            moment=moment,
            sender=sender,
        )
    if not hasattr(adapter, "fingerprint") or not hasattr(adapter, "psql_run"):
        return _refuse(session, run, job, moment, "restore tests need PostgreSQL with psql")
    if server.engine is not Engine.POSTGRESQL:
        return _refuse(session, run, job, moment, "restore tests need PostgreSQL")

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


ORACLE_SCHEMA_PREFIX = "DBMON_V_"


def new_oracle_schema() -> str:
    """Return a short throwaway schema name that also fits Oracle 11g."""
    return f"{ORACLE_SCHEMA_PREFIX}{random_tokens.token_hex(4).upper()}"


def _scratch_credential(session: Session, row) -> object | None:
    if row.credential_ref is None:
        return None
    from app.services.secrets import SecretCipher, load_credential

    return load_credential(session, SecretCipher.from_environment(), row.credential_ref)


def _rename_owner(source: SourceFingerprint, old: str, new: str) -> SourceFingerprint:
    """Move the restored tables back under the source owner names."""
    if old == new:
        return source
    prefix = old.upper() + "."
    tables = tuple(
        replace(table, table=new.upper() + "." + table.table[len(prefix) :])
        if table.table.upper().startswith(prefix)
        else table
        for table in source.tables
    )
    objects = tuple(
        replace(item, owner=new.upper()) if item.owner.upper() == old.upper() else item
        for item in source.objects
    )
    return SourceFingerprint(tables=tables, objects=objects)


def _oracle_test(
    *,
    session: Session,
    run: BackupRun,
    job: BackupJob,
    execution: JobExecution,
    manifest: ArtifactManifest,
    source: SourceFingerprint,
    settings,
    storage: StorageAdapter,
    remote: StorageAdapter | None,
    moment: datetime,
    sender,
) -> RestoreTestResult:
    """Restore an Oracle dump into a throwaway schema on the test server only."""
    from sqlmodel import select

    from app.core.enums import Engine as Engines
    from app.models import Server
    from app.services.records import server_to_domain
    from app.services.runtime import build_adapter

    if execution.server.engine is not Engines.ORACLE:
        return _refuse(session, run, job, moment, "restore tests need Oracle or PostgreSQL")
    target_row = session.exec(
        select(Server).where(
            Server.engine == Engines.ORACLE.value,
            Server.is_scratch == True,  # noqa: E712
            Server.enabled == True,  # noqa: E712
            Server.id != job.server_id,
        )
    ).first()
    if target_row is None:
        return _refuse(
            session,
            run,
            job,
            moment,
            "no Oracle test server is registered. Add an Oracle server with the "
            "restore test target box ticked. DBMON never restores into the source.",
        )
    credential = _scratch_credential(session, target_row)
    if credential is None:
        return _refuse(session, run, job, moment, "the Oracle test server has no password")
    target_server = server_to_domain(target_row)
    adapter = build_adapter(target_row, settings)
    tablespace, source_owner = _remap_choices(job, source)
    schema = new_oracle_schema()
    schema_password = random_tokens.token_urlsafe(18)
    result: RestoreTestResult
    created = False
    try:
        adapter.create_scratch_schema(target_server, credential, schema, schema_password)
        created = True
        artifact = storage.get(
            Path(run.artifact_path).name,
            Path(settings.workdir) / "restore-test" / Path(run.artifact_path).name,
        )
        adapter.import_into_schema(
            artifact,
            target_server,
            credential,
            source_owner=source_owner,
            schema=schema,
            remap_tablespace=tablespace,
        )
        restored = adapter.fingerprint(target_server, credential, owners=(schema,))
        renamed = _rename_owner(restored, schema, source_owner)
        problems = compare_fingerprints(source, renamed)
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
                detail=f"{len(source.tables)} table(s) match in schema {schema}",
                tables_checked=len(source.tables),
            )
    except (DbmonError, OSError) as exc:
        result = RestoreTestResult(status="failed", detail=f"{type(exc).__name__}: {exc}")
    finally:
        if created:
            ok, note = adapter.drop_scratch_schema(target_server, credential, schema)
            if not ok:
                result = RestoreTestResult(
                    status="failed",
                    detail=(
                        f"CLEANUP FAILED: the scratch schema {schema} on "
                        f"{target_server.name} may still exist. {note}. "
                        f"Drop it by hand before the next run test."
                    ),
                    tables_checked=result.tables_checked,
                    problems=result.problems,
                )
    _save(session, run, job, manifest, result, moment, storage, remote, sender)
    return result


def _sqlserver_test(
    *,
    session: Session,
    run: BackupRun,
    job: BackupJob,
    execution: JobExecution,
    manifest: ArtifactManifest,
    source: SourceFingerprint,
    settings,
    storage: StorageAdapter,
    remote: StorageAdapter | None,
    moment: datetime,
    sender,
) -> RestoreTestResult:
    """Restore the newest backup to a scratch database on the same server."""
    from dataclasses import replace as replace_dataclass

    adapter = execution.adapter
    server = execution.server
    credential = execution.credential
    if not hasattr(adapter, "restore") or not hasattr(adapter, "drop_scratch_database"):
        return _refuse(session, run, job, moment, "restore tests need the SQL Server adapter")
    folder = (job.oracle_directory or "").strip()
    if not folder:
        return _refuse(
            session,
            run,
            job,
            moment,
            "the job has no backup folder on the SQL Server, so set it first",
        )
    adapter.restore_folder = folder
    if run.artifact_path is None:
        return _refuse(session, run, job, moment, "the run has no artifact")
    name = Path(run.artifact_path).name
    scratch = new_scratch_name()
    result: RestoreTestResult
    try:
        artifact = storage.get(name, Path(settings.workdir) / "restore-test" / name)
        target = replace_dataclass(server, database=scratch, is_scratch=True)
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
                detail=f"{len(source.tables)} table(s) match in database {scratch}",
                tables_checked=len(source.tables),
            )
    except (DbmonError, OSError) as exc:
        result = RestoreTestResult(status="failed", detail=f"{type(exc).__name__}: {exc}")
    finally:
        ok, note = adapter.drop_scratch_database(server, credential, scratch)
        if not ok:
            result = RestoreTestResult(
                status="failed",
                detail=(
                    f"CLEANUP FAILED: the scratch database {scratch} on "
                    f"{server.name} may still exist. {note}. Drop it by hand before "
                    "the next run test."
                ),
                tables_checked=result.tables_checked,
                problems=result.problems,
            )
    _save(session, run, job, manifest, result, moment, storage, remote, sender)
    return result


def _mongodb_test(
    *,
    session: Session,
    run: BackupRun,
    job: BackupJob,
    execution: JobExecution,
    manifest: ArtifactManifest,
    source: SourceFingerprint,
    settings,
    storage: StorageAdapter,
    remote: StorageAdapter | None,
    moment: datetime,
    sender,
) -> RestoreTestResult:
    """Restore the newest archive to a scratch database on the same server."""
    from dataclasses import replace as replace_dataclass

    adapter = execution.adapter
    server = execution.server
    credential = execution.credential
    if not hasattr(adapter, "restore") or not hasattr(adapter, "drop_scratch_database"):
        return _refuse(session, run, job, moment, "restore tests need the MongoDB adapter")
    if job.backup_kind == "transaction_log":
        return _refuse(
            session,
            run,
            job,
            moment,
            "an oplog run has no dump to restore, so test the parent full dump instead",
        )
    scratch = new_scratch_name()
    result: RestoreTestResult
    try:
        name = Path(run.artifact_path).name if run.artifact_path else "missing"
        artifact = storage.get(name, Path(settings.workdir) / "restore-test" / name)
        target = replace_dataclass(server, database=scratch, is_scratch=True)
        adapter.restore_source = server.database
        adapter.restore(artifact, target, credential)
        restored = adapter.fingerprint(server, credential, database=scratch)
        problems = compare_fingerprints(source, restored)
        if problems:
            result = RestoreTestResult(
                status="failed",
                detail=f"{len(problems)} collection difference(s)",
                tables_checked=len(source.tables),
                problems=tuple(problems),
            )
        else:
            result = RestoreTestResult(
                status="passed",
                detail=f"{len(source.tables)} collection(s) match in database {scratch}",
                tables_checked=len(source.tables),
            )
    except (DbmonError, OSError) as exc:
        result = RestoreTestResult(status="failed", detail=f"{type(exc).__name__}: {exc}")
    finally:
        ok, note = adapter.drop_scratch_database(server, credential, scratch)
        if not ok:
            result = RestoreTestResult(
                status="failed",
                detail=(
                    f"CLEANUP FAILED: the scratch database {scratch} on "
                    f"{server.name} may still exist. {note}. Drop it by hand before "
                    "the next run test."
                ),
                tables_checked=result.tables_checked,
                problems=result.problems,
            )
    _save(session, run, job, manifest, result, moment, storage, remote, sender)
    return result


def _mysql_test(
    *,
    session: Session,
    run: BackupRun,
    job: BackupJob,
    execution: JobExecution,
    manifest: ArtifactManifest,
    source: SourceFingerprint,
    settings,
    storage: StorageAdapter,
    remote: StorageAdapter | None,
    moment: datetime,
    sender,
) -> RestoreTestResult:
    """Restore the newest dump to a scratch database on the same MySQL server."""
    from dataclasses import replace as replace_dataclass

    adapter = execution.adapter
    server = execution.server
    credential = execution.credential
    if not hasattr(adapter, "restore") or not hasattr(adapter, "drop_scratch_database"):
        return _refuse(session, run, job, moment, "restore tests need the MySQL adapter")
    if job.backup_kind == "transaction_log":
        return _refuse(
            session,
            run,
            job,
            moment,
            "a binary log run has no dump to restore, so test the parent full dump "
            "instead",
        )
    scratch = new_scratch_name()
    result: RestoreTestResult
    try:
        artifact = storage.get(
            Path(run.artifact_path).name if run.artifact_path else "",
            Path(settings.workdir) / "restore-test"
            / (Path(run.artifact_path).name if run.artifact_path else "missing"),
        )
        target = replace_dataclass(server, database=scratch, is_scratch=True)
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
                detail=f"{len(source.tables)} table(s) match in database {scratch}",
                tables_checked=len(source.tables),
            )
    except (DbmonError, OSError) as exc:
        result = RestoreTestResult(status="failed", detail=f"{type(exc).__name__}: {exc}")
    finally:
        ok, note = adapter.drop_scratch_database(server, credential, scratch)
        if not ok:
            result = RestoreTestResult(
                status="failed",
                detail=(
                    f"CLEANUP FAILED: the scratch database {scratch} on "
                    f"{server.name} may still exist. {note}. Drop it by hand before "
                    "the next run test."
                ),
                tables_checked=result.tables_checked,
                problems=result.problems,
            )
    _save(session, run, job, manifest, result, moment, storage, remote, sender)
    return result


def _remap_choices(job: BackupJob, source: SourceFingerprint) -> tuple[str, str]:
    """Return the tablespace pair and source owner for impdp."""
    mapping = (job.oracle_remap_schema or "").strip()
    source_owner = ""
    if source.tables:
        source_owner = source.tables[0].table.split(".", 1)[0].upper()
    elif source.objects:
        source_owner = source.objects[0].owner.upper()
    if ":" in mapping:
        left, right = mapping.split(":", 1)
        source_owner = left.strip().upper() or source_owner
        mapping = right.strip()
    tablespace = (job.oracle_remap_tablespace or "").strip()
    if ":" not in tablespace:
        tablespace = ""
    return tablespace, source_owner or "SYSTEM"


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
