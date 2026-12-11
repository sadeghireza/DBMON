"""Read-only Oracle fingerprint: object counts plus an ordered table sample.

The sample is ordered by a deterministic key, not by the physical row order.
Each row is turned into one string, hashed, and the per-row hashes are sorted
before they are combined. A second run over the same data therefore produces
the same checksum, even after a restore that stores the rows in a new order.
This is the same idea that fixed the PostgreSQL fingerprint.

Reads only. Every statement here is a SELECT, apart from the NLS format
settings that make ``TO_CHAR`` stable for dates.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from app.core.fingerprint import (
    FINGERPRINT_SAMPLE_ROWS,
    ObjectFingerprint,
    SourceFingerprint,
    TableFingerprint,
)

OWNER_PATTERN = re.compile(r"^[A-Z0-9_$#]{1,30}$")
SAFE_TYPES = (
    "CHAR",
    "VARCHAR2",
    "NCHAR",
    "NVARCHAR2",
    "NUMBER",
    "FLOAT",
    "BINARY_FLOAT",
    "BINARY_DOUBLE",
    "DATE",
    "TIMESTAMP",
    "INTERVAL",
    "SMALLINT",
    "INTEGER",
    "DECIMAL",
)
SESSION_SETUP = (
    "ALTER SESSION SET NLS_DATE_FORMAT = 'YYYY-MM-DD HH24:MI:SS'",
    "ALTER SESSION SET NLS_TIMESTAMP_FORMAT = 'YYYY-MM-DD HH24:MI:SS.FF6'",
    "ALTER SESSION SET NLS_TIMESTAMP_TZ_FORMAT = "
    "'YYYY-MM-DD HH24:MI:SS.FF6 TZH:TZM'",
)


def quote_identifier(name: str) -> str:
    """Quote one Oracle owner or table name."""
    return '"' + name.replace('"', '""') + '"'


def check_owner(owner: str) -> str:
    """Return a safe upper-case owner, or raise ``ValueError``."""
    value = owner.strip().upper()
    if not OWNER_PATTERN.match(value):
        raise ValueError(f"'{owner}' is not a safe Oracle schema name.")
    return value


def owner_list(owners: Iterable[str]) -> str:
    """Return the SQL list of owners for an IN clause."""
    return ", ".join("'" + check_owner(owner) + "'" for owner in owners)


def objects_sql(owners: Sequence[str]) -> str:
    """Return object counts per owner and object type."""
    return (
        "SELECT owner, object_type, COUNT(*) FROM all_objects "
        f"WHERE owner IN ({owner_list(owners)}) "
        "GROUP BY owner, object_type ORDER BY owner, object_type"
    )


def tables_sql(owners: Sequence[str]) -> str:
    """Return the permanent, non-nested tables per owner."""
    return (
        "SELECT owner, table_name FROM all_tables "
        f"WHERE owner IN ({owner_list(owners)}) "
        "AND temporary = 'N' AND nested = 'NO' "
        "ORDER BY owner, table_name"
    )


def columns_sql(owners: Sequence[str]) -> str:
    """Return the column list used to build each table sample."""
    return (
        "SELECT owner, table_name, column_name, data_type FROM all_tab_columns "
        f"WHERE owner IN ({owner_list(owners)}) ORDER BY owner, table_name, column_id"
    )


def supported_type(data_type: str) -> bool:
    """Return true when a column may enter the content sample."""
    upper = data_type.upper()
    return any(upper.startswith(kind) for kind in SAFE_TYPES)


def row_expression(columns: Sequence[str]) -> str:
    """Return one string per row, with a fixed separator and NULL marker."""
    parts = [f"NVL(TO_CHAR({quote_identifier(column)}), '~')" for column in columns]
    return " || '|' || ".join(parts)


def sample_hash(expression: str, *, family: str) -> str:
    """Return the SQL hash of one row expression."""
    if family == "11g":
        return f"TO_CHAR(ORA_HASH({expression}, 4294967295))"
    return f"STANDARD_HASH({expression}, 'MD5')"


def table_sql(owner: str, table: str, columns: Sequence[str], *, family: str) -> str:
    """Return one row: the exact count and the sample checksum."""
    qualified = f"{quote_identifier(owner)}.{quote_identifier(table)}"
    if not columns:
        return f"SELECT COUNT(*), '' FROM {qualified}"
    hashed = sample_hash(row_expression(columns), family=family)
    return (
        f"SELECT (SELECT COUNT(*) FROM {qualified}), "
        "NVL((SELECT STANDARD_HASH(LISTAGG(h, ','), 'MD5') FROM "
        f"(SELECT {hashed} AS h FROM {qualified} ORDER BY 1) "
        f"WHERE ROWNUM <= {FINGERPRINT_SAMPLE_ROWS}), '') FROM dual"
    )


def count_sql(owner: str, table: str) -> str:
    """Return the exact row count of one table."""
    return f"SELECT COUNT(*) FROM {quote_identifier(owner)}.{quote_identifier(table)}"


def parse_tables(rows: Sequence[Sequence[object]]) -> list[tuple[str, str]]:
    """Read ``(owner, table)`` pairs from the catalog rows."""
    pairs: list[tuple[str, str]] = []
    for row in rows:
        if len(row) < 2:
            continue
        pairs.append((str(row[0]).strip(), str(row[1]).strip()))
    return pairs


def group_columns(rows: Sequence[Sequence[object]]) -> dict[tuple[str, str], list[str]]:
    """Group the usable columns by table, in catalog order."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        if len(row) < 4:
            continue
        owner, table, column, data_type = (str(value) for value in row[:4])
        if not supported_type(data_type):
            continue
        grouped.setdefault((owner.strip(), table.strip()), []).append(column.strip())
    return grouped


def parse_objects(rows: Sequence[Sequence[object]]) -> tuple[ObjectFingerprint, ...]:
    """Read object counts from the catalog rows."""
    counts: list[ObjectFingerprint] = []
    for row in rows:
        if len(row) != 3:
            continue
        counts.append(
            ObjectFingerprint(
                owner=str(row[0]).strip(),
                object_type=str(row[1]).strip(),
                count=int(row[2] or 0),
            )
        )
    return tuple(counts)


def parse_table_result(name: str, row: Sequence[object]) -> TableFingerprint:
    """Read one count and checksum row."""
    count = int(row[0] or 0) if row else 0
    checksum = str(row[1] or "") if len(row) > 1 else ""
    return TableFingerprint(table=name, row_count=count, checksum=checksum)


def build_fingerprint(
    objects: tuple[ObjectFingerprint, ...],
    tables: Sequence[TableFingerprint],
) -> SourceFingerprint:
    """Combine the object counts and the table rows."""
    return SourceFingerprint(objects=objects, tables=tuple(tables))


__all__ = [
    "SAFE_TYPES",
    "SESSION_SETUP",
    "build_fingerprint",
    "check_owner",
    "columns_sql",
    "count_sql",
    "group_columns",
    "objects_sql",
    "owner_list",
    "parse_objects",
    "parse_table_result",
    "parse_tables",
    "quote_identifier",
    "row_expression",
    "sample_hash",
    "supported_type",
    "table_sql",
    "tables_sql",
]
