"""The MongoDB versions DBMON knows, and what each one supports.

MongoDB has no differential backup. A full dump is ``mongodump --gzip
--archive``; a point-in-time run copies the oplog window and needs a replica
set. The panel, ``docs/MONGODB.md`` and the adapter read this table.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SUPPORTED = "supported"
READ_ONLY = "read_only"
UNKNOWN = "unknown"

BACKUP_KINDS = (
    "full: mongodump --gzip --archive, with --oplog on a replica set",
    "transaction_log: the oplog window from the parent full dump to now",
)

SUPPORTED_KINDS = ("full", "transaction_log")

_LEAST_PRIVILEGE = (
    "The built-in backup role (mongodump, and the oplog read)",
    "The built-in restore role (mongorestore into the scratch database)",
    "The built-in clusterMonitor role (server status and the oplog window)",
    "createIndex and dropDatabase on the scratch database only",
)

_NOT_SUPPORTED = (
    "Differential backup (MongoDB has no such backup)",
    "Point-in-time recovery on a standalone server with no oplog",
    "Encrypted storage engine keys and the key management server",
    "Sharded cluster consistency without stopping the balancer",
    "Users and roles when the dump is restored into a scratch database",
)


@dataclass(frozen=True, slots=True)
class MongoFamily:
    """One MongoDB version family and its compatibility row."""

    family: str
    label: str
    support: str
    tools: str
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
            "tools": self.tools,
            "min_privileges": list(self.min_privileges),
            "not_supported": list(self.not_supported),
            "backup_kinds": list(self.backup_kinds),
        }


FAMILIES: tuple[MongoFamily, ...] = (
    MongoFamily(
        family="8.0",
        label="MongoDB 8.0",
        support=SUPPORTED,
        tools="mongodump, mongorestore and mongosh from the 8.0 tools (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=SUPPORTED_KINDS,
    ),
    MongoFamily(
        family="7.0",
        label="MongoDB 7.0",
        support=SUPPORTED,
        tools="mongodump, mongorestore and mongosh from the 7.0 tools (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=SUPPORTED_KINDS,
    ),
    MongoFamily(
        family="6.0",
        label="MongoDB 6.0",
        support=SUPPORTED,
        tools="mongodump, mongorestore and mongosh from the 6.0 tools (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=SUPPORTED_KINDS,
    ),
    MongoFamily(
        family="5.0",
        label="MongoDB 5.0",
        support=SUPPORTED,
        tools="mongodump, mongorestore and mongosh from the 5.0 tools (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=SUPPORTED_KINDS,
    ),
    MongoFamily(
        family="4.4",
        label="MongoDB 4.4",
        support=SUPPORTED,
        tools="mongodump, mongorestore and mongo from the 4.4 tools (or newer)",
        min_privileges=_LEAST_PRIVILEGE,
        not_supported=_NOT_SUPPORTED,
        backup_kinds=SUPPORTED_KINDS,
    ),
    MongoFamily(
        family="4.2",
        label="MongoDB 4.2 (read-only best effort)",
        support=READ_ONLY,
        tools="not used: backup is refused",
        min_privileges=("clusterMonitor",),
        not_supported=("Full dump", "Oplog copy", "Restore test"),
        backup_kinds=(),
    ),
)

_BY_FAMILY = {family.family: family for family in FAMILIES}
_VERSION = re.compile(r"^(\d+)\.(\d+)")


def family_for_version(version: str) -> MongoFamily:
    """Map a server version to its row. An unknown value is read-only."""
    match = _VERSION.match(version.strip())
    if match:
        family = f"{match.group(1)}.{match.group(2)}"
        if family in _BY_FAMILY:
            return _BY_FAMILY[family]
    return MongoFamily(
        family="unknown",
        label=f"MongoDB {version or 'unknown'} (not in the compatibility table)",
        support=UNKNOWN,
        tools="not used: backup is refused",
        min_privileges=("clusterMonitor",),
        not_supported=("Full dump", "Oplog copy", "Restore test"),
        backup_kinds=(),
    )


def family_for_banner(banner: str) -> MongoFamily:
    """Read the family from ``mongosh`` version output."""
    match = re.search(r"(\d+\.\d+\.\d+)", banner)
    return family_for_version(match.group(1) if match else banner)


def compatibility_rows() -> list[dict[str, object]]:
    """Return the table as JSON-ready rows for the panel and the docs."""
    return [family.to_dict() for family in FAMILIES]


__all__ = [
    "BACKUP_KINDS",
    "FAMILIES",
    "MongoFamily",
    "READ_ONLY",
    "SUPPORTED",
    "SUPPORTED_KINDS",
    "compatibility_rows",
    "family_for_banner",
    "family_for_version",
]
