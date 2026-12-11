"""The Oracle compatibility table, read-only for the panel."""

from __future__ import annotations

from fastapi import APIRouter

from app.adapters.oracle_compat import compatibility_rows

router = APIRouter(prefix="/api/oracle", tags=["oracle"])


@router.get("/compatibility")
def compatibility() -> list[dict[str, object]]:
    """Return one row per Oracle version family."""
    return compatibility_rows()


__all__ = ["router"]
