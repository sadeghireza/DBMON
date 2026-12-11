"""Backup kinds declared by each engine adapter."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BackupKind:
    """One backup kind that the job form can show."""

    key: str
    label: str
    description: str
    requires_full: bool = False
    implemented: bool = True
    refused_reason: str = ""


POSTGRES_KINDS = (
    BackupKind(
        key="full",
        label="Full logical dump",
        description="pg_dump custom format. Restores one database to one point in time.",
    ),
    BackupKind(
        key="directory",
        label="Full directory dump",
        description="pg_dump directory format. Uses parallel workers, kept as one archive.",
    ),
    BackupKind(
        key="schema",
        label="Schema only",
        description="Tables, indexes and roles without row data. Small and fast.",
    ),
    BackupKind(
        key="base",
        label="Physical base backup",
        description="pg_basebackup. The start of a physical chain. Next piece.",
        implemented=False,
    ),
    BackupKind(
        key="wal",
        label="WAL archive",
        description="Streamed WAL for point-in-time recovery. Needs a base backup.",
        requires_full=True,
        implemented=False,
    ),
)

ORACLE_KINDS = (
    BackupKind(
        key="full",
        label="Data Pump export",
        description=(
            "expdp with CONTENT=ALL, packed with its log. Restore by impdp into a "
            "scratch schema."
        ),
    ),
    BackupKind(
        key="schema",
        label="Metadata only",
        description="expdp with CONTENT=METADATA_ONLY. Definitions without row data.",
    ),
    BackupKind(
        key="level0",
        label="Level 0 (full)",
        description="RMAN level 0. The full piece of an incremental chain. Next piece.",
        implemented=False,
    ),
    BackupKind(
        key="level1",
        label="Level 1 (incremental)",
        description="RMAN level 1. Needs a level 0 backup.",
        requires_full=True,
        implemented=False,
    ),
    BackupKind(
        key="archivelog",
        label="Archived redo logs",
        description="Archived redo for point-in-time recovery. Needs a level 0.",
        requires_full=True,
        implemented=False,
    ),
)


SQLSERVER_KINDS = (
    BackupKind(
        key="full",
        label="Full backup",
        description=(
            "BACKUP DATABASE with CHECKSUM. One file that holds the whole "
            "database. A full backup closes every older differential and log "
            "chain, so the chain starts again here."
        ),
    ),
    BackupKind(
        key="differential",
        label="Differential backup",
        description=(
            "BACKUP DATABASE ... WITH DIFFERENTIAL. Every page that changed "
            "since the last full backup. It needs a full backup as its parent, "
            "and the chain closes at the next full backup."
        ),
        requires_full=True,
    ),
    BackupKind(
        key="transaction_log",
        label="Transaction log backup",
        description=(
            "BACKUP LOG with CHECKSUM. Every log record since the last log "
            "backup. It needs a full backup and a full recovery model, and the "
            "log chain must stay unbroken: no log backup may be skipped."
        ),
        requires_full=True,
    ),
)


MYSQL_KINDS = (
    BackupKind(
        key="full",
        label="Full logical dump",
        description=(
            "mysqldump with --single-transaction, routines, triggers and events. "
            "One .sql file that holds the whole database. A full dump starts a "
            "new chain."
        ),
    ),
    BackupKind(
        key="differential",
        label="Differential backup",
        description=(
            "MySQL and MariaDB have no differential backup. Use a full dump plus "
            "the binary log kind for point-in-time recovery."
        ),
        requires_full=True,
        implemented=False,
        refused_reason=(
            "MySQL and MariaDB have no differential backup, so DBMON refuses this "
            "kind. Use a full dump plus the binary log kind for point-in-time "
            "recovery."
        ),
    ),
    BackupKind(
        key="transaction_log",
        label="Binary log (point in time)",
        description=(
            "Flushes the binary logs, copies the newest log files into the job "
            "folder and records the position. Replay them on top of the last full "
            "dump. Needs log_bin=ON and a full dump as its parent."
        ),
        requires_full=True,
    ),
)


MONGODB_KINDS = (
    BackupKind(
        key="full",
        label="Full logical dump",
        description=(
            "mongodump --gzip --archive. One archive that holds every collection. "
            "On a replica set it also carries an oplog slice, so the dump is "
            "consistent to a point in time. A full dump starts a new chain."
        ),
    ),
    BackupKind(
        key="differential",
        label="Differential backup",
        description=(
            "MongoDB has no differential backup. Use a full dump plus the oplog "
            "kind for point-in-time recovery."
        ),
        requires_full=True,
        implemented=False,
        refused_reason=(
            "MongoDB has no differential backup, so DBMON refuses this kind. Use a "
            "full dump plus the oplog kind for point-in-time recovery."
        ),
    ),
    BackupKind(
        key="transaction_log",
        label="Oplog (point in time)",
        description=(
            "Copies the oplog window from the newest full dump to now and records "
            "the timestamp and term. Replay it on top of the full dump. Needs a "
            "replica set and a full dump as its parent."
        ),
        requires_full=True,
    ),
)


def kinds_for_engine(engine: str) -> tuple[BackupKind, ...]:
    if engine == "postgresql":
        return POSTGRES_KINDS
    if engine == "oracle":
        return ORACLE_KINDS
    if engine == "sqlserver":
        return SQLSERVER_KINDS
    if engine in ("mysql", "mariadb"):
        return MYSQL_KINDS
    if engine == "mongodb":
        return MONGODB_KINDS
    return ()


def kind_for(engine: str, key: str) -> BackupKind | None:
    return next((item for item in kinds_for_engine(engine) if item.key == key), None)


__all__ = [
    "BackupKind",
    "ORACLE_KINDS",
    "MONGODB_KINDS",
    "MYSQL_KINDS",
    "POSTGRES_KINDS",
    "SQLSERVER_KINDS",
    "kind_for",
    "kinds_for_engine",
]
