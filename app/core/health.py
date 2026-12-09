"""Health rules for dump artifacts: size and SHA-256 checks."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.core.domain import HealthRules


@dataclass(frozen=True, slots=True)
class HealthIssue:
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class HealthReport:
    """Result of checking one artifact.

    ``ok`` is true only when there are no issues.
    """

    size_bytes: int
    sha256: str | None
    issues: tuple[HealthIssue, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return not self.issues

    def issue_codes(self) -> tuple[str, ...]:
        return tuple(issue.code for issue in self.issues)


def check_size(size_bytes: int, rules: HealthRules) -> list[HealthIssue]:
    """Return an issue when the artifact is smaller than the configured minimum."""
    if size_bytes < rules.minimum_size_bytes:
        return [
            HealthIssue(
                code="artifact_too_small",
                message=(
                    f"Artifact has {size_bytes} bytes; minimum is "
                    f"{rules.minimum_size_bytes} bytes."
                ),
            )
        ]
    return []


def check_checksum(
    actual_sha256: str | None,
    expected_sha256: str | None,
    rules: HealthRules,
) -> list[HealthIssue]:
    """Compare the stored checksum with the manifest checksum."""
    if expected_sha256 is None:
        if rules.require_checksum:
            return [HealthIssue(code="checksum_missing", message="Manifest has no SHA-256 value.")]
        return []
    if actual_sha256 is None:
        return [HealthIssue(code="checksum_missing", message="No SHA-256 value was computed.")]
    if actual_sha256.lower() != expected_sha256.lower():
        return [
            HealthIssue(
                code="checksum_mismatch",
                message=f"Expected SHA-256 {expected_sha256}, got {actual_sha256}.",
            )
        ]
    return []


def evaluate_artifact(
    *,
    size_bytes: int,
    sha256: str | None,
    expected_size_bytes: int | None,
    expected_sha256: str | None,
    rules: HealthRules,
) -> HealthReport:
    """Run every health check and collect the issues."""
    issues: list[HealthIssue] = []
    issues.extend(check_size(size_bytes, rules))
    if expected_size_bytes is not None and size_bytes != expected_size_bytes:
        issues.append(
            HealthIssue(
                code="size_mismatch",
                message=f"Expected {expected_size_bytes} bytes, got {size_bytes}.",
            )
        )
    issues.extend(check_checksum(sha256, expected_sha256, rules))
    return HealthReport(size_bytes=size_bytes, sha256=sha256, issues=tuple(issues))
