"""The Oracle version families that DBMON knows, and what each one supports.

The panel, the docs and the adapter read this one table. Every row names the
Data Pump client version to use, the least privilege set and what is not
supported, so a support answer never depends on memory.

19c, 21c and 23ai are supported for Data Pump backups and restore tests.
11g and 12c are read-only best effort: DBMON can read the version, the
privilege state and a fingerprint, but it refuses a backup or a restore.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SUPPORTED = "supported"
READ_ONLY = "read_only"
UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class OracleFamily:
    """One Oracle version family and its compatibility row."""

    family: str
    label: str
    support: str
    datapump_client: str
    min_privileges: tuple[str, ...]
    not_supported: tuple[str, ...]
    dump_parameters: tuple[str, ...]

    @property
    def write_support(self) -> bool:
        """Return true when backup and restore are allowed for this family."""
        return self.support == SUPPORTED

    def to_dict(self) -> dict[str, object]:
        return {
            "family": self.family,
            "label": self.label,
            "support": self.support,
            "datapump_client": self.datapump_client,
            "min_privileges": list(self.min_privileges),
            "not_supported": list(self.not_supported),
            "dump_parameters": list(self.dump_parameters),
        }


_DATAPUMP_12_PLUS = ("CONTENT", "PARALLEL", "LOGTIME=ALL", "REUSE_DUMPFILES=NO")

FAMILIES: tuple[OracleFamily, ...] = (
    OracleFamily(
        family="19c",
        label="Oracle 19c",
        support=SUPPORTED,
        datapump_client="expdp from the 19c client (or newer, never older)",
        min_privileges=(
            "CREATE SESSION",
            "SELECT_CATALOG_ROLE",
            "EXP_FULL_DATABASE, or the narrower SELECT grants plus DBMON_ORACLE_OWNERS",
            "READ on the Oracle DIRECTORY object",
            "CREATE USER and DROP USER for the restore test schema, on the test server only",
            "IMP_FULL_DATABASE, or the narrower object grants, on the test server only",
        ),
        not_supported=(
            "RMAN level 0 and level 1 backups",
            "Archived redo logs and point-in-time recovery",
            "Backup of the CDB root or of one pluggable database on its own",
            "Encrypted tablespaces without the wallet on the DBMON host",
        ),
        dump_parameters=_DATAPUMP_12_PLUS,
    ),
    OracleFamily(
        family="21c",
        label="Oracle 21c",
        support=SUPPORTED,
        datapump_client="expdp from the 21c client (or newer, never older)",
        min_privileges=(
            "CREATE SESSION",
            "SELECT_CATALOG_ROLE",
            "EXP_FULL_DATABASE, or the narrower SELECT grants plus DBMON_ORACLE_OWNERS",
            "READ on the Oracle DIRECTORY object",
            "CREATE USER and DROP USER for the restore test schema, on the test server only",
            "IMP_FULL_DATABASE, or the narrower object grants, on the test server only",
        ),
        not_supported=(
            "RMAN level 0 and level 1 backups",
            "Archived redo logs and point-in-time recovery",
            "Backup of the CDB root or of one pluggable database on its own",
            "Encrypted tablespaces without the wallet on the DBMON host",
        ),
        dump_parameters=_DATAPUMP_12_PLUS,
    ),
    OracleFamily(
        family="23ai",
        label="Oracle 23ai",
        support=SUPPORTED,
        datapump_client="expdp from the 23ai client (or newer, never older)",
        min_privileges=(
            "CREATE SESSION",
            "SELECT_CATALOG_ROLE",
            "EXP_FULL_DATABASE, or the narrower SELECT grants plus DBMON_ORACLE_OWNERS",
            "READ on the Oracle DIRECTORY object",
            "CREATE USER and DROP USER for the restore test schema, on the test server only",
            "IMP_FULL_DATABASE, or the narrower object grants, on the test server only",
        ),
        not_supported=(
            "RMAN level 0 and level 1 backups",
            "Archived redo logs and point-in-time recovery",
            "Backup of the CDB root or of one pluggable database on its own",
            "Encrypted tablespaces without the wallet on the DBMON host",
            "Vector index rebuild done by the server after import is not checked",
        ),
        dump_parameters=_DATAPUMP_12_PLUS,
    ),
    OracleFamily(
        family="12c",
        label="Oracle 12c (read-only best effort)",
        support=READ_ONLY,
        datapump_client="not used: backup is refused",
        min_privileges=(
            "CREATE SESSION",
            "SELECT_CATALOG_ROLE",
        ),
        not_supported=(
            "Data Pump backup",
            "Restore test",
            "RMAN and point-in-time recovery",
        ),
        dump_parameters=_DATAPUMP_12_PLUS,
    ),
    OracleFamily(
        family="11g",
        label="Oracle 11g (read-only best effort)",
        support=READ_ONLY,
        datapump_client="not used: backup is refused",
        min_privileges=(
            "CREATE SESSION",
            "SELECT_CATALOG_ROLE",
        ),
        not_supported=(
            "Data Pump backup",
            "Restore test",
            "RMAN and point-in-time recovery",
            "LOGTIME and REUSE_DUMPFILES (11g has no such Data Pump parameters)",
        ),
        dump_parameters=("CONTENT", "PARALLEL"),
    ),
)

_BY_FAMILY = {family.family: family for family in FAMILIES}
_MAJOR = re.compile(r"^(11|12|19|21|23)")
_MAJOR_FAMILY = {"11": "11g", "12": "12c", "19": "19c", "21": "21c", "23": "23ai"}


def _normalized(version: str) -> str:
    return re.sub(r"[^0-9a-z]", "", version.strip().lower())


def family_for_version(version: str) -> OracleFamily:
    """Map a configured or detected version to its family row.

    ``19c``, a full dotted release number and ``19`` all map to the 19c row.
    An unknown
    value maps to a read-only row, so DBMON never writes on a surprise.
    """
    key = _normalized(version)
    for family in ("23ai", "21c", "19c", "12c", "11g"):
        if key == family or key.startswith(family):
            return _BY_FAMILY[family]
    match = _MAJOR.match(key)
    if match:
        return _BY_FAMILY[_MAJOR_FAMILY[match.group(1)]]
    return OracleFamily(
        family="unknown",
        label=f"Oracle {version or 'unknown'} (not in the compatibility table)",
        support=UNKNOWN,
        datapump_client="not used: backup is refused",
        min_privileges=("CREATE SESSION", "SELECT_CATALOG_ROLE"),
        not_supported=("Data Pump backup", "Restore test", "RMAN and point-in-time recovery"),
        dump_parameters=_DATAPUMP_12_PLUS,
    )


def family_for_banner(banner: str) -> OracleFamily:
    """Read the family from a server banner, for example ``Oracle Database 19c``."""
    lowered = banner.lower()
    for family in ("23ai", "21c", "19c", "12c", "11g"):
        if family in lowered:
            return _BY_FAMILY[family]
    match = re.search(r"(\d+\.\d+\.\d+)", banner)
    if match:
        return family_for_version(match.group(1))
    return family_for_version("")


def compatibility_rows() -> list[dict[str, object]]:
    """Return the table as JSON-ready rows for the panel and the docs."""
    return [family.to_dict() for family in FAMILIES]


__all__ = [
    "FAMILIES",
    "READ_ONLY",
    "SUPPORTED",
    "UNKNOWN",
    "OracleFamily",
    "compatibility_rows",
    "family_for_banner",
    "family_for_version",
]
