# DBMON

Self-hosted database backup manager with scheduled backups, off-host copies,
verified restores and a web panel.

This repository contains the skeleton, the domain core, the PostgreSQL backup
path, the Oracle Data Pump path, local storage with SHA-256 manifests, the
CLI, the API, a time-zone aware scheduler daemon, job locks, catch-up,
daily/weekly/monthly retention, audit rows, the panel, the phone app and the
  test suite, the SQL Server path, the MySQL/MariaDB path and the MongoDB
path.

## Features

- PostgreSQL 11 to 17 backup through a version-specific `pg_dump`, custom
  format, real progress and a hard timeout.
- Local storage directory with a SHA-256 manifest beside each artifact.
- Size, checksum and path-traversal checks.
- Credentials encrypted with a Fernet key from the environment.
- Scheduler daemon (`dbmon-scheduler`) that wakes every 30 seconds, uses the
  job cron in the job timezone (default `Asia/Tehran`) and never overlaps a
  job with a database lock.
- Catch-up of a missed run once when it is less than 6 hours late. Older
  misses are recorded and skipped.
- Daily, weekly and monthly retention. Only files with a DBMON manifest are
  deleted, manifest first.
- Audit row and notifier call for every run outcome.
- CLI: `dbmon servers add`, `dbmon backup run <job>`,
  `dbmon retention apply <job> [--dry-run]`.
- FastAPI: `/api/health`, `/api/servers`, `/api/runs`.
- React + Vite panel source that lists servers and runs.
- Alembic migrations for the full schema.
- Oracle 19c, 21c and 23ai backup through `expdp`. The job names its own
  Oracle DIRECTORY object and DBMON checks it before every run; the
  environment path is only a default. Also a read-only fingerprint,
  a restore test into a throwaway schema on a separate test server, and a
  compatibility table in the panel and in `docs/ORACLE.md`. 11g and 12c are
  read-only best effort.
- SQL Server 2016 to 2022 backup through `sqlcmd`: full, differential and
  transaction log, with `CHECKSUM`, compression where the edition allows it,
  `STATS = 10` progress and a `RESTORE VERIFYONLY` result in the run record.
  The job names its backup folder on the server and DBMON checks it first.
  See `docs/SQLSERVER.md`.
- MySQL 5.7, 8.0, 8.4 and MariaDB 10.x backup through the `mysql` client:
  a `mysqldump --single-transaction` full dump and a binary log copy that
  flushes the logs, copies the newest files and records the position, with a
  scratch restore test. A differential kind is refused because MySQL has none.
  The dump folder is on the DBMON host and DBMON checks it first. See
  `docs/MYSQL.md`.
- MongoDB 4.4 to 8.0 backup through the MongoDB tools: a `mongodump` gzip
  archive, with `--oplog` on a replica set, and an oplog window copy with the
  start and end stamp and the term, plus a scratch restore test. A
  differential kind is refused because MongoDB has none. The dump folder is on
  the DBMON host and DBMON checks it first. See `docs/MONGODB.md`.
- SFTP and S3 destinations with the same storage interface.

## Layout

```
app/core        pure domain: servers, jobs, runs, retention, health, cron
app/adapters    PostgreSQL, Oracle, local/SFTP/S3 storage, command runner
app/services    scheduler, backup runner, verifier, restorer, retention,
                audit, locks, notifier, secrets
app/models      SQLModel tables
app/api         FastAPI routers
app/cli.py      command-line entry points
alembic/        migrations
tests/          pytest suite
web/            React + Vite + TypeScript panel
docs/           architecture, runbook, engine guide and decision records
deploy/         systemd units and deployment notes
```

## Quick start

Python 3.11 or newer is required.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Generate a field key and put it in `.env` as `DBMON_FIELD_KEY`. Keep the env
file at mode `0600`; the key must not live in the database:

```bash
python -c "from app.services.secrets import SecretCipher; print(SecretCipher.generate_key())"
```

Every stored database password, destination secret, SMTP password, webhook
secret, Telegram token and TOTP secret is encrypted with this key. The panel
never shows the clear value. To rotate the key, set `DBMON_FIELD_KEY_OLD` to
the current key and `DBMON_FIELD_KEY` to the new one, then run:

```bash
dbmon secrets rotate
```

Point `DBMON_PG_DUMP_PATH_<version>` at the matching client binary, for
example `/usr/lib/postgresql/16/bin/pg_dump`. Each supported version needs
its own path. Do not use a `latest` symlink.

Create the database and start the API:

