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
- `DBMON_FIELD_KEY` (generate with the command in the README)
- `DBMON_LOCAL_TIMEZONE` (default `Asia/Tehran`)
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

Use the panel. You need one registered server and one storage directory.

1. Open **Jobs** and press **Create job**.
2. Name: `nightly-pg-prod`.
3. Server: pick the server from the list. The database field shows the
database on that server.
4. Schedule: `0 2 * * *` for 02:00 each day. The form shows the next three
run times in the job timezone. A bad cron is refused and nothing is saved.
5. Timezone: `Asia/Tehran` (or your site timezone).
6. Retention days: `30`. Retention copies: `7`.
7. Destination: `/var/lib/dbmon/backups` (a local directory on the host).
8. Second destination: optional. Pick a saved destination, or leave it empty.
9. Keep **Enabled** on and press **Create job**.

Cron expressions have five fields (minute, hour, day of month, month, day of
week) and run in the job timezone. Lists, ranges and steps are supported.

To change a schedule, open **Jobs**, press **Edit** on the job, change the
cron or timezone, check the next three run times, then press **Save changes**.
The scheduler reads the new schedule on its next tick, within 30 seconds.
Changing the schedule does not start a missed run.

You can also create a job with the API. Send the CSRF token from login:

```bash
curl -b cookies.txt -X POST http://127.0.0.1:8000/api/jobs \
  -H 'Content-Type: application/json' -H "X-CSRF-Token: <token>" \
  -d '{"name":"nightly-pg-prod","server_id":1,"schedule_cron":"0 2 * * *","timezone":"Asia/Tehran","storage_target":"/var/lib/dbmon/backups","retention_days":30,"retention_copies":7,"enabled":true}'
```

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
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon scheduler run --once
```

Then watch the service:

```bash
sudo journalctl -u dbmon-scheduler -f
```

The service runs `dbmon scheduler run`. It wakes every 30 seconds by default
(`DBMON_SCHEDULER_INTERVAL_SECONDS`) and writes one log line per tick:
`runs`, `missed`, `locked` and `errors` counts. The unit reads
`/opt/dbmon/.env`. Put the same values there as in the API environment file,
or point `EnvironmentFile` at one shared file.

The scheduler keeps its last handled occurrence in the `job_schedules`
table. After a restart it does not run the same occurrence again. A missed
occurrence younger than 6 hours (`DBMON_MISSED_RUN_MAX_HOURS`) runs once;
an older one is logged as `missed_run` and skipped. The job lock has one row
per job, so two schedulers cannot run the same job at the same time.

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

DBMON sends one message for a failed backup, a failed restore test and a
missing remote copy. Telegram, email and webhook are separate channels; a
repeated event for the same run is not sent again to the same channel. SMS
is present as an interface only and is not configured. Email and webhook
steps are in sections 11 and 12.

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

The bot token and the chat id are encrypted with `DBMON_FIELD_KEY` and are
never returned by `GET /api/settings/telegram`; it reports only `configured`
and `enabled`. Each message has the run id, the job name, what failed and
the UTC time. Sent events are recorded in `alert_deliveries`, so a failed
backup produces one message even if the scheduler retries the job.

If no message arrives, check that the bot is a member of the chat, that the
token is current, and that `DBMON_FIELD_KEY` did not change after the token
was saved.

## 11. Set up email alerts

Use an SMTP relay that accepts mail from the DBMON host.

1. Open **Settings → Alerts** and find **Email alerts**.
2. Fill in the SMTP host, port, user and password. Placeholders:
   `smtp.example.com`, `587`, `dbmon@example.com`.
3. Set **From address** and **To address**. The to address receives every
   alert.
4. Keep **TLS** on for STARTTLS on port 587. Turn it off only for a relay on
   the same host that does not offer TLS.
5. Keep **Enabled** on, press **Save email**, then **Send test email**.

The password is encrypted with `DBMON_FIELD_KEY` and is never returned by
the API. `GET /api/settings/email` reports `password_set` only. The same
events as Telegram go to this mailbox: failed backup, failed restore test
and missing remote copy. Each channel records its own delivery, so email
and Telegram each send once and a broken email server does not stop
Telegram.

The API form is the same:

```bash
curl -b cookies.txt -X PUT http://127.0.0.1:8000/api/settings/email \
  -H 'Content-Type: application/json' -H "X-CSRF-Token: <token>" \
  -d '{"host":"smtp.example.com","port":587,"username":"dbmon@example.com","password":"<smtp-password>","from_address":"dbmon@example.com","to_address":"ops@example.com","use_tls":true,"enabled":true}'
