"""Super admin user management.

Every route here needs ``superadmin``. The route matrix also maps these
paths to ``MANAGE_USERS``, so the generic check agrees with this one.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.api.deps import enforce_route_permission, get_session, require
from app.core.roles import Role
from app.models import User
from app.services.audit import actor_from_request
from app.services.users import (
    UserError,
    create_user,
    delete_user,
    disable_totp,
    get_user,
    list_users,
    reset_password,
    set_active,
    set_role,
)

router = APIRouter(
    prefix="/api/users",
    tags=["users"],
    dependencies=[
        Depends(require(Role.SUPERADMIN)),
        Depends(enforce_route_permission),
    ],
)


class UserRead(BaseModel):
    id: int
    username: str
    role: str
    active: bool
    totp_enabled: bool
    created_at: datetime
    updated_at: datetime | None = None


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=8, max_length=500)
    role: str = "viewer"
    active: bool = True


class UserUpdate(BaseModel):
    role: str | None = None
    active: bool | None = None


class PasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=500)


def _read(row: User) -> UserRead:
    return UserRead(
        id=row.id or 0,
        username=row.username,
        role=row.role,
        active=row.active,
        totp_enabled=row.totp_enabled,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _actor(request: Request):
    return actor_from_request(request)


@router.get("", response_model=list[UserRead])
def read_users(session: Session = Depends(get_session)) -> list[UserRead]:
    return [_read(row) for row in list_users(session)]


@router.post("", response_model=UserRead, status_code=201)
def add_user(
    body: UserCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> UserRead:
    try:
        row = create_user(
            session,
            username=body.username,
            password=body.password,
            role=body.role,
            active=body.active,
            actor=_actor(request),
        )
    except UserError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return _read(row)


@router.patch("/{user_id}", response_model=UserRead)
def change_user(
    user_id: int,
    body: UserUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> UserRead:
    if body.role is None and body.active is None:
        raise HTTPException(status_code=400, detail="Nothing to change.")
    try:
        row = get_user(session, user_id)
        if body.role is not None and body.role != row.role:
            row = set_role(
                session,
                user=row,
                role=body.role,
                actor=_actor(request),
                actor_session_id=getattr(request.state, "session_id", None),
            )
        if body.active is not None and body.active != row.active:
            row = set_active(
                session,
                user=row,
                active=body.active,
                actor=_actor(request),
                actor_session_id=getattr(request.state, "session_id", None),
            )
    except UserError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return _read(row)


@router.post("/{user_id}/password", response_model=UserRead)
def change_password(
    user_id: int,
    body: PasswordReset,
    request: Request,
    session: Session = Depends(get_session),
) -> UserRead:
    try:
        row = get_user(session, user_id)
        row = reset_password(
            session,
            user=row,
            password=body.password,
            actor=_actor(request),
            actor_session_id=getattr(request.state, "session_id", None),
        )
    except UserError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return _read(row)


@router.post("/{user_id}/totp/disable", response_model=UserRead)
def turn_off_totp(
    user_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> UserRead:
    try:
        row = get_user(session, user_id)
        row = disable_totp(session, user=row, actor=_actor(request))
    except UserError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return _read(row)


@router.delete("/{user_id}", status_code=204)
def remove_user(
    user_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> None:
    try:
        row = get_user(session, user_id)
        delete_user(
            session,
            user=row,
            actor_id=getattr(request.state, "user_id", None),
            actor=_actor(request),
        )
    except UserError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


__all__ = ["router"]
