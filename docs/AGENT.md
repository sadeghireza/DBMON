# DBMON agent

The agent runs a backup on the database server. It is for a server that DBMON
cannot reach, for example a client site behind a firewall. The agent makes
only outbound HTTPS connections. It opens no port and needs no inbound rule.

The agent is a second backup path. The central scheduler does not run a job
that is assigned to an agent.

## What the agent can do

- Poll DBMON for the jobs assigned to it.
- Read its database credential for a job, run the local `pg_dump` or Oracle
  tool, and write the artifact and manifest to the destination in the job.
- Report the run result, size, hash, paths and manifest back to DBMON.

## What the agent cannot do

- It cannot see another agent's jobs or runs.
- It cannot work after it is revoked.
- It cannot ask DBMON to run a job that is not assigned to it.
- It does not open a listening socket, and it does not accept inbound
  connections.
- It does not send the database password anywhere except the local backup
  command. The password is not written to its log.

## 1. Install

Use the same Python version as DBMON (3.11 or later). The agent only needs
the database client tools that `dbmon backup` already uses.

```bash
sudo useradd --system --home /opt/dbmon-agent --shell /usr/sbin/nologin dbmon-agent
sudo mkdir -p /opt/dbmon-agent /var/lib/dbmon
sudo chown -R dbmon-agent:dbmon-agent /opt/dbmon-agent /var/lib/dbmon
```

Copy the DBMON code to `/opt/dbmon-agent`, then:

```bash
cd /opt/dbmon-agent
python3 -m venv .venv
.venv/bin/pip install .
```

Create `/opt/dbmon-agent/agent.env`:

```bash
DBMON_AGENT_SERVER_URL=https://dbmon.example.com
DBMON_AGENT_TOKEN_FILE=/var/lib/dbmon/agent.token
DBMON_AGENT_INTERVAL_SECONDS=60
DBMON_WORKDIR=/var/lib/dbmon/work
DBMON_LOG_DIR=/var/lib/dbmon/logs
DBMON_PG_DUMP_PATH_16=/usr/lib/postgresql/16/bin/pg_dump
DBMON_PG_RESTORE_PATH_16=/usr/lib/postgresql/16/bin/pg_restore
```

Protect the file and the token directory:

```bash
sudo chmod 600 /opt/dbmon-agent/agent.env
sudo chown dbmon-agent:dbmon-agent /opt/dbmon-agent/agent.env
sudo chmod 700 /var/lib/dbmon
```

The agent never needs `DBMON_SECRET_KEY` or a database URL. It does not read
the DBMON database.

## 2. systemd unit

The shipped unit is `deploy/systemd/dbmon-agent.service`. It runs as root by
default, like the DBMON units, so a fresh server needs no extra account. Add
`User=dbmon-agent` and `Group=dbmon-agent` if you created that user.

```bash
sudo cp deploy/systemd/dbmon-agent.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable dbmon-agent
```

Do not start it yet. Pair it first.

## 3. Firewall rule

Allow only outbound HTTPS. Do not add an inbound rule for DBMON.

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow out 443/tcp
sudo ufw enable
```

If the DBMON URL uses a non-standard port, allow only that outbound port.
The agent also needs the database port, usually on localhost or the LAN, for
the backup command.

## 4. Pair the agent

1. In the panel, open **Agents** and press **Create agent**. Give it the site
   name, for example `site-a`.
2. Copy the pairing token now. It is shown once and expires after one hour.
3. On the database server, save the token in a protected file:

```bash
sudo install -m 600 -o dbmon-agent -g dbmon-agent /dev/null /var/lib/dbmon/agent.token
sudo -u dbmon-agent tee /var/lib/dbmon/agent.token >/dev/null <<'TOKEN'
dbmon_pair_replace-with-the-real-token
TOKEN
```

4. Run one poll. The agent exchanges the pairing token for its own credential,
   saves it in the same file and starts polling:

```bash
sudo -u dbmon-agent /opt/dbmon-agent/.venv/bin/dbmon agent run --once
```

Expected output: `Paired with https://dbmon.example.com...` then
`Poll finished: jobs=0`.

5. Start the service:

```bash
sudo systemctl start dbmon-agent
sudo journalctl -u dbmon-agent -f
```

6. Open **Jobs**, edit a job and set **Run by** to the agent. The job storage
   destination must be a path on the agent host, for example
   `/var/lib/dbmon/backups`. The central scheduler skips this job.

## 5. Revoke an agent

Open **Agents** and press **Revoke**. The next poll returns 401 and the agent
stops. The service stays stopped until you pair a new agent.

To pair again, create a new agent token or a new agent, put the new token in
the token file, and restart the service.

## 6. Limits

- One job per agent is handled at a time, one after another.
- The agent writes the artifact and its manifest locally or to the destination
  in the job. The server does not delete agent artifacts. Apply retention on
  the agent side or with a separate policy.
- The run history and alerts are still on the DBMON server. A failed agent
  run sends the normal alerts.
- The agent credential is a random token. DBMON stores only its SHA-256 hash.
  The pairing token is also stored as a hash and it is single use.
