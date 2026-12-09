"""Shared FastAPI dependencies."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlmodel import Session


def get_session(request: Request) -> Iterator[Session]:
    """Open one session per request on the application engine."""
    with Session(request.app.state.engine) as session:
        yield session
