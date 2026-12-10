"""Add a second (remote) destination per job and per run.

Revision ID: 0003_remote
Revises: 0002_scheduler
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_remote"
down_revision = "0002_scheduler"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("backup_jobs") as batch:
        batch.add_column(sa.Column("remote_target", sa.String(), nullable=True))
    with op.batch_alter_table("backup_runs") as batch:
        batch.add_column(sa.Column("remote_target", sa.String(), nullable=True))
        batch.add_column(sa.Column("remote_artifact_path", sa.String(), nullable=True))
        batch.add_column(sa.Column("remote_manifest_path", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("backup_runs") as batch:
        batch.drop_column("remote_manifest_path")
        batch.drop_column("remote_artifact_path")
        batch.drop_column("remote_target")
    with op.batch_alter_table("backup_jobs") as batch:
        batch.drop_column("remote_target")
