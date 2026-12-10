"""Login, session info and logout for the single admin account."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.api.deps import get_app_settings, get_session
from app.api.security import COOKIE_NAME, is_https
from app.config import Settings
from app.models import AdminUser
from app.services.auth import (
    SESSION_HOURS,
    check_rate_limit,
    create_session,
    find_admin,
    find_session,
    record_attempt,
    revoke_session,
    verify_password,
    verify_totp,
)

logger = logging.getLogger("dbmon.auth")
router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=500)
    totp_code: str | None = Field(default=None, max_length=10)


class LoginResponse(BaseModel):
    username: str | None = None
    csrf_token: str | None = None
    totp_enabled: bool = False
    totp_required: bool = False


class SessionResponse(BaseModel):
    username: str
    csrf_token: str
    totp_enabled: bool


def client_ip(request: Request) -> str:
    """Return the caller IP, honouring one trusted reverse proxy."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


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
        minutes = max(1, limit.retry_after_seconds // 60)
        return error(
            429,
            f"Too many failed logins. Try again in {minutes} minutes.",
            retry_after=limit.retry_after_seconds,
        )

    admin = find_admin(session, username)
    if admin is None or not verify_password(admin.password_hash, payload.password):
        record_attempt(session, username=username, ip=ip, success=False)
        logger.warning("login failed user=%s ip=%s", username, ip)
        return error(401, "Invalid username or password.")

    if settings.require_totp and not admin.totp_enabled:
        logger.warning("login refused user=%s ip=%s reason=totp_not_enrolled", username, ip)
        return error(403, "Two-factor login is required. Enroll with: dbmon admin totp")

    if admin.totp_enabled:
        if not payload.totp_code:
            return LoginResponse(totp_required=True)
        if not verify_totp(admin, payload.totp_code):
            record_attempt(session, username=username, ip=ip, success=False)
            session.add(admin)
            session.commit()
            logger.warning("login failed user=%s ip=%s reason=totp", username, ip)
            return error(401, "The code is not valid. Wait for the next code and try again.")

    record_attempt(session, username=username, ip=ip, success=True)
    token, row = create_session(
        session,
        admin,
        ip=ip,
        user_agent=request.headers.get("user-agent", ""),
        now=datetime.now(UTC),
    )
    _set_cookie(response, token, request)
    logger.info("login ok user=%s ip=%s", username, ip)
    return LoginResponse(
        username=admin.username,
        csrf_token=row.csrf_token,
        totp_enabled=admin.totp_enabled,
    )


@router.get("/session", response_model=SessionResponse)
def current_session(request: Request, session: Session = Depends(get_session)):
    """Return the session payload, including the CSRF token."""
    admin = session.exec(select(AdminUser).where(AdminUser.username == request.state.admin)).first()
    return SessionResponse(
        username=request.state.admin,
        csrf_token=request.state.csrf_token,
        totp_enabled=bool(admin and admin.totp_enabled),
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
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


__all__ = ["client_ip", "router"]
