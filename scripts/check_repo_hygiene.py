#!/usr/bin/env python3
"""Fail when the working tree contains a secret or a real infrastructure host.

This is a lightweight check, not a replacement for a secret scanner. It runs
in CI and locally.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "backups",
    "work",
    "logs",
}
TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".toml",
    ".ini",
    ".cfg",
    ".yml",
    ".yaml",
    ".json",
    ".example",
    ".ts",
    ".tsx",
    ".css",
    ".html",
    ".service",
    ".conf",
    ".txt",
    ".sh",
}

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("api-key", re.compile(r"\bsk-[A-Za-z0-9]{32,}\b")),
    ("dbmon-key", re.compile(r"DBMON_SECRET_KEY\s*=\s*[A-Za-z0-9_\-]{20,}")),
)

IPV4_PATTERN = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
ALLOWED_IPS = {"127.0.0.1", "0.0.0.0", "255.255.255.255"}
DOC_IP_PREFIXES = ("192.0.2.", "198.51.100.", "203.0.113.")
HOSTNAME_LINE = re.compile(
    r"(?i)^\s*(?:export\s+)?(?:DBMON_LDAP_URL|DBMON_SMTP_HOST|LDAP_URL|SMTP_HOST)\s*=\s*(\S+)"
)
ALLOWED_HOST_SUFFIXES = ("example.com", "example.org", "example.net", "localhost")


def iter_files() -> list[Path]:
    try:
        output = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout
        paths = [ROOT / item for item in output.decode().split("\0") if item]
    except (subprocess.CalledProcessError, FileNotFoundError):
        paths = [path for path in ROOT.rglob("*") if path.is_file()]
    return [
        path
        for path in paths
        if path.is_file()
        and not any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts)
        and (path.suffix in TEXT_SUFFIXES or path.name.startswith(".env"))
        and path.resolve() != Path(__file__).resolve()
    ]


def _check_host(value: str) -> str | None:
    candidate = value.strip().strip("'\"")
    if not candidate:
        return None
    if "://" in candidate:
        parts = urlsplit(candidate)
        host = parts.hostname or ""
    else:
        host = candidate.split("/")[0].split(":")[0]
    if not host or host in ALLOWED_IPS:
        return None
    if host.endswith(ALLOWED_HOST_SUFFIXES):
        return None
    return f"non-example hostname {host!r}"


def scan_text(text: str) -> list[tuple[int, str, str]]:
    findings: list[tuple[int, str, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for name, pattern in SECRET_PATTERNS:
            if pattern.search(line):
                findings.append((number, "secret", name))
        for match in IPV4_PATTERN.finditer(line):
            address = match.group(0)
            if address in ALLOWED_IPS or address.startswith(DOC_IP_PREFIXES):
                continue
            findings.append((number, "host", f"IP address {address}"))
        host_match = HOSTNAME_LINE.match(line)
        if host_match:
            problem = _check_host(host_match.group(1))
            if problem:
                findings.append((number, "host", problem))
    return findings


def main() -> int:
    violations = 0
    for path in iter_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line, kind, detail in scan_text(text):
            print(f"{path.relative_to(ROOT)}:{line}: {kind}: {detail}")
            violations += 1
    if violations:
        print(f"Hygiene check failed with {violations} finding(s).")
        return 1
    print("Hygiene check passed: no secrets or infrastructure hostnames found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
