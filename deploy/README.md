# Deployment

Docker is not required. A plain Python virtual environment is enough.

Both units run as **root** by default, because a fresh install has no
service account and the virtual environment may point into `/root`. They do
not hide `/root` (`ProtectHome` is off), so the interpreter can start. If you
want a service account, create it, give it read access to `/opt/dbmon` and
the environment file, then add `User=` and `Group=` to both units.

1. Create `/opt/dbmon` for the code and the virtual environment, and
   `/var/lib/dbmon` if you keep the database, backups, work and logs there.
2. Install the application with `pip install .` in a virtual environment.
3. Copy `.env.example` to the environment file, set `DBMON_SECRET_KEY`, the
   database URL and the version-specific tool paths. Restrict the file
   (`chmod 600`).
   - API unit: `/etc/dbmon/dbmon.env`
   - scheduler unit: `/opt/dbmon/.env`
   Keep the two files in sync, or point both units at one file.
4. Run `alembic upgrade head`.
5. Install both units and start them:
   - `systemd/dbmon-api.service`
   - `systemd/dbmon-scheduler.service`
6. Put an authenticated reverse proxy in front of the API. Do not expose
   port 8000 to an untrusted network.

The units allow writes to `/opt/dbmon` and `/var/lib/dbmon`, so the data can
live under either path. The API binds to `127.0.0.1` by default. The
scheduler wakes every 30 seconds and can be tested with:

```bash
/opt/dbmon/.venv/bin/dbmon scheduler run --once
```

The scheduler unit name is `dbmon-scheduler.service`.

See `docs/RUNBOOK.md` for install, first backup, retention and restore drill
steps.
