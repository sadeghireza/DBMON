"""Add backup agents and a job assignment column.

Revision ID: 0008_agents
Revises: 0007_notify
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_agents"
down_revision = "0007_notify"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("pairing_hash", sa.String(), nullable=False),
        sa.Column("pairing_expires_at", sa.DateTime(), nullable=True),
        sa.Column("pairing_used_at", sa.DateTime(), nullable=True),
        sa.Column("credential_hash", sa.String(), nullable=True),
        sa.Column("revoked", sa.Boolean(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_agents_name", "agents", ["name"], unique=True)
    op.create_index("ix_agents_pairing_hash", "agents", ["pairing_hash"])
    op.create_index(
        "ix_agents_credential_hash", "agents", ["credential_hash"], unique=True
    )

    with op.batch_alter_table("backup_jobs") as batch:
        batch.add_column(sa.Column("agent_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_backup_jobs_agent_id", "agents", ["agent_id"], ["id"]
        )
        batch.create_index("ix_backup_jobs_agent_id", ["agent_id"])


def downgrade() -> None:
    with op.batch_alter_table("backup_jobs") as batch:
        batch.drop_index("ix_backup_jobs_agent_id")
        batch.drop_constraint("fk_backup_jobs_agent_id", type_="foreignkey")
        batch.drop_column("agent_id")
    op.drop_index("ix_agents_credential_hash", table_name="agents")
    op.drop_index("ix_agents_pairing_hash", table_name="agents")
    op.drop_index("ix_agents_name", table_name="agents")
    op.drop_table("agents")
