"""Build and parse the read-only table fingerprint with psql.

The fingerprint query is one statement with ``UNION ALL``: an exact
``count(*)`` and an MD5 of a small ordered sample of rows per table. It reads
only and has a statement timeout.
"""

from __future__ import annotations

from app.core.fingerprint import FINGERPRINT_SAMPLE_ROWS, SourceFingerprint, TableFingerprint

SEPARATOR = chr(31)
TABLE_LIST_SQL = (
    "SELECT schemaname || '.' || relname "
    "FROM pg_stat_user_tables ORDER BY 1"
)
STATEMENT_TIMEOUT_MS = 120000


def quote_identifier(name: str) -> str:
    """Quote one schema-qualified table name from the catalog."""
    parts = name.split(".", 1)
    return ".".join('"' + part.replace('"', '""') + '"' for part in parts)


def build_fingerprint_sql(tables: list[str]) -> str:
    """Return one SELECT with a fingerprint row per table."""
    selects: list[str] = []
    for table in tables:
        literal = table.replace("'", "''")
        quoted = quote_identifier(table)
        selects.append(
            "SELECT '"
            + literal
            + "' || chr(31) || (SELECT count(*) FROM "
            + quoted
            + ") || chr(31) || "
            + "(SELECT coalesce(md5(string_agg(x, '|' ORDER BY x)), '') "
            + "FROM (SELECT t::text AS x FROM "
            + f"{quoted} t ORDER BY t::text LIMIT {FINGERPRINT_SAMPLE_ROWS}) s)"
        )
    return " UNION ALL ".join(selects)


def parse_tables(output: str) -> list[str]:
    """Read the table list from psql output."""
    return [line.strip() for line in output.splitlines() if line.strip()]


def parse_fingerprint(output: str) -> SourceFingerprint:
    """Parse one fingerprint line per table."""
    tables: list[TableFingerprint] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split(SEPARATOR)
        if len(parts) != 3:
            continue
        tables.append(
            TableFingerprint(
                table=parts[0].strip(),
                row_count=int(parts[1].strip() or 0),
                checksum=parts[2].strip(),
            )
        )
    return SourceFingerprint(tables=tuple(tables))


__all__ = [
    "SEPARATOR",
    "STATEMENT_TIMEOUT_MS",
    "TABLE_LIST_SQL",
    "build_fingerprint_sql",
    "parse_fingerprint",
    "parse_tables",
    "quote_identifier",
]
