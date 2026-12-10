# DBMON runbook

Operational steps for one DBMON host. Commands assume the `dbmon` service
account and `/opt/dbmon` as the installation directory. Adjust the paths for
your site. Use `example.com` and `127.0.0.1` only in examples.

## 1. Install

```bash
sudo useradd --system --home /opt/dbmon --shell /usr/sbin/nologin dbmon
sudo mkdir -p /opt/dbmon /var/lib/dbmon /etc/dbmon
sudo chown -R dbmon:dbmon /opt/dbmon /var/lib/dbmon /etc/dbmon
```

Install the code and the Python environment:

```bash
cd /opt/dbmon
python3 -m venv .venv
.venv/bin/pip install .
```

Copy `.env.example` to `/etc/dbmon/dbmon.env` and set at least:

- `DBMON_DATABASE_URL=sqlite:////var/lib/dbmon/dbmon.db`
- `DBMON_SECRET_KEY` (generate with the command in the README)
- `DBMON_STORAGE_ROOT=/var/lib/dbmon/backups`
- `DBMON_WORKDIR=/var/lib/dbmon/work`
- `DBMON_LOG_DIR=/var/lib/dbmon/logs`
- the version-specific `DBMON_PG_DUMP_PATH_<version>` and
  `DBMON_PG_RESTORE_PATH_<version>` values

Protect the file:

```bash
sudo chmod 600 /etc/dbmon/dbmon.env
sudo chown dbmon:dbmon /etc/dbmon/dbmon.env
```

Apply the schema:

```bash
cd /opt/dbmon
sudo -u dbmon env $(grep -v '^#' /etc/dbmon/dbmon.env | xargs) .venv/bin/alembic upgrade head
```

Start the API and install the scheduler unit:

```bash
sudo cp deploy/systemd/dbmon-api.service /etc/systemd/system/
sudo cp deploy/systemd/dbmon-scheduler.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dbmon-api dbmon-scheduler
```

The API listens on `127.0.0.1:8000`. Put an authenticated proxy in front of
it until the auth piece is available.

## Create the admin, enroll 2FA, log in

Do this once, after the install and before you open the panel.

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon admin create --username admin
```

You are asked for the password twice. Use at least 12 characters. The
password is stored as an Argon2id hash and is never shown again.

Optional but recommended: enroll an authenticator app.

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon admin totp
```

Add the printed `otpauth://` URI or the secret to the app, then type one
6-digit code to confirm. To require it for every login, set
`DBMON_REQUIRE_TOTP=true` in the environment file and restart the API. To turn
it off: `dbmon admin totp --disable`.

Log in at the panel, or with curl:

```bash
curl -i -c cookies.txt -X POST http://127.0.0.1:8000/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"the-password"}'
```

With 2FA on, the first response says `totp_required`. Send the password and
the code again in one request with `"totp_code":"123456"`.

The response carries `csrf_token`. Send it as `X-CSRF-Token` on every
`POST`, `PUT` and `DELETE`:

```bash
curl -b cookies.txt -X POST http://127.0.0.1:8000/api/servers \
  -H 'Content-Type: application/json' -H "X-CSRF-Token: <token>" -d @server.json
```

Five failed logins in 15 minutes lock the login and return `429` with the
wait time. The panel shows the same message. See `docs/SECURITY.md`.

## 2. Register a server

```bash
echo 'change-me' | sudo -u dbmon /opt/dbmon/.venv/bin/dbmon servers add \
  --name pg-prod --engine postgresql --version 16 \
  --host 127.0.0.1 --port 5432 --database appdb \
  --username backup --password-stdin
```

Use a database login that can read the database and has no write rights.
The password is encrypted before it is stored.

## 3. Create the first job

Piece 2 has no job-create command. Run this one-time snippet as the service
account. Change the name, server, schedule, timezone and storage target.

```bash
cd /opt/dbmon
sudo -u dbmon env $(grep -v '^#' /etc/dbmon/dbmon.env | xargs) .venv/bin/python - <<'PY'
from sqlmodel import Session
from app.config import get_settings
from app.db import create_db_engine
from app.models import BackupJob, Server

engine = create_db_engine(get_settings().database_url)
with Session(engine) as session:
    server = session.query(Server).filter_by(name="pg-prod").one()
    session.add(BackupJob(
        name="nightly-pg-prod",
        server_id=server.id,
        schedule_cron="0 2 * * *",
        timezone="Asia/Tehran",
        storage_target="/var/lib/dbmon/backups",
        keep_daily=7,
        keep_weekly=4,
        keep_monthly=12,
    ))
    session.commit()
PY
```

Cron expressions have five fields and run in the job timezone. The default
timezone for a new model row is `Asia/Tehran`.

## 4. First backup

