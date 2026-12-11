"""The SQL Server compatibility table, read-only for the panel."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.adapters.sqlserver_compat import compatibility_rows
from app.api.deps import enforce_route_permission

router = APIRouter(
    prefix="/api/sqlserver",
    tags=["sqlserver"],
    dependencies=[Depends(enforce_route_permission)],
)


@router.get("/compatibility")
def compatibility() -> list[dict[str, object]]:
    """Return one row per SQL Server version family."""
    return compatibility_rows()


__all__ = ["router"]
