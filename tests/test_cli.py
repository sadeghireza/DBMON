"""CLI tests, including a real subprocess dump through a fake pg_dump."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from app.cli import main
from app.db import create_db_engine, create_tables
from app.models import BackupJob, BackupRun, Secret, Server
from app.services.secrets import SecretCipher
from sqlmodel import Session, select


def write_fake_tool(tmp_path: Path, exit_code: int = 0) -> Path:
    binary = tmp_path / "bin" / "pg_dump"
    binary.parent.mkdir(parents=True, exist_ok=True)
    script = (
        "#!/usr/bin/env python3\n"
        "import sys\n"
        'if "--version" in sys.argv:\n'
        '    print("pg_dump (PostgreSQL) 16.3")\n'
        "    raise SystemExit(0)\n"
        f"sys.stdout.buffer.write(b'PGDMP' + b'p' * 4096)\n"
        f"raise SystemExit({exit_code})\n"
    )
    binary.write_text(script, encoding="utf-8")
    binary.chmod(0o755)
    return binary


def set_env(monkeypatch, tmp_path: Path, exit_code: int = 0) -> Path:
    binary = write_fake_tool(tmp_path, exit_code)
    monkeypatch.setenv("DBMON_DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setenv("DBMON_SECRET_KEY", SecretCipher.generate_key())
    monkeypatch.setenv("DBMON_STORAGE_ROOT", str(tmp_path / "backups"))
    monkeypatch.setenv("DBMON_WORKDIR", str(tmp_path / "work"))
    monkeypatch.setenv("DBMON_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("DBMON_PG_DUMP_PATH_16", str(binary))
    monkeypatch.setenv("DBMON_PG_RESTORE_PATH_16", str(binary))
    return binary


def seed_job(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'cli.db'}")
    create_tables(engine)
    cipher = SecretCipher(os.environ["DBMON_SECRET_KEY"])
    with Session(engine) as session:
        from app.core.domain import DatabaseCredential
        from app.services.secrets import save_credential

        secret = save_credential(
            session, cipher, "server:pg-test", DatabaseCredential("backup", "pw")
        )
        server = Server(
            name="pg-test",
            engine="postgresql",
            version="16",
            host="127.0.0.1",
            port=5432,
            database="appdb",
            credential_ref=secret.id,
        )
        session.add(server)
        session.commit()
        session.refresh(server)
        session.add(
            BackupJob(
                name="nightly",
                server_id=server.id or 0,
                schedule_cron="0 2 * * *",
                storage_target=str(tmp_path / "backups"),
            )
        )
        session.commit()


def test_servers_add_encrypts_the_password(
    monkeypatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    set_env(monkeypatch, tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO("real-password\n"))
    code = main(
        [
            "servers",
            "add",
            "--name",
            "pg-test",
            "--engine",
            "postgresql",
            "--version",
            "16",
            "--host",
            "127.0.0.1",
            "--database",
            "appdb",
            "--username",
            "backup",
            "--password-stdin",
        ]
    )
    assert code == 0
    assert "Registered server pg-test" in capsys.readouterr().out
    engine = create_db_engine(f"sqlite:///{tmp_path / 'cli.db'}")
    with Session(engine) as session:
        secret = session.exec(select(Secret)).one()
        assert "real-password" not in secret.ciphertext
        server = session.exec(select(Server)).one()
        assert server.credential_ref == secret.id


def test_backup_run_end_to_end_with_real_subprocess(
    monkeypatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    set_env(monkeypatch, tmp_path)
    seed_job(tmp_path)
    code = main(["backup", "run", "nightly"])
    assert code == 0
    output = capsys.readouterr().out
    assert "status verified" in output
    engine = create_db_engine(f"sqlite:///{tmp_path / 'cli.db'}")
    with Session(engine) as session:
        run = session.exec(select(BackupRun)).one()
        assert run.status == "verified"
        assert run.size_bytes and run.size_bytes > 0
        assert run.artifact_path and Path(run.artifact_path).is_file()
        assert run.manifest_path and Path(run.manifest_path).is_file()
        assert run.sha256 and len(run.sha256) == 64
    assert list((tmp_path / "logs").glob("*.log"))


def test_backup_run_records_a_failed_command(
    monkeypatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    set_env(monkeypatch, tmp_path, exit_code=3)
    seed_job(tmp_path)
    code = main(["backup", "run", "nightly"])
    assert code == 1
    assert "status failed" in capsys.readouterr().out
    engine = create_db_engine(f"sqlite:///{tmp_path / 'cli.db'}")
    with Session(engine) as session:
        run = session.exec(select(BackupRun)).one()
        assert run.status == "failed"
        assert run.error and "exit code 3" in run.error


def test_unknown_job_returns_exit_code_two(monkeypatch, tmp_path: Path) -> None:
    set_env(monkeypatch, tmp_path)
    assert main(["backup", "run", "does-not-exist"]) == 2
