"""Add restore test results, remote status and Telegram alerts.

Revision ID: 0006_restore
Revises: 0005_auth
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_restore"
down_revision = "0005_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("backup_runs") as batch:
        batch.add_column(
            sa.Column("remote_status", sa.String(), nullable=False, server_default="not_set")
        )
        batch.add_column(sa.Column("restore_test_status", sa.String(), nullable=True))
        batch.add_column(sa.Column("restore_tested_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("restore_test_error", sa.String(), nullable=True))

    op.create_table(
        "telegram_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "credential_ref", sa.Integer(), sa.ForeignKey("secrets.id"), nullable=True
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "alert_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("backup_runs.id"), nullable=False),
        sa.Column("detail", sa.String(), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_alert_deliveries_kind", "alert_deliveries", ["kind"])
    op.create_index("ix_alert_deliveries_run_id", "alert_deliveries", ["run_id"])


def downgrade() -> None:
    op.drop_table("alert_deliveries")
    op.drop_table("telegram_settings")
    with op.batch_alter_table("backup_runs") as batch:
        batch.drop_column("restore_test_error")
        batch.drop_column("restore_tested_at")
        batch.drop_column("restore_test_status")
        batch.drop_column("remote_status")
