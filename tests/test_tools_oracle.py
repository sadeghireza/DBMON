"""Version-specific tool discovery and the Oracle adapter basics."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.adapters.oracle import OracleAdapter
from app.adapters.oracle_config import oracle_config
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


def test_config_resolves_paths_from_one_home_directory() -> None:
    config = oracle_config(
        "19c",
        {
            "DBMON_ORACLE_HOME_19C": "/opt/oracle/19c",
            "DBMON_ORACLE_DUMP_PATH": "/u01/dpump",
            "PATH": "/usr/bin",
        },
    )
    assert config.bin_dir == "/opt/oracle/19c/bin"
    assert config.dump_path == "/u01/dpump"
    assert config.connect_string("db1", 1521, "ORCL") == "db1:1521/ORCL"


def test_tns_alias_wins_when_it_is_configured() -> None:
    config = oracle_config(
        "19c",
        {"DBMON_ORACLE_CONNECT_IDENTIFIER": "ORCL_ALIAS", "PATH": "/usr/bin"},
    )
    assert config.connect_string("db1", 1521, "ORCL") == "ORCL_ALIAS"


def test_oracle_capabilities_are_reported(tmp_path: Path) -> None:
    adapter = OracleAdapter(
        FakeCommandRunner(),
        "23ai",
        config=oracle_config("23ai", {"PATH": "/usr/bin"}),
    )
    capabilities = adapter.capabilities()
    assert capabilities.engine == "oracle"
    assert capabilities.output_format == "datapump"
    assert capabilities.supports_point_in_time is False
    assert capabilities.supports_parallel_restore is True
    assert adapter.detect_version() == "23ai"
