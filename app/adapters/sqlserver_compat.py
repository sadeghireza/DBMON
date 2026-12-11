"""The SQL Server versions DBMON knows, and what each one supports.

The panel, ``docs/SQLSERVER.md`` and the adapter read this one table. A row
names the backup kinds, the least privilege set and what is not supported, so
a support answer never depends on memory.

SQL Server 2016 and newer are supported for full, differential and
transaction log backups with ``sqlcmd``. Older releases are read-only: DBMON
reads the version and a fingerprint but refuses a backup.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SUPPORTED = "supported"
READ_ONLY = "read_only"
UNKNOWN = "unknown"

BACKUP_KINDS = (
    "full: BACKUP DATABASE with CHECKSUM, the start of a new chain",
    "differential: changed pages since the last full, needs a full parent",
    "transaction_log: BACKUP LOG, needs an unbroken log chain from a full",
)

SUPPORTED_KINDS = ("full", "differential", "transaction_log")


@dataclass(frozen=True, slots=True)
class SqlServerFamily:
    """One SQL Server version family and its compatibility row."""

    family: str
    label: str
    support: str
    sqlcmd_client: str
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
            "sqlcmd_client": self.sqlcmd_client,
            "min_privileges": list(self.min_privileges),
            "not_supported": list(self.not_supported),
            "backup_kinds": list(self.backup_kinds),
        }


_LEAST_PRIVILEGE = (
    "CONNECT SQL on the server",
    "BACKUP DATABASE on the database (or db_backupoperator)",
    "BACKUP LOG on the database (or db_backupoperator)",
    "db_datareader for the read-only fingerprint",
    "CREATE DATABASE and DROP DATABASE for the restore test, on the test server only",
    "EXECUTE on master.dbo.xp_fileexist and master.dbo.xp_create_subdir for the folder check",
)

_WRITE_KINDS = tuple(item.split(":", 1)[0] for item in BACKUP_KINDS)
_NOT_SUPPORTED = (
    "Always On availability group preferred replicas (the backup runs on the host DBMON reaches)",
    "Backup to a URL (Azure Blob Storage or S3-compatible storage)",
    "TDE certificate and private key backup",
    "Point-in-time restore of a database with the SIMPLE recovery model",
    "FILESTREAM and FileTable data outside the normal backup file",
)

FAMILIES: tuple[SqlServerFamily, ...] = (
    SqlServerFamily(
        family="2022",
        label="SQL Server 2022",
        support=SUPPORTED,
        sqlcmd_client="sqlcmd from the SQL Server 2022 command-line tools (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=_WRITE_KINDS,
    ),
    SqlServerFamily(
        family="2019",
        label="SQL Server 2019",
        support=SUPPORTED,
        sqlcmd_client="sqlcmd from the SQL Server 2019 command-line tools (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=_WRITE_KINDS,
    ),
    SqlServerFamily(
        family="2017",
        label="SQL Server 2017",
        support=SUPPORTED,
        sqlcmd_client="sqlcmd from the SQL Server 2017 command-line tools (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=_WRITE_KINDS,
    ),
    SqlServerFamily(
        family="2016",
        label="SQL Server 2016",
        support=SUPPORTED,
        sqlcmd_client="sqlcmd from the SQL Server 2016 command-line tools (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=_WRITE_KINDS,
    ),
    SqlServerFamily(
        family="2014",
        label="SQL Server 2014 (read-only best effort)",
        support=READ_ONLY,
        sqlcmd_client="not used: backup is refused",
        min_privileges=("CONNECT SQL", "db_datareader"),
        not_supported=(
            "Full backup",
            "Differential backup",
            "Transaction log backup",
            "Restore test",
        ),
        backup_kinds=(),
    ),
    SqlServerFamily(
        family="2012",
        label="SQL Server 2012 (read-only best effort)",
        support=READ_ONLY,
        sqlcmd_client="not used: backup is refused",
        min_privileges=("CONNECT SQL", "db_datareader"),
        not_supported=(
            "Full backup",
            "Differential backup",
            "Transaction log backup",
            "Restore test",
        ),
        backup_kinds=(),
    ),
)

_BY_FAMILY = {family.family: family for family in FAMILIES}
_MAJOR_TO_FAMILY = {
    "17": "2022",
    "16": "2022",
    "15": "2019",
    "14": "2017",
    "13": "2016",
    "12": "2014",
    "11": "2012",
}
_NUMBER = re.compile(r"(\d+)(?:\.(\d+))?")


def family_for_version(version: str) -> SqlServerFamily:
    """Map a configured version or product major number to its row.

    ``2022``, ``16`` and ``16.0.1000.6`` map to the 2022 row. A value that is
    not in the table maps to a read-only row, so DBMON never writes on a
    surprise.
    """
    key = version.strip().lower()
    for family in ("2022", "2019", "2017", "2016", "2014", "2012"):
        if key == family:
            return _BY_FAMILY[family]
    match = _NUMBER.search(key)
    if match:
        major = match.group(1)
        if major in _MAJOR_TO_FAMILY:
            return _BY_FAMILY[_MAJOR_TO_FAMILY[major]]
    return SqlServerFamily(
        family="unknown",
        label=f"SQL Server {version or 'unknown'} (not in the compatibility table)",
        support=UNKNOWN,
        sqlcmd_client="not used: backup is refused",
        min_privileges=("CONNECT SQL", "db_datareader"),
        not_supported=(
            "Full backup",
            "Differential backup",
            "Transaction log backup",
            "Restore test",
        ),
        backup_kinds=(),
    )


def family_for_banner(banner: str) -> SqlServerFamily:
    """Read the family from ``SELECT @@VERSION`` output."""
    match = re.search(r"SQL Server\s+(\d{4})", banner, re.IGNORECASE)
    if match:
        return family_for_version(match.group(1))
    match = re.search(r"(\d+\.\d+\.\d+)", banner)
    if match:
        return family_for_version(match.group(1).split(".", 1)[0])
    return family_for_version("")


def compatibility_rows() -> list[dict[str, object]]:
    """Return the table as JSON-ready rows for the panel and the docs."""
    return [family.to_dict() for family in FAMILIES]


__all__ = [
    "BACKUP_KINDS",
    "FAMILIES",
    "READ_ONLY",
    "SUPPORTED",
    "SUPPORTED_KINDS",
    "SqlServerFamily",
    "compatibility_rows",
    "family_for_banner",
    "family_for_version",
]