Run the job by hand before you trust the schedule:

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon backup run nightly-pg-prod
```

Expected result: exit code 0, status `verified`, an artifact in the storage
directory and a `<artifact>.dbmon.json` manifest next to it. With `--remote`,
the status is `verified_remote` after the copy matches by size and SHA-256.

Check the newest run:

```bash
sudo -u dbmon sqlite3 /var/lib/dbmon/dbmon.db \
  "select id,status,size_bytes,artifact_path from backup_runs order by id desc limit 3;"
```

Run the scheduler once and check the output:

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon-scheduler --once
```

Then watch the service:

```bash
sudo journalctl -u dbmon-scheduler -f
```

The daemon wakes every 30 seconds by default
(`DBMON_SCHEDULER_INTERVAL_SECONDS`).

## 5. Retention

Preview first:

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon retention apply nightly-pg-prod --dry-run
```

The dry run prints each artifact path and does not delete anything. Apply:

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon retention apply nightly-pg-prod
```

Retention keeps the newest run in each of the newest daily, weekly and
monthly buckets. It deletes only files inside the job storage root that have
a DBMON manifest. It removes the manifest first. A missing or foreign
manifest stops the deletion.

Retention runs after a verified backup. A failed backup never starts it.

When the job has a remote destination (SFTP or S3), retention prunes the
expired copies there as well. The dry run prints the remote names with the
local ones, and nothing is deleted. A remote delete is skipped when the
artifact name is unknown, and the report lists it under `skipped`.

## 6. Test that a backup restores

DBMON restores one run into a temporary database on the same PostgreSQL
server, compares every table with the fingerprint recorded in the manifest,
and drops the temporary database again.

Safety rules:

- the temporary database is always named `dbmon_verify_<random>`;
- a target that is not empty is refused;
- only a name that starts with `dbmon_verify_` can be dropped;
- the temporary database is dropped in every case, also after a failure.

Prerequisites:

- the run status is `verified` or `verified_remote`;
- the manifest has a `fingerprint` section (new backups record it);
- `DBMON_PSQL_PATH_<version>` points to the `psql` binary of that major
  version, for example `DBMON_PSQL_PATH_16=/usr/lib/postgresql/16/bin/psql`;
- `DBMON_PG_RESTORE_PATH_<version>` points to `pg_restore`;
- the backup login may create and drop databases, for example
  `ALTER ROLE backup CREATEDB;`.

Run the test:

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon restore-test 42
```

Exit code 0 means every table matched. Exit code 1 means the test failed or
was refused; the command prints the reason and each difference, for example
`public.orders: row count 1200 != 1198`. The result is stored on the run and
in the manifest under `restore_test`.

In the panel, open **Runs** and press **Restore test**. The table shows the
result of the last test and the detail.

If the manifest has no fingerprint, the test is refused. Set the psql path
and run a new backup; DBMON then records the table list and the row count per
table, plus a hash over 50 sampled rows per table. That read is cheap and
read-only, and it has a 120 second statement timeout. A missing psql path
only logs `fingerprint skipped`; the backup itself still succeeds.

Manual drill fallback:

1. Register a **scratch** server. Never use the source server.

```bash
echo 'scratch-password' | sudo -u dbmon /opt/dbmon/.venv/bin/dbmon servers add \
  --name pg-scratch --engine postgresql --version 16 \
  --host 127.0.0.1 --port 5433 --database restore_test \
  --username postgres --password-stdin --scratch
```

2. Find an artifact and its manifest in `/var/lib/dbmon/backups`.
3. Check the file size and SHA-256 with the stored manifest:

```bash
cd /var/lib/dbmon/backups
sha256sum nightly-pg-prod-<artifact>.dump
cat nightly-pg-prod-<artifact>.dump.sha256.json
```

The two SHA-256 values must match.

4. Restore to the scratch database with the matching `pg_restore` binary:

```bash
/usr/lib/postgresql/16/bin/pg_restore \
  --clean --if-exists --no-owner \
  --host 127.0.0.1 --port 5433 --username postgres \
  --dbname restore_test nightly-pg-prod-<artifact>.dump
