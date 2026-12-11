"""One Oracle session for the thin driver.

The preferred path is ``python-oracledb`` in thin mode. Thin mode needs no
Oracle Instant Client and no ORACLE_HOME, so a DBMON host can read a version
banner and a fingerprint without any Oracle client installed. Data Pump still
needs the ``expdp`` binary; that is a separate check in the adapter.

Tests inject their own session through ``OracleAdapter(..., session_factory=)``
and never import the driver.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from app.adapters.oracle_config import OracleConfig
from app.core.domain import DatabaseCredential, DatabaseServer
from app.core.errors import DbmonError

DRIVER_SETTING = "oracledb"
DRIVER_HINT = "pip install 'dbmon[oracle]'"


class OracleSession(Protocol):
    """The read and DDL calls the adapter needs from one connection."""

    banner: str
    version: str

    def query(self, sql: str) -> list[tuple[Any, ...]]:
        """Run one read-only statement and return its rows."""

    def execute(self, sql: str) -> None:
        """Run one DDL statement and commit it."""

    def close(self) -> None:
        """Close the connection."""


class OracleDriverMissing(DbmonError):
    """The thin driver is not installed on this host."""

    code = "oracle_driver_missing"

    def __init__(self) -> None:
        super().__init__(
            "The Oracle thin driver 'oracledb' is not installed, so DBMON cannot "
            "read the server version or the fingerprint. Install it with "
            f"{DRIVER_HINT}. No Oracle Instant Client is needed for this. "
            "Data Pump backups also need the expdp binary."
        )


class ThinSession:
    """A thin-mode connection from ``python-oracledb``."""

    def __init__(self, connection: Any, banner: str, version: str) -> None:
        self._connection = connection
        self.banner = banner
        self.version = version

    def query(self, sql: str) -> list[tuple[Any, ...]]:
        with self._connection.cursor() as cursor:
            cursor.execute(sql)
            return [tuple(row) for row in cursor.fetchall()]

    def execute(self, sql: str) -> None:
        with self._connection.cursor() as cursor:
            cursor.execute(sql)
        self._connection.commit()

    def close(self) -> None:
        self._connection.close()


def _banner(connection: Any) -> str:
    """Read the server banner, with a fallback to the driver version string."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT banner FROM v$version WHERE ROWNUM = 1")
            row = cursor.fetchone()
        if row and row[0]:
            return str(row[0])
    except Exception:  # noqa: BLE001 - the banner is nice to have, not required
        pass
    return f"Oracle Database {connection.version}"


def open_session(
    server: DatabaseServer,
    credential: DatabaseCredential,
    config: OracleConfig,
) -> OracleSession:
    """Open a thin-mode session, or raise a clear message when it is absent."""
    try:
        import oracledb
    except ModuleNotFoundError as exc:  # pragma: no cover - depends on the host
        raise OracleDriverMissing() from exc
    dsn = config.connect_string(server.host, server.port, server.database)
    connection = oracledb.connect(
        user=credential.username,
        password=credential.password,
        dsn=dsn,
        tcp_connect_timeout=15,
    )
    version = str(getattr(connection, "version", "") or "")
    return ThinSession(connection, _banner(connection), version)


SessionFactory = Callable[[DatabaseServer, DatabaseCredential], OracleSession]


__all__ = [
    "DRIVER_HINT",
    "OracleDriverMissing",
    "OracleSession",
    "SessionFactory",
    "ThinSession",
    "open_session",
]
