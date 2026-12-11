"""Login, session info and logout for the single admin account."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.api.deps import (
    current_user,
    enforce_route_permission,
    get_app_settings,
    get_session,
)
from app.api.security import COOKIE_NAME, is_https
from app.api.security import client_ip as security_client_ip
from app.config import Settings
from app.models import User
from app.services.audit import AuditActor, record_audit
from app.services.auth import (
    SESSION_HOURS,
    check_rate_limit,
    create_session,
    find_admin,
    find_session,
    record_attempt,
    revoke_session,
    verify_login_password,
    verify_totp,
)

logger = logging.getLogger("dbmon.auth")
router = APIRouter(
    prefix="/api/auth",
    tags=["auth"],
    dependencies=[Depends(enforce_route_permission)],
)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=500)
    totp_code: str | None = Field(default=None, max_length=10)
    device_name: str | None = Field(default=None, max_length=80)


class LoginResponse(BaseModel):
    username: str | None = None
    csrf_token: str | None = None
    totp_enabled: bool = False
    totp_required: bool = False
    role: str | None = None


class SessionResponse(BaseModel):
    username: str
    csrf_token: str
    totp_enabled: bool
    role: str


def client_ip(request: Request) -> str:
    """Return the caller IP. A forwarded header is used only from a proxy."""
    return security_client_ip(request)


def error(status_code: int, message: str, *, retry_after: int | None = None) -> JSONResponse:
    """Return one plain JSON error."""
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    content: dict[str, object] = {"detail": message}
    if retry_after is not None:
        content["retry_after"] = retry_after
    return JSONResponse(status_code=status_code, content=content, headers=headers)


def _set_cookie(response: Response, token: str, request: Request) -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_HOURS * 3600,
        path="/",
        httponly=True,
        samesite="lax",
        secure=is_https(request),
    )


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    """Check the password, then the optional TOTP code, and start a session."""
    ip = client_ip(request)
    username = payload.username.strip()
    limit = check_rate_limit(session, username=username, ip=ip)
    if not limit.allowed:
        record_audit(
            session,
            action="failed-login",
            entity_type="user",
            entity_name=username,
            field_name="login",
            new_value="rate limited",
            actor=AuditActor(username=username, client_ip=ip),
        )
        minutes = max(1, limit.retry_after_seconds // 60)
        return error(
            429,
            f"Too many failed logins. Try again in {minutes} minutes.",
            retry_after=limit.retry_after_seconds,
        )

    admin = find_admin(session, username)
    if not verify_login_password(admin, payload.password):
        record_attempt(session, username=username, ip=ip, success=False)
        record_audit(
            session,
            action="failed-login",
            entity_type="user",
            entity_id=admin.id if admin else None,
            entity_name=username,
            field_name="login",
            new_value="invalid credentials",
            actor=AuditActor(username=username, client_ip=ip),
        )
        logger.warning("login failed user=%s ip=%s", username, ip)
        return error(401, "Invalid username or password.")

    if not admin.active:
        record_attempt(session, username=username, ip=ip, success=False)
        record_audit(
            session,
            action="failed-login",
            entity_type="user",
            entity_id=admin.id,
            entity_name=username,
            field_name="login",
            new_value="disabled account",
            actor=AuditActor(username=username, client_ip=ip),
        )
        logger.warning("login refused user=%s ip=%s reason=disabled", username, ip)
        return error(401, "Invalid username or password.")

    if settings.require_totp and not admin.totp_enabled:
        logger.warning("login refused user=%s ip=%s reason=totp_not_enrolled", username, ip)
        return error(403, "Two-factor login is required. Enroll with: dbmon admin totp")

    if admin.totp_enabled:
        if not payload.totp_code:
            return LoginResponse(totp_required=True)
        if not verify_totp(admin, payload.totp_code):
            record_attempt(session, username=username, ip=ip, success=False)
            record_audit(
                session,
                action="failed-login",
                entity_type="user",
                entity_id=admin.id,
                entity_name=username,
                field_name="totp",
                new_value="invalid code",
                actor=AuditActor(username=username, client_ip=ip),
            )
            session.add(admin)
            session.commit()
            logger.warning("login failed user=%s ip=%s reason=totp", username, ip)
            return error(401, "The code is not valid. Wait for the next code and try again.")

    record_attempt(session, username=username, ip=ip, success=True)
    record_audit(
        session,
        action="login",
        entity_type="user",
        entity_id=admin.id,
        entity_name=admin.username,
        field_name="session",
        new_value="started",
        actor=AuditActor(user_id=admin.id, username=admin.username, client_ip=ip),
    )
    # The phone app marks its login with a header. Such a session is read-only.
    mobile = request.headers.get("x-dbmon-client", "").strip().lower() == "mobile"
    agent = request.headers.get("user-agent", "")
    device = (payload.device_name or "").strip()
    if device:
        agent = f"{device} · {agent}"
    token, row = create_session(
        session,
        admin,
        ip=ip,
        user_agent=agent,
        mobile=mobile,
        now=datetime.now(UTC),
    )
    _set_cookie(response, token, request)
    logger.info("login ok user=%s ip=%s", username, ip)
    return LoginResponse(
        username=admin.username,
        csrf_token=row.csrf_token,
        totp_enabled=admin.totp_enabled,
        role=admin.role,
    )


@router.get("/session", response_model=SessionResponse)
def current_session(
    request: Request, user: User = Depends(current_user)
) -> SessionResponse:
    """Return the session payload, including the role and the CSRF token."""
    return SessionResponse(
        username=user.username,
        csrf_token=request.state.csrf_token,
        totp_enabled=user.totp_enabled,
        role=user.role,
    )


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
):
    """Revoke the current session and clear the cookie."""
    token = request.cookies.get(COOKIE_NAME, "")
    row = find_session(session, token) if token else None
    if row is not None:
        revoke_session(session, row)
        record_audit(
            session,
            action="logout",
            entity_type="user",
            entity_id=row.admin_id,
            entity_name=getattr(request.state, "admin", ""),
            field_name="session",
            old_value="live",
            new_value="revoked",
            actor=AuditActor(
                user_id=getattr(request.state, "user_id", None),
                username=getattr(request.state, "admin", ""),
                client_ip=client_ip(request),
            ),
        )
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


__all__ = ["client_ip", "router"]
