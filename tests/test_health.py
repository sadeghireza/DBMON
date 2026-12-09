"""Health rule tests."""

from __future__ import annotations

from app.core.domain import HealthRules
from app.core.health import evaluate_artifact


def test_healthy_artifact_has_no_issues() -> None:
    report = evaluate_artifact(
        size_bytes=2048,
        sha256="a" * 64,
        expected_size_bytes=2048,
        expected_sha256="a" * 64,
        rules=HealthRules(minimum_size_bytes=100),
    )
    assert report.ok
    assert report.issue_codes() == ()


def test_small_artifact_reports_one_issue() -> None:
    report = evaluate_artifact(
        size_bytes=10,
        sha256="a" * 64,
        expected_size_bytes=10,
        expected_sha256="a" * 64,
        rules=HealthRules(minimum_size_bytes=100),
    )
    assert not report.ok
    assert report.issue_codes() == ("artifact_too_small",)


def test_checksum_mismatch_is_reported() -> None:
    report = evaluate_artifact(
        size_bytes=2048,
        sha256="b" * 64,
        expected_size_bytes=2048,
        expected_sha256="a" * 64,
        rules=HealthRules(),
    )
    assert not report.ok
    assert "checksum_mismatch" in report.issue_codes()


def test_missing_checksum_can_be_required() -> None:
    report = evaluate_artifact(
        size_bytes=2048,
        sha256=None,
        expected_size_bytes=None,
        expected_sha256=None,
        rules=HealthRules(require_checksum=True),
    )
    assert "checksum_missing" in report.issue_codes()


def test_size_mismatch_is_reported() -> None:
    report = evaluate_artifact(
        size_bytes=2048,
        sha256="a" * 64,
        expected_size_bytes=1024,
        expected_sha256="a" * 64,
        rules=HealthRules(),
    )
    assert "size_mismatch" in report.issue_codes()
