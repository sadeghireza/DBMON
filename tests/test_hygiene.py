"""Repository hygiene check tests."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from scripts.check_repo_hygiene import scan_text


def test_repository_has_no_secrets_or_hostnames() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/check_repo_hygiene.py"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_scanner_detects_a_private_key_header() -> None:
    marker = "-----BEGIN " + "RSA PRIVATE KEY-----"
    assert any(kind == "secret" for _, kind, _ in scan_text(marker))


def test_scanner_detects_a_private_ip() -> None:
    address = ".".join(["10", "20", "30", "40"])
    findings = scan_text(f"host = {address}")
    assert any(kind == "host" for _, kind, _ in findings)


def test_scanner_detects_a_real_ldap_host() -> None:
    host = "ldap" + ".corp.invalid"
    findings = scan_text(f"DBMON_LDAP_URL=ldaps://{host}:636")
    assert any(kind == "host" for _, kind, _ in findings)


def test_scanner_accepts_example_hosts() -> None:
    assert scan_text("DBMON_LDAP_URL=ldaps://ldap.example.com:636") == []


def test_repository_root_exists() -> None:
    assert (Path(__file__).resolve().parents[1] / "pyproject.toml").is_file()
