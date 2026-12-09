"""Local storage, manifest and stub adapter tests."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from app.adapters.storage.local import LocalStorageAdapter
from app.adapters.storage.s3 import S3StorageAdapter
from app.adapters.storage.sftp import SftpStorageAdapter
from app.core.domain import BackupArtifact
from app.core.errors import ArtifactNotFound, ArtifactTooSmall, ChecksumMismatch, StorageError


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorageAdapter:
    return LocalStorageAdapter(tmp_path / "backups", min_size_bytes=100)


def test_store_writes_artifact_and_manifest(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    stored = storage.store(sample_artifact, "nightly.dump")
    assert Path(stored.artifact_path).read_bytes() == sample_artifact.path.read_bytes()
    assert Path(stored.manifest_path).is_file()
    manifest = json.loads(Path(stored.manifest_path).read_text())
    assert manifest["sha256"] == sample_artifact.sha256
    assert manifest["size_bytes"] == sample_artifact.size_bytes
    assert manifest["artifact"] == "nightly.dump"
    assert manifest["database"] == "appdb"


def test_stored_artifact_passes_verification(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    storage.store(sample_artifact, "nightly.dump")
    report = storage.verify("nightly.dump")
    assert report.ok
    assert report.sha256 == sample_artifact.sha256
    assert report.size_bytes == sample_artifact.size_bytes


def test_checksum_mismatch_is_detected(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    stored = storage.store(sample_artifact, "nightly.dump")
    Path(stored.artifact_path).write_bytes(b"corrupted content")
    report = storage.verify("nightly.dump")
    assert not report.ok
    assert "checksum_mismatch" in report.issue_codes()


def test_size_mismatch_is_detected(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    stored = storage.store(sample_artifact, "nightly.dump")
    manifest_path = Path(stored.manifest_path)
    manifest = json.loads(manifest_path.read_text())
    manifest["size_bytes"] += 1
    manifest_path.write_text(json.dumps(manifest))
    report = storage.verify("nightly.dump")
    assert not report.ok
    assert "size_mismatch" in report.issue_codes()


def test_too_small_artifact_is_not_stored(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    small = replace(sample_artifact, size_bytes=10)
    with pytest.raises(ArtifactTooSmall):
        storage.store(small, "small.dump")
    assert not (storage.root / "small.dump").exists()


def test_store_rejects_checksum_before_copy(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    wrong = replace(sample_artifact, sha256="0" * 64)
    with pytest.raises(ChecksumMismatch):
        storage.store(wrong, "wrong.dump")
    assert not (storage.root / "wrong.dump").exists()
    assert not (storage.root / "wrong.dump.partial").exists()


def test_store_rejects_path_traversal(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    with pytest.raises(StorageError):
        storage.store(sample_artifact, "../escape.dump")


def test_verify_missing_artifact_raises(storage: LocalStorageAdapter) -> None:
    with pytest.raises(ArtifactNotFound):
        storage.verify("missing.dump")


def test_delete_removes_artifact_and_manifest(
    storage: LocalStorageAdapter, sample_artifact: BackupArtifact
) -> None:
    stored = storage.store(sample_artifact, "nightly.dump")
    assert storage.exists("nightly.dump")
    storage.delete("nightly.dump")
    assert not storage.exists("nightly.dump")
    assert not Path(stored.manifest_path).exists()


def test_sftp_adapter_is_an_explicit_stub() -> None:
    adapter = SftpStorageAdapter(host="sftp.example.com", remote_path="/backups")
    with pytest.raises(NotImplementedError):
        adapter.store(None, "x.dump")  # type: ignore[arg-type]


def test_s3_adapter_is_an_explicit_stub() -> None:
    adapter = S3StorageAdapter(bucket="dbmon-backups")
    with pytest.raises(NotImplementedError):
        adapter.verify("x.dump")
