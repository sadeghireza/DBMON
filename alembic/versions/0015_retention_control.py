"""Add legal-hold ownership and the agent-side cleanup marker.

``backup_runs.held_by`` and ``held_at`` record who set a legal hold and when.
``backup_runs.agent_cleanup`` is ``pending`` when retention would have removed
a run that an agent also keeps on its own host; the file stays until the agent
side deletion piece runs.

SQLite needs a server default for each NOT NULL column. Other dialects drop
the default after the add, so the schema matches the models.

Revision ID: 0015_retention_control
Revises: 0014_agent_site
Create Date: 2026-12-12
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015_retention_control"
down_revision = "0014_agent_site"
branch_labels = None
depends_on = None

RUN_COLUMNS = [
    ("held_by", sa.String(), False, ""),
    ("held_at", sa.DateTime(), True, None),
    ("agent_cleanup", sa.String(), False, ""),
]


def upgrade() -> None:
    existing = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("backup_runs")
    }
    sqlite = op.get_bind().dialect.name == "sqlite"
    for name, kind, nullable, default in RUN_COLUMNS:
        if name in existing:
            continue
        column = sa.Column(
            name,
            kind,
            nullable=nullable,
            server_default=None if nullable else default,
        )
        op.add_column("backup_runs", column)
        if not nullable and not sqlite:
            op.alter_column("backup_runs", name, server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("backup_runs") as batch:
        for name, _kind, _nullable, _default in RUN_COLUMNS:
            batch.drop_column(name)
