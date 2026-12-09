"""Add job timezone and buckets, locks, schedule state and audit events.

Revision ID: 0002_scheduler
Revises: 0001_initial
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_scheduler"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "backup_jobs",
        sa.Column("timezone", sa.String(), nullable=False, server_default="Asia/Tehran"),
    )
    op.add_column(
        "backup_jobs",
        sa.Column("keep_daily", sa.Integer(), nullable=False, server_default="7"),
    )
    op.add_column(
        "backup_jobs",
        sa.Column("keep_weekly", sa.Integer(), nullable=False, server_default="4"),
    )
    op.add_column(
        "backup_jobs",
        sa.Column("keep_monthly", sa.Integer(), nullable=False, server_default="12"),
    )

    op.create_table(
        "job_locks",
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("backup_jobs.id"), primary_key=True),
        sa.Column("owner", sa.String(), nullable=False),
        sa.Column("acquired_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "job_schedules",
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("backup_jobs.id"), primary_key=True),
        sa.Column("last_due_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("backup_jobs.id"), nullable=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("backup_runs.id"), nullable=True),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("message", sa.String(), nullable=False),
        sa.Column("details", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_audit_events_kind", "audit_events", ["kind"])
    op.create_index("ix_audit_events_job_id", "audit_events", ["job_id"])
    op.create_index("ix_audit_events_run_id", "audit_events", ["run_id"])


def downgrade() -> None:
    op.drop_table("audit_events")
    op.drop_table("job_schedules")
    op.drop_table("job_locks")
    with op.batch_alter_table("backup_jobs") as batch:
        batch.drop_column("keep_monthly")
        batch.drop_column("keep_weekly")
        batch.drop_column("keep_daily")
        batch.drop_column("timezone")