```bash
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

A fresh database seeds one `superadmin` from `DBMON_ADMIN_USER` and
`DBMON_ADMIN_PASSWORD` on the first start. The password is hashed and is never
logged. An existing `admin_users` row keeps its password hash and becomes the
first `superadmin`, so the current login still works after the migration.

Add more people with a role. The password is read twice from the terminal, or
once from stdin:

```bash
dbmon users add --username maria --role operator
dbmon users set-role --username maria --role admin
dbmon users reset-password --username maria
dbmon users disable-2fa --username maria
dbmon users list
```

| Role | Can do |
| --- | --- |
| `viewer` | Read every page and the phone app. |
| `operator` | Also run jobs, stop runs and acknowledge alerts. |
| `admin` | Also create and edit servers, jobs, destinations and credentials; run, hold, restore-test and clean up. |
| `superadmin` | Everything, plus user management and settings. |

The last active super admin cannot be demoted, disabled or deleted. A user
cannot delete themselves. A role or password change closes that user's other
sessions at once.

Register a server. The password is read from stdin and stored encrypted:

```bash
echo 'change-me' | dbmon servers add \
  --name pg-local --engine postgresql --version 16 \
  --host 127.0.0.1 --port 5432 --database appdb \
  --username backup --password-stdin
```

Add a job with a short Python snippet:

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
        timezone="Asia/Tehran",
        storage_target="./backups",
        keep_daily=7,
        keep_weekly=4,
        keep_monthly=12,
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

## Scheduler

Run one tick:

```bash
dbmon-scheduler --once
```

Run the daemon:

```bash
dbmon-scheduler
```

The scheduler reads `DBMON_SCHEDULER_INTERVAL_SECONDS` (default 30) and
`DBMON_MISSED_RUN_MAX_HOURS` (default 6). Install
`deploy/systemd/dbmon-scheduler.service` for a permanent service.

A missed occurrence under 6 hours old runs once. An older miss writes one
`missed_run` audit row and does not run. The scheduler uses one lock row per
job, so two processes cannot run the same job.

## Retention

```bash
dbmon retention apply nightly-pg-local --dry-run
dbmon retention apply nightly-pg-local
```

Retention keeps the newest run in each of the newest daily, weekly and
monthly buckets. It deletes only files inside the job storage root that have a
DBMON manifest. It removes the manifest first. A failed backup never starts
retention.

## API

```bash
curl http://127.0.0.1:8000/api/health
curl http://127.0.0.1:8000/api/servers
curl http://127.0.0.1:8000/api/runs
```

Every API call except health, login and the agent pairing call needs a live
session and a CSRF token. Every protected route also has a role rule; a role
that is too weak gets `403`. Keep the API on localhost and put one TLS reverse
proxy in front. See [the security model](docs/SECURITY.md) and the
[offline installation guide](docs/INSTALL.md).

## Panel

```bash
cd web
npm install
npm run dev
```

Vite proxies `/api` to `http://127.0.0.1:8000`. `npm run build` type-checks
and builds the panel.

The header shows your role. The panel hides an action your role cannot use;
the server enforces the same rule. **Users** is visible to a super admin only.

Settings live in the panel under **Settings**:

- **Servers**: source databases, with the user, password, tool path and TLS
  mode. A password is written once and is never returned.
- **Destinations**: local folders, SFTP servers and S3 or MinIO buckets. Each
  has **Test connection**, which writes, reads back and deletes one probe
  file. The same tab assigns a remote destination to each backup job.
- **Runs**: status of every run, with **Check copies** for the local copy,
  the manifest and the remote copy.

## Phone app

The API serves a small read-only app at `/m/`. Open `https://<host>/m/` on a
phone, sign in with the same account, and use **Add to Home Screen**.

- Screens: Overview, Jobs, one job with its recent runs, and Alerts.
- A session that starts from the phone app is read-only. The API refuses every
  write from that session and writes a refused row in the audit log.
- Alerts arrive live over Server-Sent Events at `/m/api/events`. The app falls
  back to polling every 30 seconds when the stream drops.
- Web Push works when the app is closed. Set `DBMON_VAPID_PUBLIC_KEY` and
  `DBMON_VAPID_PRIVATE_KEY` (make them with `dbmon push keys`), then press
  **Enable notifications** on the phone. Sliders in the panel under
  **Settings → Phone notifications** send a test notification. A phone that
  fails three deliveries is disabled.

`npm run build` builds the panel and the phone app from the same tree. Vite
writes the phone app to `web/dist/m/`, and the API serves it at `/m/`.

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

- [Agent rules](AGENTS.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Runbook](docs/RUNBOOK.md)
- [Oracle support](docs/ORACLE.md)
- [SQL Server support](docs/SQLSERVER.md)
- [MySQL and MariaDB support](docs/MYSQL.md)
- [MongoDB support](docs/MONGODB.md)
- [The optional agent](docs/AGENT.md)
- [Backup-file retention](docs/RETENTION.md)
- [Adding a database engine](docs/ADDING_AN_ENGINE.md)
- [Contributing](CONTRIBUTING.md)
- [ADR 0001: no Django](docs/decisions/0001-no-django.md)
- [ADR 0002: LDAP instead of local users](docs/decisions/0002-ldap-instead-of-local-users.md)
- [ADR 0003: restore only onto registered scratch targets](docs/decisions/0003-restore-only-registered-scratch-targets.md)
- [Security policy](SECURITY.md)

## License

MIT. See [LICENSE](LICENSE).
