"""Artifact manifest format and validation tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.core.artifact_manifest import (
    ArtifactManifest,
    check_manifest,
    manifest_name,
)
from app.core.domain import HealthRules
from app.core.errors import ManifestError


def manifest() -> ArtifactManifest:
    moment = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
    return ArtifactManifest(
        artifact_name="nightly.dump",
        engine="postgresql",
        engine_version="16",
        server_id=1,
        job_id=2,
        run_id=3,
        started_at=moment,
        finished_at=moment,
        size_bytes=100,
        sha256="a" * 64,
        destination="local:./backups",
        tool_version="16.3",
    )


def test_manifest_json_round_trip() -> None:
    original = manifest()
    parsed = ArtifactManifest.from_json(original.to_json())
    assert parsed == original
    assert parsed.started_at.tzinfo is not None


def test_manifest_has_no_credential_field() -> None:
    data = manifest().to_dict()
    assert "password" not in data
    assert "credential" not in data
    assert "secret" not in data


def test_manifest_name_is_a_sidecar() -> None:
    assert manifest_name("nightly.dump") == "nightly.dump.dbmon.json"


def test_wrong_artifact_name_is_an_issue() -> None:
    issues = check_manifest(
        manifest(),
        artifact_name="other.dump",
        size_bytes=100,
        sha256="a" * 64,
        rules=HealthRules(minimum_size_bytes=1),
    )
    assert [issue.code for issue in issues] == ["artifact_name_mismatch"]


def test_bad_hash_is_an_issue() -> None:
    issues = check_manifest(
        manifest(),
        artifact_name="nightly.dump",
        size_bytes=100,
        sha256="b" * 64,
        rules=HealthRules(minimum_size_bytes=1),
    )
    assert [issue.code for issue in issues] == ["checksum_mismatch"]


def test_unknown_format_version_is_an_issue() -> None:
    from dataclasses import replace

    issues = check_manifest(
        replace(manifest(), format_version=99),
        artifact_name="nightly.dump",
        size_bytes=100,
        sha256="a" * 64,
        rules=HealthRules(minimum_size_bytes=1),
    )
    assert "manifest_format" in [issue.code for issue in issues]


def test_broken_json_raises_a_manifest_error() -> None:
    with pytest.raises(ManifestError):
        ArtifactManifest.from_json("{not json")
