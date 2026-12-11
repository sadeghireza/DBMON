"""The MySQL and MariaDB versions DBMON knows, and what each one supports.

The panel, ``docs/MYSQL.md`` and the adapter read this one table. A row names
the client tools, the least privilege set and what is not supported.

MySQL 5.7 and 8.0 and MariaDB 10.x are supported for a full logical dump and
a binary log copy. There is no differential backup in MySQL or MariaDB.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SUPPORTED = "supported"
READ_ONLY = "read_only"
UNKNOWN = "unknown"

BACKUP_KINDS = (
    "full: mysqldump --single-transaction with routines, triggers and events",
    "transaction_log: FLUSH BINARY LOGS, copy the newest log files, record the position",
)

SUPPORTED_KINDS = ("full", "transaction_log")

_LEAST_PRIVILEGE = (
    "SELECT on every database to back up",
    "LOCK TABLES on every database to back up (mysqldump --single-transaction)",
    "RELOAD for FLUSH BINARY LOGS",
    "REPLICATION CLIENT for SHOW MASTER STATUS and SHOW BINARY LOGS",
    "SHOW VIEW for view definitions",
    "TRIGGER for trigger definitions",
    "EVENT for event definitions",
    "CREATE and DROP on the test server only, for the dbmon_verify_ database",
)

_NOT_SUPPORTED = (
    "Differential backup (MySQL and MariaDB have no such backup)",
    "Physical backup through XtraBackup or mariabackup",
    "Encrypted InnoDB tablespace keys and the keyring",
    "Point-in-time replay without the binary logs from every step",
    "MyISAM tables that change during a --single-transaction dump",
)


@dataclass(frozen=True, slots=True)
class MysqlFamily:
    """One MySQL or MariaDB version family and its compatibility row."""

    family: str
    label: str
    support: str
    client: str
    min_privileges: tuple[str, ...]
    not_supported: tuple[str, ...]
    backup_kinds: tuple[str, ...]

    @property
    def write_support(self) -> bool:
        return self.support == SUPPORTED

    def to_dict(self) -> dict[str, object]:
        return {
            "family": self.family,
            "label": self.label,
            "support": self.support,
            "client": self.client,
            "min_privileges": list(self.min_privileges),
            "not_supported": list(self.not_supported),
            "backup_kinds": list(self.backup_kinds),
        }


FAMILIES: tuple[MysqlFamily, ...] = (
    MysqlFamily(
        family="8.4",
        label="MySQL 8.4",
        support=SUPPORTED,
        client="mysql, mysqldump and mysqlbinlog from the 8.4 client (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=SUPPORTED_KINDS,
    ),
    MysqlFamily(
        family="8.0",
        label="MySQL 8.0",
        support=SUPPORTED,
        client="mysql, mysqldump and mysqlbinlog from the 8.0 client (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=SUPPORTED_KINDS,
    ),
    MysqlFamily(
        family="5.7",
        label="MySQL 5.7",
        support=SUPPORTED,
        client="mysql, mysqldump and mysqlbinlog from the 5.7 client (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=SUPPORTED_KINDS,
    ),
    MysqlFamily(
        family="10.x",
        label="MariaDB 10.x",
        support=SUPPORTED,
        client="mariadb-client tools: mysql, mysqldump and mysqlbinlog",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=SUPPORTED_KINDS,
    ),
    MysqlFamily(
        family="5.6",
        label="MySQL 5.6 (read-only best effort)",
        support=READ_ONLY,
        client="not used: backup is refused",
        min_privileges=("SELECT",),
        not_supported=("Full dump", "Binary log copy", "Restore test"),
        backup_kinds=(),
    ),
)

_BY_FAMILY = {family.family: family for family in FAMILIES}
_MARIADB = re.compile(r"^(\d+)\.(\d+)")
_MYSQL = re.compile(r"^(\d+)\.(\d+)")


def family_for_version(engine: str, version: str) -> MysqlFamily:
    """Map an engine and a version to its row.

    MariaDB 10.x maps to the MariaDB row. MySQL 5.7, 8.0 and 8.4 map to their
    own rows. A value that is not in the table is read-only, so DBMON never
    writes on a surprise.
    """
    key = version.strip().lower()
    if engine == "mariadb" or "mariadb" in key:
        if key.startswith("10."):
            return _BY_FAMILY["10.x"]
        return _unknown(version, "MariaDB")
    match = _MYSQL.match(key)
    if match:
        family = f"{match.group(1)}.{match.group(2)}"
        if family in _BY_FAMILY:
            return _BY_FAMILY[family]
        if family == "5.6":
            return _BY_FAMILY["5.6"]
    return _unknown(version, "MySQL")


def family_for_banner(engine: str, banner: str) -> MysqlFamily:
    """Read the family from ``SELECT VERSION()`` output."""
    match = re.search(r"(\d+\.\d+\.\d+)", banner)
    version = match.group(1) if match else banner
    return family_for_version(engine, version)


def _unknown(version: str, product: str) -> MysqlFamily:
    return MysqlFamily(
        family="unknown",
        label=f"{product} {version or 'unknown'} (not in the compatibility table)",
        support=UNKNOWN,
        client="not used: backup is refused",
        min_privileges=("SELECT",),
        not_supported=("Full dump", "Binary log copy", "Restore test"),
        backup_kinds=(),
    )


def compatibility_rows() -> list[dict[str, object]]:
    """Return the table as JSON-ready rows for the panel and the docs."""
    return [family.to_dict() for family in FAMILIES]


__all__ = [
    "BACKUP_KINDS",
    "FAMILIES",
    "READ_ONLY",
    "SUPPORTED",
    "SUPPORTED_KINDS",
    "MysqlFamily",
    "compatibility_rows",
    "family_for_banner",
    "family_for_version",
]
