# The optional agent

Some client sites will not open a port to DBMON. The agent is a small program
inside their network. It makes only outbound HTTPS connections to DBMON, takes
its own jobs from the queue, runs the backup locally, and sends the result
back. Nothing listens on an inbound port at the client.

## What leaves the client network

| Leaves | Stays |
| --- | --- |
| Job id, run id and status | Database rows, except the fingerprint counts |
| Progress bytes, duration, size and SHA-256 | The dump or archive file, unless the job says upload |
| The artifact, only when the job delivery is `upload` | Database password in a request, only for the job the site owns |
| The manifest (tool version, fingerprint, artifact name) | Agent secret and TLS pin |
| Agent version, host name and the server certificate fingerprint it saw | The 0600 secret file and the local dump folder |

The server never sends a shell command, a script or a free-form argument. The
agent validates every field of a job against a fixed list, and it refuses an
unknown field or an unknown job type. Only the backup kinds that DBMON already
knows can run.

## Outbound only

- One direction: the agent dials `https://<dbmon>` on port 443. The panel and
  the database ports are never opened to DBMON.
- The server certificate is verified against the system trust store. The
  host name is checked.
- A SHA-256 pin is optional. It goes in `DBMON_AGENT_PIN_SHA256` or
  `--pin-sha256`. When the pin and the certificate differ, the agent refuses
  the call and the panel shows "The server certificate does NOT match the pin."
- A failed poll waits with exponential backoff (5 s, 10 s, 20 s … up to
  300 s, with jitter). It is never a tight loop.
- A `401` stops the agent: the credential was revoked or is no longer valid.

## Enrolment

1. The super admin opens **Agents** in the panel, enters a site name and gets
   a one-time token. The token is shown once and expires after one hour.
2. The installer takes that token as its only input. It writes the token to
   the secret file and starts the service.
3. On the first poll the agent exchanges the token for its own long-lived
   secret. The server clears the token hash, so the token cannot be used again.
4. The agent stores the secret in a file with mode 0600. On Windows the file
   has an ACL for `SYSTEM` and `Administrators` only.
5. The site page shows connected or waiting, the version, the host name and
   the last heartbeat.

## Install

Linux, as root:

```sh
sudo deploy/agent/install-linux.sh dbmon_pair_...
```

The script creates the `dbmon-agent` service account, `/var/lib/dbmon-agent`,
`/etc/dbmon-agent/agent.env` (0640), the token file (0600), and
`dbmon-agent.service`. It enables and starts the unit.

Uninstall:

```sh
sudo deploy/agent/uninstall-linux.sh
```

Windows, in an elevated PowerShell:

```powershell
.\deploy\agent\install-windows.ps1 -Token dbmon_pair_...
```

The script uses NSSM. It creates the `DBMONAgent` service, writes
`C:\ProgramData\DBMON\agent.token` with an ACL for `SYSTEM` and
`Administrators`, and starts the service. Uninstall with
`deploy\agent\uninstall-windows.ps1`.

The service account needs the database client tools and the same least
privilege as a direct backup: `pg_dump`/`pg_restore` for PostgreSQL, `expdp`
and `impdp` for Oracle, `sqlcmd` for SQL Server, the MySQL client tools, or
the MongoDB tools. It needs no inbound firewall rule.

## Work, lease and stop

- The agent polls `/api/agent/jobs` and sees only jobs assigned to its site.
- `POST /api/agent/runs` claims one job with a lease. A second claim on the
  same job is refused with `409` while the lease is live. A crashed agent
  loses its lease when it expires.
- One job runs at a time. The agent reports byte progress, and the server
  returns any `stop` or `kill` request. The agent stops at the next safe point
  and reports `stopped`.
- Uploads are chunked. Each chunk carries its offset, and the server appends
  at that offset. A retry asks `GET /api/agent/uploads/<id>` for the current
  offset and resumes. The complete call checks the size and SHA-256 before the
  bytes enter the artifact store. A bad checksum is refused.
- With delivery `local`, the file stays in the dump folder on the agent host
  and the run records that path.

## Revoke

Panel: **Agents → Revoke**. The credential hash is dropped, so the next poll
is refused with `401`. The agent stops. Then run the uninstall script on the
client host to remove the unit, the secret and the folder. Revoke first: the
uninstall alone does not stop an old copy that still holds a valid secret.

## Limits

- A sharded cluster and a client proxy that blocks outbound 443 both need
  local changes. The agent cannot help there.
- The agent does not open a tunnel and does not forward a port.
- The server cannot start a job on an agent. The agent polls.
- A stop takes effect at the next progress report or chunk boundary, not in
  the middle of a database dump.
