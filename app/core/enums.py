"""Enumerations shared by the domain, the adapters and the persistence layer.

These values are stored as text in SQLite. Do not rename an existing member
without a migration that rewrites the stored rows.
"""

from __future__ import annotations

from enum import StrEnum


class Engine(StrEnum):
    """Database engines that DBMON can back up."""

    POSTGRESQL = "postgresql"
    ORACLE = "oracle"
    SQLSERVER = "sqlserver"
    MYSQL = "mysql"
    MARIADB = "mariadb"
    MONGODB = "mongodb"


class RunStatus(StrEnum):
    """Lifecycle states of one backup run.

    Allowed transitions:

    PENDING -> RUNNING -> SUCCEEDED -> VERIFIED
                       \\-> FAILED
                       \\-> TIMED_OUT
    VERIFIED -> VERIFIED_REMOTE when the remote copy is verified.
    SUCCEEDED / VERIFIED / VERIFIED_REMOTE -> FAILED on a later failure.

    Any terminal state may be replaced by a later verification result.
    """

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    VERIFIED = "verified"
    VERIFIED_REMOTE = "verified_remote"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    EXPIRED = "expired"


TERMINAL_RUN_STATUSES = frozenset(
    {
        RunStatus.SUCCEEDED,
        RunStatus.VERIFIED,
        RunStatus.VERIFIED_REMOTE,
        RunStatus.FAILED,
        RunStatus.TIMED_OUT,
        RunStatus.EXPIRED,
    }
)


class ApprovalState(StrEnum):
    """Approval state of a restore request."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class RestoreStatus(StrEnum):
    """Execution state of a restore request."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Role(StrEnum):
    """Roles mapped from LDAP groups. Only used by later pieces."""

    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"
