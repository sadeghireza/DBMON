# Install DBMON offline

This guide installs DBMON on one Linux server. The archive contains the API,
the scheduler, the built panel and the built phone app. **No runtime request
goes to the internet.** Fonts, scripts and styles are served by DBMON itself.

Commands use these placeholders. Replace them with your own values.

| Placeholder | Meaning |
| --- | --- |
| `dbmon.example.com` | The panel DNS name. |
| `/opt/dbmon` | Application folder. |
| `/etc/dbmon/dbmon.env` | Environment file. |
| `/var/lib/dbmon` | Database, backups, work files and logs. |
| `dbmon` | Optional service user. |

Do not copy a real password or private key into this document.

## 1. Build the archive

Run this on a connected build machine, not on the client server:

```bash
cd dbmon
scripts/package.sh
```

The script runs `npm run build` and writes two files to `release/`:

- `dbmon-0.2.1-src.tar.gz`: source, migrations, deploy files, docs and the
  built `web/dist`.
- `dbmon-0.2.1-web.tar.gz`: only the built panel and phone app.

It prints the sha256 and the byte size. The archives are deterministic, so a
second run from the same source gives the same hashes.

## 2. Server requirements

- Linux x86_64 or arm64, systemd, nginx.
- Python **3.11 or newer**, `python3-venv`, `tar`, `gzip`.
- 2 CPU cores, 2 GiB RAM and free disk for the backup files.
- SQLite is the default database. No separate database server is needed.
- Node.js 18 or newer is needed only on the machine that builds the archive,
  not on the client server.
- Database client tools for each engine you back up:
  - PostgreSQL: one `pg_dump` and `pg_restore` per major version.
  - Oracle: `expdp`, `impdp` and optionally `rman`.
  - SQL Server: `sqlcmd`.
  - MySQL or MariaDB: `mysql`, `mysqldump` and `mysqlbinlog`.
  - MongoDB: `mongosh`, `mongodump` and `mongorestore`.
- An offline wheelhouse for Python packages. Build it on a connected machine:

```bash
python3 -m venv /tmp/dbmon-build
/tmp/dbmon-build/bin/pip download --dest /tmp/dbmon-wheels .
```

Copy `/tmp/dbmon-wheels` to the client server, for example to
`/opt/dbmon/wheels`.

## 3. Unpack and install

```bash
sudo install -d -m 0750 /opt/dbmon
sudo tar -xzf dbmon-0.2.1-src.tar.gz -C /opt/dbmon --strip-components=1
cd /opt/dbmon
sudo python3 -m venv .venv
sudo .venv/bin/pip install --no-index --find-links=/opt/dbmon/wheels .
```

The build output is already in `/opt/dbmon/web/dist`. Do not run `npm` on the
client server. The panel is served at `/`, `/app/` and `/m/` by the API.

Create the service user and the data folders:

```bash
sudo useradd --system --home /opt/dbmon --shell /usr/sbin/nologin dbmon
sudo install -d -m 0750 -o dbmon -g dbmon /var/lib/dbmon
sudo install -d -m 0750 -o dbmon -g dbmon /var/lib/dbmon/backups
sudo install -d -m 0750 -o dbmon -g dbmon /var/lib/dbmon/work
sudo install -d -m 0750 -o dbmon -g dbmon /var/lib/dbmon/logs
sudo chown -R dbmon:dbmon /opt/dbmon
```

The unit files below add `User=dbmon` and `Group=dbmon`. The shipped files in
`deploy/systemd` do not set a user and run as root. Add the two lines or keep
the root default. The service user needs read access to `/opt/dbmon` and the
environment file, and write access to `/var/lib/dbmon`.

## 4. Environment file

```bash
sudo install -d -m 0750 -o root -g dbmon /etc/dbmon
sudo install -m 0640 -o root -g dbmon /opt/dbmon/.env.example /etc/dbmon/dbmon.env
sudo editor /etc/dbmon/dbmon.env
```

The main keys, one line each:

| Key | Meaning |
| --- | --- |
| `DBMON_DATABASE_URL` | Database URL. Use `sqlite:////var/lib/dbmon/dbmon.db`. |
| `DBMON_FIELD_KEY` | Fernet key for stored secrets. Keep it outside the database. |
| `DBMON_FIELD_KEY_ID` | Label stored with each encrypted value. |
| `DBMON_FIELD_KEY_OLD` | Previous key, used only by `dbmon secrets rotate`. |
| `DBMON_LOCAL_TIMEZONE` | Time zone for the audit log local time. |
| `DBMON_PANEL_URL` | Public panel base URL used in alert links, for example `https://dbmon.example.com`. |
| `DBMON_STORAGE_ROOT` | Default local backup folder. |
| `DBMON_WORKDIR` | Temporary dump and upload folder. |
| `DBMON_LOG_DIR` | Log folder. |
| `DBMON_LOG_LEVEL` | `INFO` or `DEBUG`. |
| `DBMON_API_HOST` | Bind address. Keep `127.0.0.1`. |
| `DBMON_API_PORT` | API port. The shipped unit uses `8000`. |
| `DBMON_TRUSTED_PROXY` | `true` when nginx overwrites `X-Forwarded-For`. |
| `DBMON_REQUIRE_TOTP` | `true` to refuse a password-only login. |
| `DBMON_ADMIN_USER` | First super admin name. Used only when `users` is empty. |
| `DBMON_ADMIN_PASSWORD` | First super admin password. Hashed at seed time. |
| `DBMON_SCHEDULER_INTERVAL_SECONDS` | Scheduler tick, default `30`. |
| `DBMON_MISSED_RUN_MAX_HOURS` | Catch-up window for a missed run. |
| `DBMON_COMMAND_TIMEOUT_SECONDS` | Backup command timeout. |
| `DBMON_MIN_ARTIFACT_BYTES` | Smallest accepted backup file. |
| `DBMON_VAPID_PUBLIC_KEY` | Web Push public key. |
| `DBMON_VAPID_PRIVATE_KEY` | Web Push private key. |
| `DBMON_VAPID_SUBJECT` | Web Push contact, for example `mailto:admin@example.com`. |
| `DBMON_AGENT_SERVER_URL` | Server URL, only on an agent host. |
| `DBMON_AGENT_TOKEN_FILE` | Agent token file, mode `0600`. |
| `DBMON_AGENT_PIN_SHA256` | Optional agent certificate pin. |

Generate the field key on the client server:

```bash
cd /opt/dbmon
sudo -u dbmon .venv/bin/python -c \
  "from app.services.secrets import SecretCipher; print(SecretCipher.generate_key())"
```

Put the value in `DBMON_FIELD_KEY`. Set the file mode back to `0640` and the
owner to `root:dbmon`.

Set the first super admin:

```dotenv
DBMON_ADMIN_USER=owner
DBMON_ADMIN_PASSWORD=<strong-password>
```

The password is hashed with Argon2id on the first start. It is never logged.
After the account exists, remove both values, or leave the password empty. To
add more users, use the CLI:

```bash
cd /opt/dbmon
sudo -u dbmon .venv/bin/dbmon users add --username maria --role operator
sudo -u dbmon .venv/bin/dbmon users list
```

## 5. Database migration

```bash
cd /opt/dbmon
sudo -u dbmon .venv/bin/alembic upgrade head
```

The migration creates the schema. On an old `admin_users` database, migration
`0016_users_roles` renames the table to `users`, marks the existing row
`superadmin` and active, and keeps its password hash. The old login keeps
working. A fresh database seeds one super admin from the environment on the
first API start.

## 6. systemd units

Install the three units:

```bash
sudo install -m 0644 /opt/dbmon/deploy/systemd/dbmon-api.service /etc/systemd/system/
sudo install -m 0644 /opt/dbmon/deploy/systemd/dbmon-scheduler.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dbmon-api dbmon-scheduler
```

`dbmon-api.service`:

```ini
[Unit]
Description=DBMON API
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=dbmon
Group=dbmon
WorkingDirectory=/opt/dbmon
EnvironmentFile=/etc/dbmon/dbmon.env
ExecStart=/opt/dbmon/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/opt/dbmon /var/lib/dbmon

[Install]
WantedBy=multi-user.target
```

`dbmon-scheduler.service`:

