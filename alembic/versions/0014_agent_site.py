"""Add the agent site fields, the delivery choice and run progress.

``agents.host_name`` and ``agents.tls_fingerprint`` show where the agent runs
and which certificate it saw. ``agents.pin_sha256`` is the fingerprint the
admin expects. ``backup_jobs.agent_delivery`` picks upload or local. A run
stores ``progress_bytes`` and a ``stop_requested`` value.

Revision ID: 0014_agent_site
Revises: 0013_backup_location
Create Date: 2026-12-12
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_agent_site"
down_revision = "0013_backup_location"
branch_labels = None
depends_on = None

AGENT_COLUMNS = [
    ("host_name", sa.String(), False),
    ("tls_fingerprint", sa.String(), False),
    ("pin_sha256", sa.String(), False),
]

JOB_COLUMNS = [
    ("agent_delivery", sa.String(), False),
]

RUN_COLUMNS = [
    ("progress_bytes", sa.Integer(), True),
    ("stop_requested", sa.String(), False),
]


def _add(table: str, columns: list[tuple[str, sa.types.TypeEngine, bool]]) -> None:
    existing = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)
    }
    for name, kind, nullable in columns:
        if name in existing:
            continue
        column = sa.Column(name, kind, nullable=nullable)
        if not nullable:
            column.server_default = sa.text("''")
        op.add_column(table, column)


def upgrade() -> None:
    _add("agents", AGENT_COLUMNS)
    _add("backup_jobs", JOB_COLUMNS)
    _add("backup_runs", RUN_COLUMNS)


def downgrade() -> None:
    with op.batch_alter_table("backup_runs") as batch:
        for name, _kind, _nullable in RUN_COLUMNS:
            batch.drop_column(name)
    with op.batch_alter_table("backup_jobs") as batch:
        for name, _kind, _nullable in JOB_COLUMNS:
            batch.drop_column(name)
    with op.batch_alter_table("agents") as batch:
        for name, _kind, _nullable in AGENT_COLUMNS:
            batch.drop_column(name)
