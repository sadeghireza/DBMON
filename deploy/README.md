# Deployment

Docker is not required. A plain service account and a Python virtual
environment are enough.

1. Create the `dbmon` system user and the directories:
   - `/opt/dbmon` for the code and the virtual environment
   - `/var/lib/dbmon` for the database, backups, work and logs
2. Install the application with `pip install .` in a virtual environment.
3. Copy `.env.example` to `/etc/dbmon/dbmon.env`, set `DBMON_SECRET_KEY`, the
   database URL and the version-specific tool paths. Restrict the file to the
   service user (`chmod 600`).
4. Run `alembic upgrade head`.
5. Install both units and start them:
   - `systemd/dbmon-api.service`
   - `systemd/dbmon-scheduler.service`
6. Put an authenticated reverse proxy in front of the API until the auth piece
   is delivered. Do not expose port 8000 to an untrusted network.

The API binds to `127.0.0.1` by default. The scheduler wakes every 30 seconds
and can be tested with:

```bash
sudo -u dbmon /opt/dbmon/.venv/bin/dbmon scheduler run --once
```

The scheduler unit name is `dbmon-scheduler.service`. Its unit reads
`/opt/dbmon/.env`, so keep that file readable by the `dbmon` user.

See `docs/RUNBOOK.md` for install, first backup, retention and restore drill
steps.
