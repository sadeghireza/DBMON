"""Roles, permissions and the one route matrix.

The matrix is the source of truth for who may call each route. The API
dependency ``enforce_route_permission`` reads it on every request. A route
that is not listed here is refused, so a new route cannot be public by
accident.

Weakest to strongest: viewer, operator, admin, superadmin. A stronger role
has every permission of the weaker role.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    """The four roles, weakest to strongest."""

    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMIN = "admin"
    SUPERADMIN = "superadmin"


ROLE_RANK: dict[Role, int] = {
    Role.VIEWER: 10,
    Role.OPERATOR: 20,
    Role.ADMIN: 30,
    Role.SUPERADMIN: 40,
}

ROLE_LABELS: dict[Role, str] = {
    Role.VIEWER: "Viewer",
    Role.OPERATOR: "Operator",
    Role.ADMIN: "Admin",
    Role.SUPERADMIN: "Super admin",
}


class Permission(StrEnum):
    """One named action. Routes use a permission, not a role name."""

    READ = "read"
    SESSION = "session"
    RUN_JOBS = "run_jobs"
    STOP_RUNS = "stop_runs"
    ACK_ALERTS = "ack_alerts"
    MANAGE_SERVERS = "manage_servers"
    MANAGE_JOBS = "manage_jobs"
    MANAGE_DESTINATIONS = "manage_destinations"
    MANAGE_AGENTS = "manage_agents"
    MANAGE_SETTINGS = "manage_settings"
    MANAGE_USERS = "manage_users"
    RESTORE_TEST = "restore_test"
    HOLD = "hold"
    CLEANUP = "cleanup"


# Who can do what, in one table.
PERMISSION_MIN_ROLE: dict[Permission, Role] = {
    Permission.READ: Role.VIEWER,
    Permission.SESSION: Role.VIEWER,
    Permission.RUN_JOBS: Role.OPERATOR,
    Permission.STOP_RUNS: Role.OPERATOR,
    Permission.ACK_ALERTS: Role.OPERATOR,
    Permission.MANAGE_SERVERS: Role.ADMIN,
    Permission.MANAGE_JOBS: Role.ADMIN,
    Permission.MANAGE_DESTINATIONS: Role.ADMIN,
    Permission.MANAGE_AGENTS: Role.ADMIN,
    Permission.RESTORE_TEST: Role.ADMIN,
    Permission.HOLD: Role.ADMIN,
    Permission.CLEANUP: Role.ADMIN,
    Permission.MANAGE_SETTINGS: Role.SUPERADMIN,
    Permission.MANAGE_USERS: Role.SUPERADMIN,
}

PUBLIC_ROUTE_PATHS = frozenset({"/api/auth/login", "/api/health"})
AGENT_ROUTE_PREFIX = "/api/agent/"

# (method, FastAPI path template, permission). Read routes are viewer level.
ROUTE_PERMISSIONS: tuple[tuple[str, str, Permission], ...] = (
    # auth
    ("GET", "/api/auth/session", Permission.SESSION),
    ("POST", "/api/auth/logout", Permission.SESSION),
    # servers
    ("GET", "/api/servers", Permission.READ),
    ("POST", "/api/servers", Permission.MANAGE_SERVERS),
    ("POST", "/api/servers/{server_id}/test", Permission.MANAGE_SERVERS),
    ("PUT", "/api/servers/{server_id}", Permission.MANAGE_SERVERS),
    ("DELETE", "/api/servers/{server_id}", Permission.MANAGE_SERVERS),
    # destinations
    ("GET", "/api/destinations", Permission.READ),
    ("POST", "/api/destinations", Permission.MANAGE_DESTINATIONS),
    ("PUT", "/api/destinations/{destination_id}", Permission.MANAGE_DESTINATIONS),
    ("DELETE", "/api/destinations/{destination_id}", Permission.MANAGE_DESTINATIONS),
    ("POST", "/api/destinations/{destination_id}/test", Permission.MANAGE_DESTINATIONS),
    # jobs
    ("GET", "/api/jobs", Permission.READ),
    ("POST", "/api/jobs", Permission.MANAGE_JOBS),
    ("GET", "/api/jobs/kinds", Permission.READ),
    ("POST", "/api/jobs/validate", Permission.READ),
    ("POST", "/api/jobs/location/check", Permission.READ),
    ("GET", "/api/jobs/preview", Permission.READ),
    ("GET", "/api/jobs/{job_id}/retention-plan", Permission.READ),
    ("POST", "/api/jobs/{job_id}/retention-preview", Permission.READ),
    ("GET", "/api/jobs/{job_id}/cleanups", Permission.READ),
    ("PUT", "/api/jobs/{job_id}", Permission.MANAGE_JOBS),
    ("DELETE", "/api/jobs/{job_id}", Permission.MANAGE_JOBS),
    ("PUT", "/api/jobs/{job_id}/remote", Permission.MANAGE_JOBS),
    ("POST", "/api/jobs/{job_id}/duplicate", Permission.MANAGE_JOBS),
    ("POST", "/api/jobs/{job_id}/run", Permission.RUN_JOBS),
    ("POST", "/api/jobs/{job_id}/cleanup", Permission.CLEANUP),
    # runs
    ("GET", "/api/runs", Permission.READ),
    ("GET", "/api/runs/{run_id}", Permission.READ),
    ("GET", "/api/runs/{run_id}/checks", Permission.READ),
    ("POST", "/api/runs/{run_id}/restore-test", Permission.RESTORE_TEST),
    # artifacts
    ("GET", "/api/artifacts", Permission.READ),
    ("POST", "/api/artifacts/{run_id}/hold", Permission.HOLD),
    ("GET", "/api/artifacts/{run_id}/download", Permission.READ),
    # audit
    ("GET", "/api/audit", Permission.READ),
    ("GET", "/api/audit/options", Permission.READ),
    ("GET", "/api/audit/export.csv", Permission.READ),
    # agents
    ("GET", "/api/agents", Permission.READ),
    ("POST", "/api/agents", Permission.MANAGE_AGENTS),
    ("POST", "/api/agents/{agent_id}/revoke", Permission.MANAGE_AGENTS),
    ("POST", "/api/agents/{agent_id}/pin", Permission.MANAGE_AGENTS),
    ("POST", "/api/agents/runs/{run_id}/control", Permission.STOP_RUNS),
    # settings
    ("GET", "/api/settings/telegram", Permission.READ),
    ("PUT", "/api/settings/telegram", Permission.MANAGE_SETTINGS),
    ("POST", "/api/settings/telegram/test", Permission.MANAGE_SETTINGS),
    ("GET", "/api/settings/email", Permission.READ),
    ("PUT", "/api/settings/email", Permission.MANAGE_SETTINGS),
    ("POST", "/api/settings/email/test", Permission.MANAGE_SETTINGS),
    ("GET", "/api/settings/webhook", Permission.READ),
    ("PUT", "/api/settings/webhook", Permission.MANAGE_SETTINGS),
    ("POST", "/api/settings/webhook/test", Permission.MANAGE_SETTINGS),
    ("GET", "/api/settings/sms", Permission.READ),
    ("PUT", "/api/settings/sms", Permission.MANAGE_SETTINGS),
    ("POST", "/api/settings/sms/test", Permission.MANAGE_SETTINGS),
    ("GET", "/api/settings/push", Permission.READ),
    ("POST", "/api/settings/push/test", Permission.MANAGE_SETTINGS),
    # users
    ("GET", "/api/users", Permission.MANAGE_USERS),
    ("POST", "/api/users", Permission.MANAGE_USERS),
    ("PATCH", "/api/users/{user_id}", Permission.MANAGE_USERS),
    ("DELETE", "/api/users/{user_id}", Permission.MANAGE_USERS),
    ("POST", "/api/users/{user_id}/password", Permission.MANAGE_USERS),
    ("POST", "/api/users/{user_id}/totp/disable", Permission.MANAGE_USERS),
    # dashboard and phone
    ("GET", "/api/stats/dashboard", Permission.READ),
    ("GET", "/m/api/overview", Permission.READ),
    ("GET", "/m/api/jobs", Permission.READ),
    ("GET", "/m/api/jobs/{job_id}", Permission.READ),
    ("GET", "/m/api/alerts", Permission.READ),
    ("GET", "/m/api/events", Permission.READ),
    ("GET", "/m/api/push/key", Permission.READ),
    ("GET", "/m/api/push/status", Permission.READ),
    ("POST", "/m/api/push/subscribe", Permission.SESSION),
    ("POST", "/m/api/push/unsubscribe", Permission.SESSION),
    # engine support tables
    ("GET", "/api/oracle/compatibility", Permission.READ),
    ("GET", "/api/sqlserver/compatibility", Permission.READ),
    ("GET", "/api/mysql/compatibility", Permission.READ),
    ("GET", "/api/mongodb/compatibility", Permission.READ),
)

_ROUTE_POLICY: dict[tuple[str, str], Permission] = {
    (method, path): permission for method, path, permission in ROUTE_PERMISSIONS
}


def is_role(value: str) -> bool:
    """Return true for one of the four role names."""
    try:
        Role(value)
    except ValueError:
        return False
    return True


def role_allows(role: str, permission: Permission) -> bool:
    """Return true when this stored role may use the permission."""
    try:
        current = Role(role)
    except ValueError:
        return False
    return ROLE_RANK[current] >= ROLE_RANK[PERMISSION_MIN_ROLE[permission]]


def permission_for(method: str, path: str) -> Permission | None:
    """Return the permission for one route, or None for a public route.

    Raise ``KeyError`` for a route that is not in the matrix. The caller
    refuses that request, so a missing entry cannot make a route public.
    """
    verb = method.upper()
    if verb in {"HEAD", "OPTIONS"}:
        verb = "GET"
    if path in PUBLIC_ROUTE_PATHS or path.startswith(AGENT_ROUTE_PREFIX):
        return None
    return _ROUTE_POLICY[(verb, path)]


def routes_for_role(role: Role) -> list[tuple[str, str, Permission]]:
    """Return the routes this role may call. Used by the docs and the panel."""
    return [
        (method, path, permission)
        for method, path, permission in ROUTE_PERMISSIONS
        if ROLE_RANK[role] >= ROLE_RANK[PERMISSION_MIN_ROLE[permission]]
    ]


__all__ = [
    "AGENT_ROUTE_PREFIX",
    "PERMISSION_MIN_ROLE",
    "PUBLIC_ROUTE_PATHS",
    "ROLE_LABELS",
    "ROLE_RANK",
    "ROUTE_PERMISSIONS",
    "Permission",
    "Role",
    "is_role",
    "permission_for",
    "role_allows",
    "routes_for_role",
]
