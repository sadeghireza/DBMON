"""Build the Data Pump command, read its log and pack the dump files.

The password goes into a private parameter file, never into ``argv``. The
parameter file is deleted after the run and its content is never logged. Every
text that leaves this module for a log or an error message passes through
``redact`` first.

Data Pump writes its files on the database host, into an Oracle DIRECTORY
object. DBMON needs the local path of that object to read the log and to pack
the dump files, so ``DBMON_ORACLE_DUMP_PATH`` is required for a backup.
"""

from __future__ import annotations

import re
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

from app.core.domain import DatabaseCredential, DatabaseServer

PASSWORD_MASK = "******"
ORA_PATTERN = re.compile(r"ORA-\d{5}:?[^\r\n]*")
MASTER_PATTERN = re.compile(r'Master table "([^"]+)"\."([^"]+)"')
MASTER_SINGLE = re.compile(r'Master table "([^"]+)"')
ERROR_SUMMARY = re.compile(r"Job .* completed with \d+ error", re.IGNORECASE)
LOG_SUFFIX = ".log"


def redact(text: str, password: str) -> str:
    """Replace every copy of the password in one text."""
    if not password:
        return text
    cleaned = text.replace(password, PASSWORD_MASK)
    escaped = password.replace("/", "\\/")
    if escaped != password:
        cleaned = cleaned.replace(escaped, PASSWORD_MASK)
    return cleaned


def ora_errors(text: str) -> list[str]:
    """Return the distinct ORA- lines, in the order they appear."""
    seen: list[str] = []
    for match in ORA_PATTERN.finditer(text or ""):
        line = " ".join(match.group(0).split())
        if line and line not in seen:
            seen.append(line)
    return seen


def log_failed(text: str) -> bool:
    """Return true when the log reports an error, even with a zero exit code."""
    return bool(ora_errors(text)) or bool(ERROR_SUMMARY.search(text or ""))


def master_table(log_text: str) -> str:
    """Return the master table name from the expdp log, or an empty string."""
    match = MASTER_PATTERN.search(log_text or "")
    if match:
        return f"{match.group(1)}.{match.group(2)}"
    single = MASTER_SINGLE.search(log_text or "")
    return single.group(1) if single else ""


@dataclass(frozen=True, slots=True)
class DumpPlan:
    """Every Data Pump choice for one run."""

    client: str
    data_pump: bool
    prefix: str
    dump_files: tuple[str, ...]
    log_file: str
    directory_object: str
    dump_path: Path
    content: str = "ALL"
    parallel: int = 1
    compression: str = ""
    extra: tuple[str, ...] = field(default_factory=tuple)


def _quote(value: str) -> str:
    """Return one single-quoted parfile value."""
    return "'" + value.replace("'", "''") + "'"


def dump_names(prefix: str, *, parallel: int, data_pump: bool) -> tuple[tuple[str, ...], str]:
    """Return the dump file pattern and the log file name."""
    if not data_pump:
        return (f"{prefix}.dmp",), f"{prefix}{LOG_SUFFIX}"
    if parallel > 1:
        return (f"{prefix}_%U.dmp",), f"{prefix}{LOG_SUFFIX}"
    return (f"{prefix}.dmp",), f"{prefix}{LOG_SUFFIX}"


def build_parfile(
    plan: DumpPlan,
    server: DatabaseServer,
    credential: DatabaseCredential,
    *,
    connect: str,
    export_mode: str,
    owners: tuple[str, ...],
    logtime: bool,
    reuse_dumpfiles: bool,
    remap_schema: str = "",
    remap_tablespace: str = "",
) -> str:
    """Return the parameter file body for expdp/impdp/exp."""
    userid = f"{credential.username}/{credential.password}@{connect}"
    lines = [f"USERID={_quote(userid)}"]
    if plan.data_pump:
        lines.append(f"DIRECTORY={plan.directory_object}")
        lines.append(f"DUMPFILE={plan.dump_files[0]}")
        lines.append(f"LOGFILE={plan.log_file}")
        lines.append(f"CONTENT={plan.content}")
        lines.append(f"PARALLEL={max(1, plan.parallel)}")
        if logtime:
            lines.append("LOGTIME=ALL")
        lines.append("REUSE_DUMPFILES=" + ("YES" if reuse_dumpfiles else "NO"))
        if plan.compression:
            lines.append(f"COMPRESSION={plan.compression}")
    else:
        lines.append(f"FILE={plan.dump_path / plan.dump_files[0]}")
        lines.append(f"LOG={plan.dump_path / plan.log_file}")
    if remap_schema:
        lines.append(f"REMAP_SCHEMA={remap_schema}")
    if remap_tablespace:
        lines.append(f"REMAP_TABLESPACE={remap_tablespace}")
    if export_mode == "schemas" and owners:
        lines.append("SCHEMAS=" + ",".join(owners))
    else:
        lines.append("FULL=Y")
    lines.extend(plan.extra)
    return "\n".join(lines) + "\n"


def write_parfile(path: Path, body: str) -> Path:
    """Write the parameter file with owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = path.open("w", encoding="utf-8")
    try:
        descriptor.write(body)
    finally:
        descriptor.close()
    path.chmod(0o600)
    return path


def find_dump_files(dump_path: Path, prefix: str) -> list[Path]:
    """Return the dump files that this run created, sorted by name."""
    if not dump_path.is_dir():
        return []
    found = [
        entry
        for entry in dump_path.iterdir()
        if entry.is_file() and entry.name.startswith(prefix) and entry.suffix.lower() == ".dmp"
    ]
    return sorted(found, key=lambda entry: entry.name)


def find_log_file(dump_path: Path, name: str) -> Path | None:
    """Return the expdp log file when it exists."""
    candidate = dump_path / name
    return candidate if candidate.is_file() else None


def file_bytes(files: list[Path]) -> int:
    """Return the total byte count of a list of files."""
    return sum(entry.stat().st_size for entry in files)


def pack_archive(target: Path, files: list[Path], log_file: Path | None) -> Path:
    """Pack the dump files and the log into one gzip archive."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(target, "w:gz") as archive:
        for entry in files:
            archive.add(entry, arcname=entry.name)
        if log_file is not None:
            archive.add(log_file, arcname=log_file.name)
    return target


def archive_summary(files: list[Path], log_file: Path | None) -> dict[str, object]:
    """Return the file list and byte counts for the run record."""
    return {
        "dump_files": [
            {"name": entry.name, "bytes": entry.stat().st_size} for entry in files
        ],
        "log_file": log_file.name if log_file else "",
        "log_bytes": log_file.stat().st_size if log_file else 0,
    }


__all__ = [
    "DumpPlan",
    "PASSWORD_MASK",
    "archive_summary",
    "build_parfile",
    "dump_names",
    "file_bytes",
    "find_dump_files",
    "find_log_file",
    "log_failed",
    "master_table",
    "ora_errors",
    "pack_archive",
    "redact",
    "write_parfile",
]
