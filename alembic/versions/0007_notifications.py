"""Add email, webhook and SMS settings and per-channel deliveries.

Revision ID: 0007_notify
Revises: 0006_restore
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_notify"
down_revision = "0006_restore"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("alert_deliveries") as batch:
        batch.add_column(
            sa.Column("channel", sa.String(), nullable=False, server_default="telegram")
        )
        batch.add_column(sa.Column("status", sa.String(), nullable=False, server_default="sent"))
        batch.add_column(
            sa.Column("error", sa.String(), nullable=False, server_default="")
        )
    op.create_index("ix_alert_deliveries_channel", "alert_deliveries", ["channel"])
    op.create_index("ix_alert_deliveries_status", "alert_deliveries", ["status"])

    op.create_table(
        "email_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("host", sa.String(), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("from_address", sa.String(), nullable=False),
        sa.Column("to_address", sa.String(), nullable=False),
        sa.Column("use_tls", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "credential_ref", sa.Integer(), sa.ForeignKey("secrets.id"), nullable=True
        ),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "webhook_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "credential_ref", sa.Integer(), sa.ForeignKey("secrets.id"), nullable=True
        ),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "sms_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("from_number", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "credential_ref", sa.Integer(), sa.ForeignKey("secrets.id"), nullable=True
        ),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("sms_settings")
    op.drop_table("webhook_settings")
    op.drop_table("email_settings")
    op.drop_index("ix_alert_deliveries_status", table_name="alert_deliveries")
    op.drop_index("ix_alert_deliveries_channel", table_name="alert_deliveries")
    with op.batch_alter_table("alert_deliveries") as batch:
        batch.drop_column("error")
        batch.drop_column("status")
        batch.drop_column("channel")
