"""Field key encryption, key ids and rotation."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.core.domain import DatabaseCredential
from app.db import create_db_engine, create_tables
from app.models import Secret
from app.services.secrets import (
    MASK,
    SecretCipher,
    SecretKeyError,
    load_credential,
    rotate_secrets,
    save_credential,
)
from sqlmodel import Session


def test_encrypt_decrypt_round_trip_and_key_id(tmp_path: Path) -> None:
    key = SecretCipher.generate_key()
    cipher = SecretCipher(key, "field-2026-01")
    credential = DatabaseCredential(username="backup", password="not-in-clear")
    token = cipher.encrypt_credential(credential)
    assert "not-in-clear" not in token
    assert cipher.decrypt_credential(token) == credential
    assert cipher.key_id == "field-2026-01"

    engine = create_db_engine(f"sqlite:///{tmp_path / 'secrets.db'}")
    create_tables(engine)
    with Session(engine) as session:
        row = save_credential(session, cipher, "server:main", credential)
        assert row.key_id == "field-2026-01"
        assert load_credential(session, cipher, row.id or 0) == credential
        stored = session.get(Secret, row.id)
        assert stored is not None
        assert stored.ciphertext != credential.password
        assert MASK == "••••"


def test_missing_field_key_is_reported(monkeypatch) -> None:
    monkeypatch.delenv("DBMON_FIELD_KEY", raising=False)
    monkeypatch.delenv("DBMON_SECRET_KEY", raising=False)
    with pytest.raises(SecretKeyError):
        SecretCipher.from_environment({})


def test_rotation_keeps_the_same_credential(tmp_path: Path) -> None:
    old = SecretCipher(SecretCipher.generate_key(), "old")
    new = SecretCipher(SecretCipher.generate_key(), "new")
    engine = create_db_engine(f"sqlite:///{tmp_path / 'rotate.db'}")
    create_tables(engine)
    with Session(engine) as session:
        row = save_credential(
            session,
            old,
            "destination:main",
            DatabaseCredential(username="backup", password="rotate-me"),
        )
        result = rotate_secrets(session, old, new)
        assert result["secrets"] == 1
        session.refresh(row)
        assert row.key_id == "new"
        assert load_credential(session, new, row.id or 0).password == "rotate-me"
