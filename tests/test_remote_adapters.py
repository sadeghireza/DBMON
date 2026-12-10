"""SFTP and S3 adapters against fake client objects. No network is used."""

from __future__ import annotations

import posixpath
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.storage.s3 import S3StorageAdapter
from app.adapters.storage.sftp import SftpStorageAdapter


class FakeAttr:
    def __init__(self, filename: str, size: int) -> None:
        self.filename = filename
        self.st_size = size
        self.st_mtime = 1767225600


class FakeSftp:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.directories: set[str] = set()
        self.closed = False

    def put(self, localpath: str, remotepath: str) -> object:
        self.files[remotepath] = Path(localpath).read_bytes()
        return None

    def get(self, remotepath: str, localpath: str) -> object:
        Path(localpath).write_bytes(self.files[remotepath])
        return None

    def stat(self, path: str) -> FakeAttr:
        if path not in self.files:
            raise FileNotFoundError(path)
        return FakeAttr(posixpath.basename(path), len(self.files[path]))

    def listdir_attr(self, path: str) -> list[FakeAttr]:
        return [
            FakeAttr(posixpath.basename(key), len(value))
            for key, value in self.files.items()
            if posixpath.dirname(key) == path
        ]

    def remove(self, path: str) -> None:
        self.files.pop(path, None)

    def mkdir(self, path: str) -> None:
        self.directories.add(path)

    def close(self) -> None:
        self.closed = True


def test_sftp_put_get_stat_list_delete(tmp_path: Path) -> None:
    client = FakeSftp()
    adapter = SftpStorageAdapter(
        host="sftp.example.com",
        remote_path="/backups",
        username="backup",
        password="not-a-real-password",
        client_factory=lambda: client,
        min_size_bytes=10,
    )
    source = tmp_path / "nightly.dump"
    source.write_bytes(b"PGDMP" + b"z" * 100)
    stored = adapter.put(source, "nightly.dump")

    assert client.files["/backups/nightly.dump"] == source.read_bytes()
    assert "not-a-real-password" not in repr(adapter)
    assert stored.artifact_path == "sftp://sftp.example.com:22/backups/nightly.dump"
    assert adapter.exists("nightly.dump")
    assert not adapter.exists("missing.dump")
    assert adapter.stat("nightly.dump").size_bytes == source.stat().st_size
    assert adapter.stat("nightly.dump").modified_at.tzinfo is not None
    restored = adapter.get("nightly.dump", tmp_path / "restored.dump")
    assert restored.read_bytes() == source.read_bytes()
    assert adapter.list() == ["nightly.dump"]
    adapter.delete("nightly.dump")
    assert not adapter.exists("nightly.dump")


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def upload_file(self, filename: str, bucket: str, key: str) -> object:
        self.objects[key] = Path(filename).read_bytes()
        return None

    def download_file(self, bucket: str, key: str, filename: str) -> object:
        Path(filename).write_bytes(self.objects[key])
        return None

    def head_object(self, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise FileNotFoundError(Key)
        return {
            "ContentLength": len(self.objects[Key]),
            "LastModified": datetime(2026, 1, 1, tzinfo=UTC),
        }

    def list_objects_v2(self, **kwargs: object) -> dict:
        prefix = str(kwargs.get("Prefix", ""))
        return {
            "Contents": [{"Key": key} for key in self.objects if key.startswith(prefix)],
            "IsTruncated": False,
        }

    def delete_object(self, Bucket: str, Key: str) -> object:  # noqa: N803
        self.objects.pop(Key, None)
        return None


def test_s3_put_get_stat_list_delete(tmp_path: Path) -> None:
    client = FakeS3()
    adapter = S3StorageAdapter(
        bucket="dbmon-backups",
        prefix="nightly",
        endpoint_url="http://127.0.0.1:9000",
        access_key_id="test-access-key",
        secret_access_key="test-secret-value",
        client_factory=lambda: client,
        min_size_bytes=10,
    )
    source = tmp_path / "nightly.dump"
    source.write_bytes(b"PGDMP" + b"q" * 200)
    stored = adapter.put(source, "nightly.dump")

    assert client.objects["nightly/nightly.dump"] == source.read_bytes()
    assert "test-secret-value" not in repr(adapter)
    assert stored.artifact_path == "s3://dbmon-backups/nightly/nightly.dump"
    assert adapter.exists("nightly.dump")
    assert not adapter.exists("missing.dump")
    assert adapter.stat("nightly.dump").size_bytes == source.stat().st_size
    restored = adapter.get("nightly.dump", tmp_path / "restored.dump")
    assert restored.read_bytes() == source.read_bytes()
    assert adapter.list() == ["nightly.dump"]
    adapter.delete("nightly.dump")
    assert not adapter.exists("nightly.dump")
    assert client.objects == {}
