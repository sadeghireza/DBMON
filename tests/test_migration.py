"""Alembic migration test."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from app.db import create_db_engine
from sqlalchemy import inspect


def test_alembic_upgrade_creates_the_schema(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DBMON_DATABASE_URL", raising=False)
    database = tmp_path / "migrated.db"
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database}")
    command.upgrade(config, "head")
    table_names = set(inspect(create_db_engine(f"sqlite:///{database}")).get_table_names())
    assert {
        "users",
        "alembic_version",
        "auth_sessions",
        "login_attempts",
        "audit_events",
        "backup_jobs",
        "backup_runs",
        "destinations",
        "job_locks",
        "job_schedules",
        "restore_requests",
        "secrets",
        "servers",
    } <= table_names
    user_columns = {
        column["name"]
        for column in inspect(create_db_engine(f"sqlite:///{database}")).get_columns("users")
    }
    assert {"role", "active", "updated_at"} <= user_columns
