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


def kinds_for_engine(engine: str) -> tuple[BackupKind, ...]:
    if engine == "postgresql":
        return POSTGRES_KINDS
    if engine == "oracle":
        return ORACLE_KINDS
    return ()


def kind_for(engine: str, key: str) -> BackupKind | None:
    return next((item for item in kinds_for_engine(engine) if item.key == key), None)


__all__ = ["BackupKind", "ORACLE_KINDS", "POSTGRES_KINDS", "kind_for", "kinds_for_engine"]
