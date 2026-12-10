"""Tool discovery for each database engine version.

DBMON never relies on a ``latest`` symlink. Each engine version has its own
environment variable and therefore its own tool path, for example
``DBMON_PG_DUMP_PATH_16=/usr/lib/postgresql/16/bin/pg_dump``.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable, Mapping

from app.core.domain import Engine, Toolchain
from app.core.errors import ToolNotFoundError

Which = Callable[[str], str | None]


def version_key(version: str) -> str:
    """Turn a version label into an environment variable suffix.

    ``"16"`` -> ``"16"``, ``"19c"`` -> ``"19C"``, ``"23ai"`` -> ``"23AI"``.
    """
    return re.sub(r"[^0-9A-Za-z]", "", version).upper()


def _resolve(
    tool: str,
    env_name: str,
    version: str,
    env: Mapping[str, str],
    which: Which,
) -> str:
    path = env.get(env_name) or which(tool)
    if not path:
        raise ToolNotFoundError(tool, version)
    return path


def pg_dump_path(
    version: str, env: Mapping[str, str] | None = None, which: Which = shutil.which
) -> str:
    """Return the pg_dump binary for one PostgreSQL major version."""
    environment = os.environ if env is None else env
    return _resolve(
        "pg_dump", f"DBMON_PG_DUMP_PATH_{version_key(version)}", version, environment, which
    )


def pg_restore_path(
    version: str, env: Mapping[str, str] | None = None, which: Which = shutil.which
) -> str:
    """Return the pg_restore binary for one PostgreSQL major version."""
    environment = os.environ if env is None else env
    return _resolve(
        "pg_restore",
        f"DBMON_PG_RESTORE_PATH_{version_key(version)}",
        version,
        environment,
        which,
    )


def psql_path(
    version: str, env: Mapping[str, str] | None = None, which: Which = shutil.which
) -> str | None:
    """Return the psql binary for one version, or None when it is not set."""
    environment = os.environ if env is None else env
    return environment.get(f"DBMON_PSQL_PATH_{version_key(version)}")


def oracle_tools(
    version: str,
    env: Mapping[str, str] | None = None,
    which: Which = shutil.which,
) -> Toolchain:
    """Find expdp and rman for one Oracle version.

    A missing tool is omitted from the result. At least one tool must exist.
    """
    environment = os.environ if env is None else env
    suffix = version_key(version)
    tools: dict[str, str] = {}
    for tool, variable in (
        ("expdp", f"DBMON_ORACLE_EXPDP_PATH_{suffix}"),
        ("rman", f"DBMON_ORACLE_RMAN_PATH_{suffix}"),
    ):
        path = environment.get(variable) or which(tool)
        if path:
            tools[tool] = path
    if not tools:
        raise ToolNotFoundError("expdp or rman", version)
    return Toolchain(engine=Engine.ORACLE, version=version, tools=tools)


__all__ = [
    "oracle_tools",
    "pg_dump_path",
    "pg_restore_path",
    "psql_path",
    "version_key",
]
