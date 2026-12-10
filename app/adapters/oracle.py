"""Oracle engine adapter stub.

Tool discovery works now. Backup, verify and restore raise
``NotImplementedError`` on purpose; piece 2 will add Data Pump and RMAN
support for 19c, 21c and 23ai.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from app.adapters.base import Capabilities, EngineAdapter, ProgressCallback, RestoreOutcome
from app.adapters.process import CommandRunner
from app.adapters.tools import oracle_tools
from app.core.domain import (
    BackupArtifact,
    DatabaseCredential,
    DatabaseServer,
    HealthRules,
    Toolchain,
)
from app.core.enums import Engine
from app.core.health import HealthReport
from app.services.backup_kinds import kinds_for_engine

NOT_IMPLEMENTED = "Oracle backup support arrives in piece 2 (Data Pump and RMAN)."


def discover_tools(
    version: str, environ: Mapping[str, str] | None = None
) -> Toolchain:
    """Find expdp and rman for this Oracle version."""
    env = os.environ if environ is None else environ
    return oracle_tools(version, env)


class OracleAdapter(EngineAdapter):
    """Interface-complete Oracle stub with working tool discovery."""

    engine = Engine.ORACLE.value

    def __init__(
        self,
        runner: CommandRunner,
        version: str,
        tools: Mapping[str, str] | None = None,
    ) -> None:
        self._runner = runner
        self._version = version
        self._tools = dict(tools or {})

    @classmethod
    def for_version(
        cls,
        runner: CommandRunner,
        version: str,
        environ: Mapping[str, str] | None = None,
    ) -> OracleAdapter:
        toolchain = discover_tools(version, environ)
        return cls(runner, version, toolchain.tools)

    def discover_tools(self) -> Toolchain:
        if not self._tools:
            return discover_tools(self._version)
        return Toolchain(engine=Engine.ORACLE, version=self._version, tools=self._tools)

    def detect_version(self) -> str:
        """Return the configured database version.

        The Data Pump client version comes from the database, not from the
        binary alone, so this waits for the real adapter in piece 2.
        """
        return self._version

    def backup_kinds(self):
        return kinds_for_engine(self.engine)

    def capabilities(self) -> Capabilities:
        return Capabilities(
            engine=self.engine,
            output_format="datapump",
            supports_streaming=False,
            supports_parallel_restore=True,
            supports_point_in_time=True,
            notes="Stub. expdp and rman tools are discovered but not used yet.",
        )

    def backup(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        progress: ProgressCallback | None = None,
    ) -> BackupArtifact:
        raise NotImplementedError(NOT_IMPLEMENTED)

    def verify(self, artifact: Path, rules: HealthRules) -> HealthReport:
        raise NotImplementedError(NOT_IMPLEMENTED)

    def restore(
        self,
        artifact: Path,
        target: DatabaseServer,
        credential: DatabaseCredential,
    ) -> RestoreOutcome:
        raise NotImplementedError(NOT_IMPLEMENTED)
