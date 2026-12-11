"""Where an Oracle Data Pump dump goes, and how DBMON checks it.

The DIRECTORY object name comes from the job. DBMON asks the database for
the OS path it points to (``ALL_DIRECTORIES``), asks whether the job account
can read and write it (``USER_TAB_PRIVS`` and ``ROLE_TAB_PRIVS``), then checks
the path on this host and reports free space.

Every failure message is one plain English sentence. No class name, no stack
trace and no password ever reaches the panel or the run record.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterable, Sequence
from pathlib import Path

from app.adapters.base import LocationReport

DIRECTORY_NAME = re.compile(r"^[A-Z][A-Z0-9_$#]{0,127}$")
REQUIRED_PRIVILEGES = ("READ", "WRITE")


def normalize_name(raw: str) -> tuple[str, str]:
    """Return the upper-case directory name, or a message when it is not valid."""
    name = (raw or "").strip().upper()
    if not name:
        return "", "The directory name is empty, so type the Oracle DIRECTORY name."
    if not DIRECTORY_NAME.match(name):
        return (
            name,
            f"The directory name {name} is not valid, so use letters, digits and "
            "underscores only.",
        )
    return name, ""


def directory_sql(name: str) -> str:
    """Return the ALL_DIRECTORIES lookup for one checked name."""
    return (
        "SELECT directory_path FROM all_directories "
        f"WHERE directory_name = '{name}'"
    )


def privilege_sql(view: str, name: str) -> str:
    """Return a privilege lookup for one view and one directory name."""
    return f"SELECT privilege FROM {view} WHERE table_name = '{name}'"


def granted_privileges(rows: Iterable[Sequence[object]]) -> set[str]:
    """Read the privilege names from USER_TAB_PRIVS or ROLE_TAB_PRIVS rows."""
    return {str(row[0]).strip().upper() for row in rows if row and row[0]}


def missing_privileges(granted: Iterable[str]) -> list[str]:
    """Return the needed privileges that the account does not have."""
    have = {value.upper() for value in granted}
    return [name for name in REQUIRED_PRIVILEGES if name not in have]


def human_bytes(value: int) -> str:
    """Return a short readable size."""
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def filesystem_report(name: str, path: str) -> LocationReport:
    """Check one reported OS path on this host and report free space."""
    if not path:
        return LocationReport(
            ok=False,
            message=(
                f"The directory {name} has no path in the database, so set its path "
                "with CREATE OR REPLACE DIRECTORY."
            ),
        )
    folder = Path(path)
    if not folder.is_dir():
        return LocationReport(
            ok=False,
            path=path,
            message=(
                f"The directory {name} points to {path}, but this path is not a "
                "directory on the DBMON host, so mount it here or point the "
                "directory at a shared path."
            ),
        )
    if not os.access(folder, os.W_OK):
        return LocationReport(
            ok=False,
            path=path,
            message=(
                f"The directory {name} points to {path}, but the DBMON user cannot "
                "write there, so fix the folder permissions."
            ),
        )
    free = shutil.disk_usage(folder).free
    return LocationReport(
        ok=True,
        path=path,
        free_bytes=free,
        message=(
            f"The directory {name} points to {path}, the account can read and write "
            f"it, and {human_bytes(free)} is free."
        ),
    )


__all__ = [
    "DIRECTORY_NAME",
    "REQUIRED_PRIVILEGES",
    "directory_sql",
    "filesystem_report",
    "granted_privileges",
    "human_bytes",
    "missing_privileges",
    "normalize_name",
    "privilege_sql",
]
