"""Credential encryption.

The Fernet key comes from ``DBMON_SECRET_KEY``. Only the encrypted blob is
stored in the database. Clear-text passwords exist only in memory for the
duration of one command.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping

from cryptography.fernet import Fernet, InvalidToken
from sqlmodel import Session, select

from app.core.domain import DatabaseCredential
from app.models import Secret

KEY_ENV = "DBMON_SECRET_KEY"


class SecretKeyError(RuntimeError):
    """The key is missing or not a valid Fernet key."""


class SecretCipher:
    """Encrypt and decrypt database credentials."""

    def __init__(self, key: str | bytes) -> None:
        raw = key.encode("utf-8") if isinstance(key, str) else key
        try:
            self._fernet = Fernet(raw)
        except (ValueError, TypeError) as exc:
            raise SecretKeyError(
                f"{KEY_ENV} must be a URL-safe base64-encoded 32-byte key."
            ) from exc

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> SecretCipher:
        env = os.environ if environ is None else environ
        key = env.get(KEY_ENV, "")
        if not key:
            raise SecretKeyError(f"{KEY_ENV} is not set.")
        return cls(key)

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode("ascii")

    def encrypt_text(self, value: str) -> str:
        """Encrypt one short text value, for example a TOTP secret."""
        return self._fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def decrypt_text(self, token: str) -> str:
        """Decrypt one short text value."""
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError) as exc:
            raise SecretKeyError("The stored value cannot be decrypted with this key.") from exc

    def encrypt_credential(self, credential: DatabaseCredential) -> str:
        payload = json.dumps(
            {"username": credential.username, "password": credential.password}
        ).encode("utf-8")
        return self._fernet.encrypt(payload).decode("ascii")

    def decrypt_credential(self, ciphertext: str) -> DatabaseCredential:
        try:
            payload = self._fernet.decrypt(ciphertext.encode("ascii"))
        except (InvalidToken, ValueError) as exc:
            raise SecretKeyError(
                "The stored credential cannot be decrypted with this key."
            ) from exc
        data = json.loads(payload)
        return DatabaseCredential(username=data["username"], password=data["password"])


def save_credential(
    session: Session,
    cipher: SecretCipher,
    name: str,
    credential: DatabaseCredential,
) -> Secret:
    """Encrypt and store a credential under a unique name."""
    existing = session.exec(select(Secret).where(Secret.name == name)).first()
    if existing is not None:
        existing.ciphertext = cipher.encrypt_credential(credential)
        session.add(existing)
        session.commit()
        session.refresh(existing)
        return existing
    secret = Secret(name=name, ciphertext=cipher.encrypt_credential(credential))
    session.add(secret)
    session.commit()
    session.refresh(secret)
    return secret


def load_credential(session: Session, cipher: SecretCipher, secret_id: int) -> DatabaseCredential:
    secret = session.get(Secret, secret_id)
    if secret is None:
        raise SecretKeyError(f"Credential {secret_id} does not exist.")
    return cipher.decrypt_credential(secret.ciphertext)
