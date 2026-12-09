"""Initial schema: servers, secrets, jobs, runs and restore requests.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "secrets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_secrets_name", "secrets", ["name"], unique=True)

    op.create_table(
        "servers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("engine", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("host", sa.String(), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("database", sa.String(), nullable=False),
        sa.Column("credential_ref", sa.Integer(), sa.ForeignKey("secrets.id"), nullable=True),
        sa.Column("is_scratch", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_servers_name", "servers", ["name"], unique=True)

    op.create_table(
        "backup_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("server_id", sa.Integer(), sa.ForeignKey("servers.id"), nullable=False),
        sa.Column("schedule_cron", sa.String(), nullable=False),
        sa.Column("storage_target", sa.String(), nullable=False),
        sa.Column("retention_days", sa.Integer(), nullable=False),
        sa.Column("retention_copies", sa.Integer(), nullable=False),
        sa.Column("tags", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_backup_jobs_name", "backup_jobs", ["name"], unique=True)
    op.create_index("ix_backup_jobs_server_id", "backup_jobs", ["server_id"])

    op.create_table(
        "backup_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("backup_jobs.id"), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(), nullable=True),
        sa.Column("artifact_path", sa.String(), nullable=True),
        sa.Column("manifest_path", sa.String(), nullable=True),
        sa.Column("log_path", sa.String(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
    )
    op.create_index("ix_backup_runs_job_id", "backup_runs", ["job_id"])
    op.create_index("ix_backup_runs_status", "backup_runs", ["status"])

    op.create_table(
        "restore_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("backup_runs.id"), nullable=False),
        sa.Column("requested_by", sa.String(), nullable=False),
        sa.Column(
            "target_server_id", sa.Integer(), sa.ForeignKey("servers.id"), nullable=False
        ),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("approval_state", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("approved_by", sa.String(), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("result", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_restore_requests_run_id", "restore_requests", ["run_id"])
    op.create_index(
        "ix_restore_requests_target_server_id", "restore_requests", ["target_server_id"]
    )
    op.create_index("ix_restore_requests_approval_state", "restore_requests", ["approval_state"])
    op.create_index("ix_restore_requests_status", "restore_requests", ["status"])


def downgrade() -> None:
    op.drop_table("restore_requests")
    op.drop_table("backup_runs")
    op.drop_table("backup_jobs")
    op.drop_table("servers")
    op.drop_table("secrets")
