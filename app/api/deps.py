"""Shared FastAPI dependencies."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlmodel import Session

from app.config import Settings


def get_app_settings(request: Request) -> Settings:
    """Return the settings object bound to this application."""
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    """Open one session per request on the application engine."""
    with Session(request.app.state.engine) as session:
        yield session


__all__ = ["get_app_settings", "get_session"]
