"""Optional test against a real throwaway PostgreSQL server.

Set all of these to run it:
  DBMON_TEST_PG_HOST, DBMON_TEST_PG_PORT, DBMON_TEST_PG_DATABASE,
  DBMON_TEST_PG_USER, DBMON_TEST_PG_PASSWORD, DBMON_TEST_PG_VERSION

When they are absent, or pg_dump is not installed, the test is skipped.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from app.adapters.postgres import PostgresAdapter
from app.adapters.process import SubprocessCommandRunner
from app.adapters.tools import pg_dump_path, pg_restore_path
from app.core.domain import DatabaseCredential, DatabaseServer
from app.core.enums import Engine
from app.core.errors import ToolNotFoundError
from app.core.health import HealthRules


@pytest.mark.integration
def test_backup_against_real_postgres(tmp_path: Path) -> None:
    keys = [
        "DBMON_TEST_PG_HOST",
        "DBMON_TEST_PG_PORT",
        "DBMON_TEST_PG_DATABASE",
        "DBMON_TEST_PG_USER",
        "DBMON_TEST_PG_PASSWORD",
    ]
    values = {key: os.environ.get(key) for key in keys}
    if not all(values.values()):
        pytest.skip("No throwaway PostgreSQL settings in the environment.")
    version = os.environ.get("DBMON_TEST_PG_VERSION", "16")
    try:
        dump_path = pg_dump_path(version)
        restore_path = pg_restore_path(version)
    except ToolNotFoundError:
        pytest.skip("pg_dump or pg_restore is not installed.")
    server = DatabaseServer(
        name="integration",
        engine=Engine.POSTGRESQL,
        version=version,
        host=values["DBMON_TEST_PG_HOST"] or "127.0.0.1",
        port=int(values["DBMON_TEST_PG_PORT"] or "5432"),
        database=values["DBMON_TEST_PG_DATABASE"] or "postgres",
    )
    credential = DatabaseCredential(
        username=values["DBMON_TEST_PG_USER"] or "postgres",
        password=values["DBMON_TEST_PG_PASSWORD"] or "",
    )
    adapter = PostgresAdapter(
        SubprocessCommandRunner(),
        dump_path=dump_path,
        restore_path=restore_path,
        version=version,
        command_timeout_seconds=120,
        min_artifact_bytes=1,
    )
    artifact = adapter.backup(server, credential, tmp_path)
    assert artifact.size_bytes > 0
    assert len(artifact.sha256) == 64
    report = adapter.verify(artifact.path, HealthRules(minimum_size_bytes=1))
    assert report.ok
