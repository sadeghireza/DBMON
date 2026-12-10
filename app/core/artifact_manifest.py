"""The JSON sidecar that proves what one stored artifact contains.

Every stored artifact has one manifest named `<artifact>.dbmon.json`. The
manifest is written before the artifact counts as healthy and is read back on
every verification.

The manifest never holds a credential. It holds only values that are safe to
show in a report: names, ids, sizes, hashes, versions and UTC times.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.domain import HealthRules
from app.core.errors import ManifestError
from app.core.fingerprint import SourceFingerprint
from app.core.health import HealthIssue

MANIFEST_SUFFIX = ".dbmon.json"
FORMAT_VERSION = 1
REQUIRED_KEYS = (
    "format_version",
    "artifact_name",
    "engine",
    "engine_version",
    "server_id",
    "job_id",
    "run_id",
    "started_at",
    "finished_at",
    "size_bytes",
    "sha256",
    "destination",
    "tool_version",
)


def manifest_name(artifact_name: str) -> str:
    """Return the manifest file name for one artifact."""
    return f"{artifact_name}{MANIFEST_SUFFIX}"


def is_manifest_name(name: str) -> bool:
    """Return true when a storage key is a manifest, not an artifact."""
    return name.endswith(MANIFEST_SUFFIX)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ArtifactManifest:
    """What one stored artifact is, and how to check it."""

    artifact_name: str
    engine: str
    engine_version: str
    server_id: int
    job_id: int
    run_id: int
    started_at: datetime
    finished_at: datetime
    size_bytes: int
    sha256: str
    destination: str
    tool_version: str
    format_version: int = FORMAT_VERSION
    fingerprint: SourceFingerprint | None = None
    restore_test: dict[str, object] | None = None

    def to_dict(self) -> dict[str, object]:
        """Return the JSON-ready form. Times are UTC ISO-8601 strings."""
        return {
            "format_version": self.format_version,
            "artifact_name": self.artifact_name,
            "engine": self.engine,
            "engine_version": self.engine_version,
            "server_id": self.server_id,
            "job_id": self.job_id,
            "run_id": self.run_id,
            "started_at": _as_utc(self.started_at).isoformat(),
            "finished_at": _as_utc(self.finished_at).isoformat(),
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "destination": self.destination,
            "tool_version": self.tool_version,
            "fingerprint": self.fingerprint.to_dict() if self.fingerprint else None,
            "restore_test": self.restore_test,
        }

    def to_json(self) -> str:
        """Return pretty JSON with a trailing newline."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_dict(cls, data: object) -> ArtifactManifest:
        """Build a manifest from parsed JSON, or raise ``ManifestError``."""
        if not isinstance(data, dict):
            raise ManifestError("Manifest is not a JSON object.")
        missing = [key for key in REQUIRED_KEYS if key not in data]
        if missing:
            raise ManifestError(f"Manifest is missing keys: {', '.join(missing)}")
        try:
            return cls(
                artifact_name=str(data["artifact_name"]),
                engine=str(data["engine"]),
                engine_version=str(data["engine_version"]),
                server_id=int(data["server_id"]),  # type: ignore[arg-type]
                job_id=int(data["job_id"]),  # type: ignore[arg-type]
                run_id=int(data["run_id"]),  # type: ignore[arg-type]
                started_at=datetime.fromisoformat(str(data["started_at"])),
                finished_at=datetime.fromisoformat(str(data["finished_at"])),
                size_bytes=int(data["size_bytes"]),  # type: ignore[arg-type]
                sha256=str(data["sha256"]),
                destination=str(data["destination"]),
                tool_version=str(data["tool_version"]),
                format_version=int(data["format_version"]),  # type: ignore[arg-type]
                fingerprint=(
                    SourceFingerprint.from_dict(data["fingerprint"])
                    if data.get("fingerprint")
                    else None
                ),
                restore_test=(
                    dict(data["restore_test"])
                    if isinstance(data.get("restore_test"), dict)
                    else None
                ),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ManifestError(f"Manifest values are not usable: {exc}") from exc

    @classmethod
    def from_json(cls, text: str) -> ArtifactManifest:
        """Parse a manifest, or raise ``ManifestError``."""
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise ManifestError("Manifest is not valid JSON.") from exc
        return cls.from_dict(parsed)


def check_manifest(
    manifest: ArtifactManifest,
    *,
    artifact_name: str,
    size_bytes: int,
    sha256: str,
    rules: HealthRules,
) -> list[HealthIssue]:
    """Compare a manifest with the real file. Return every issue."""
    issues: list[HealthIssue] = []
    if manifest.format_version != FORMAT_VERSION:
        issues.append(
            HealthIssue(
                code="manifest_format",
                message=(
                    f"Manifest format {manifest.format_version} is not supported; "
                    f"expected {FORMAT_VERSION}."
                ),
            )
        )
    if manifest.artifact_name != artifact_name:
        issues.append(
            HealthIssue(
                code="artifact_name_mismatch",
                message=(
                    f"Manifest names {manifest.artifact_name!r}, "
                    f"but the file is {artifact_name!r}."
                ),
            )
        )
    if manifest.size_bytes != size_bytes:
        issues.append(
            HealthIssue(
                code="size_mismatch",
                message=f"Manifest says {manifest.size_bytes} bytes, file has {size_bytes}.",
            )
        )
    if rules.require_checksum and not manifest.sha256:
        issues.append(HealthIssue(code="checksum_missing", message="Manifest has no SHA-256."))
    elif manifest.sha256.lower() != sha256.lower():
        issues.append(
            HealthIssue(
                code="checksum_mismatch",
                message=f"Manifest SHA-256 {manifest.sha256}, file SHA-256 {sha256}.",
            )
        )
    return issues


__all__ = [
    "FORMAT_VERSION",
    "MANIFEST_SUFFIX",
    "ArtifactManifest",
    "check_manifest",
    "is_manifest_name",
    "manifest_name",
]