```ini
[Unit]
Description=DBMON backup scheduler
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=dbmon
Group=dbmon
WorkingDirectory=/opt/dbmon
EnvironmentFile=/etc/dbmon/dbmon.env
ExecStart=/opt/dbmon/.venv/bin/dbmon scheduler run
Restart=always
RestartSec=10
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/opt/dbmon /var/lib/dbmon

[Install]
WantedBy=multi-user.target
```

There is **no separate uploader unit**. The API receives the chunked agent
upload. The agent is the client-side uploader and runs on the database host.
Its unit is `dbmon-agent.service` and it needs `agent.env` with the server URL
and token path. See `docs/AGENT.md`.

If you use a port other than 8000, add a drop-in:

```bash
sudo install -d /etc/systemd/system/dbmon-api.service.d
sudo tee /etc/systemd/system/dbmon-api.service.d/port.conf >/dev/null <<'EOF'
[Service]
ExecStart=
ExecStart=/opt/dbmon/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8092
EOF
sudo systemctl daemon-reload
sudo systemctl restart dbmon-api
```

## 7. nginx reverse proxy

TLS ends at nginx. The app listens on `127.0.0.1:8000`. Set
`DBMON_TRUSTED_PROXY=true` when nginx sets `X-Forwarded-For`.

```nginx
upstream dbmon_api {
    server 127.0.0.1:8000;
    keepalive 16;
}

server {
    listen 80;
    server_name dbmon.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name dbmon.example.com;

    ssl_certificate     /etc/letsencrypt/live/dbmon.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/dbmon.example.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;

    # One agent chunk is 16 MiB. Allow room for headers and retries.
    client_max_body_size 20m;

    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "same-origin" always;
    add_header X-Frame-Options "DENY" always;

    location = /m/api/events {
        proxy_pass http://dbmon_api;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 1h;
    }

    location / {
        proxy_pass http://dbmon_api;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Test and reload:

```bash
sudo nginx -t
sudo systemctl reload nginx
```

The app serves the strict headers on `/`, `/app/` and `/m/` too. Do not serve
`web/dist` from nginx directly, because then nginx must send every header.

Ports:

- `443`: public HTTPS.
- `80`: redirect only.
- `8000`: app on loopback. The drop-in example uses `8092`.
- `22`: SSH. Do not expose the app port to the internet.

## 8. First start and checks

```bash
sudo systemctl status dbmon-api --no-pager
curl -fsS http://127.0.0.1:8000/api/health
curl -fsS https://dbmon.example.com/api/health
```

Open `https://dbmon.example.com/`. Log in with the super admin from the
environment. The role shows in the header.

Check that the page has no external font:

```bash
grep -R "fonts.googleapis.com\|fonts.gstatic.com" /opt/dbmon/web/dist && echo FAIL || echo OK
```

The expected result is `OK`.

## 9. Backup and logs

Back up four things:

- the database;
- the environment file, because `DBMON_FIELD_KEY` decrypts stored secrets;
- `/var/lib/dbmon/backups`;
- the current code archive, for rollback.

For SQLite, stop the API for a cold copy, or use the online backup command:

```bash
sudo install -d -m 0700 /var/backups/dbmon
sudo -u dbmon sqlite3 /var/lib/dbmon/dbmon.db \
  ".backup '/var/backups/dbmon/dbmon-$(date +%F).db'"
sudo tar -C /etc -czf /var/backups/dbmon/etc-dbmon-$(date +%F).tar.gz dbmon
```

Logs:

```bash
sudo journalctl -u dbmon-api -u dbmon-scheduler -f
sudo ls -l /var/lib/dbmon/logs
```

Audit rows are in the panel under **Audit log**. The API keeps no log of
passwords or tokens.

## 10. Upgrade

1. Back up the database, the environment file, the backup folder and the
   current archive.
2. Unpack the new archive over the code folder.
3. Reinstall the Python package from the new wheelhouse.
4. Run the migration.
5. Restart both services.

```bash
sudo systemctl stop dbmon-api dbmon-scheduler
sudo tar -xzf dbmon-0.2.1-src.tar.gz -C /opt/dbmon --strip-components=1
cd /opt/dbmon
sudo .venv/bin/pip install --no-index --find-links=/opt/dbmon/wheels --upgrade .
sudo -u dbmon .venv/bin/alembic upgrade head
sudo systemctl start dbmon-api dbmon-scheduler
curl -fsS http://127.0.0.1:8000/api/health
```

