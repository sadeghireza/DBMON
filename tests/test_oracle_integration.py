"""Optional test against a real Oracle server.

Set all of these to run it:
  DBMON_TEST_ORACLE_DSN       host:port/service_name
  DBMON_TEST_ORACLE_USER      a least-privilege account
  DBMON_TEST_ORACLE_PASSWORD
  DBMON_TEST_ORACLE_VERSION   optional, default 19c

The test needs ``python-oracledb`` in thin mode. It reads only: one connect
test, one version detection and one fingerprint. It never runs expdp and it
never writes to the database.
"""

from __future__ import annotations

import os

import pytest
from app.adapters.oracle import OracleAdapter
from app.adapters.oracle_config import oracle_config
from app.adapters.process import SubprocessCommandRunner
from app.core.domain import DatabaseCredential, DatabaseServer
from app.core.enums import Engine


def _server(dsn: str, version: str) -> DatabaseServer:
    host, rest = dsn.split(":", 1)
    port_text, service = rest.split("/", 1)
    return DatabaseServer(
        name="oracle-integration",
        engine=Engine.ORACLE,
        version=version,
        host=host,
        port=int(port_text),
        database=service,
    )


@pytest.mark.integration
def test_connect_and_fingerprint_against_real_oracle() -> None:
    dsn = os.environ.get("DBMON_TEST_ORACLE_DSN", "")
    user = os.environ.get("DBMON_TEST_ORACLE_USER", "")
    password = os.environ.get("DBMON_TEST_ORACLE_PASSWORD", "")
    if not (dsn and user and password):
        pytest.skip("No Oracle test database settings in the environment.")
    pytest.importorskip("oracledb")
    version = os.environ.get("DBMON_TEST_ORACLE_VERSION", "19c")
    config = oracle_config(version)
    adapter = OracleAdapter(
        SubprocessCommandRunner(),
        version,
        config=config,
        command_timeout_seconds=120,
    )
    server = _server(dsn, version)
    credential = DatabaseCredential(username=user, password=password)
    banner = adapter.connect_test(server, credential)
    assert "Oracle" in banner
    assert adapter.detected_version
    fingerprint = adapter.fingerprint(server, credential)
    assert fingerprint.objects
