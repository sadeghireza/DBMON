"""The MySQL and MariaDB compatibility table, read-only for the panel."""

from __future__ import annotations

from fastapi import APIRouter

from app.adapters.mysql_compat import compatibility_rows

router = APIRouter(prefix="/api/mysql", tags=["mysql"])


@router.get("/compatibility")
def compatibility() -> list[dict[str, object]]:
    """Return one row per MySQL or MariaDB version family."""
    return compatibility_rows()


__all__ = ["router"]
