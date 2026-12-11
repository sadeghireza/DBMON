"""Oracle settings for one version, read from the environment.

Nothing here is hardcoded: every path, the Oracle DIRECTORY object, the local
dump path and the TNS admin directory come from the environment. The same
values feed the connect test, the fingerprint and the Data Pump command.

Environment names, with ``<VER>`` the version suffix (``19C``, ``21C``,
``23AI``):

``DBMON_ORACLE_HOME_<VER>``        ORACLE_HOME for the client binaries
``DBMON_ORACLE_EXPDP_PATH_<VER>``  exact path of expdp
``DBMON_ORACLE_EXP_PATH_<VER>``    exact path of the legacy exp tool
``DBMON_ORACLE_SQLPLUS_PATH_<VER>``exact path of sqlplus (optional)
``DBMON_ORACLE_TNS_ADMIN``         directory that holds tnsnames.ora
``DBMON_ORACLE_CONNECT_IDENTIFIER``tnsnames alias, when one is used
``DBMON_ORACLE_DIRECTORY_OBJECT``  Oracle DIRECTORY name, default DATA_PUMP_DIR
``DBMON_ORACLE_DUMP_PATH``         local path of that DIRECTORY object
``DBMON_ORACLE_OWNERS``            comma list of schemas, empty means a full export
``DBMON_ORACLE_COMPRESSION``       empty, BASIC or ALL
``DBMON_ORACLE_SAMPLE_ROWS``       rows per table in the fingerprint sample
``DBMON_ORACLE_ALLOW_SYSDBA``      1 permits a SYSDBA account on purpose
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.adapters.tools import version_key

DEFAULT_DIRECTORY = "DATA_PUMP_DIR"
DEFAULT_SAMPLE_ROWS = 50


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _owners(value: str | None) -> tuple[str, ...]:
    return tuple(part.strip().upper() for part in (value or "").split(",") if part.strip())


@dataclass(frozen=True, slots=True)
class OracleConfig:
    """Resolved Oracle settings for one version."""

    version: str
    oracle_home: str = ""
    bin_dir: str = ""
    expdp: str = ""
    impdp: str = ""
    exp: str = ""
    sqlplus: str = ""
    tns_admin: str = ""
    connect_identifier: str = ""
    directory_object: str = DEFAULT_DIRECTORY
    dump_path: str = ""
    owners: tuple[str, ...] = ()
    compression: str = ""
    sample_rows: int = DEFAULT_SAMPLE_ROWS
    allow_sysdba: bool = False
    environ: Mapping[str, str] = field(default_factory=dict)

    @property
    def tools(self) -> dict[str, str]:
        """Return the tools that exist, keyed by logical name."""
        found = {}
        for name in ("expdp", "impdp", "exp", "sqlplus"):
            path = getattr(self, name)
            if path:
                found[name] = path
        return found

    def child_env(self) -> dict[str, str]:
        """Return the environment for expdp, impdp and sqlplus.

        PATH gets the Oracle bin directory first, so a Data Pump run finds
        its own libraries. ORACLE_HOME and TNS_ADMIN go in only when set.
        """
        env: dict[str, str] = {}
        base_path = self.environ.get("PATH", os.defpath)
        if self.bin_dir:
            env["PATH"] = self.bin_dir + os.pathsep + base_path
        if self.oracle_home:
            env["ORACLE_HOME"] = self.oracle_home
        if self.tns_admin:
            env["TNS_ADMIN"] = self.tns_admin
        env["NLS_DATE_FORMAT"] = "YYYY-MM-DD HH24:MI:SS"
        env["NLS_LANG"] = self.environ.get("NLS_LANG", "AMERICAN_AMERICA.AL32UTF8")
        return env

    def connect_string(self, host: str, port: int, service: str) -> str:
        """Return the ezconnect string, or the tnsnames alias when set."""
        if self.connect_identifier:
            return self.connect_identifier
        return f"{host}:{port}/{service}"


def _find(
    name: str,
    env_name: str,
    env: Mapping[str, str],
    bin_dir: str,
) -> str:
    """Return an explicit path, then a path under bin_dir, then PATH."""
    explicit = (env.get(env_name) or "").strip()
    if explicit:
        return explicit
    if bin_dir:
        candidate = os.path.join(bin_dir, name)
        if os.path.isfile(candidate):
            return candidate
    return shutil.which(name, path=env.get("PATH") or os.defpath) or ""


def oracle_config(
    version: str, environ: Mapping[str, str] | None = None
) -> OracleConfig:
    """Read the Oracle settings for one version."""
    env = dict(os.environ if environ is None else environ)
    suffix = version_key(version)
    oracle_home = (env.get(f"DBMON_ORACLE_HOME_{suffix}") or "").strip()
    bin_dir = (env.get(f"DBMON_ORACLE_BIN_{suffix}") or "").strip()
    if not bin_dir and oracle_home:
        bin_dir = os.path.join(oracle_home, "bin")
    return OracleConfig(
        version=version,
        oracle_home=oracle_home,
        bin_dir=bin_dir,
        expdp=_find("expdp", f"DBMON_ORACLE_EXPDP_PATH_{suffix}", env, bin_dir),
        impdp=_find("impdp", f"DBMON_ORACLE_IMPDP_PATH_{suffix}", env, bin_dir),
        exp=_find("exp", f"DBMON_ORACLE_EXP_PATH_{suffix}", env, bin_dir),
        sqlplus=_find("sqlplus", f"DBMON_ORACLE_SQLPLUS_PATH_{suffix}", env, bin_dir),
        tns_admin=(env.get("DBMON_ORACLE_TNS_ADMIN") or "").strip(),
        connect_identifier=(env.get("DBMON_ORACLE_CONNECT_IDENTIFIER") or "").strip(),
        directory_object=(
            env.get("DBMON_ORACLE_DIRECTORY_OBJECT") or DEFAULT_DIRECTORY
        ).strip(),
        dump_path=(env.get("DBMON_ORACLE_DUMP_PATH") or "").strip(),
        owners=_owners(env.get("DBMON_ORACLE_OWNERS")),
        compression=(env.get("DBMON_ORACLE_COMPRESSION") or "").strip().upper(),
        sample_rows=_sample_rows(env.get("DBMON_ORACLE_SAMPLE_ROWS")),
        allow_sysdba=_flag(env.get("DBMON_ORACLE_ALLOW_SYSDBA")),
        environ=env,
    )


def _sample_rows(value: str | None) -> int:
    try:
        rows = int((value or "").strip() or DEFAULT_SAMPLE_ROWS)
    except ValueError:
        return DEFAULT_SAMPLE_ROWS
    return max(1, min(rows, 1000))


__all__ = ["DEFAULT_DIRECTORY", "DEFAULT_SAMPLE_ROWS", "OracleConfig", "oracle_config"]
