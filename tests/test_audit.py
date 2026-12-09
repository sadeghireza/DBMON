"""Audit row tests."""

from __future__ import annotations

import json
from pathlib import Path

from app.db import create_db_engine, create_tables
from app.services.audit import record_event
from sqlmodel import Session


def test_record_event_stores_details(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    create_tables(engine)
    with Session(engine) as session:
        event = record_event(
            session,
            kind="backup_verified",
            actor="test",
            message="job finished",
            job_id=None,
            details={"size_bytes": 2048},
        )
        assert event.id is not None
        assert event.details is not None
        assert json.loads(event.details) == {"size_bytes": 2048}
