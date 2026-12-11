"""The built frontend must load every asset from the same origin."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

DIST = Path(__file__).resolve().parents[1] / "web" / "dist"
EXTERNAL_FONT_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")


def test_the_built_frontend_has_no_external_font_url() -> None:
    if not (DIST / "index.html").is_file():
        pytest.skip("web/dist is not built")
    for path in DIST.rglob("*"):
        if path.suffix not in {".html", ".css", ".js"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for host in EXTERNAL_FONT_HOSTS:
            assert host not in text, f"{host} in {path}"


def test_every_built_font_file_is_present() -> None:
    if not (DIST / "index.html").is_file():
        pytest.skip("web/dist is not built")
    css = "\n".join(
        path.read_text(encoding="utf-8") for path in DIST.rglob("*.css")
    )
    urls = re.findall(r"url\(([^)]+\.woff2)\)", css)
    assert urls, "the built CSS has no font files"
    for url in urls:
        relative = url.strip("\"'").lstrip("/")
        assert (DIST / relative).is_file(), f"missing font {url}"
