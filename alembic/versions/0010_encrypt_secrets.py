"""Encrypt every stored secret with the field key and add the audit log.

Revision ID: 0010_encrypt_secrets
Revises: 0009_job_kinds
Create Date: 2026-12-10
"""

from __future__ import annotations

import hashlib
import json
import os

import sqlalchemy as sa
from alembic import op
from cryptography.fernet import Fernet, InvalidToken

revision = "0010_encrypt_secrets"
down_revision = "0009_job_kinds"
branch_labels = None
depends_on = None

FIELD_ENV = "DBMON_FIELD_KEY"
KEY_ID_ENV = "DBMON_FIELD_KEY_ID"
OLD_ENV = "DBMON_SECRET_KEY"


def _cipher(env_name: str) -> Fernet:
    key = os.environ.get(env_name, "")
    if not key:
        raise RuntimeError(
            f"{env_name} is not set. Secrets cannot be encrypted. No data was changed."
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f"{env_name} is not a valid Fernet key. No data was changed.") from exc


def _key_id() -> str:
    value = os.environ.get(KEY_ID_ENV, "").strip()
    if value:
        return value[:64]
    key = os.environ.get(FIELD_ENV, "")
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def _rows(connection, sql: str) -> list[tuple]:
    return list(connection.execute(sa.text(sql)))


def upgrade() -> None:
    connection = op.get_bind()
    secret_rows = _rows(connection, "SELECT id, ciphertext FROM secrets")
    totp_rows = _rows(
        connection,
        "SELECT id, totp_secret FROM admin_users WHERE totp_secret IS NOT NULL",
    )
    field = None
    old = None
    if secret_rows or totp_rows:
        field = _cipher(FIELD_ENV)
        old = _cipher(OLD_ENV)

    with op.batch_alter_table("secrets") as batch:
        batch.add_column(sa.Column("key_id", sa.String(), nullable=False, server_default="legacy"))
        batch.create_index("ix_secrets_key_id", ["key_id"])

    with op.batch_alter_table("admin_users") as batch:
        batch.add_column(sa.Column("totp_key_id", sa.String(), nullable=True))

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("local_time", sa.DateTime(), nullable=False),
        sa.Column("timezone", sa.String(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("client_ip", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("entity_type", sa.String(), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("entity_name", sa.String(), nullable=False),
        sa.Column("field_name", sa.String(), nullable=False),
        sa.Column("old_value", sa.Text(), nullable=True),
        sa.Column("new_value", sa.Text(), nullable=True),
    )
    for column in (
        "occurred_at",
        "user_id",
        "username",
        "action",
        "entity_type",
        "entity_id",
        "entity_name",
    ):
        op.create_index(f"ix_audit_log_{column}", "audit_log", [column])

    if not secret_rows and not totp_rows:
        op.execute("UPDATE secrets SET key_id = 'legacy'")
        return

    assert field is not None and old is not None
    key_id = _key_id()
    for row_id, ciphertext in secret_rows:
        try:
            payload = json.loads(old.decrypt(ciphertext.encode("ascii")))
        except (InvalidToken, ValueError, TypeError) as exc:
            raise RuntimeError(
                f"Secret row {row_id} cannot be decrypted with {OLD_ENV}. "
                "No rows were changed."
            ) from exc
        encrypted = field.encrypt(json.dumps(payload).encode("utf-8")).decode("ascii")
        connection.execute(
            sa.text("UPDATE secrets SET ciphertext = :value, key_id = :key_id WHERE id = :id"),
            {"value": encrypted, "key_id": key_id, "id": row_id},
        )
    for row_id, ciphertext in totp_rows:
        try:
            value = old.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, TypeError) as exc:
            raise RuntimeError(
                f"TOTP row {row_id} cannot be decrypted with {OLD_ENV}. No rows were changed."
            ) from exc
        encrypted = field.encrypt(value.encode("utf-8")).decode("ascii")
        connection.execute(
            sa.text(
                "UPDATE admin_users SET totp_secret = :value, totp_key_id = :key_id WHERE id = :id"
            ),
            {"value": encrypted, "key_id": key_id, "id": row_id},
        )


def downgrade() -> None:
    connection = op.get_bind()
    secret_rows = _rows(connection, "SELECT id, ciphertext FROM secrets")
    totp_rows = _rows(
        connection,
        "SELECT id, totp_secret FROM admin_users WHERE totp_secret IS NOT NULL",
    )
    field = None
    old = None
    if secret_rows or totp_rows:
        field = _cipher(FIELD_ENV)
        old = _cipher(OLD_ENV)
    if field is not None and old is not None:
        for row_id, ciphertext in secret_rows:
            try:
                payload = json.loads(field.decrypt(ciphertext.encode("ascii")))
            except (InvalidToken, ValueError, TypeError) as exc:
                raise RuntimeError(
                    f"Secret row {row_id} cannot be decrypted with {FIELD_ENV}. "
                    "No data was changed."
                ) from exc
            encrypted = old.encrypt(json.dumps(payload).encode("utf-8")).decode("ascii")
            connection.execute(
                sa.text("UPDATE secrets SET ciphertext = :value WHERE id = :id"),
                {"value": encrypted, "id": row_id},
            )
        for row_id, ciphertext in totp_rows:
            try:
                value = field.decrypt(ciphertext.encode("ascii")).decode("utf-8")
            except (InvalidToken, ValueError, TypeError) as exc:
                raise RuntimeError(
                    f"TOTP row {row_id} cannot be decrypted with {FIELD_ENV}. "
                    "No data was changed."
                ) from exc
            encrypted = old.encrypt(value.encode("utf-8")).decode("ascii")
            connection.execute(
                sa.text("UPDATE admin_users SET totp_secret = :value WHERE id = :id"),
                {"value": encrypted, "id": row_id},
            )

    op.drop_table("audit_log")
    with op.batch_alter_table("admin_users") as batch:
        batch.drop_column("totp_key_id")
    with op.batch_alter_table("secrets") as batch:
        batch.drop_index("ix_secrets_key_id")
        batch.drop_column("key_id")
