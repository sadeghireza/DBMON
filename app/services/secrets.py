"""Field encryption for every secret DBMON stores in its database.

The Fernet key comes from ``DBMON_FIELD_KEY`` and stays outside the database.
Each encrypted row records the key id, so a later rotation can find the old key.
Clear-text values exist only in memory for one request or command.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping

from cryptography.fernet import Fernet, InvalidToken
from sqlmodel import Session, select

from app.core.domain import DatabaseCredential
from app.models import AdminUser, Secret

FIELD_KEY_ENV = "DBMON_FIELD_KEY"
KEY_ENV = "DBMON_SECRET_KEY"  # legacy name kept for older imports
KEY_OLD_ENV = "DBMON_FIELD_KEY_OLD"
KEY_ID_ENV = "DBMON_FIELD_KEY_ID"
FALLBACK_ENV = "DBMON_SECRET_KEY"
_RUNTIME: SecretCipher | None = None
MASK = "••••"
MASKED_PREFIX = "masked:"


class SecretKeyError(RuntimeError):
    """The key is missing or not a valid Fernet key."""


def key_fingerprint(key: str) -> str:
    """Return a stable short id for one key. It does not reveal the key."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def mask_value(value: object) -> str:
    """Return a safe audit or display value for a secret field."""
    if value is None or value == "":
        return ""
    return MASK


def is_masked(value: str | None) -> bool:
    return bool(value) and (value == MASK or value.startswith(MASKED_PREFIX))


class SecretCipher:
    """Encrypt and decrypt stored secrets with one key."""

    def __init__(self, key: str | bytes, key_id: str = "") -> None:
        raw = key.encode("utf-8") if isinstance(key, str) else key
        try:
            self._fernet = Fernet(raw)
        except (ValueError, TypeError) as exc:
            raise SecretKeyError(
                f"{FIELD_KEY_ENV} must be a URL-safe base64-encoded 32-byte key."
            ) from exc
        text = key_id.strip() or key_fingerprint(raw.decode("ascii"))
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", text):
            raise SecretKeyError("The key id may use letters, digits, dot, dash and underscore.")
        self.key_id = text

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> SecretCipher:
        env = os.environ if environ is None else environ
        key = env.get(FIELD_KEY_ENV, "")
        if key:
            return cls(key, env.get(KEY_ID_ENV, ""))
        key = env.get(FALLBACK_ENV, "")
        if key:
            return cls(key, env.get(KEY_ID_ENV, ""))
        if environ is None and _RUNTIME is not None:
            return _RUNTIME
        raise SecretKeyError(f"{FIELD_KEY_ENV} is not set.")

    @classmethod
    def from_settings(cls, settings) -> SecretCipher:
        value = settings.field_key.get_secret_value() or settings.secret_key.get_secret_value()
        if not value:
            raise SecretKeyError(f"{KEY_ENV} is not set.")
        return cls(value, settings.field_key_id)

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode("ascii")

    def encrypt_text(self, value: str) -> str:
        """Encrypt one short text value."""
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
    ciphertext = cipher.encrypt_credential(credential)
    if existing is not None:
        existing.ciphertext = ciphertext
        existing.key_id = cipher.key_id
        session.add(existing)
        session.commit()
        session.refresh(existing)
        return existing
    secret = Secret(name=name, ciphertext=ciphertext, key_id=cipher.key_id)
    session.add(secret)
    session.commit()
    session.refresh(secret)
    return secret


def load_credential(session: Session, cipher: SecretCipher, secret_id: int) -> DatabaseCredential:
    secret = session.get(Secret, secret_id)
    if secret is None:
        raise SecretKeyError(f"Credential {secret_id} does not exist.")
    return cipher.decrypt_credential(secret.ciphertext)


def rotate_secrets(session: Session, old: SecretCipher, new: SecretCipher) -> dict[str, int]:
    """Re-encrypt every stored secret and TOTP value with the new key."""
    secrets = session.exec(select(Secret)).all()
    admins = session.exec(select(AdminUser).where(AdminUser.totp_secret.is_not(None))).all()
    for secret in secrets:
        credential = old.decrypt_credential(secret.ciphertext)
        secret.ciphertext = new.encrypt_credential(credential)
        secret.key_id = new.key_id
        session.add(secret)
    for admin in admins:
        if not admin.totp_secret:
            continue
        admin.totp_secret = new.encrypt_text(old.decrypt_text(admin.totp_secret))
        admin.totp_key_id = new.key_id
        session.add(admin)
    session.commit()
    return {"secrets": len(secrets), "totp": len(admins)}


def set_runtime_cipher(key: str, key_id: str = "") -> SecretCipher:
    """Bind the cipher built from settings for this service process."""
    global _RUNTIME
    _RUNTIME = SecretCipher(key, key_id)
    return _RUNTIME


def rotate_from_environment(session: Session) -> dict[str, int]:
    """Rotate with the new env key and the old key from the same env file."""
    new_key = os.environ.get(FIELD_KEY_ENV, "")
    old_key = os.environ.get(KEY_OLD_ENV, "") or os.environ.get(FALLBACK_ENV, "")
    if not new_key:
        raise SecretKeyError(f"{FIELD_KEY_ENV} is not set.")
    if not old_key:
        raise SecretKeyError(f"{KEY_OLD_ENV} is not set.")
    old = SecretCipher(old_key, "old")
    new = SecretCipher(new_key, os.environ.get(KEY_ID_ENV, ""))
    return rotate_secrets(session, old, new)


__all__ = [
    "FIELD_KEY_ENV",
    "KEY_ENV",
    "KEY_ID_ENV",
    "KEY_OLD_ENV",
    "MASK",
    "SecretCipher",
    "SecretKeyError",
    "is_masked",
    "key_fingerprint",
    "load_credential",
    "mask_value",
    "rotate_from_environment",
    "rotate_secrets",
    "save_credential",
    "set_runtime_cipher",
]
