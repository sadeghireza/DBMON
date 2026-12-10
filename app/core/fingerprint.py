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
class SourceFingerprint:
    """The table fingerprints of one database."""

    tables: tuple[TableFingerprint, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {"tables": [table.to_dict() for table in self.tables]}

    @classmethod
    def from_dict(cls, data: object) -> SourceFingerprint:
        if not isinstance(data, dict):
            raise ValueError("A fingerprint must be an object.")
        tables: Any = data.get("tables", [])
        if not isinstance(tables, list):
            raise ValueError("The table list in a fingerprint must be a list.")
        return cls(tables=tuple(TableFingerprint.from_dict(item) for item in tables))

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
    return problems


__all__ = [
    "FINGERPRINT_SAMPLE_ROWS",
    "SourceFingerprint",
    "TableFingerprint",
    "compare_fingerprints",
]
