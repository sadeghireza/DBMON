"""Health endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

from app import __version__
from app.api.deps import enforce_route_permission

router = APIRouter(
    prefix="/api",
    tags=["health"],
    dependencies=[Depends(enforce_route_permission)],
)


@router.get("/health")
def health(request: Request) -> dict[str, str]:
    """Report application and database health."""
    database = "ok"
    try:
        with request.app.state.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:
        database = "error"
    return {
        "status": "ok" if database == "ok" else "degraded",
        "version": __version__,
        "database": database,
    }
