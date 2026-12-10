"""FastAPI application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.engine import Engine

from app import __version__
from app.api.routers import destinations, health, jobs, runs, servers
from app.config import Settings, get_settings
from app.db import create_db_engine, create_tables


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    """Build the API. Tests pass an engine that points at a temporary database."""
    config = settings or get_settings()
    db_engine = engine or create_db_engine(config.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        create_tables(db_engine)
        app.state.engine = db_engine
        yield

    app = FastAPI(
        title="DBMON API",
        version=__version__,
        description="Servers, storage destinations, backup jobs and runs.",
        lifespan=lifespan,
    )
    app.state.settings = config
    app.state.engine = db_engine
    app.include_router(health.router)
    app.include_router(servers.router)
    app.include_router(destinations.router)
    app.include_router(jobs.router)
    app.include_router(runs.router)
    return app


app = create_app()
