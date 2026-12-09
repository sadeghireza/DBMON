# DBMON architecture

DBMON is a self-hosted database backup manager for PostgreSQL and Oracle.
This document describes the design of piece 1 and the constraints that later
pieces must keep.

## Goals

- Scheduled backups with a version-correct client tool for each server.
- Off-host copies of every artifact.
- A health proof for every artifact: byte size and SHA-256 manifest.
- Restores only onto registered scratch servers, with operator approval.
- No self-registration. Authentication is through the company LDAP.
- No Django. Python 3.11+, FastAPI, SQLModel, SQLite in WAL mode, Alembic,
  React and Vite.

## Layers

```
app/
  core/       Pure domain. No web, no SQL, no subprocess.
  adapters/   Database engines and storage targets.
  services/   Scheduler, backup runner, verifier, restorer, notifier.
  models/     SQLModel tables.
  api/        FastAPI routers.
  cli.py      Command-line entry points.
web/          React + Vite + TypeScript panel.
alembic/      Schema migrations.
```

Dependencies point inward:

```
API / CLI -> services -> core
                |
                +-> adapters (interfaces from adapters/base.py)
models <- services (convert rows to core objects at the boundary)
```

`app.core` imports only the standard library. Adapters do not import
services. Services do not import FastAPI.

### Core

- `domain.py`: immutable dataclasses for servers, jobs, artifacts, runs,
  restore requests, retention and health rules.
- `enums.py`: `Engine`, `RunStatus`, `ApprovalState`, `RestoreStatus`, `Role`.
- `health.py`: size and checksum rules. Returns a `HealthReport` with issue
  codes.
- `retention.py`: pure function that selects runs for deletion.
- `schedule.py`: five-field cron parser and next-run calculation.
- `errors.py`: stable error codes for the API and the CLI.

### Adapters

One module per engine and one per storage target. An adapter is bound to one
tool version. It never looks up a `latest` symlink.

#### Engine adapter interface

`app/adapters/base.py` defines `EngineAdapter`:

```python
discover_tools() -> Toolchain
detect_version() -> str
capabilities() -> Capabilities
backup(server, credential, workdir, progress) -> BackupArtifact
verify(artifact_path, rules) -> HealthReport
restore(artifact_path, target, credential) -> RestoreOutcome
```

- `discover_tools` resolves absolute tool paths for the configured version.
- `detect_version` reads the client version from the tool itself.
- `capabilities` states the format, streaming and parallel restore support.
- `backup` writes a new artifact and reports progress in real bytes.
- `verify` checks the local file. The storage layer owns the manifest check.
- `restore` refuses a target that is not marked as scratch.

`CommandRunner` is the boundary to the operating system. Production uses
`SubprocessCommandRunner`; tests use a fake runner. A timeout sends SIGTERM
to the process group and then SIGKILL. A partial artifact is removed.

PostgreSQL uses `pg_dump --format=custom`. The dump goes to stdout and is
written to the artifact file in chunks, so progress is measured, not guessed.
The password is passed in `PGPASSWORD`, never in `argv`.

Oracle has the same interface and working `expdp`/`rman` discovery. Its
backup, verify and restore methods raise `NotImplementedError` until piece 2.

#### Storage interface

`StorageAdapter` defines:

```python
store(artifact, name) -> StoredArtifact
verify(name) -> HealthReport
exists(name) -> bool
delete(name) -> None
```

The local adapter copies the artifact, computes the SHA-256 during the copy,
compares it with the adapter result, rejects path traversal, and writes a
manifest beside the artifact:

```
<artifact>.sha256.json
{artifact, size_bytes, sha256, engine, database, created_at, stored_at}
```

Verification recomputes the file hash and compares both size and hash with
the manifest. SFTP and S3 are stubs behind the same interface.

## Job lifecycle

```
pending -> running -> succeeded -> verified
                   \-> failed
                   \-> timed_out
verified / succeeded -> failed   (a later verification failed)
```

