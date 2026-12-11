"""Add the Oracle adapter columns.

- ``servers.detected_version`` keeps the version the server reported.
- ``backup_runs.details`` keeps the engine facts for one run, as JSON text.
- ``backup_jobs.oracle_remap_schema`` and ``oracle_remap_tablespace`` keep the
  restore test remap choices of one job.

Revision ID: 0012_oracle
Revises: 0011_mobile_push
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_oracle"
down_revision = "0011_mobile_push"
branch_labels = None
depends_on = None

NEW_COLUMNS = {
    "servers": [("detected_version", sa.String(), True)],
    "backup_runs": [("details", sa.Text(), True)],
    "backup_jobs": [
        ("oracle_remap_schema", sa.String(), True),
        ("oracle_remap_tablespace", sa.String(), True),
    ],
}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, columns in NEW_COLUMNS.items():
        existing = {column["name"] for column in inspector.get_columns(table)}
        for name, kind, nullable in columns:
            if name in existing:
                continue
            op.add_column(table, sa.Column(name, kind, nullable=nullable))


def downgrade() -> None:
    for table, columns in NEW_COLUMNS.items():
        with op.batch_alter_table(table) as batch:
            for name, _kind, _nullable in columns:
                batch.drop_column(name)
