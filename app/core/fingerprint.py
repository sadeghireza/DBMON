"""A cheap, read-only fingerprint of the source tables.

The fingerprint is a table list, an exact row count and a hash of a small
sample of rows per table. It goes into the manifest at backup time and the
restore test compares it with the restored copy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

FINGERPRINT_SAMPLE_ROWS = 50


@dataclass(frozen=True, slots=True)
class TableFingerprint:
    """One table: its name, row count and sample checksum."""

    table: str
    row_count: int
    checksum: str

    def to_dict(self) -> dict[str, object]:
        return {
            "table": self.table,
            "row_count": self.row_count,
            "checksum": self.checksum,
        }

    @classmethod
    def from_dict(cls, data: object) -> TableFingerprint:
        if not isinstance(data, dict):
            raise ValueError("A table fingerprint must be an object.")
        return cls(
            table=str(data["table"]),
            row_count=int(data["row_count"]),  # type: ignore[arg-type]
            checksum=str(data["checksum"]),
        )


@dataclass(frozen=True, slots=True)
class ObjectFingerprint:
    """One object type per owner: the schema shape, not the row data."""

    owner: str
    object_type: str
    count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "owner": self.owner,
            "object_type": self.object_type,
            "count": self.count,
        }

    @classmethod
    def from_dict(cls, data: object) -> ObjectFingerprint:
        if not isinstance(data, dict):
            raise ValueError("An object fingerprint must be an object.")
        return cls(
            owner=str(data["owner"]),
            object_type=str(data["object_type"]),
            count=int(data["count"]),  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True)
class SourceFingerprint:
    """The table fingerprints of one database.

    ``objects`` is filled by the Oracle adapter with counts per owner and
    object type. PostgreSQL leaves it empty.
    """

    tables: tuple[TableFingerprint, ...] = ()
    objects: tuple[ObjectFingerprint, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "tables": [table.to_dict() for table in self.tables],
            "objects": [item.to_dict() for item in self.objects],
        }

    @classmethod
    def from_dict(cls, data: object) -> SourceFingerprint:
        if not isinstance(data, dict):
            raise ValueError("A fingerprint must be an object.")
        tables: Any = data.get("tables", [])
        if not isinstance(tables, list):
            raise ValueError("The table list in a fingerprint must be a list.")
        raw_objects: Any = data.get("objects", [])
        if raw_objects is not None and not isinstance(raw_objects, list):
            raise ValueError("The object list in a fingerprint must be a list.")
        return cls(
            tables=tuple(TableFingerprint.from_dict(item) for item in tables),
            objects=tuple(
                ObjectFingerprint.from_dict(item) for item in (raw_objects or [])
            ),
        )

    def by_table(self) -> dict[str, TableFingerprint]:
        return {table.table: table for table in self.tables}


def compare_fingerprints(
    source: SourceFingerprint,
    restored: SourceFingerprint,
) -> list[str]:
    """Return one message for each difference. An empty list means a match."""
    problems: list[str] = []
    source_tables = source.by_table()
    restored_tables = restored.by_table()
    for name in sorted(source_tables):
        if name not in restored_tables:
            problems.append(f"table {name} is missing after restore")
            continue
        expected = source_tables[name]
        actual = restored_tables[name]
        if expected.row_count != actual.row_count:
            problems.append(
                f"table {name} has {actual.row_count} rows, expected {expected.row_count}"
            )
        elif expected.checksum != actual.checksum:
            problems.append(f"table {name} content differs")
    for name in sorted(set(restored_tables) - set(source_tables)):
        problems.append(f"table {name} is not in the source fingerprint")
    problems.extend(_compare_objects(source.objects, restored.objects))
    return problems


def _compare_objects(
    source: tuple[ObjectFingerprint, ...],
    restored: tuple[ObjectFingerprint, ...],
) -> list[str]:
    """Return one message for each object count that differs.

    An empty list on either side means that engine does not record object
    counts, so there is nothing to compare.
    """
    if not source or not restored:
        return []
    source_counts = {(item.owner, item.object_type): item.count for item in source}
    restored_counts = {(item.owner, item.object_type): item.count for item in restored}
    problems: list[str] = []
    for key in sorted(set(source_counts) | set(restored_counts)):
        expected = source_counts.get(key, 0)
        actual = restored_counts.get(key, 0)
        if expected != actual:
            problems.append(
                f"{key[1]} count for {key[0]} is {actual}, expected {expected}"
            )
    return problems


__all__ = [
    "FINGERPRINT_SAMPLE_ROWS",
    "ObjectFingerprint",
    "SourceFingerprint",
    "TableFingerprint",
    "compare_fingerprints",
]
