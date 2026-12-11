"""The SQL Server compatibility table, read-only for the panel."""

from __future__ import annotations

from fastapi import APIRouter

from app.adapters.sqlserver_compat import compatibility_rows

router = APIRouter(prefix="/api/sqlserver", tags=["sqlserver"])


@router.get("/compatibility")
def compatibility() -> list[dict[str, object]]:
    """Return one row per SQL Server version family."""
    return compatibility_rows()


__all__ = ["router"]
