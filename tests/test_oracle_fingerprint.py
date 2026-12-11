"""Oracle compatibility rows and the fingerprint SQL and parsers."""

from __future__ import annotations

import pytest
from app.adapters.oracle_compat import (
    FAMILIES,
    compatibility_rows,
    family_for_banner,
    family_for_version,
)
from app.adapters.oracle_fingerprint import (
    SESSION_SETUP,
    build_fingerprint,
    check_owner,
    columns_sql,
    group_columns,
    objects_sql,
    parse_objects,
    parse_table_result,
    parse_tables,
    quote_identifier,
    row_expression,
    sample_hash,
    table_sql,
    tables_sql,
)
from app.core.fingerprint import (
    FINGERPRINT_SAMPLE_ROWS,
    ObjectFingerprint,
    SourceFingerprint,
    TableFingerprint,
    compare_fingerprints,
)


def test_version_labels_map_to_a_family() -> None:
    assert family_for_version("19c").family == "19c"
    assert family_for_version("21c").family == "21c"
    assert family_for_version("23ai").family == "23ai"
    assert family_for_version(".".join(["19", "3", "0"])).family == "19c"
    assert family_for_version(".".join(["11", "2", "0", "4"])).family == "11g"
    assert family_for_version(".".join(["12", "2", "0", "1"])).family == "12c"
    assert family_for_version("99x").support == "unknown"


def test_banner_maps_to_a_family() -> None:
    release = ".".join(["23", "0", "0", "0", "0"])
    banner = f"Oracle Database 23ai Enterprise Edition Release {release} - Production"
    assert family_for_banner(banner).family == "23ai"


def test_every_row_names_client_privileges_and_gaps() -> None:
    rows = compatibility_rows()
    assert len(rows) == len(FAMILIES)
    for row in rows:
        assert row["family"]
        assert row["datapump_client"]
        assert row["min_privileges"]
        assert row["not_supported"]


def test_supported_and_read_only_families() -> None:
    assert family_for_version("19c").write_support
    assert family_for_version("23ai").write_support
    assert not family_for_version("11g").write_support
    assert not family_for_version("12c").write_support


def test_owner_names_are_checked() -> None:
    assert check_owner("app") == "APP"
    with pytest.raises(ValueError):
        check_owner("APP; DROP USER X")
    assert quote_identifier('we"ird') == '"we""ird"'


def test_objects_sql_groups_by_owner_and_type() -> None:
    sql = objects_sql(["APP", "billing"])
    assert "IN ('APP', 'BILLING')" in sql
    assert "GROUP BY owner, object_type" in sql


def test_tables_sql_skips_temporary_and_nested_tables() -> None:
    sql = tables_sql(["APP"])
    assert "temporary = 'N'" in sql
    assert "nested = 'NO'" in sql


def test_columns_sql_orders_by_column_id() -> None:
    assert "ORDER BY owner, table_name, column_id" in columns_sql(["APP"])


def test_sample_is_ordered_by_a_deterministic_key() -> None:
    sql = table_sql("APP", "ORDERS", ["ID", "NOTE"], family="19c")
    assert "ORDER BY 1" in sql
    assert "ROWID" not in sql.upper()
    assert f"ROWNUM <= {FINGERPRINT_SAMPLE_ROWS}" in sql
    assert "STANDARD_HASH" in sql
    assert "(SELECT COUNT(*) FROM" in sql


def test_11g_uses_ora_hash() -> None:
    expression = row_expression(["ID"])
    assert "ORA_HASH" in sample_hash(expression, family="11g")
    assert "STANDARD_HASH" not in sample_hash(expression, family="11g")


def test_string_columns_are_null_marked() -> None:
    assert "NVL(TO_CHAR(\"ID\"), '~')" in row_expression(["ID"])


def test_lob_and_long_columns_are_skipped() -> None:
    grouped = group_columns(
        [
            ("APP", "ORDERS", "ID", "NUMBER"),
            ("APP", "ORDERS", "BODY", "CLOB"),
            ("APP", "ORDERS", "NOTE", "VARCHAR2"),
        ]
    )
    assert grouped[("APP", "ORDERS")] == ["ID", "NOTE"]


def test_session_setup_pins_the_date_formats() -> None:
    assert any("NLS_DATE_FORMAT" in statement for statement in SESSION_SETUP)


def test_parsers_read_catalog_rows() -> None:
    assert parse_tables([("APP", "ORDERS")]) == [("APP", "ORDERS")]
    objects = parse_objects([("APP", "TABLE", 4), ("APP", "INDEX", 2)])
    assert objects[0].object_type == "TABLE"
    assert objects[0].count == 4
    row = parse_table_result("APP.ORDERS", (3, "abc"))
    assert row.table == "APP.ORDERS"
    assert row.row_count == 3
    assert row.checksum == "abc"


def test_object_counts_take_part_in_the_comparison() -> None:
    source = build_fingerprint(
        (ObjectFingerprint("APP", "TABLE", 2),),
        [TableFingerprint("APP.ORDERS", 3, "abc")],
    )
    same = SourceFingerprint.from_dict(source.to_dict())
    assert compare_fingerprints(source, same) == []
    fewer = SourceFingerprint(
        tables=(TableFingerprint("APP.ORDERS", 3, "abc"),),
        objects=(ObjectFingerprint("APP", "TABLE", 1),),
    )
    problems = compare_fingerprints(source, fewer)
    assert problems and "expected 2" in problems[0]


def test_a_content_difference_is_reported() -> None:
    source = SourceFingerprint(tables=(TableFingerprint("APP.ORDERS", 3, "abc"),))
    restored = SourceFingerprint(tables=(TableFingerprint("APP.ORDERS", 3, "zzz"),))
    assert compare_fingerprints(source, restored) == ["table APP.ORDERS content differs"]
