"""FastAPI application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.engine import Engine

from app import __version__
from app.api.routers import (
    agent_api,
    agents,
    alert_settings,
    artifacts,
    audit,
    auth,
    destinations,
    health,
    jobs,
    notifications,
    runs,
    servers,
    stats,
)
from app.api.security import AuthGuardMiddleware, SecurityHeadersMiddleware
from app.config import Settings, field_key, get_settings
from app.db import create_db_engine, create_tables
from app.services.secrets import set_runtime_cipher


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    """Build the API. Tests pass an engine that points at a temporary database."""
    config = settings or get_settings()
    db_engine = engine or create_db_engine(config.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        key, key_id = field_key(config)
        set_runtime_cipher(key, key_id)
        create_tables(db_engine)
        app.state.engine = db_engine
        yield

    app = FastAPI(
        title="DBMON API",
        version=__version__,
        description="Single-admin API for servers, destinations, jobs and runs.",
        lifespan=lifespan,
    )
    app.state.settings = config
    app.state.engine = db_engine
    app.add_middleware(AuthGuardMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(auth.router)
    app.include_router(health.router)
    app.include_router(servers.router)
    app.include_router(destinations.router)
    app.include_router(jobs.router)
    app.include_router(runs.router)
    app.include_router(alert_settings.router)
    app.include_router(notifications.router)
    app.include_router(stats.router)
    app.include_router(artifacts.router)
    app.include_router(audit.router)
    app.include_router(agents.router)
    app.include_router(agent_api.router)
    return app


app = create_app()
