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
  services/   Scheduler, backup runner, verifier, restorer, notifier,
              retention, audit and job locks.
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

Every destination implements one interface:

```python
put(source: Path, name: str) -> StoredArtifact
get(name: str, destination: Path) -> Path
exists(name: str) -> bool
stat(name: str) -> StorageStat
list() -> list[str]
delete(name: str) -> None
```

`put` streams a local file into the destination and returns a reference. A
reference never contains a credential.

Destinations:

- local directory (`local:/path` or a plain path);
- SFTP over paramiko (`sftp://user@host:port/path`), host keys checked
  against the system known_hosts file;
- S3 or S3-compatible storage (`s3://bucket/prefix`), with boto3, an optional
  endpoint URL (MinIO) and an optional region.

SFTP and S3 settings and credentials come from `DBMON_SFTP_*` and
`DBMON_S3_*` environment variables. Secret values are `SecretStr` fields, so
`repr(settings)` prints only `**********`.

##### Manifest

One JSON sidecar per artifact, named `<artifact>.dbmon.json`:

```json
{"format_version": 1, "artifact_name": "...", "engine": "postgresql",
 "engine_version": "16", "server_id": 1, "job_id": 1, "run_id": 7,
 "started_at": "...", "finished_at": "...", "size_bytes": 123,
 "sha256": "...", "destination": "local:./backups", "tool_version": "16.3"}
```

It is written before the artifact counts as healthy and read back on every
verification. A missing manifest, an unparsable manifest, a different
artifact name, a size or a hash mismatch means "not healthy". Retention
deletes the manifest first and only when it names the same artifact.

##### Second destination

After a successful local store and verify, the scheduler copies the artifact
and its manifest to the job remote destination, reads both back, and compares
the size and SHA-256 of the remote file with the manifest. Only then is the
run `verified_remote`. A failed copy keeps the run `failed` and deletes no
file.

`dbmon verify <run-id>` checks a run on every destination and prints a table
of destination, size, hash and health. `dbmon integrity <destination>` checks
every artifact in one destination and lists the bad ones.

## Job lifecycle

```
pending -> running -> succeeded -> verified -> expired
                   \-> failed
                   \-> timed_out
verified / succeeded -> failed   (a later verification failed)
```

- `pending`: a run row exists but no command has started.
- `running`: the engine command is in progress.
- `succeeded`: the dump finished and the artifact was stored.
- `verified`: size and SHA-256 match the manifest.
- `verified_remote`: the local copy is verified and the remote copy matched
  by size and SHA-256. This is the terminal good state for a remote job.
- `failed`: a command exited non-zero, an adapter refused the work, or a
  health check failed.
- `timed_out`: the command exceeded `DBMON_COMMAND_TIMEOUT_SECONDS`.
- `expired`: retention removed the artifact. The run row stays for history.

The run row stores start and finish times, size, SHA-256, artifact path,
manifest path, log path and a short error. The log file holds progress lines
but never a password.

## Retention

Piece 2 jobs use `BucketRetentionPolicy`: `keep_daily`, `keep_weekly` and
`keep_monthly`. Each value keeps the newest run in that many buckets. Buckets
use the job timezone, so a run at 00:30 local time belongs to that local day.
A value of zero disables the bucket. At least one bucket must be enabled.

`select_for_bucket_deletion(runs, policy)` only looks at successful runs. It
returns the runs that no daily, weekly or monthly bucket keeps. The piece 1
`RetentionPolicy` stays available for the older day/copy rule.

The service applies retention after a verified backup and on the
`dbmon retention apply` command. It never deletes a file that DBMON does not
own:

- the artifact and manifest must be inside the job storage root;
- the manifest must name the same artifact and contain a SHA-256 value;
- a missing, foreign or unreadable manifest stops the deletion;
- the manifest is deleted first, then the artifact.

A dry run prints the paths and changes nothing. A failed backup never starts
retention.

## Scheduler daemon

`dbmon-scheduler` is a separate systemd service. It wakes every 30 seconds
(`DBMON_SCHEDULER_INTERVAL_SECONDS`). On each tick it loads every enabled
job and computes the latest cron occurrence in the job timezone (default
`Asia/Tehran`).

State is stored in `job_schedules.last_due_at`. A new job uses its
`created_at` as the reference, so a time before the job existed does not
count. If the latest occurrence is newer than the state, DBMON handles it:

- younger than 6 hours (`DBMON_MISSED_RUN_MAX_HOURS`): run once and write a
  `catch_up` audit row when the run is late;
- older than 6 hours: write one `missed_run` audit row and skip the run.

Only the latest occurrence is used. A long outage never starts a backlog.

`job_locks` has one row per job id. The scheduler inserts the row before a
backup and deletes it in a `finally` block. A second process cannot insert
the same job id, so two runs of one job cannot overlap. A lease timestamp
allows a new process to take a lock left by a crashed process. The lease is
the command timeout plus ten minutes.

## Backup schedule

Jobs use a five-field cron expression in their own timezone. `is_due`
compares the next fire time with a reference time. `latest_occurrence`
returns the most recent fire time for catch-up decisions. The scheduler
daemon uses the state row and the lock table described above.

## Audit and notifications

Every run outcome writes an `audit_events` row with the actor, job, run,
message and JSON details. Catch-up runs, missed runs, scheduler errors,
retention actions and failed retention also write audit rows.

The scheduler and the CLI call the notifier interface after every run. The
only channel in this piece is the log channel. The interface is ready for
SMTP, webhook, SMS and Telegram modules.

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

This release has local accounts with the roles `viewer`, `operator`, `admin`
and `superadmin`, all Argon2id hashed. A fresh database seeds one super admin
from `DBMON_ADMIN_USER` and `DBMON_ADMIN_PASSWORD`; `dbmon users add --role`
adds the others. `app/core/roles.py` holds the permission matrix and every
route is checked against it by one dependency. Login sets an HttpOnly,
SameSite=Lax session cookie (`Secure` over HTTPS). Sessions last 12 hours
absolute and 60 minutes idle, carry the user id and a CSRF token that every
state-changing request must send as `X-CSRF-Token`. A role change applies on
the next request. An optional TOTP second factor can be enrolled with
`dbmon admin totp` and forced with `DBMON_REQUIRE_TOTP=true`. Five failed
logins per username and per IP in 15 minutes lock the login. Details are in
`docs/SECURITY.md`.

The API is expected to listen on localhost behind one TLS reverse proxy. The
app serves `/`, `/app/` and `/m/` and sends the CSP and HSTS headers on the
static HTML as well as the API.

Not in this release: LDAP, per-server membership and a self-service password
reset. The planned LDAP model stays in
`docs/decisions/0002-ldap-instead-of-local-users.md`.

## Secrets

`DBMON_FIELD_KEY` is a Fernet key from the environment. Credentials are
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

**Piece 2 — Scheduler and retention (delivered).**
Time-zone aware scheduler daemon, database job locks, six-hour catch-up,
daily/weekly/monthly retention, audit rows and notifier calls.

**Piece 3 — Storage destinations (delivered).**
One storage interface, working SFTP and S3-compatible destinations, a
verified second copy per job, the `<artifact>.dbmon.json` manifest,
`dbmon verify` and `dbmon integrity`.

**Next — Oracle.**
Data Pump and RMAN backup, verify and restore; Oracle version discovery
through the database.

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
