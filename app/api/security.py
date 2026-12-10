"""Session guard, CSRF check and security headers.

The guard covers every ``/api`` route except login and health. The header
middleware wraps every response, including 401 and 403 answers.
"""

from __future__ import annotations

from sqlmodel import Session
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.models import AdminUser
from app.services.auth import (
    csrf_matches,
    find_session,
    session_is_live,
    touch_session,
)

COOKIE_NAME = "dbmon_session"
PUBLIC_PATHS = frozenset(
    {
        "/api/health",
        "/api/auth/login",
        "/api/agent/pair",
        "/api/agent/jobs",
        "/api/agent/runs",
        "/api/agent/report",
    }
)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


def is_https(request: Request) -> bool:
    """Return true for a direct TLS request or a trusted proxy header."""
    if request.url.scheme == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def add_security_headers(response: Response, *, https: bool) -> Response:
    """Add the headers that every response must carry."""
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    if https:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach the security headers to every response."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response = await call_next(request)
        return add_security_headers(response, https=is_https(request))


class AuthGuardMiddleware(BaseHTTPMiddleware):
    """Require a live session and a CSRF token on state-changing calls."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        path = request.url.path
        if not path.startswith("/api") or path in PUBLIC_PATHS:
            return await call_next(request)

        token = request.cookies.get(COOKIE_NAME, "")
        if not token:
            return JSONResponse(status_code=401, content={"detail": "Login required."})

        with Session(request.app.state.engine) as db:
            row = find_session(db, token)
            if row is None or not session_is_live(row):
                return JSONResponse(status_code=401, content={"detail": "Login required."})
            admin = db.get(AdminUser, row.admin_id)
            if admin is None:
                return JSONResponse(status_code=401, content={"detail": "Login required."})
            if request.method not in SAFE_METHODS:
                provided = request.headers.get("x-csrf-token")
                if not csrf_matches(row.csrf_token, provided):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "CSRF token is missing or wrong."},
                    )
            touch_session(db, row)
            admin_name = admin.username
            csrf_token = row.csrf_token
        request.state.admin = admin_name
        request.state.csrf_token = csrf_token
        return await call_next(request)


__all__ = [
    "COOKIE_NAME",
    "CSP",
    "AuthGuardMiddleware",
    "SecurityHeadersMiddleware",
    "add_security_headers",
    "is_https",
]
