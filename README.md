# DBMON

Self-hosted database backup manager with scheduled backups, off-host copies,
verified restores and a web panel.

This repository contains **piece 1**: the skeleton, the domain core, the
PostgreSQL backup path, local storage with SHA-256 manifests, the CLI, a
read-only API and the test suite. Oracle, SFTP, S3, auth, notifications and
restore execution are stubs or later pieces.

## Features in this piece

- PostgreSQL 11 to 17 backup through a version-specific `pg_dump`, custom
  format, real progress and a hard timeout.
- Local storage directory with a SHA-256 manifest beside each artifact.
- Size, checksum and path-traversal checks.
- Credentials encrypted with a Fernet key from the environment.
- CLI: `dbmon servers add`, `dbmon backup run <job>`.
- FastAPI: `/api/health`, `/api/servers`, `/api/runs`.
- React + Vite panel source that lists servers and runs.
- Alembic migration for the full piece 1 schema.
- Oracle `expdp`/`rman` discovery and an interface-complete stub.
- SFTP and S3 adapter stubs with the same storage interface.

## Layout

```
app/core        pure domain: servers, jobs, runs, retention, health, cron
app/adapters    PostgreSQL, Oracle stub, local/SFTP/S3 storage, command runner
app/services    backup runner, scheduler, verifier, restorer, notifier, secrets
app/models      SQLModel tables
app/api         FastAPI routers
app/cli.py      command-line entry points
alembic/        migrations
tests/          pytest suite
web/            React + Vite + TypeScript panel
docs/           architecture and decision records
deploy/         systemd unit and deployment notes
```

## Quick start

Python 3.11 or newer is required.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Generate a key and put it in `.env` as `DBMON_SECRET_KEY`:

```bash
python -c "from app.services.secrets import SecretCipher; print(SecretCipher.generate_key())"
```

Point `DBMON_PG_DUMP_PATH_<version>` at the matching client binary, for
example `/usr/lib/postgresql/16/bin/pg_dump`. Each supported version needs
its own path. Do not use a `latest` symlink.

Create the database and start the API:

```bash
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Register a server. The password is read from stdin and stored encrypted:

```bash
echo 'change-me' | dbmon servers add \
  --name pg-local --engine postgresql --version 16 \
  --host 127.0.0.1 --port 5432 --database appdb \
  --username backup --password-stdin
```

Piece 1 has no job-create command. Add a job with a short Python snippet:

```bash
python - <<'PY'
from sqlmodel import Session
from app.config import get_settings
from app.db import create_db_engine
from app.models import BackupJob, Server

engine = create_db_engine(get_settings().database_url)
with Session(engine) as session:
    server = session.query(Server).filter_by(name="pg-local").one()
    session.add(BackupJob(
        name="nightly-pg-local",
        server_id=server.id,
        schedule_cron="0 2 * * *",
        storage_target="./backups",
        retention_days=30,
        retention_copies=7,
        tags="nightly,local",
    ))
    session.commit()
PY
```

Run one backup:

```bash
dbmon backup run nightly-pg-local
```

The run is stored with its status, size, SHA-256 and artifact path. The
manifest is written next to the artifact as `<name>.sha256.json`.

## API

```bash
curl http://127.0.0.1:8000/api/health
curl http://127.0.0.1:8000/api/servers
curl http://127.0.0.1:8000/api/runs
```

The API is read-only in this piece and has no login. Keep it on localhost or
behind an authenticated proxy.

## Panel

```bash
cd web
npm install
npm run dev
```

Vite proxies `/api` to `http://127.0.0.1:8000`. `npm run build` type-checks
and builds the panel.

## Tests

```bash
ruff check .
pytest
python scripts/check_repo_hygiene.py
```

The suite uses a fake command runner. It also runs a real `pg_dump`
subprocess through a fake executable in the CLI tests. To test against a
throwaway PostgreSQL server, set `DBMON_TEST_PG_HOST`, `DBMON_TEST_PG_PORT`,
`DBMON_TEST_PG_DATABASE`, `DBMON_TEST_PG_USER`, `DBMON_TEST_PG_PASSWORD` and
optional `DBMON_TEST_PG_VERSION`; otherwise that test skips.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [ADR 0001: no Django](docs/decisions/0001-no-django.md)
- [ADR 0002: LDAP instead of local users](docs/decisions/0002-ldap-instead-of-local-users.md)
- [ADR 0003: restore only onto registered scratch targets](docs/decisions/0003-restore-only-registered-scratch-targets.md)
- [Security policy](SECURITY.md)

## License

MIT. See [LICENSE](LICENSE).