```

Use `PGPASSWORD` from a protected environment, not from the command line.
5. Run a small read-only query on the scratch database and record the result.
6. Drop or recreate the scratch database after the drill.

Prefer `dbmon restore-test` above. It enforces the same rules on the source
server, without a second server. The safety rules are in
`docs/ARCHITECTURE.md`.

## 10. Set up alerts

DBMON sends one Telegram message for a failed backup, a failed restore test
and a missing remote copy. A repeated event for the same run is not sent
again.

1. In Telegram, talk to `@BotFather`: send `/newbot`, choose a name, and copy
the token. Placeholder: `123456789:AAExampleTokenDoNotUse`.
2. Add the bot to the chat or group and send it one message. For a group,
   give the bot at least the right to post.
3. Read the chat id (placeholder `-1001234567890`):

```bash
curl -s "https://api.telegram.org/bot123456789:AAExampleTokenDoNotUse/getUpdates"
```

The `chat.id` field in the answer is the value to use.
4. Open **Settings → Alerts**, paste the bot token and the chat id, keep
   **Enabled** on, and press **Save alerts**. Then press **Send test
   message** and check the chat.

The API does the same; the token and chat id are write-only:

```bash
curl -b cookies.txt -X PUT http://127.0.0.1:8000/api/settings/telegram \
  -H 'Content-Type: application/json' -H "X-CSRF-Token: <token>" \
  -d '{"bot_token":"123456789:AAExampleTokenDoNotUse","chat_id":"-1001234567890","enabled":true}'
curl -b cookies.txt -X POST http://127.0.0.1:8000/api/settings/telegram/test \
  -H "X-CSRF-Token: <token>"
```

The bot token and the chat id are encrypted with `DBMON_SECRET_KEY` and are
never returned by `GET /api/settings/telegram`; it reports only `configured`
and `enabled`. Each message has the run id, the job name, what failed and
the UTC time. Sent events are recorded in `alert_deliveries`, so a failed
backup produces one message even if the scheduler retries the job.

If no message arrives, check that the bot is a member of the chat, that the
token is current, and that `DBMON_SECRET_KEY` did not change after the token
was saved.

## 7. Common failures

| Symptom | Cause | Action |
| --- | --- | --- |
| `tool_not_found` | The version path is missing | Set `DBMON_PG_DUMP_PATH_<version>` to the exact binary. Do not use a `latest` link. |
| `backup_timeout` | The dump ran longer than the timeout | Raise `DBMON_COMMAND_TIMEOUT_SECONDS` and check database load. |
| `artifact_too_small` | The dump wrote almost nothing | Check the database name and the login rights. Read the run log. |
| `checksum_mismatch` | The artifact changed after storage | Do not restore it. Keep the file for analysis and run a new backup. |
| Run stays `running` | The process stopped during a dump | The lock expires after the command timeout plus 10 minutes. The next tick can run. |
| Scheduler logs `locked` | A backup of the same job is still running | Wait. Do not start a second scheduler. |
| Job never runs | Cron or timezone is wrong | Run `dbmon-scheduler --once` and check the job `timezone` and `schedule_cron`. |
| `missed_run` audit | The scheduler was down for more than 6 hours | Run the job by hand if a fresh backup is needed. |
| `DBMON_SECRET_KEY is not set` | The environment file is not loaded | Check the systemd unit and the file permissions. |
| Retention skips a file | Manifest is missing or outside the root | Inspect the path. Do not delete the file by hand without a backup. |
| `manifest_missing` | The sidecar is absent | Run a new backup. Do not restore the artifact. |
| `remote_copy_error` | The second destination refused the copy | Check SFTP access or the S3 keys and endpoint. The run is `failed`; no file was deleted. |

## 8. Add a second server as an SFTP destination

Use the panel: **Settings → Destinations → Add destination**. These values
are examples. Put your real host, user and key in the form; never commit
them.

1. Name: `backup-vps`
2. Kind: `SFTP`
3. Host: `backup.example.com`
4. Port: `22`
5. User: `dbmon`
6. Remote base path: `/var/backups/dbmon`
7. Password: the SFTP password, or leave it empty and set a key file path.
8. Key file path: `/etc/dbmon/id_ed25519` (optional)
9. Host key fingerprint: `SHA256:...` from `ssh-keygen -lf` on the second
   server (optional, but recommended).

Save, then press **Test connection**. DBMON writes one small probe file,
reads it back, compares the bytes and deletes it. A green line means the
path, key and rights work.

Assign it to a job on the same tab under **Remote copies per job**. The next
run copies the artifact after the local copy and manifest are healthy, then
marks the run `verified_remote`.

Run **Runs → Check copies** to read the local copy, the manifest and the
remote copy again at any time.

The same values can be set with the API: `POST /api/destinations`, then
`PUT /api/jobs/<id>/remote` with `{"remote_destination_id": <id>}`.

## 9. Verify artifacts

Check one run on every destination it was copied to:

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon verify 42
```

The table shows destination, size, hash and health. Exit code 1 means at
least one copy is not healthy.

Check every artifact in one destination:

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon integrity local:/var/lib/dbmon/backups
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon integrity s3://dbmon-backups/nightly
```

Run a backup with a second destination:

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon backup run nightly-pg-prod \
  --remote sftp://backup@backup.example.com:22/var/backups/dbmon
```

The SFTP password or key file, and the S3 keys, are read from the
`DBMON_SFTP_*` and `DBMON_S3_*` environment variables. Keep them in the
systemd environment file, not on the command line.
