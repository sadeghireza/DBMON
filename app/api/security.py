"""Session guard, CSRF check, body cap and security headers.

The guard covers every ``/api`` route except login and health. The header
middleware wraps every response, including 401 and 403 answers. The body
middleware refuses a request that is larger than its route needs, before the
route reads it into memory.
"""

from __future__ import annotations

import ipaddress

from sqlmodel import Session
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.models import User
from app.services.audit import AuditActor, record_audit
from app.services.auth import (
    csrf_matches,
    find_session,
    session_is_live,
    touch_session,
)

COOKIE_NAME = "dbmon_session"
AGENT_UPLOAD_PREFIX = "/api/agent/uploads/"
MAX_JSON_BODY_BYTES = 1 * 1024 * 1024
MAX_UPLOAD_BODY_BYTES = 17 * 1024 * 1024


def _peer_is_trusted(request: Request) -> bool:
    """Return true when this peer may set the forwarded client headers."""
    settings = getattr(request.app.state, "settings", None)
    if settings is not None and getattr(settings, "trusted_proxy", False):
        return True
    host = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def client_ip(request: Request) -> str:
    """Return the caller IP, trusting a forwarded header only from a proxy.

    A direct public client cannot choose its own audit IP or move its login
    failures into another bucket by sending ``X-Forwarded-For``.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded and _peer_is_trusted(request):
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
    "style-src 'self' https://fonts.googleapis.com; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self' https://fonts.gstatic.com; "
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


def add_security_headers(response: Response, *, https: bool, path: str = "") -> Response:
    """Add the headers that every response must carry."""
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    if path.startswith(("/api", "/m/api")):
        response.headers["Cache-Control"] = "no-store"
    if https:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach the security headers to every response."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        return add_security_headers(
            response, https=is_https(request), path=request.url.path
        )


class BodySizeLimitMiddleware:
    """Refuse a request body that is larger than its route allows.

    JSON calls are capped at 1 MiB. An agent upload chunk is capped at 17 MiB,
    which is one MiB above the 16 MiB chunk that the upload service accepts.
    The check runs before the route reads the body, so a large body cannot
    exhaust memory.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope.get("method") in SAFE_METHODS:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        limit = (
            MAX_UPLOAD_BODY_BYTES
            if path.startswith(AGENT_UPLOAD_PREFIX)
            else MAX_JSON_BODY_BYTES
        )
        declared: int | None = None
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = None
                break
        if declared is not None and declared > limit:
            await self._reject(scope, receive, send)
            return
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            body = message.get("body", b"")
            total += len(body)
            if total > limit:
                await self._reject(scope, receive, send)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break
        payload = b"".join(chunks)
        replayed = False

        async def replay():
            nonlocal replayed
            if replayed:
                return {"type": "http.request", "body": b"", "more_body": False}
            replayed = True
            return {"type": "http.request", "body": payload, "more_body": False}

        await self.app(scope, replay, send)

    @staticmethod
    async def _reject(scope, receive, send) -> None:
        response = JSONResponse(
            status_code=413, content={"detail": "The request body is too large."}
        )
        await response(scope, receive, send)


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
            user = db.get(User, row.admin_id)
            if user is None or not user.active:
                return refuse(db, request, 401, "Login required.")
            if row.mobile:
                if request.method not in SAFE_METHODS:
                    if path not in MOBILE_WRITE_ALLOWED:
                        return refuse(db, request, 403, READ_ONLY_DETAIL, user.username)
                elif path not in MOBILE_READ_PATHS and not path.startswith(
                    MOBILE_READ_PREFIXES
                ):
                    return refuse(db, request, 403, READ_ONLY_DETAIL, user.username)
            if request.method not in SAFE_METHODS:
                provided = request.headers.get("x-csrf-token")
                if not csrf_matches(row.csrf_token, provided):
                    return refuse(
                        db, request, 403, "CSRF token is missing or wrong.", user.username
                    )
            touch_session(db, row)
            user_name = user.username
            user_id = user.id
            user_role = user.role
            csrf_token = row.csrf_token
            session_id = row.id
        request.state.admin = user_name
        request.state.admin_id = user_id
        request.state.user_id = user_id
        request.state.user_role = user_role
        request.state.session_id = session_id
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
    "AGENT_UPLOAD_PREFIX",
    "COOKIE_NAME",
    "CSP",
    "MAX_JSON_BODY_BYTES",
    "MAX_UPLOAD_BODY_BYTES",
    "MOBILE_WRITE_ALLOWED",
    "READ_ONLY_DETAIL",
    "AuthGuardMiddleware",
    "BodySizeLimitMiddleware",
    "SecurityHeadersMiddleware",
    "add_security_headers",
    "client_ip",
    "is_https",
]
