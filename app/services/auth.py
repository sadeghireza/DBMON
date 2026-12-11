"""Admin password, session, CSRF, TOTP and login rate limit.

Everything here is small and synchronous. The raw session token and the raw
password never leave this module in a stored form: only the Argon2id hash and
a SHA-256 of the session token are kept.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlmodel import Session, select

from app.core.errors import DbmonError
from app.core.roles import Role
from app.models import AuthSession, LoginAttempt, User
from app.services.secrets import SecretCipher, SecretKeyError

SESSION_HOURS = 12
IDLE_MINUTES = 60
RATE_LIMIT_MAX_FAILURES = 5
RATE_LIMIT_WINDOW_MINUTES = 15
TOTP_STEP_SECONDS = 30

_hasher = PasswordHasher()
# Verified for an unknown user name, so the answer time does not reveal whether
# the account exists. The value is never a valid login password.
DUMMY_PASSWORD_HASH = _hasher.hash("dbmon-dummy-password-not-used")


class AuthError(DbmonError):
    code = "auth_error"


class AdminExists(AuthError):
    code = "admin_exists"


def hash_password(password: str) -> str:
    """Return an Argon2id hash of a password."""
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Return true when the password matches the stored hash."""
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def create_admin(session: Session, username: str, password: str) -> User:
    """Create the first super admin. It refuses a second account."""
    existing = session.exec(select(User)).first()
    if existing is not None:
        raise AdminExists(f"An admin account already exists: {existing.username}")
    row = User(
        username=username.strip(),
        password_hash=hash_password(password),
        role=Role.SUPERADMIN.value,
        active=True,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def verify_login_password(user: User | None, password: str) -> bool:
    """Check a login password, also when the user name is unknown."""
    if user is None:
        verify_password(DUMMY_PASSWORD_HASH, password)
        return False
    return verify_password(user.password_hash, password)


def find_admin(session: Session, username: str) -> User | None:
    """Find one user by name. The old name is kept for callers."""
    return session.exec(select(User).where(User.username == username)).first()


def find_user(session: Session, username: str) -> User | None:
    return find_admin(session, username)


def first_admin(session: Session) -> User | None:
    """Return the first super admin, for the CLI commands."""
    return session.exec(
        select(User).where(User.role == Role.SUPERADMIN.value).order_by(User.id)
    ).first()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(
    session: Session,
    admin: User,
    *,
    ip: str = "",
    user_agent: str = "",
    mobile: bool = False,
    now: datetime | None = None,
) -> tuple[str, AuthSession]:
    """Create a session and return the raw token once."""
    moment = now or datetime.now(UTC)
    token = secrets.token_urlsafe(32)
    row = AuthSession(
        token_hash=_token_hash(token),
        csrf_token=secrets.token_urlsafe(32),
        admin_id=admin.id or 0,
        created_at=moment,
        last_seen_at=moment,
        expires_at=moment + timedelta(hours=SESSION_HOURS),
        idle_expires_at=moment + timedelta(minutes=IDLE_MINUTES),
        ip=ip,
        user_agent=user_agent[:300],
        mobile=mobile,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return token, row


def find_session(session: Session, token: str) -> AuthSession | None:
    statement = select(AuthSession).where(AuthSession.token_hash == _token_hash(token))
    return session.exec(statement).first()


def session_is_live(row: AuthSession, now: datetime | None = None) -> bool:
    """Return true when the session is not revoked and not expired."""
    moment = now or datetime.now(UTC)
    if row.revoked_at is not None:
        return False
    return moment < _aware(row.expires_at) and moment < _aware(row.idle_expires_at)


def touch_session(session: Session, row: AuthSession, now: datetime | None = None) -> None:
    """Extend the idle window, never past the absolute expiry."""
    moment = now or datetime.now(UTC)
    row.last_seen_at = moment
    idle = moment + timedelta(minutes=IDLE_MINUTES)
    row.idle_expires_at = min(idle, _aware(row.expires_at))
    session.add(row)
    session.commit()


def revoke_session(session: Session, row: AuthSession, now: datetime | None = None) -> None:
    row.revoked_at = now or datetime.now(UTC)
    session.add(row)
    session.commit()


def revoke_all_sessions(
    session: Session, admin_id: int, *, except_session_id: int | None = None
) -> int:
    """Revoke every live session of one user, except the named session."""
    rows = session.exec(
        select(AuthSession).where(
            AuthSession.admin_id == admin_id,
            AuthSession.revoked_at.is_(None),  # type: ignore[union-attr]
        )
    ).all()
    revoked = 0
    for row in rows:
        if except_session_id is not None and row.id == except_session_id:
            continue
        row.revoked_at = datetime.now(UTC)
        session.add(row)
        revoked += 1
    session.commit()
    return revoked


def csrf_matches(expected: str, provided: str | None) -> bool:
    """Compare two CSRF tokens in constant time."""
    if not provided:
        return False
    return hmac.compare_digest(expected, provided)


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Result of the login failure check."""

    allowed: bool
    retry_after_seconds: int = 0
    reason: str = ""


def _oldest_failure(
    session: Session, *, username: str, ip: str, since: datetime
) -> datetime | None:
    rows = session.exec(
        select(LoginAttempt).where(
            LoginAttempt.success == False,  # noqa: E712
            LoginAttempt.attempted_at >= since,
            (LoginAttempt.username == username) | (LoginAttempt.ip == ip),
        )
    ).all()
    if not rows:
        return None
    return min(_aware(row.attempted_at) for row in rows)


def check_rate_limit(
    session: Session,
    *,
    username: str,
    ip: str,
    now: datetime | None = None,
) -> RateLimitDecision:
    """Lock after 5 failures per username and per IP in 15 minutes."""
    moment = now or datetime.now(UTC)
    since = moment - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)
    rows = session.exec(
        select(LoginAttempt).where(
            LoginAttempt.success == False,  # noqa: E712
            LoginAttempt.attempted_at >= since,
        )
    ).all()
    by_user = sum(1 for row in rows if row.username == username)
    by_ip = sum(1 for row in rows if row.ip == ip)
    if by_user < RATE_LIMIT_MAX_FAILURES and by_ip < RATE_LIMIT_MAX_FAILURES:
        return RateLimitDecision(allowed=True)
    oldest = _oldest_failure(session, username=username, ip=ip, since=since)
    wait = RATE_LIMIT_WINDOW_MINUTES * 60
    if oldest is not None:
        ready_at = oldest + timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)
        wait = max(1, int((ready_at - moment).total_seconds()))
    return RateLimitDecision(allowed=False, retry_after_seconds=wait, reason="too_many_failures")


def record_attempt(
    session: Session,
    *,
    username: str,
    ip: str,
    success: bool,
    now: datetime | None = None,
) -> None:
    row = LoginAttempt(
        username=username,
        ip=ip,
        success=success,
        attempted_at=now or datetime.now(UTC),
    )
    session.add(row)
    session.commit()
    if success:
        _clear_failures(session, username=username, ip=ip)


def _clear_failures(session: Session, *, username: str, ip: str) -> None:
    rows = session.exec(
        select(LoginAttempt).where(
            LoginAttempt.success == False,  # noqa: E712
            (LoginAttempt.username == username) | (LoginAttempt.ip == ip),
        )
    ).all()
    for row in rows:
        session.delete(row)
    if rows:
        session.commit()


def totp_uri(secret: str, username: str, issuer: str = "DBMON") -> str:
    """Return the otpauth URI for a QR code or manual entry."""
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=issuer)


def totp_secret_for(admin: User, cipher: SecretCipher | None = None) -> str | None:
    """Decrypt the TOTP secret of an admin, or return None."""
    if not admin.totp_secret:
        return None
    try:
        return (cipher or SecretCipher.from_environment()).decrypt_text(admin.totp_secret)
    except SecretKeyError:
        return None


def verify_totp(
    admin: User,
    code: str,
    now: datetime | None = None,
    cipher: SecretCipher | None = None,
) -> bool:
    """Check a code and refuse a code step that was already used."""
    if not admin.totp_enabled or not admin.totp_secret:
        return False
    secret = totp_secret_for(admin, cipher)
    if secret is None:
        return False
    moment = now or datetime.now(UTC)
    step = int(moment.timestamp()) // TOTP_STEP_SECONDS
    for offset in (0, -1, 1):
        candidate = step + offset
        if candidate <= admin.totp_last_step:
            continue
        generated = pyotp.TOTP(secret).at(candidate * TOTP_STEP_SECONDS)
        if hmac.compare_digest(generated, code.strip()):
            admin.totp_last_step = candidate
            return True
    return False


__all__ = [
    "IDLE_MINUTES",
    "RATE_LIMIT_MAX_FAILURES",
    "RATE_LIMIT_WINDOW_MINUTES",
    "SESSION_HOURS",
    "AdminExists",
    "AuthError",
    "RateLimitDecision",
    "check_rate_limit",
    "create_admin",
    "create_session",
    "csrf_matches",
    "find_admin",
    "find_session",
    "find_user",
    "first_admin",
    "hash_password",
    "record_attempt",
    "revoke_all_sessions",
    "revoke_session",
    "session_is_live",
    "totp_secret_for",
    "totp_uri",
    "touch_session",
    "DUMMY_PASSWORD_HASH",
    "verify_login_password",
    "verify_password",
    "verify_totp",
]
