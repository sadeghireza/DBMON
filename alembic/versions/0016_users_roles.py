"""Add roles to the user table and seed the first super admin.

The old ``admin_users`` table is renamed to ``users``. Every existing row
keeps its Argon2id password hash and becomes an active ``superadmin``, so the
operator keeps the login they already use.

When the table is empty and ``DBMON_ADMIN_USER`` and ``DBMON_ADMIN_PASSWORD``
are set, one super admin is inserted with a fresh Argon2id hash. The password
is never printed and never stored in clear form.

Revision ID: 0016_users_roles
Revises: 0015_retention_control
Create Date: 2026-12-12
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op

revision = "0016_users_roles"
down_revision = "0015_retention_control"
branch_labels = None
depends_on = None

USER_COLUMNS = (
    ("role", sa.String(), "superadmin"),
    ("active", sa.Boolean(), 1),
    ("updated_at", sa.DateTime(), None),
)


def _columns(bind, table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(table)}


def _seed_superadmin(bind) -> None:
    """Insert the environment super admin when the table is still empty."""
    username = os.environ.get("DBMON_ADMIN_USER", "").strip()
    password = os.environ.get("DBMON_ADMIN_PASSWORD", "")
    if not username or not password:
        return
    count = bind.execute(sa.text("SELECT COUNT(*) FROM users")).scalar_one()
    if count:
        return
    from argon2 import PasswordHasher

    hashed = PasswordHasher().hash(password)
    bind.execute(
        sa.text(
            "INSERT INTO users "
            "(username, password_hash, role, active, totp_enabled, totp_last_step, "
            "created_at, updated_at) "
            "VALUES (:username, :password_hash, 'superadmin', :active, 0, 0, "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ).bindparams(
            username=username, password_hash=hashed, active=True
        )
    )


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "users" not in tables and "admin_users" in tables:
        op.rename_table("admin_users", "users")
    elif "users" not in tables:
        op.create_table(
            "users",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("username", sa.String(), nullable=False, unique=True),
            sa.Column("password_hash", sa.String(), nullable=False),
            sa.Column("role", sa.String(), nullable=False, server_default="superadmin"),
            sa.Column("active", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("totp_secret", sa.String(), nullable=True),
            sa.Column("totp_key_id", sa.String(), nullable=True),
            sa.Column("totp_enabled", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("totp_last_step", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        )

    existing = _columns(bind, "users")
    for name, kind, default in USER_COLUMNS:
        if name in existing:
            continue
        column = sa.Column(
            name,
            kind,
            nullable=default is None,
            server_default=None if default is None else str(default),
        )
        op.add_column("users", column)

    op.execute("UPDATE users SET role = 'superadmin' WHERE role IS NULL OR role = ''")
    op.execute("UPDATE users SET active = 1 WHERE active IS NULL")
    op.execute("UPDATE users SET updated_at = created_at WHERE updated_at IS NULL")
    _seed_superadmin(bind)


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        for name, _kind, _default in USER_COLUMNS:
            batch.drop_column(name)
    op.rename_table("users", "admin_users")
