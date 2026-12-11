"""The MongoDB dump folder check.

``mongodump`` runs on the DBMON host and writes the archive there, so the
folder is a local path. The check answers four questions: it exists, it is a
folder, DBMON can write there, and the free space is enough. Every failure is
one plain English sentence.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from app.adapters.base import LocationReport

MIN_FREE_BYTES = 512 * 1024 * 1024


def normalize_folder(value: str) -> tuple[str, str]:
    """Return the folder without a trailing slash, or a plain problem."""
    folder = (value or "").strip()
    if not folder:
        return "", (
            "A MongoDB job needs the folder for its dump files, for example "
            "/var/backups/dbmon."
        )
    if len(folder) > 1000:
        return "", "The dump folder is too long, so use a shorter path."
    if not os.path.isabs(folder):
        return "", (
            f"The dump folder {folder} is not an absolute path, so use a full path "
            "such as /var/backups/dbmon."
        )
    return folder.rstrip("/") or "/", ""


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
    *,
    min_free_bytes: int = MIN_FREE_BYTES,
) -> LocationReport:
    """Check one local folder and return one plain sentence."""
    path = Path(folder)
    if not path.exists():
        return LocationReport(
            ok=False,
            path=folder,
            message=(
                f"The dump folder {folder} does not exist on the DBMON host, so "
                "create it or pick another one."
            ),
        )
    if not path.is_dir():
        return LocationReport(
            ok=False,
            path=folder,
            message=(
                f"{folder} is a file, not a folder, so pick a folder for the dump "
                "files."
            ),
        )
    try:
        usage = shutil.disk_usage(folder)
    except OSError:
        usage = None
    free_bytes = usage.free if usage is not None else None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix="dbmon-write-", delete=True):
            pass
    except OSError:
        return LocationReport(
            ok=False,
            path=folder,
            free_bytes=free_bytes,
            message=(
                f"DBMON cannot write to {folder}, so give the DBMON user write "
                "permission on the folder or pick another one."
            ),
        )
    if free_bytes is not None and free_bytes < min_free_bytes:
        return LocationReport(
            ok=False,
            path=folder,
            free_bytes=free_bytes,
            message=(
                f"The disk that holds {folder} has only {human_bytes(free_bytes)} "
                "free, so free some space or pick another folder."
            ),
        )
    space = (
        f" and the disk has {human_bytes(free_bytes)} free"
        if free_bytes is not None
        else ""
    )
    return LocationReport(
        ok=True,
        path=folder,
        free_bytes=free_bytes,
        message=f"The folder {folder} exists and DBMON can write to it{space}.",
    )


__all__ = [
    "MIN_FREE_BYTES",
    "folder_report",
    "human_bytes",
    "normalize_folder",
]
