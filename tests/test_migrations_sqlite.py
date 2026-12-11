"""Run the real migration chain against an existing SQLite database.

The API tests build a fresh schema with ``create_all``, so they never exercise
the ALTER TABLE path. This test upgrades a file to the revision before the
agent change, inserts a row, then upgrades to head.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).resolve().parents[1]
OLD_REVISION = "0013_backup_location"


def _config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    return config


def test_the_agent_migration_runs_on_an_old_sqlite_file(
    tmp_path: Path, monkeypatch
) -> None:
    url = f"sqlite:///{tmp_path / 'old.db'}"
    monkeypatch.setenv("DBMON_DATABASE_URL", url)
    config = _config(url)

    command.upgrade(config, OLD_REVISION)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO agents "
                "(id, name, pairing_hash, revoked, version, created_at) "
                "VALUES (1, 'site-a', 'hash', 0, '0.1.0', '2026-01-01 00:00:00')"
            )
        )

    command.upgrade(config, "0014_agent_site")
    agent_columns = {
        column["name"] for column in inspect(engine).get_columns("agents")
    }
    job_columns = {
        column["name"] for column in inspect(engine).get_columns("backup_jobs")
    }
    run_columns = {
        column["name"] for column in inspect(engine).get_columns("backup_runs")
    }
    assert {"host_name", "tls_fingerprint", "pin_sha256"} <= agent_columns
    assert "agent_delivery" in job_columns
    assert {"progress_bytes", "stop_requested"} <= run_columns

    command.upgrade(config, "head")
    run_columns = {
        column["name"] for column in inspect(engine).get_columns("backup_runs")
    }
    assert {"held_by", "held_at", "agent_cleanup"} <= run_columns

    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT name, host_name, pin_sha256 FROM agents WHERE id = 1")
        ).one()
        job = connection.execute(
            text(
                "INSERT INTO backup_jobs "
                "(name, server_id, schedule_cron, timezone, storage_target, "
                "retention_days, retention_copies, keep_daily, keep_weekly, "
                "keep_monthly, enabled, tags, created_at) "
                "VALUES ('nightly', 1, '0 2 * * *', 'UTC', '/tmp', 30, 7, 7, 4, 12, 1, "
                "'', '2026-01-01 00:00:00')"
            )
        )
        assert job.rowcount == 1
        delivery = connection.execute(
            text("SELECT agent_delivery FROM backup_jobs WHERE name = 'nightly'")
        ).scalar_one()
        version = connection.execute(text("SELECT version_num FROM alembic_version"))
        assert version.scalar_one() == "0015_retention_control"
    assert row == ("site-a", "", "")
    assert delivery == "local"
