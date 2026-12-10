"""Local storage interface and manifest verification tests."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from app.adapters.hashing import sha256_file
from app.adapters.storage.local import LocalStorageAdapter
from app.core.artifact_manifest import manifest_name
from app.core.domain import BackupArtifact
from app.core.errors import ArtifactNotFound, ArtifactTooSmall, StorageError

from tests.conftest import write_test_manifest


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorageAdapter:
    return LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)


def test_put_get_and_stat_round_trip(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    stored = storage.put(sample_artifact.path, "nightly.dump")
    assert stored.size_bytes == sample_artifact.size_bytes
    assert stored.sha256 == sample_artifact.sha256
    restored = storage.get("nightly.dump", sample_artifact.path.parent / "restored.dump")
    assert restored.read_bytes() == sample_artifact.path.read_bytes()
    info = storage.stat("nightly.dump")
    assert info.size_bytes == sample_artifact.size_bytes
    assert info.modified_at.tzinfo is not None


def test_exists_list_and_delete(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    storage.put(sample_artifact.path, "nightly.dump")
    write_test_manifest(
        storage,
        "nightly.dump",
        size_bytes=sample_artifact.size_bytes,
        sha256=sample_artifact.sha256,
    )
    assert storage.exists("nightly.dump")
    assert storage.list() == ["nightly.dump"]
    storage.delete("nightly.dump")
    assert not storage.exists("nightly.dump")
    assert not (storage.root / manifest_name("nightly.dump")).exists()
    assert not storage.exists(manifest_name("nightly.dump"))


def test_store_still_rejects_a_small_artifact(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    small = replace(sample_artifact, size_bytes=10)
    with pytest.raises(ArtifactTooSmall):
        storage.store(small, "small.dump")
    assert not (storage.root / "small.dump").exists()


def test_put_rejects_path_traversal(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    with pytest.raises(StorageError):
        storage.put(sample_artifact.path, "../escape.dump")


def test_verify_missing_artifact_raises(storage: LocalStorageAdapter) -> None:
    with pytest.raises(ArtifactNotFound):
        storage.verify("missing.dump")


def test_manifest_is_written_beside_the_artifact(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    storage.put(sample_artifact.path, "nightly.dump")
    manifest = write_test_manifest(
        storage,
        "nightly.dump",
        size_bytes=sample_artifact.size_bytes,
        sha256=sample_artifact.sha256,
    )
    path = storage.root / manifest_name("nightly.dump")
    data = json.loads(path.read_text())
    assert data["artifact_name"] == "nightly.dump"
    assert data["sha256"] == sample_artifact.sha256
    assert data["format_version"] == 1
    assert data["destination"] == storage.target
    assert manifest.artifact_name == "nightly.dump"
    assert storage.read_manifest("nightly.dump") == manifest


def test_verify_passes_when_size_and_hash_match(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    with_artifact = storage.put(sample_artifact.path, "nightly.dump")
    write_test_manifest(
        storage,
        "nightly.dump",
        size_bytes=with_artifact.size_bytes,
        sha256=with_artifact.sha256,
    )
    report = storage.verify("nightly.dump")
    assert report.ok
    assert report.sha256 == sample_artifact.sha256


def test_missing_manifest_is_not_healthy(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    storage.put(sample_artifact.path, "nightly.dump")
    report = storage.verify("nightly.dump")
    assert not report.ok
    assert "manifest_missing" in report.issue_codes()


def test_wrong_artifact_name_is_not_healthy(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    stored = storage.put(sample_artifact.path, "nightly.dump")
    write_test_manifest(
        storage,
        "nightly.dump",
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
    )
    manifest_path = storage.root / manifest_name("nightly.dump")
    data = json.loads(manifest_path.read_text())
    data["artifact_name"] = "other.dump"
    manifest_path.write_text(json.dumps(data))
    report = storage.verify("nightly.dump")
    assert not report.ok
    assert "artifact_name_mismatch" in report.issue_codes()


def test_bad_hash_is_not_healthy(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    stored = storage.put(sample_artifact.path, "nightly.dump")
    write_test_manifest(
        storage,
        "nightly.dump",
        size_bytes=stored.size_bytes,
        sha256="0" * 64,
    )
    report = storage.verify("nightly.dump")
    assert not report.ok
    assert "checksum_mismatch" in report.issue_codes()


def test_unparsable_manifest_is_not_healthy(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    storage.put(sample_artifact.path, "nightly.dump")
    (storage.root / manifest_name("nightly.dump")).write_text("{not json")
    report = storage.verify("nightly.dump")
    assert not report.ok
    assert "manifest_unreadable" in report.issue_codes()


def test_same_size_different_bytes_are_detected(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    stored = storage.put(sample_artifact.path, "nightly.dump")
    write_test_manifest(
        storage,
        "nightly.dump",
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
    )
    original = Path(stored.artifact_path).read_bytes()
    Path(stored.artifact_path).write_bytes(b"X" * len(original))
    report = storage.verify("nightly.dump")
    assert not report.ok
    assert "checksum_mismatch" in report.issue_codes()
    assert sha256_file(Path(stored.artifact_path)) == report.sha256
