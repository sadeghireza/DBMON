"""Fingerprint SQL: quoting, exact row counts and the failure reason."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.adapters.postgres_fingerprint import (
    TABLE_LIST_SQL,
    build_fingerprint_sql,
    parse_tables,
    quote_identifier,
)
from app.core.domain import DatabaseCredential, DatabaseServer
from app.core.errors import BackupFailed
from app.core.fingerprint import FINGERPRINT_SAMPLE_ROWS
from app.services.backup import source_fingerprint


class FailingAdapter:
    """An adapter whose fingerprint query fails like psql."""

    engine = "postgresql"

    def fingerprint(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
    ) -> None:
        raise BackupFailed(1, 'ERROR: relation "public.missing" does not exist\n')


def test_table_list_returns_raw_unquoted_names() -> None:
    assert "format(" not in TABLE_LIST_SQL
    assert "schemaname || '.' || relname" in TABLE_LIST_SQL


def test_mixed_case_table_name_is_quoted_once() -> None:
    tables = parse_tables("public.Stagetbl_PayMTI\n")
    sql = build_fingerprint_sql(tables)
    assert 'FROM "public"."Stagetbl_PayMTI"' in sql
    assert '""' not in sql
    assert sql.count("Stagetbl_PayMTI") == 3
    assert "'public.Stagetbl_PayMTI'" in sql


def test_row_count_is_exact_and_sample_stays_limited() -> None:
    tables = ["public.orders", "public.Stagetbl_PayMTI"]
    sql = build_fingerprint_sql(tables)
    assert sql.count("(SELECT count(*) FROM") == len(tables)
    assert sql.count(f"LIMIT {FINGERPRINT_SAMPLE_ROWS}") == len(tables)
    for table in tables:
        quoted = quote_identifier(table)
        assert f"(SELECT count(*) FROM {quoted})" in sql
        assert (
            f"(SELECT t::text AS x FROM {quoted} t ORDER BY t::text "
            f"LIMIT {FINGERPRINT_SAMPLE_ROWS})" in sql
        )


def sample_checksum(sql: str, rows: list[str]) -> str:
    """Model the query: sort row text, keep 50, join in order, then md5."""
    assert "ORDER BY t::text LIMIT" in sql
    sample = sorted(rows)[:FINGERPRINT_SAMPLE_ROWS]
    return hashlib.md5("|".join(sample).encode()).hexdigest()


def test_sample_rows_are_ordered_before_the_limit() -> None:
    sql = build_fingerprint_sql(["public.cf_payments"])
    assert 'FROM "public"."cf_payments" t ORDER BY t::text LIMIT 50' in sql


def test_same_rows_in_a_different_physical_order_hash_the_same() -> None:
    sql = build_fingerprint_sql(["public.cf_payments"])
    rows = [f"({index},'pay-{index}')" for index in range(60)]
    assert sample_checksum(sql, rows) == sample_checksum(sql, list(reversed(rows)))


def test_failure_log_contains_the_psql_reason(
    pg_server: DatabaseServer,
    credential: DatabaseCredential,
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "run.log"
    result = source_fingerprint(FailingAdapter(), pg_server, credential, log_path)
    assert result is None
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert "fingerprint skipped BackupFailed" in lines[0]
    assert 'relation "public.missing" does not exist' in lines[0]
