"""Shared FastAPI dependencies and the one role check.

``current_user`` resolves the logged-in user on every request. The user's
role is read from the database, not from the session, so a role change takes
effect on the next request.

``require(role)`` is the explicit check for a fixed role. Every protected
route also carries ``enforce_route_permission``, which reads the matrix in
``app.core.roles`` and refuses a route that has no entry.
"""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from sqlmodel import Session

from app.config import Settings
from app.core.roles import ROLE_RANK, Permission, Role, permission_for, role_allows
from app.models import User


def get_app_settings(request: Request) -> Settings:
    """Return the settings object bound to this application."""
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    """Open one session per request on the application engine."""
    with Session(request.app.state.engine) as session:
        yield session


def _resolve_user(request: Request, session: Session) -> User:
    """Return the active user from the session guard, or refuse."""
    user_id = getattr(request.state, "user_id", None)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Login required.")
    user = session.get(User, user_id)
    if user is None or not user.active:
        raise HTTPException(status_code=401, detail="Login required.")
    return user


def current_user(
    request: Request, session: Session = Depends(get_session)
) -> User:
    """Resolve the logged-in user and refuse a disabled account."""
    return _resolve_user(request, session)


def require(role: Role):
    """Return a dependency that needs at least this role."""

    def check(user: User = Depends(current_user)) -> User:
        try:
            rank = ROLE_RANK[Role(user.role)]
        except ValueError:
            rank = 0
        if rank < ROLE_RANK[role]:
            raise HTTPException(status_code=403, detail="Your role cannot do this.")
        return user

    check.__rbac_role__ = role  # type: ignore[attr-defined]
    return check


def enforce_route_permission(
    request: Request, session: Session = Depends(get_session)
) -> None:
    """Enforce the route matrix for this request.

    A public route returns before the user lookup. A route that is missing
    from the matrix gets ``403``, so a forgotten entry is never open.
    """
    route = request.scope.get("route")
    path = getattr(route, "path", request.url.path)
    try:
        needed: Permission | None = permission_for(request.method, path)
    except KeyError:
        raise HTTPException(status_code=403, detail="This route has no role rule.") from None
    if needed is None:
        return
    user = _resolve_user(request, session)
    if not role_allows(user.role, needed):
        raise HTTPException(status_code=403, detail="Your role cannot do this.")


enforce_route_permission.__rbac_global__ = True  # type: ignore[attr-defined]


__all__ = [
    "current_user",
    "enforce_route_permission",
    "get_app_settings",
    "get_session",
    "require",
]
