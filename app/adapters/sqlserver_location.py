"""The SQL Server backup folder check: T-SQL text and plain parsing.

The check runs on the server through ``sqlcmd`` and answers three questions:

1. does the folder exist and is it a folder (``xp_fileexist``);
2. can the SQL Server service account write there (``xp_create_subdir`` on a
   small ``dbmon_probe`` subfolder; if that subfolder already exists, write
   access was proven by an earlier check);
3. how much free space is on that drive (``xp_fixeddrives``).

Every line comes back with a marker, so a sqlcmd message or a warning cannot
be mistaken for a result.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from app.adapters.base import LocationReport

FOLDER_TOKEN = "DBMON_FOLDER|"
WRITE_TOKEN = "DBMON_WRITE|"
DRIVE_TOKEN = "DBMON_DRIVE|"
PROBE_NAME = "dbmon_probe"
MIN_FREE_BYTES = 512 * 1024 * 1024
_DRIVE = re.compile(r"^([A-Za-z]):(?:\\|$)")
_BAD_CHARS = set('"<>|*?')


def normalize_folder(value: str) -> tuple[str, str]:
    """Return the folder without a trailing backslash, or a plain problem."""
    folder = (value or "").strip()
    if not folder:
        return "", (
            "A SQL Server job needs the backup folder on the server, for example "
            "D:\\Backups\\DBMON."
        )
    folder = folder.rstrip("\\") or folder
    if len(folder) > 240:
        return "", "The backup folder is too long, so use a shorter folder path."
    is_drive = bool(_DRIVE.match(folder))
    is_share = folder.startswith("\\\\")
    if not is_drive and not is_share:
        return "", (
            f"The backup folder {folder} is not an absolute Windows path, so use a "
            "drive path such as D:\\Backups\\DBMON or a share such as "
            "\\\\server\\share\\DBMON."
        )
    if any(character in _BAD_CHARS for character in folder):
        return "", (
            f"The backup folder {folder} has a character that Windows does not "
            'allow in a path, so remove it: " < > | * ?'
        )
    return folder, ""


def quote(value: str) -> str:
    """Escape a value for a T-SQL N'...' literal."""
    return value.replace("'", "''")


def file_path(folder: str, name: str) -> str:
    """Return one file path inside a folder."""
    return f"{folder}\\{name}"


def probe_folder(folder: str) -> str:
    return file_path(folder, PROBE_NAME)


def check_sql(folder: str) -> str:
    """Return one T-SQL script that prints the three check results."""
    probe = quote(probe_folder(folder))
    target = quote(folder)
    return (
        "SET NOCOUNT ON;\n"
        "DECLARE @exists int, @isdir int, @probe int, @probedir int;\n"
        f"EXEC master.dbo.xp_fileexist N'{target}', @exists OUTPUT, @isdir OUTPUT;\n"
        f"PRINT '{FOLDER_TOKEN}' + CONVERT(varchar(10), ISNULL(@exists, 0)) + '|' "
        "+ CONVERT(varchar(10), ISNULL(@isdir, 0));\n"
        f"EXEC master.dbo.xp_fileexist N'{probe}', @probe OUTPUT, @probedir OUTPUT;\n"
        "IF ISNULL(@probe, 0) = 0\n"
        "BEGIN\n"
        "  BEGIN TRY\n"
        f"    EXEC master.dbo.xp_create_subdir N'{probe}';\n"
        f"    PRINT '{WRITE_TOKEN}1|';\n"
        "  END TRY\n"
        "  BEGIN CATCH\n"
        f"    PRINT '{WRITE_TOKEN}0|' + REPLACE(ERROR_MESSAGE(), CHAR(10), ' ');\n"
        "  END CATCH\n"
        "END\n"
        f"ELSE PRINT '{WRITE_TOKEN}1|';\n"
        "CREATE TABLE #dbmon_drives (drive char(1), free_mb int);\n"
        "INSERT INTO #dbmon_drives EXEC master.dbo.xp_fixeddrives;\n"
        f"SELECT '{DRIVE_TOKEN}' + drive + '|' + CONVERT(varchar(20), free_mb) "
        "FROM #dbmon_drives;\n"
    )


@dataclass
class FolderState:
    """What the check script reported."""

    folder_seen: bool = False
    exists: bool = False
    is_directory: bool = False
    write_ok: bool = False
    write_error: str = ""
    drives: dict[str, int] = field(default_factory=dict)


def parse_check(text: str) -> FolderState:
    """Read the marker lines from sqlcmd output."""
    state = FolderState()
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(FOLDER_TOKEN):
            state.folder_seen = True
            parts = line[len(FOLDER_TOKEN) :].split("|")
            if len(parts) >= 2:
                state.exists = _int(parts[0]) == 1
                state.is_directory = _int(parts[1]) == 1
        elif line.startswith(WRITE_TOKEN):
            parts = line[len(WRITE_TOKEN) :].split("|", 1)
            state.write_ok = _int(parts[0]) == 1
            if len(parts) > 1:
                state.write_error = parts[1].strip()
        elif line.startswith(DRIVE_TOKEN):
            parts = line[len(DRIVE_TOKEN) :].split("|")
            if len(parts) >= 2 and parts[0]:
                state.drives[parts[0].strip().upper()] = _int(parts[1])
    return state


def _int(value: str) -> int:
    try:
        return int(value.strip())
    except (TypeError, ValueError):
        return 0


def free_bytes_for(folder: str, state: FolderState) -> int | None:
    """Return the free space of the drive that holds the folder, if reported."""
    match = _DRIVE.match(folder)
    if not match:
        return None
    megabytes = state.drives.get(match.group(1).upper())
    return None if megabytes is None else megabytes * 1024 * 1024


def human_bytes(value: int) -> str:
    """Return a short readable size for one sentence."""
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:.1f} {unit}" if unit != "B" else f"{int(amount)} B"
        amount /= 1024
    return f"{value} B"


def folder_report(
    folder: str,
    state: FolderState,
    *,
    min_free_bytes: int = MIN_FREE_BYTES,
) -> LocationReport:
    """Turn a folder state into one plain sentence."""
    free_bytes = free_bytes_for(folder, state)
    if not state.folder_seen:
        return LocationReport(
            ok=False,
            path=folder,
            message=(
                f"DBMON could not check the folder {folder}, so make sure the account "
                "can run master.dbo.xp_fileexist and try again."
            ),
        )
    if not state.exists:
        return LocationReport(
            ok=False,
            path=folder,
            message=(
                f"The folder {folder} does not exist on the SQL Server, so create it "
                "or pick another one."
            ),
        )
    if not state.is_directory:
        return LocationReport(
            ok=False,
            path=folder,
            message=(
                f"{folder} is a file, not a folder, so pick a folder for the backup "
                "files."
            ),
        )
    if not state.write_ok:
        detail = f" SQL Server said: {state.write_error}." if state.write_error else ""
        return LocationReport(
            ok=False,
            path=folder,
            free_bytes=free_bytes,
            message=(
                f"The SQL Server service account cannot write to {folder}, so give "
                f"that account write permission on the folder or pick another "
                f"one.{detail}"
            ),
        )
    if free_bytes is not None and free_bytes < min_free_bytes:
        return LocationReport(
            ok=False,
            path=folder,
            free_bytes=free_bytes,
            message=(
                f"The drive that holds {folder} has only {human_bytes(free_bytes)} "
                "free, so free some space or pick another folder."
            ),
        )
    space = (
        f" and the drive has {human_bytes(free_bytes)} free"
        if free_bytes is not None
        else ""
    )
    return LocationReport(
        ok=True,
        path=folder,
        free_bytes=free_bytes,
        message=(
            f"The folder {folder} exists, the SQL Server service account can write "
            f"to it{space}."
        ),
    )


def local_candidate(folder: str) -> Path:
    """Return the folder as a path on the DBMON host, for a shared mount."""
    return Path(folder)


__all__ = [
    "DRIVE_TOKEN",
    "FOLDER_TOKEN",
    "FolderState",
    "MIN_FREE_BYTES",
    "PROBE_NAME",
    "WRITE_TOKEN",
    "check_sql",
    "file_path",
    "folder_report",
    "free_bytes_for",
    "human_bytes",
    "local_candidate",
    "normalize_folder",
    "parse_check",
    "probe_folder",
    "quote",
]
