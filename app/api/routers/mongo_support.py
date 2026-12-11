"""The MongoDB compatibility table, read-only for the panel."""

from __future__ import annotations

from fastapi import APIRouter

from app.adapters.mongo_compat import compatibility_rows

router = APIRouter(prefix="/api/mongodb", tags=["mongodb"])


@router.get("/compatibility")
def compatibility() -> list[dict[str, object]]:
    """Return one row per MongoDB version family."""
    return compatibility_rows()


__all__ = ["router"]
