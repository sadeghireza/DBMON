"""Credential encryption tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.core.domain import DatabaseCredential
from app.services.secrets import (
    KEY_ENV,
    SecretCipher,
    SecretKeyError,
    load_credential,
    save_credential,
)
from sqlmodel import Session, SQLModel, create_engine


@pytest.fixture
def cipher() -> SecretCipher:
    return SecretCipher(SecretCipher.generate_key())


def test_roundtrip_returns_the_same_credential(cipher: SecretCipher) -> None:
    credential = DatabaseCredential(username="backup", password="s3cret-value")
    token = cipher.encrypt_credential(credential)
    assert "s3cret-value" not in token
    assert cipher.decrypt_credential(token) == credential


def test_another_key_cannot_decrypt(cipher: SecretCipher) -> None:
    token = cipher.encrypt_credential(DatabaseCredential("u", "p"))
    other = SecretCipher(SecretCipher.generate_key())
    with pytest.raises(SecretKeyError):
        other.decrypt_credential(token)


def test_invalid_key_is_rejected() -> None:
    with pytest.raises(SecretKeyError):
        SecretCipher("too-short")


def test_missing_environment_key_is_reported() -> None:
    with pytest.raises(SecretKeyError):
        SecretCipher.from_environment({})
    assert KEY_ENV == "DBMON_SECRET_KEY"


def test_save_and_load_credential(tmp_path: Path, cipher: SecretCipher) -> None:
    from app.models import Secret

    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        saved = save_credential(session, cipher, "server:pg", DatabaseCredential("u", "p"))
        assert saved.id is not None
        row = session.get(Secret, saved.id)
        assert row is not None
        assert row.ciphertext != "p"
        loaded = load_credential(session, cipher, saved.id)
    assert loaded == DatabaseCredential("u", "p")
