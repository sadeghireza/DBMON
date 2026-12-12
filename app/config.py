"""Application settings, read from environment variables only.

Copy ``.env.example`` to ``.env`` and fill in the values. Secrets belong in
the environment or a secret manager, never in the repository.
"""

from __future__ import annotations

import os

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DBMON_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "sqlite:///./dbmon.db"
    secret_key: SecretStr = SecretStr("")
    field_key: SecretStr = SecretStr("")
    field_key_id: str = ""
    local_timezone: str = "Asia/Tehran"
    panel_url: str = ""
    storage_root: str = "./backups"
    workdir: str = "./work"
    log_dir: str = "./logs"
    command_timeout_seconds: int = 3600
    min_artifact_bytes: int = 1024
    pg_sslmode: str | None = None
    mssql_sqlcmd_path: str = ""
    mssql_local_root: str = ""
    mssql_min_free_mb: int = 512
    mysql_client_path: str = ""
    mysql_dump_path: str = ""
    mysql_binlog_path: str = ""
    mysql_min_free_mb: int = 512
    mongo_shell_path: str = ""
    mongo_dump_path: str = ""
    mongo_restore_path: str = ""
    mongo_min_free_mb: int = 512
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    log_level: str = "INFO"
    scheduler_interval_seconds: int = 30
    missed_run_max_hours: float = 6.0
    agent_server_url: str = ""
    agent_token_file: str = "/var/lib/dbmon/agent.token"
    agent_pin_sha256: str = ""
    agent_interval_seconds: int = 60
    ldap_url: str = ""
    ldap_base_dn: str = ""
    ldap_group_admin: str = ""
    ldap_group_operator: str = ""
    ldap_group_viewer: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    sftp_port: int = 22
    sftp_username: str = ""
    sftp_password: SecretStr = SecretStr("")
    sftp_key_file: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = ""
    s3_access_key_id: SecretStr = SecretStr("")
    s3_secret_access_key: SecretStr = SecretStr("")
    require_totp: bool = False
    trusted_proxy: bool = False
    admin_user: str = ""
    admin_password: SecretStr = SecretStr("")
    vapid_public_key: str = ""
    vapid_private_key: SecretStr = SecretStr("")
    vapid_subject: str = "mailto:admin@localhost"


MIN_SECRET_KEY_LENGTH = 32


def get_settings() -> Settings:
    return Settings()


def check_secret_key(settings: Settings) -> str:
    """Return the legacy secret key, or raise a startup error."""
    value = settings.secret_key.get_secret_value()
    if not value:
        raise RuntimeError("DBMON_SECRET_KEY is not set. The service will not start.")
    if len(value) < MIN_SECRET_KEY_LENGTH:
        raise RuntimeError(
            f"DBMON_SECRET_KEY is too short. Use at least {MIN_SECRET_KEY_LENGTH} characters."
        )
    return value


def field_key(settings: Settings) -> tuple[str, str]:
    """Return the field encryption key and its id.

    ``DBMON_FIELD_KEY`` is the normal key. The legacy ``DBMON_SECRET_KEY``
    is accepted as a fallback so an upgrade does not stop the service.
    """
    value = settings.field_key.get_secret_value()
    fallback = False
    if not value:
        value = settings.secret_key.get_secret_value()
        fallback = True
    if not value:
        raise RuntimeError("DBMON_FIELD_KEY is not set. The service will not start.")
    if len(value) < MIN_SECRET_KEY_LENGTH:
        raise RuntimeError("DBMON_FIELD_KEY is too short.")
    key_id = settings.field_key_id.strip()
    if not key_id:
        key_id = "legacy" if fallback else "primary"
    return value, key_id


def tool_path_from_env(tool: str, version: str) -> str | None:
    """Read a version-specific tool path, for example DBMON_PG_DUMP_PATH_16."""
    suffix = "".join(ch for ch in version if ch.isalnum()).upper()
    return os.environ.get(f"DBMON_{tool.upper()}_PATH_{suffix}")
