"""Add server connection fields and saved storage destinations.

Revision ID: 0004_settings
Revises: 0003_remote
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_settings"
down_revision = "0003_remote"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("servers") as batch:
        batch.add_column(sa.Column("username", sa.String(), nullable=False, server_default=""))
        batch.add_column(sa.Column("tool_path", sa.String(), nullable=True))
        batch.add_column(sa.Column("sslmode", sa.String(), nullable=True))

    op.create_table(
        "destinations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("host", sa.String(), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("key_file", sa.String(), nullable=False),
        sa.Column("host_key_fingerprint", sa.String(), nullable=False),
        sa.Column("bucket", sa.String(), nullable=False),
        sa.Column("endpoint_url", sa.String(), nullable=False),
        sa.Column("region", sa.String(), nullable=False),
        sa.Column("path_style", sa.Boolean(), nullable=False),
        sa.Column("credential_ref", sa.Integer(), sa.ForeignKey("secrets.id"), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_destinations_name", "destinations", ["name"], unique=True)

    with op.batch_alter_table("backup_jobs") as batch:
        batch.add_column(sa.Column("remote_destination_id", sa.Integer(), nullable=True))
        batch.create_index(
            "ix_backup_jobs_remote_destination_id", ["remote_destination_id"]
        )


def downgrade() -> None:
    with op.batch_alter_table("backup_jobs") as batch:
        batch.drop_index("ix_backup_jobs_remote_destination_id")
        batch.drop_column("remote_destination_id")
    op.drop_table("destinations")
    with op.batch_alter_table("servers") as batch:
        batch.drop_column("sslmode")
        batch.drop_column("tool_path")
        batch.drop_column("username")
