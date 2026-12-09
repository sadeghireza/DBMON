"""Version-specific tool discovery and the Oracle stub."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.adapters.oracle import OracleAdapter
from app.adapters.tools import oracle_tools, pg_dump_path, version_key
from app.core.enums import Engine
from app.core.errors import ToolNotFoundError

from tests.conftest import FakeCommandRunner


def test_version_key_normalizes_oracle_labels() -> None:
    assert version_key("19c") == "19C"
    assert version_key("23ai") == "23AI"
    assert version_key("16") == "16"


def test_pg_dump_path_uses_version_specific_variable() -> None:
    env = {"DBMON_PG_DUMP_PATH_16": "/opt/pg/16/bin/pg_dump"}
    assert pg_dump_path("16", env, which=lambda _: None) == "/opt/pg/16/bin/pg_dump"


def test_pg_dump_path_missing_tool_raises() -> None:
    with pytest.raises(ToolNotFoundError):
        pg_dump_path(
            "17",
            {"DBMON_PG_DUMP_PATH_16": "/opt/pg/16/bin/pg_dump"},
            which=lambda _: None,
        )


def test_oracle_tool_discovery_finds_both_tools() -> None:
    env = {
        "DBMON_ORACLE_EXPDP_PATH_19C": "/opt/oracle/19c/bin/expdp",
        "DBMON_ORACLE_RMAN_PATH_19C": "/opt/oracle/19c/bin/rman",
    }
    toolchain = oracle_tools("19c", env, which=lambda _: None)
    assert toolchain.engine is Engine.ORACLE
    assert toolchain.tools == {
        "expdp": "/opt/oracle/19c/bin/expdp",
        "rman": "/opt/oracle/19c/bin/rman",
    }


def test_oracle_tool_discovery_requires_a_tool() -> None:
    with pytest.raises(ToolNotFoundError):
        oracle_tools("21c", {}, which=lambda _: None)


def test_oracle_backup_is_a_clear_stub(tmp_path: Path) -> None:
    adapter = OracleAdapter(
        FakeCommandRunner(),
        "19c",
        {"expdp": "/opt/oracle/19c/bin/expdp"},
    )
    from app.core.domain import DatabaseCredential, DatabaseServer

    server = DatabaseServer(
        name="ora",
        engine=Engine.ORACLE,
        version="19c",
        host="127.0.0.1",
        port=1521,
        database="ORCL",
    )
    with pytest.raises(NotImplementedError, match="piece 2"):
        adapter.backup(server, DatabaseCredential("system", "secret"), tmp_path)


def test_oracle_capabilities_are_reported() -> None:
    adapter = OracleAdapter(FakeCommandRunner(), "23ai", {"rman": "/opt/rman"})
    capabilities = adapter.capabilities()
    assert capabilities.engine == "oracle"
    assert capabilities.supports_point_in_time is True
    assert adapter.detect_version() == "23ai"
