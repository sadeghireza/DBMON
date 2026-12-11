"""FastAPI application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.engine import Engine
from sqlmodel import Session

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
    mobile,
    mongo_support,
    mysql_support,
    notifications,
    oracle_support,
    push_settings,
    runs,
    servers,
    sqlserver_support,
    stats,
    users,
)
from app.api.security import (
    AuthGuardMiddleware,
    BodySizeLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.config import Settings, field_key, get_settings
from app.db import create_db_engine, create_tables
from app.services.push import push_config_from_settings, set_runtime_push
from app.services.secrets import set_runtime_cipher
from app.services.users import seed_superadmin

WEB_ROOT = Path(__file__).resolve().parents[2] / "web"
MOBILE_PUBLIC = WEB_ROOT / "public" / "m"
MOBILE_BUILD = WEB_ROOT / "dist" / "m"
PANEL_BUILD = WEB_ROOT / "dist"
PWA_FILES = {
    "manifest.webmanifest": "application/manifest+json",
    "sw.js": "text/javascript",
}
ICONS = {"icon-192.png", "icon-512.png", "apple-touch-icon.png"}


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    """Build the API. Tests pass an engine that points at a temporary database."""
    config = settings or get_settings()
    db_engine = engine or create_db_engine(config.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        key, key_id = field_key(config)
        set_runtime_cipher(key, key_id)
        set_runtime_push(push_config_from_settings(config))
        create_tables(db_engine)
        with Session(db_engine) as db:
            seed_superadmin(
                db,
                config.admin_user,
                config.admin_password.get_secret_value(),
            )
        app.state.engine = db_engine
        yield

    app = FastAPI(
        title="DBMON API",
        version=__version__,
        description="Role-based API for servers, destinations, jobs and runs.",
        lifespan=lifespan,
    )
    app.state.settings = config
    app.state.engine = db_engine
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(AuthGuardMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(auth.router)
    app.include_router(users.router)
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
    app.include_router(mobile.router)
    app.include_router(push_settings.router)
    app.include_router(oracle_support.router)
    app.include_router(sqlserver_support.router)
    app.include_router(mysql_support.router)
    app.include_router(mongo_support.router)

    @app.get("/m/manifest.webmanifest", include_in_schema=False)
    def mobile_manifest() -> FileResponse:
        return FileResponse(MOBILE_PUBLIC / "manifest.webmanifest")

    @app.get("/m/sw.js", include_in_schema=False)
    def mobile_service_worker() -> FileResponse:
        return FileResponse(
            MOBILE_PUBLIC / "sw.js",
            media_type="text/javascript",
            headers={"Service-Worker-Allowed": "/m/", "Cache-Control": "no-cache"},
        )

    @app.get("/m/icons/{name}", include_in_schema=False)
    def mobile_icon(name: str) -> FileResponse:
        if name not in ICONS:
            raise HTTPException(status_code=404, detail="Not found.")
        return FileResponse(MOBILE_PUBLIC / "icons" / name, media_type="image/png")

    # The phone app is built by the same Vite build into web/dist/m.
    app.mount("/m", StaticFiles(directory=MOBILE_BUILD, html=True, check_dir=False), name="m")
    # Serve the panel from the same process when the build is present, so the
    # panel HTML also carries the security headers. A reverse proxy that
    # already serves web/dist still wins, because it answers before the API.
    if PANEL_BUILD.is_dir():
        # /app is an alias for the same build. A fresh install can point nginx
        # at either path and still get the strict headers from this process.
        app.mount(
            "/app",
            StaticFiles(directory=PANEL_BUILD, html=True, check_dir=False),
            name="panel-app",
        )
        app.mount("/", StaticFiles(directory=PANEL_BUILD, html=True, check_dir=False), name="panel")
    return app


app = create_app()
