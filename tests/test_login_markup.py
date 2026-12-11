"""Login screen markup and the English-only rule for both frontends."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
DIST = WEB / "dist"
ARABIC = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFEFF]")


def test_login_markup_has_two_panels_and_three_english_points() -> None:
    source = (WEB / "src" / "auth.tsx").read_text(encoding="utf-8")

    assert 'className="login-intro"' in source
    assert 'className="login-form"' in source
    assert 'dir="rtl"' not in source

    points = re.search(r'<ul className="login-intro__points">(.*?)</ul>', source, re.S)
    assert points is not None
    items = re.findall(r"<li>(.*?)</li>", points.group(1), re.S)
    assert len(items) == 3

    expected = [
        "Scheduled encrypted backups, with a second copy on another server",
        "PostgreSQL, MySQL/MariaDB, SQL Server, Oracle RMAN and MongoDB",
        "Full settings audit with before and after values, and role-based access",
    ]
    for item, text in zip(items, expected, strict=True):
        assert item.strip() == text

    eyebrow = re.search(r'<p className="login-intro__eyebrow">(.*?)</p>', source, re.S)
    assert eyebrow is not None
    assert eyebrow.group(1).strip() == "DBMON panel — backup and monitoring"

    for line in (
        "Backup and monitoring for databases",
        "Take a backup, test a restore, and see the state of every database in one place.",
        "Sign in with a super admin account and an optional two-factor code",
    ):
        assert line in source


def test_login_layout_is_split_and_stacks_below_1024() -> None:
    css = (WEB / "src" / "styles.css").read_text(encoding="utf-8")

    page = re.search(r"\.login-page \{(.*?)\}", css, re.S)
    assert page is not None
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in page.group(1)

    card = re.search(r"\.login-card \{(.*?)\}", css, re.S)
    assert card is not None
    assert "min(420px, 100%)" in card.group(1)

    assert "@media (max-width: 1023px)" in css


def _frontend_text_files() -> list[Path]:
    files: list[Path] = []
    for base in (WEB / "src", WEB / "m"):
        files.extend(path for path in base.rglob("*") if path.suffix in {".ts", ".tsx", ".css"})
    files.extend([WEB / "index.html", WEB / "m" / "index.html"])
    return files


def test_the_frontend_source_has_no_arabic_script() -> None:
    for path in _frontend_text_files():
        text = path.read_text(encoding="utf-8")
        match = ARABIC.search(text)
        assert match is None, f"Arabic-script text in {path}: {match.group(0)!r}"
        assert 'dir="rtl"' not in text
        assert 'lang="fa"' not in text
        assert "toLocaleString()" not in text
        assert "toLocaleString(undefined" not in text
        assert "toLocaleDateString()" not in text
        assert "toLocaleDateString(undefined" not in text


def test_the_built_frontend_has_no_arabic_script() -> None:
    if not (DIST / "index.html").is_file():
        return
    for path in DIST.rglob("*"):
        if path.suffix not in {".html", ".css", ".js"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        match = ARABIC.search(text)
        assert match is None, f"Arabic-script text in {path}: {match.group(0)!r}"
