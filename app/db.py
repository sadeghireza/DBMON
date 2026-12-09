"""Database engine setup for SQLite in WAL mode."""

from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine


def create_db_engine(database_url: str) -> Engine:
    """Create a SQLite engine with WAL and foreign keys enabled.

    A non-SQLite URL is accepted so tests and future deployments can point at
    another supported database, but SQLite is the supported default.
    """
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    engine = create_engine(database_url, connect_args=connect_args)

    if database_url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def create_tables(engine: Engine) -> None:
    """Create tables directly. Alembic is the production path."""
    SQLModel.metadata.create_all(engine)


def session_factory(engine: Engine):
    """Return a Session factory bound to one engine."""
    return lambda: Session(engine)
