"""Write and read the artifact manifest in any destination.

A manifest is uploaded through the same ``put`` as an artifact, so local,
SFTP and S3 destinations follow one code path. The manifest is written before
the artifact is verified, and every verification reads it back.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from app.adapters.base import StorageAdapter
from app.core.artifact_manifest import ArtifactManifest, manifest_name
from app.core.domain import StoredArtifact
from app.core.fingerprint import SourceFingerprint


def write_manifest(
    storage: StorageAdapter,
    manifest: ArtifactManifest,
    *,
    overwrite: bool = False,
) -> StoredArtifact:
    """Upload a manifest next to its artifact."""
    name = manifest_name(manifest.artifact_name)
    with tempfile.TemporaryDirectory(prefix="dbmon-manifest-write-") as raw:
        path = Path(raw) / name
        path.write_text(manifest.to_json(), encoding="utf-8")
        return storage.put(path, name, overwrite=overwrite)


def build_manifest(
    *,
    artifact_name: str,
    engine: str,
    engine_version: str,
    server_id: int,
    job_id: int,
    run_id: int,
    started_at,
    finished_at,
    size_bytes: int,
    sha256: str,
    destination: str,
    tool_version: str,
    fingerprint: SourceFingerprint | None = None,
) -> ArtifactManifest:
    """Build a manifest without a credential field."""
    return ArtifactManifest(
        artifact_name=artifact_name,
        engine=engine,
        engine_version=engine_version,
        server_id=server_id,
        job_id=job_id,
        run_id=run_id,
        started_at=started_at,
        finished_at=finished_at,
        size_bytes=size_bytes,
        sha256=sha256,
        destination=destination,
        tool_version=tool_version,
        fingerprint=fingerprint,
    )


__all__ = ["build_manifest", "write_manifest"]
