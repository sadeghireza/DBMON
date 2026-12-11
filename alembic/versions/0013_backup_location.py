"""Add the per-job backup location on the target server.

``oracle_directory`` holds the Oracle DIRECTORY object name of one job and
``oracle_file_prefix`` an optional file-name prefix. The environment value
``DBMON_ORACLE_DUMP_PATH`` stays a default for old rows only.

Revision ID: 0013_backup_location
Revises: 0012_oracle
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_backup_location"
down_revision = "0012_oracle"
branch_labels = None
depends_on = None

NEW_COLUMNS = [
    ("oracle_directory", sa.String(), True),
    ("oracle_file_prefix", sa.String(), True),
]


def upgrade() -> None:
    existing = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("backup_jobs")
    }
    for name, kind, nullable in NEW_COLUMNS:
        if name in existing:
            continue
        op.add_column("backup_jobs", sa.Column(name, kind, nullable=nullable))


def downgrade() -> None:
    with op.batch_alter_table("backup_jobs") as batch:
        for name, _kind, _nullable in NEW_COLUMNS:
            batch.drop_column(name)