The archive includes `web/dist`, so do not run `npm` on the server.

## 11. Rollback

The safest rollback restores the database backup from before the upgrade.
Migration `0016_users_roles` has a downgrade, but a database restore is simpler
and keeps every row.

```bash
sudo systemctl stop dbmon-api dbmon-scheduler
sudo mv /opt/dbmon /opt/dbmon.failed
sudo install -d -m 0750 /opt/dbmon
sudo tar -xzf dbmon-0.2.0-src.tar.gz -C /opt/dbmon --strip-components=1
sudo cp /var/backups/dbmon/dbmon-YYYY-MM-DD.db /var/lib/dbmon/dbmon.db
sudo chown dbmon:dbmon /var/lib/dbmon/dbmon.db
cd /opt/dbmon
sudo python3 -m venv .venv
sudo .venv/bin/pip install --no-index --find-links=/opt/dbmon/wheels .
sudo systemctl start dbmon-api dbmon-scheduler
```

If you must downgrade the schema without a database restore:

```bash
cd /opt/dbmon
sudo -u dbmon .venv/bin/alembic downgrade -1
```

Check the login and one test backup after a rollback.

## 12. Uninstall

```bash
sudo systemctl disable --now dbmon-api dbmon-scheduler
sudo rm /etc/systemd/system/dbmon-api.service
sudo rm /etc/systemd/system/dbmon-scheduler.service
sudo rm -rf /etc/systemd/system/dbmon-api.service.d
sudo rm -rf /opt/dbmon
sudo rm -rf /etc/dbmon
sudo systemctl daemon-reload
```

Remove the nginx site and reload nginx. Keep `/var/lib/dbmon` and
`/var/backups/dbmon` until you no longer need the backups:

```bash
sudo rm -rf /var/lib/dbmon /var/backups/dbmon
sudo userdel dbmon
```

## 13. Alert channels

The panel sends one message for a failed backup, a failed restore test, a
missing remote copy and a missed schedule. Each channel records its own
result, so one broken channel does not stop a backup or the other channels.

**Telegram**

1. Create a bot with BotFather and copy its token.
2. Add the bot to the group and get the group chat id. A group id starts with
   `-100`.
3. Open **Settings**, enter the bot token and group chat id, enable the
   channel and click **Send test message**.

The token and chat id are encrypted with `DBMON_FIELD_KEY` and are never
returned by the API. The sender uses `https://api.telegram.org` directly. It
retries HTTP 429 and 5xx replies with backoff and uses the standard
`HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY` variables.

**SMS**

SMS is off by default. The shipped `generic_http` driver covers a panel that
sends one HTTP request. Save one JSON object in **Settings**; the object is
encrypted as one blob and is never returned. A test message is sent with the
**Send test message** button.

```json
{
  "url": "https://sms.example.com/api/send",
  "method": "POST",
  "headers": {"Authorization": "Bearer replace-me"},
  "params": {
    "sender": "1000",
    "receptor": "09120000000",
    "message": "{message}"
  },
  "body_format": "form",
  "success_json_path": "status",
  "success_value": "ok"
}
```

- `url` is a template and may use `{message}` or any top-level string value.
- `method` is `GET` or `POST`.
- `params` values are templates; `{message}` is replaced with the alert text.
- `body_format` is `form` (default) or `json`.
- `success_status` checks the HTTP status; `success_json_path` with
  `success_value` checks one JSON field; `success_contains` checks the body.
- `timeout` is optional and defaults to 10 seconds.

A site with a different panel API implements `SmsDriver` and registers it in
`app/services/sms_alert.py`. No panel code changes are needed for a panel that
fits the generic driver.

## 14. Offline check

The product must work with no internet access:

- the panel and phone app load their fonts from the same origin;
- the font licence is at `/fonts/OFL.txt` and `/m/fonts/OFL.txt`;
- no page loads a script, style or font from a CDN;
- the API has no outbound call at start or at login;
- Web Push and alert channels are optional and use only the endpoints you
  configure.

Run this check after every upgrade:

```bash
grep -R "https://fonts.googleapis.com\|https://fonts.gstatic.com" \
  /opt/dbmon/web/dist && echo FAIL || echo OK
```
