"""The MySQL and MariaDB compatibility table, read-only for the panel."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.adapters.mysql_compat import compatibility_rows
from app.api.deps import enforce_route_permission

router = APIRouter(
    prefix="/api/mysql",
    tags=["mysql"],
    dependencies=[Depends(enforce_route_permission)],
)


@router.get("/compatibility")
def compatibility() -> list[dict[str, object]]:
    """Return one row per MySQL or MariaDB version family."""
    return compatibility_rows()


__all__ = ["router"]
