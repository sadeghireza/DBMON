"""Add job kinds, chains, GFS depth, legal hold and storage thresholds.

Revision ID: 0009_job_kinds
Revises: 0008_agents
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_job_kinds"
down_revision = "0008_agents"
branch_labels = None
depends_on = None


def _column(name: str, kind: sa.types.TypeEngine, default: object) -> sa.Column:
    return sa.Column(name, kind, nullable=False, server_default=str(default))


def upgrade() -> None:
    with op.batch_alter_table("backup_jobs") as batch:
        batch.add_column(_column("backup_kind", sa.String(), "full"))
        batch.add_column(sa.Column("parent_job_id", sa.Integer(), nullable=True))
        batch.add_column(_column("schema_only", sa.Boolean(), sa.false()))
        batch.add_column(_column("dump_format", sa.String(), "custom"))
        batch.add_column(_column("parallel_jobs", sa.Integer(), 1))
        batch.add_column(_column("keep_yearly", sa.Integer(), 4))
        batch.add_column(_column("size_cap_gb", sa.Float(), 0))
        batch.add_column(_column("remote_retention_days", sa.Integer(), 30))
        batch.add_column(_column("remote_retention_copies", sa.Integer(), 7))
        batch.add_column(_column("remote_keep_daily", sa.Integer(), 7))
        batch.add_column(_column("remote_keep_weekly", sa.Integer(), 4))
        batch.add_column(_column("remote_keep_monthly", sa.Integer(), 12))
        batch.add_column(_column("remote_keep_yearly", sa.Integer(), 4))
        batch.create_foreign_key(
            "fk_backup_jobs_parent_job_id", "backup_jobs", ["parent_job_id"], ["id"]
        )
        batch.create_index("ix_backup_jobs_parent_job_id", ["parent_job_id"])

    op.execute(
        "UPDATE backup_jobs SET backup_kind = 'level0' "
        "WHERE server_id IN (SELECT id FROM servers WHERE engine = 'oracle')"
    )

    with op.batch_alter_table("backup_runs") as batch:
        batch.add_column(_column("held", sa.Boolean(), sa.false()))

    with op.batch_alter_table("destinations") as batch:
        batch.add_column(_column("min_free_percent", sa.Integer(), 0))


def downgrade() -> None:
    with op.batch_alter_table("destinations") as batch:
        batch.drop_column("min_free_percent")
    with op.batch_alter_table("backup_runs") as batch:
        batch.drop_column("held")
    with op.batch_alter_table("backup_jobs") as batch:
        batch.drop_index("ix_backup_jobs_parent_job_id")
        batch.drop_constraint("fk_backup_jobs_parent_job_id", type_="foreignkey")
        for column in (
            "remote_keep_yearly",
            "remote_keep_monthly",
            "remote_keep_weekly",
            "remote_keep_daily",
            "remote_retention_copies",
            "remote_retention_days",
            "size_cap_gb",
            "keep_yearly",
            "parallel_jobs",
            "dump_format",
            "schema_only",
            "parent_job_id",
            "backup_kind",
        ):
            batch.drop_column(column)
