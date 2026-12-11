"""User records, role safety rails and audit rows.

Every change writes one field-level audit row. Password values are masked
before they reach the audit table.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlmodel import Session, select

from app.core.roles import Role, is_role
from app.models import User, utcnow
from app.services.audit import AuditActor, audit_changes
from app.services.auth import hash_password, revoke_all_sessions


class UserError(Exception):
    """A user change that the rules refuse."""


def _normalise(username: str) -> str:
    name = username.strip()
    if len(name) < 3:
        raise UserError("The user name must have at least 3 characters.")
    if len(name) > 80:
        raise UserError("The user name must have at most 80 characters.")
    return name


def _check_password(password: str) -> None:
    if len(password) < 8:
        raise UserError("The password must have at least 8 characters.")


def active_superadmins(session: Session) -> int:
    """Count the super admins that can still log in."""
    rows = session.exec(
        select(User).where(
            User.role == Role.SUPERADMIN.value,
            User.active.is_(True),  # type: ignore[union-attr]
        )
    ).all()
    return len(rows)


def list_users(session: Session) -> Sequence[User]:
    return session.exec(select(User).order_by(User.username)).all()


def get_user(session: Session, user_id: int) -> User:
    row = session.get(User, user_id)
    if row is None:
        raise UserError("That user does not exist.")
    return row


def _snapshot(row: User, *, password: str | None = None) -> dict[str, object]:
    values: dict[str, object] = {
        "username": row.username,
        "role": row.role,
        "active": row.active,
        "totp_enabled": row.totp_enabled,
    }
    if password is not None:
        values["password"] = password
    return values


def create_user(
    session: Session,
    *,
    username: str,
    password: str,
    role: str,
    active: bool = True,
    actor: AuditActor | None = None,
    timezone: str = "Asia/Tehran",
) -> User:
    """Create one user and write the create audit rows."""
    name = _normalise(username)
    _check_password(password)
    if not is_role(role):
        raise UserError("That role is not known.")
    if session.exec(select(User).where(User.username == name)).first() is not None:
        raise UserError("That user name is already taken.")
    row = User(
        username=name,
        password_hash=hash_password(password),
        role=role,
        active=active,
        updated_at=utcnow(),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    audit_changes(
        session,
        action="create",
        entity_type="user",
        entity_id=row.id,
        entity_name=row.username,
        before={},
        after=_snapshot(row, password=password),
        secret_fields={"password"},
        actor=actor or AuditActor(username="system"),
        timezone=timezone,
    )
    return row


def set_role(
    session: Session,
    *,
    user: User,
    role: str,
    actor: AuditActor | None = None,
    actor_session_id: int | None = None,
    timezone: str = "Asia/Tehran",
) -> User:
    """Change a role. The last active super admin cannot be demoted."""
    if not is_role(role):
        raise UserError("That role is not known.")
    if (
        user.role == Role.SUPERADMIN.value
        and role != Role.SUPERADMIN.value
        and user.active
        and active_superadmins(session) <= 1
    ):
        raise UserError("The last active super admin cannot be demoted.")
    before = _snapshot(user)
    user.role = role
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    audit_changes(
        session,
        action="update",
        entity_type="user",
        entity_id=user.id,
        entity_name=user.username,
        before=before,
        after=_snapshot(user),
        actor=actor or AuditActor(username="system"),
        timezone=timezone,
    )
    revoke_all_sessions(session, user.id, except_session_id=actor_session_id)
    return user


def set_active(
    session: Session,
    *,
    user: User,
    active: bool,
    actor: AuditActor | None = None,
    actor_session_id: int | None = None,
    timezone: str = "Asia/Tehran",
) -> User:
    """Enable or disable a user. A disabled user loses every session."""
    if (
        not active
        and user.role == Role.SUPERADMIN.value
        and user.active
        and active_superadmins(session) <= 1
    ):
        raise UserError("The last active super admin cannot be disabled.")
    before = _snapshot(user)
    user.active = active
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    audit_changes(
        session,
        action="update",
        entity_type="user",
        entity_id=user.id,
        entity_name=user.username,
        before=before,
        after=_snapshot(user),
        actor=actor or AuditActor(username="system"),
        timezone=timezone,
    )
    if not active:
        # A disabled user must not keep any live session, including this one.
        revoke_all_sessions(session, user.id)
    else:
        revoke_all_sessions(session, user.id, except_session_id=actor_session_id)
    return user


def reset_password(
    session: Session,
    *,
    user: User,
    password: str,
    actor: AuditActor | None = None,
    actor_session_id: int | None = None,
    timezone: str = "Asia/Tehran",
) -> User:
    """Set a new password, mask it in the audit and revoke other sessions."""
    _check_password(password)
    before = {"password": "old"}
    user.password_hash = hash_password(password)
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    audit_changes(
        session,
        action="update",
        entity_type="user",
        entity_id=user.id,
        entity_name=user.username,
        before=before,
        after={"password": password},
        secret_fields={"password"},
        actor=actor or AuditActor(username="system"),
        timezone=timezone,
    )
    revoke_all_sessions(session, user.id, except_session_id=actor_session_id)
    return user


def disable_totp(
    session: Session,
    *,
    user: User,
    actor: AuditActor | None = None,
    timezone: str = "Asia/Tehran",
) -> User:
    """Turn off 2FA and forget the encrypted secret."""
    before = _snapshot(user)
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_key_id = None
    user.totp_last_step = 0
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    audit_changes(
        session,
        action="update",
        entity_type="user",
        entity_id=user.id,
        entity_name=user.username,
        before=before,
        after=_snapshot(user),
        actor=actor or AuditActor(username="system"),
        timezone=timezone,
    )
    return user


def delete_user(
    session: Session,
    *,
    user: User,
    actor_id: int | None,
    actor: AuditActor | None = None,
    timezone: str = "Asia/Tehran",
) -> None:
    """Delete a user. Nobody deletes themselves or the last super admin."""
    if actor_id is not None and user.id == actor_id:
        raise UserError("You cannot delete your own account.")
    if (
        user.role == Role.SUPERADMIN.value
        and user.active
        and active_superadmins(session) <= 1
    ):
        raise UserError("The last active super admin cannot be deleted.")
    before = _snapshot(user)
    audit_changes(
        session,
        action="delete",
        entity_type="user",
        entity_id=user.id,
        entity_name=user.username,
        before=before,
        after={},
        actor=actor or AuditActor(username="system"),
        timezone=timezone,
        commit=False,
    )
    revoke_all_sessions(session, user.id)
    session.delete(user)
    session.commit()


def seed_superadmin(session: Session, username: str, password: str) -> User | None:
    """Create the first super admin when the table is empty."""
    if session.exec(select(User)).first() is not None:
        return None
    name = username.strip()
    if not name or not password:
        return None
    return create_user(
        session,
        username=name,
        password=password,
        role=Role.SUPERADMIN.value,
        actor=AuditActor(username="system"),
    )


__all__ = [
    "UserError",
    "active_superadmins",
    "create_user",
    "delete_user",
    "disable_totp",
    "get_user",
    "list_users",
    "reset_password",
    "seed_superadmin",
    "set_active",
    "set_role",
]
