"""Login screen markup: two panels, Persian product points and the split layout."""

from __future__ import annotations

import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web" / "src"


def flat(text: str) -> str:
    """Drop zero-width joiners and whitespace so Persian wording compares cleanly."""
    return re.sub(r"[\s\u200c]+", "", text)


def test_login_markup_has_two_panels_and_three_points() -> None:
    source = (WEB / "auth.tsx").read_text(encoding="utf-8")

    assert 'className="login-intro"' in source
    assert 'className="login-form"' in source
    assert 'dir="rtl"' in source

    points = re.search(r'<ul className="login-intro__points">(.*?)</ul>', source, re.S)
    assert points is not None
    items = re.findall(r"<li>(.*?)</li>", points.group(1), re.S)
    assert len(items) == 3

    expected = [
        "پشتیبان رمزنگاری‌شده با زمان‌بندی، و مسیر دوم روی سرور دیگر",
        "پشتیبانی از PostgreSQL، MySQL/MariaDB، SQL Server، Oracle RMAN و MongoDB",
        "لاگ کامل تغییر تنظیمات با مقدار قبل و بعد و دسترسی نقش‌محور",
    ]
    for item, text in zip(items, expected, strict=True):
        assert flat(item) == flat(text)

    eyebrow = re.search(r'<p className="login-intro__eyebrow">(.*?)</p>', source, re.S)
    assert eyebrow is not None
    assert "پنل DBMON" in eyebrow.group(1)
    # Every intro line starts with a Persian word, never Latin text.
    assert re.match(r"^[\u0600-\u06FF]", eyebrow.group(1).strip())
    for item in items:
        assert re.match(r"^[\u0600-\u06FF]", item.strip()), item

    for line in (
        "پشتیبان‌گیری و پایش پایگاه‌داده",
        "نسخهٔ پشتیبان بگیرید، بازیابی را آزمایش کنید و وضعیت هر پایگاه‌داده را یکجا ببینید.",
        "ورود فقط با حساب ساختهٔ سوپر ادمین، رمز دومرحله‌ای و تأیید دستگاه",
    ):
        assert flat(line) in flat(source)


def test_login_layout_is_split_and_stacks_below_1024() -> None:
    css = (WEB / "styles.css").read_text(encoding="utf-8")

    page = re.search(r"\.login-page \{(.*?)\}", css, re.S)
    assert page is not None
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in page.group(1)

    card = re.search(r"\.login-card \{(.*?)\}", css, re.S)
    assert card is not None
    assert "min(420px, 100%)" in card.group(1)

    assert "@media (max-width: 1023px)" in css