- `pending`: a run row exists but no command has started.
- `running`: the engine command is in progress.
- `succeeded`: the dump finished and the artifact was stored.
- `verified`: size and SHA-256 match the manifest. This is the terminal good
  state.
- `failed`: a command exited non-zero, an adapter refused the work, or a
  health check failed.
- `timed_out`: the command exceeded `DBMON_COMMAND_TIMEOUT_SECONDS`.

The run row stores start and finish times, size, SHA-256, artifact path,
manifest path, log path and a short error. The log file holds progress lines
but never a password.

## Retention

`RetentionPolicy` has `keep_days` and `keep_copies`.

`select_for_deletion(runs, policy, now)` returns terminal runs that are older
than `keep_days` and outside the newest `keep_copies` successful runs. The
newest successful run is never selected. Running or pending runs are never
selected. The caller deletes the files first and then the rows.

## Backup schedule

Jobs use a five-field cron expression in UTC. `is_due` compares the next fire
time with the current time, using the last run as the reference. The
scheduler service only selects jobs; a later piece adds the long-running
process that launches them.

## Restore safety rules

1. A restore request names one run, one requester and one target.
2. An operator approves it. The requester cannot approve their own request.
3. The target must be a registered server with `is_scratch = true`.
4. The service checks the approval and the scratch flag. The engine adapter
   checks the scratch flag again.
5. The database name of the target is separate from the source. The target
   credential is used, not the source credential.
6. Every approval and execution is stored on the request row for the audit
   trail.

The PostgreSQL adapter can run `pg_restore`. Restore execution is not enabled
through the API in piece 1; only the rules and the service exist.

## Authentication

Piece 1 has no login. The API is expected to listen on localhost or behind an
authenticated reverse proxy.

The planned model:

- LDAP bind with a service account or the user's own bind.
- An LDAP group filter maps groups to roles: `admin`, `operator`, `viewer`.
- LDAPS is supported, including an internal CA supplied by the operator.
- No self-registration and no local user table.
- One optional break-glass local account. It is enabled by hand on the
  server, its use is audited, and it is never created by the application.

## Secrets

`DBMON_SECRET_KEY` is a Fernet key from the environment. Credentials are
encrypted before storage in the `secrets` table. The `servers` table stores
only `credential_ref`. Keys and clear-text passwords never appear in the
repository, logs or API responses.

## Notifications

Every channel is a plugin behind `NotificationChannel`. Piece 1 ships a log
channel. Email over SMTP, webhook, SMS gateway and Telegram will be separate
modules in `app/services` or `app/adapters`, selected by configuration.

## Testing

- Adapter tests use a fake `CommandRunner` for success, non-zero exit,
  timeout, small artifacts, checksum mismatch and progress.
- CLI tests run a fake `pg_dump` executable through a real subprocess.
- A real PostgreSQL test runs only when `DBMON_TEST_PG_*` variables and
  `pg_dump` are present. Otherwise it skips.
- Retention, cron, health, secrets, API and migrations have their own tests.

## Roadmap

**Piece 2 — Oracle and off-host copies.**
Data Pump and RMAN backup, verify and restore; SFTP and S3 copy; Oracle
version discovery through the database.

**Piece 3 — Restore execution.**
Approval API, restore worker, scratch target registry enforcement, restore
logs and health checks.

**Piece 4 — Auth and audit.**
LDAP bind, group mapping, sessions, CSRF protection, break-glass account,
audit log, role enforcement.

**Piece 5 — Notifications.**
SMTP, webhook, SMS gateway and Telegram plugins, retries and channel tests.

**Piece 6 — Panel.**
Charts per server and backup, health history, availability, restore request
screens, retention controls and admin pages.

**Piece 7 — Operations.**
Packaging without mandatory Docker, systemd units, backup of the DBMON
database, upgrade guide and metrics endpoint.
