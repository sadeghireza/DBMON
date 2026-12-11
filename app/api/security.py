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
from app.services.audit import AuditActor, record_audit
from app.services.auth import (
    csrf_matches,
    find_session,
    session_is_live,
    touch_session,
)

COOKIE_NAME = "dbmon_session"


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


def refuse(
    db: Session, request: Request, status: int, detail: str, username: str = ""
) -> JSONResponse:
    """Record a refused request, then return its error."""
    record_audit(
        db,
        action="refused",
        entity_type="session",
        entity_name=request.url.path,
        field_name="request",
        new_value=detail,
        actor=AuditActor(username=username, client_ip=client_ip(request)),
    )
    return JSONResponse(status_code=status, content={"detail": detail})


PUBLIC_PATHS = frozenset(
    {
        "/api/health",
        "/api/auth/login",
        "/api/agent/pair",
    }
)
# Every agent endpoint authenticates its own bearer credential, so the session
# guard lets the whole prefix through. Nothing under it reads a panel session.
AGENT_PREFIX = "/api/agent/"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# A session started by the phone app may write only these paths. They touch
# the phone's own push row or end the session, never stored data.
MOBILE_WRITE_ALLOWED = frozenset(
    {"/api/auth/logout", "/m/api/push/subscribe", "/m/api/push/unsubscribe"}
)
MOBILE_READ_PREFIXES = ("/m/api",)
MOBILE_READ_PATHS = frozenset({"/api/auth/session", "/api/health"})
READ_ONLY_DETAIL = "This session is read-only. Use the desktop panel to make changes."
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

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        return add_security_headers(response, https=is_https(request))


class AuthGuardMiddleware(BaseHTTPMiddleware):
    """Require a live session and a CSRF token on state-changing calls."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        protected = path.startswith("/api") or path.startswith("/m/api")
        if not protected or path in PUBLIC_PATHS or path.startswith(AGENT_PREFIX):
            return await call_next(request)

        token = request.cookies.get(COOKIE_NAME, "")
        if not token:
            with Session(request.app.state.engine) as db:
                return refuse(db, request, 401, "Login required.")

        with Session(request.app.state.engine) as db:
            row = find_session(db, token)
            if row is None or not session_is_live(row):
                return refuse(db, request, 401, "Login required.")
            admin = db.get(AdminUser, row.admin_id)
            if admin is None:
                return refuse(db, request, 401, "Login required.")
            if row.mobile:
                if request.method not in SAFE_METHODS:
                    if path not in MOBILE_WRITE_ALLOWED:
                        return refuse(db, request, 403, READ_ONLY_DETAIL, admin.username)
                elif path not in MOBILE_READ_PATHS and not path.startswith(
                    MOBILE_READ_PREFIXES
                ):
                    return refuse(db, request, 403, READ_ONLY_DETAIL, admin.username)
            if request.method not in SAFE_METHODS:
                provided = request.headers.get("x-csrf-token")
                if not csrf_matches(row.csrf_token, provided):
                    return refuse(
                        db, request, 403, "CSRF token is missing or wrong.", admin.username
                    )
            touch_session(db, row)
            admin_name = admin.username
            admin_id = admin.id
            csrf_token = row.csrf_token
        request.state.admin = admin_name
        request.state.admin_id = admin_id
        request.state.client_ip = client_ip(request)
        request.state.csrf_token = csrf_token
        response = await call_next(request)
        if request.method not in SAFE_METHODS and response.status_code >= 400:
            with Session(request.app.state.engine) as db:
                record_audit(
                    db,
                    action="refused",
                    entity_type="session",
                    entity_name=path,
                    field_name="request",
                    new_value=f"HTTP {response.status_code}",
                    actor=AuditActor(
                        user_id=request.state.admin_id,
                        username=request.state.admin,
                        client_ip=request.state.client_ip,
                    ),
                )
        return response


__all__ = [
    "COOKIE_NAME",
    "CSP",
    "MOBILE_WRITE_ALLOWED",
    "READ_ONLY_DETAIL",
    "AuthGuardMiddleware",
    "SecurityHeadersMiddleware",
    "add_security_headers",
    "client_ip",
    "is_https",
]