curl -b cookies.txt -X POST http://127.0.0.1:8000/api/settings/email/test \
  -H "X-CSRF-Token: <token>"
```

## 12. Set up a webhook

A webhook receives a small JSON body for the same events.

1. Open **Settings → Alerts** and find **Webhook alerts**.
2. Set the URL. It must start with `http://` or `https://`. Placeholder:
   `https://hooks.example.com/dbmon`.
3. Optional: set a shared secret. DBMON sends
   `X-DBMON-Signature: sha256=<hex>` when a secret is set. The hex value is
   HMAC-SHA256 over the exact request body, keyed with the shared secret.
4. Keep **Enabled** on, press **Save webhook**, then **Send test webhook**.

The body has these fields:

```json
{"detail":"exit code 1","event":"backup_failed","job_name":"nightly-pg-prod","run_id":12,"status":"failed","time":"2026-12-10T02:00:00+00:00"}
```

`time` is UTC. The request has a 10 second timeout and one retry. A failed
webhook is recorded with status `failed` and does not block the other
channels. Check a signature with Python:

```bash
python3 - <<'PY'
import hashlib, hmac
body = b'{"detail":"test message","event":"test","job_name":"test","run_id":0,"status":"ok","time":"2026-01-01T00:00:00+00:00"}'
print("sha256=" + hmac.new(b"<shared-secret>", body, hashlib.sha256).hexdigest())
PY
```

SMS is not configured. The provider interface and the settings fields exist,
but DBMON sends no text message until a site adds a provider.

## 7. Common failures

### Why did a run not start

Check these in order:

1. **The job is enabled.** Open **Jobs**. A disabled job shows a `disabled`
pill and the scheduler skips it. Press **Edit**, turn **Enabled** on and save.
2. **The service is running.** `systemctl status dbmon-scheduler`. If it is
not running, start it: `sudo systemctl start dbmon-scheduler`.
3. **The clock and timezone are right.** The panel preview shows the next
three run times. A cron time is in the job timezone, not the server timezone.
4. **The tick sees the job.** `sudo journalctl -u dbmon-scheduler -n 50`
shows one line per tick. `runs=0` with `locked=1` means the previous run is
still going.
5. **A run was missed.** A miss older than 6 hours is recorded as
`missed_run` and is not run. Use **Run now** on the Jobs screen for one fresh
backup.
6. **The run failed at once.** Open **Runs**, press **Open** on the run and
read the error and the manifest summary. The run log path is on the run row.


| Symptom | Cause | Action |
| --- | --- | --- |
| `tool_not_found` | The version path is missing | Set `DBMON_PG_DUMP_PATH_<version>` to the exact binary. Do not use a `latest` link. |
| `backup_timeout` | The dump ran longer than the timeout | Raise `DBMON_COMMAND_TIMEOUT_SECONDS` and check database load. |
| `artifact_too_small` | The dump wrote almost nothing | Check the database name and the login rights. Read the run log. |
| `checksum_mismatch` | The artifact changed after storage | Do not restore it. Keep the file for analysis and run a new backup. |
| Run stays `running` | The process stopped during a dump | The lock expires after the command timeout plus 10 minutes. The next tick can run. |
| Scheduler logs `locked` | A backup of the same job is still running | Wait. Do not start a second scheduler. |
| Job never runs | Cron or timezone is wrong, or the job is disabled | Run `dbmon scheduler run --once`, then use **Why did a run not start** below. |
| Job is `locked` in the log | A backup of the same job is still running | Wait for the run to finish. Do not start a second scheduler. |
| `missed_run` audit | The scheduler was down for more than 6 hours | Run the job by hand if a fresh backup is needed. |
| `DBMON_FIELD_KEY is not set` | The environment file is not loaded | Check the systemd unit and the file permissions. |
| `The stored credential cannot be decrypted` | The field key changed without rotation | Restore the old key, then run `dbmon secrets rotate` |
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
