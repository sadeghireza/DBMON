# DBMON security model

DBMON is a small, self-hosted tool with local accounts and four roles:
`viewer`, `operator`, `admin` and `superadmin`. It has no self-registration and
no LDAP yet. This page states what is protected, what is not, how the stored
secrets are encrypted and rotated, what is logged, and what the operator must
do.

## Threat model in plain words

DBMON keeps the keys to the databases it backs up. The assets that matter are:

- database passwords;
- storage secrets (SFTP password, S3 secret key);
- alert secrets (SMTP password, webhook shared secret, Telegram token);
- the TOTP secret and the login session;
- backup files and their SHA-256 manifests;
- the audit record of who changed what.

The attackers we plan for:

- **Someone on the network** who reaches the panel, the phone app or the API.
  They must not get in without the password and the TOTP code, and repeated
  guesses must not work.
- **A stolen database file.** A copy of `dbmon.db` alone must not reveal any
  stored password or key, because the field key lives outside the database.
- **A compromised agent.** The agent is a lower-trust host. It must not be
  able to make the server read or delete a file outside its own job folder, or
  act on another agent's job.
- **A crafted request.** Input must not become SQL, a shell command, a path
  outside the job folder, or a body large enough to exhaust memory.
- **A malicious page in the operator's browser.** The session cookie is
  `HttpOnly`; state-changing calls need a CSRF token; the CSP blocks foreign
  script.

We do **not** plan for root on the DBMON host. Root can read the environment
file and the database. That is outside the product boundary and is why the
deployment checklist below matters.

## Users, roles and login

### The role matrix

A stronger role has every permission of the weaker role. The matrix lives in
one module, `app/core/roles.py`, and every protected route is checked against
it on each request.

| Role | Read | Run jobs, stop runs, ack alerts | Servers, jobs, destinations, agents, hold, restore test, cleanup | Settings | Users |
| --- | --- | --- | --- | --- | --- |
| `viewer` | yes | no | no | no | no |
| `operator` | yes | yes | no | no | no |
| `admin` | yes | yes | yes | no | no |
| `superadmin` | yes | yes | yes | yes | yes |

- `GET` routes are viewer level. `validate`, `location/check` and
  `retention-preview` are POST but read-only, so they are viewer level too.
- A route that is missing from the matrix is refused with `403`. A test walks
  every API route and fails if a protected route has no role rule, so a new
  route cannot be public by accident.
- The role is read from the `users` row on every request, not from the session
  cookie. A role change takes effect on the next request.

### Accounts

- On the first start, when the `users` table is empty, the app seeds one
  `superadmin` from `DBMON_ADMIN_USER` and `DBMON_ADMIN_PASSWORD`. The password
  is hashed with Argon2id at seed time and is never logged. The same seed runs
  in the `0016_users_roles` migration.
- The migration renames `admin_users` to `users` and marks every existing row
  `superadmin` and active. An existing account keeps its Argon2id hash, so the
  current login keeps working.
- `dbmon users add --username <name> --role <role>` creates an account. The
  password is read twice at the terminal, or once with `--password-stdin`.
- `dbmon users set-role`, `reset-password`, `disable-2fa` and `list` manage an
  account in the same style as `dbmon admin totp`.
- `dbmon admin create` still creates the first super admin on an empty table.
- The last active super admin cannot be demoted, disabled or deleted. A user
  cannot delete their own account. These checks run in the service layer, so
  the API and the CLI both obey them.
- A disabled account is refused at the session guard and by the role check. A
  disable call revokes all of that user's sessions at once.
- A role or password change revokes the target's sessions, except the session
  that made the change. An admin can act on their own role without losing the
  current request.
- The password is never returned by an API call and never written to a log.
- An unknown user name and a wrong password take the same path and return the
  same message. The unknown name is still checked against a dummy Argon2id
  hash, so the answer time does not reveal whether the account exists.
- `POST /api/auth/login` checks the password, then the TOTP code when the
  account has one.
- A successful login creates a random 256-bit token. Only its SHA-256 hash is
  stored in `auth_sessions`.
- The cookie is `HttpOnly`, `SameSite=Lax`, and `Secure` when the request is
  HTTPS. It expires after 12 hours absolute and after 60 minutes idle.
- `POST /api/auth/logout` revokes the stored session on the server, so a
  copied cookie stops working.
- Every `/api` route except `/api/auth/login`, `/api/health` and the agent
  calls requires a live session. A missing, expired, revoked or disabled
  session gets `401`.
- The session row carries the user id, not the role. The CSRF token and the
  12 hour / 60 minute limits are unchanged.

### Two-factor login

- `dbmon admin totp` prints the `otpauth://` URI and asks for one 6-digit code
  to confirm. The secret is encrypted with `DBMON_FIELD_KEY` before it is
  stored.
- One code works once. The time step is stored in `totp_last_step`, so a code
  from that step or an older step is refused on every later login.
- Set `DBMON_REQUIRE_TOTP=true` to refuse a password-only login for an admin
  that has not enrolled. Enrol first, then set the flag and restart the API.
- DBMON has **no backup codes**. Recovery is the host command
  `dbmon users disable-2fa --username <name>` (or `dbmon admin totp --disable`
  for the first account), run by someone who can read the environment file.
  That is deliberate: a printed recovery code is one more secret to protect.

### Login rate limit

- 5 failed tries per user name and 5 per IP in 15 minutes. After that the
  login returns `429` with `Retry-After`.
- Each failure writes one `login_attempts` row and one log line with the user
  name and the IP. The password and the code are never logged.
- A successful login clears the failures for that user name and IP.
- The IP comes from the direct peer. `X-Forwarded-For` is used only when the
  peer is a loopback or private address, or when `DBMON_TRUSTED_PROXY=true`.
  A direct public client cannot choose its audit IP or move its failures into
  another bucket.

### CSRF

- Each session has its own random CSRF token. `GET /api/auth/session` and the
  login response return it.
- Every `POST`, `PUT`, `PATCH` and `DELETE` must send it in `X-CSRF-Token`.
- The token is compared in constant time. A missing or wrong token gets
  `403`, before the route runs.

### The phone app

- A session that starts from the phone app is read-only, for every role. It
  may read `/m/api` and may write only its own push subscription or logout.
  Every other write gets `403` and one refused row in the audit log. A viewer
  or operator can use the phone app; it never shows an edit control.
- `POST /m/api/push/subscribe` and `unsubscribe` write an audit row.

## Secrets at rest

- `DBMON_FIELD_KEY` comes from the environment only (for example
  `/etc/dbmon/dbmon.env`, mode `0600`). The service refuses to start when it is
  missing or is not a valid Fernet key. Older deployments can set the legacy
  `DBMON_SECRET_KEY` instead; this name is deprecated.
- The key encrypts database passwords, destination secrets, SMTP and webhook
  secrets, the Telegram token, the SMS password and TOTP secrets. Every
  ciphertext row records a `key_id` and the `totp_key_id` column records the
  same for TOTP.
- All write paths use the same `save_credential` helper: the panel API, the
  CLI (`dbmon servers add`), the job runner, the agent enrolment and the alert
  settings. There is no clear-text credential column in the schema.
- A `Secret` row holds one JSON blob `{"username", "password"}`. The username
  is not secret; the password is. The blob is encrypted before it is stored.
- **Agent tokens** are one-way SHA-256 hashes, not encrypted values, because
  they only need verification and never need to be read back. A database copy
  cannot be replayed as an agent token.
- **VAPID private key** is read from the environment and is never written to
  the database. `dbmon push keys` prints it for the env file.
- **SFTP key file and passphrase.** DBMON stores only the path of the key file,
  not the key material, and has no passphrase field. The key file stays on
  disk with OS permissions. This is not a database secret, so there is nothing
  to encrypt in the database.
- The clear value exists only in memory for one request, command or backup
  run. It is never written to a log, an error message, an API response, an
  audit old/new value, or a manifest.
- Audit values for a secret field are replaced with `••••`; the audit row
  records that the field was set, not what it was set to.
- The one place a database password leaves the server is the job payload for a
  **paired agent**, which needs it to connect to the database. That call is
  HTTPS-only, authenticated by the agent credential, and can be pinned to the
  server certificate SHA-256. The agent keeps the password in memory for the
  one run and does not store it. Do not route an agent through an untrusted
  proxy.
- Alerts, webhooks and Telegram never include a stored secret in the request
  body. A webhook request is signed with HMAC-SHA256 when a secret is set.

### Key rotation with a new key id

1. Keep the old key in `DBMON_FIELD_KEY_OLD` and put the new key in
   `DBMON_FIELD_KEY`.
2. Set a new label in `DBMON_FIELD_KEY_ID`, for example `2026-12`.
3. Run `dbmon secrets rotate`. It re-encrypts every `secrets` row and every
   TOTP row in one transaction and writes the new key id.
4. Restart the API and the scheduler, then confirm the login and one test
   backup.
5. Remove `DBMON_FIELD_KEY_OLD` after a verified backup of the database.

A database backup without the env key cannot be decrypted. Back up the env
file separately, with the same access control, and store it where a database
copy alone cannot reach it.

## Input and file safety

- Every SQL statement in the application is parameterised or uses a fixed
  string with escaped identifiers. There is no f-string SQL built from request
  text. The audit search filter, the settings tables and the migrations all use
  bound parameters.
- No shell is used. Backup tools run as an argv list through
  `SubprocessCommandRunner`; a password goes into the child environment, never
  into `argv` or the log.
- Artifact names must be a plain file name. Local, SFTP and S3 storage each
  refuse a name with a path separator or `..`. Agent upload names are reduced
  to a safe name before they touch the disk.
- The artifact download route serves a file only when it resolves inside the
  job's own local storage folder. A path that arrives from an agent report
  cannot read another file on the host.
- Retention deletes only files inside the job's storage root that have a DBMON
  manifest; it checks the resolved path and the manifest checksum first.
- Upload offsets must equal the current file size, a chunk is capped at
  16 MiB, and the whole upload is capped by its declared size and SHA-256.
- A JSON request body is capped at 1 MiB and an upload chunk at 17 MiB before
  the route reads it. A larger body gets `413`.
- Cron, time zone, Oracle DIRECTORY names, file prefixes, ports, sizes and
  enum values are validated on the server, not only in the panel.

## Response headers

Every response, including `401` and `403`, carries:

- `Content-Security-Policy` with `default-src 'self'`, `script-src 'self'`,
  `style-src 'self' https://fonts.googleapis.com`, `font-src 'self'
  https://fonts.gstatic.com`, `frame-ancestors 'none'`, `base-uri 'self'` and
  `form-action 'self'`. The two font origins are the only third-party sources
  the panel uses.
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: same-origin`
- `X-Frame-Options: DENY`
- `Cross-Origin-Opener-Policy: same-origin`
- `Cache-Control: no-store` on `/api` and `/m/api` answers.
- `Strict-Transport-Security` when the request arrives over HTTPS, directly or
  with `X-Forwarded-Proto: https`.

The API serves the panel at `/`, `/app/` and the phone app at `/m/` when
`web/dist` is present. Those static HTML pages carry the same CSP, HSTS and
frame headers as the API, so a fresh install is safe with no extra proxy
config. This closes the earlier gap where `/app/` and `/m/` had no CSP and
nothing sent HSTS. A reverse proxy that serves `web/dist` itself bypasses the
app and must add the same headers; prefer proxying `/app` and `/m` to the app.
When TLS ends at the proxy, send `X-Forwarded-Proto: https` so the app adds
HSTS.

The production build writes no source maps. `web/dist` is not committed; build
it with `npm run build` before you deploy.

## Audit coverage

- Every change to a user, role, active flag, password, 2FA state, server, job,
  schedule, destination, credential, alert setting, agent, push subscription,
  legal hold, restore test or cleanup writes an audit row with the user, the
  time, the entity, the field, the old value and the new value.
- A password change writes `••••` as both the old and the new value. The clear
  password never reaches the audit table.
- Secret fields store `••••` in the old and new value. A credential row records
  only that the password was set or changed.
- Refused logins, refused requests and read-only-phone writes also write a
  row.
- The admin audit log has no update or delete endpoint. A database
  administrator with direct write access can still alter rows.

## What is not protected

- **No per-server isolation.** Roles are global. An `admin` can manage every
  server, job and destination in the instance. Use one DBMON instance per team
  when the teams must not see each other's databases.
- **No LDAP and no corporate single sign-on.** See
  `docs/decisions/0002-ldap-instead-of-local-users.md`.
- **No TLS in the app.** Run it behind one reverse proxy that terminates TLS
  and forwards to `127.0.0.1:8000`. Restrict the proxy to the office network
  or a VPN. The cookie is only `Secure` when the proxy sends
  `X-Forwarded-Proto: https`.
- **No protection against a compromised host or root.** Root on the server can
  read the database and the key.
- **No second factor on the agent.** The agent uses a bearer credential and
  optional certificate pinning. Protect its token file with mode `0600` and
  revoke the agent when a host is retired.
- **No backup codes.** Recovery needs host access, as described above.
- **A configured webhook URL and a phone push endpoint are outbound URLs.**
  The admin chooses them. Do not point them at an internal service you do not
  trust.

## Deployment hardening list

1. Put `DBMON_FIELD_KEY` and the other secrets in an env file with mode `0600`,
   owned by the service user. Never commit it. Keep the database file `0600`
   as well.
2. Run the API and the scheduler as a dedicated service user, not root. Add
   `User=` and `Group=` to both systemd units and give that user read access to
   `/opt/dbmon` and the env file, plus write access to `/var/lib/dbmon`.
3. Put one reverse proxy in front and enable HTTPS. Forward `/api`, `/m`,
   `/app` and `/` to the app, and set `DBMON_TRUSTED_PROXY=true` when the proxy
   overwrites `X-Forwarded-For`. Send `X-Forwarded-Proto: https` from the proxy;
   the app then sends HSTS and the strict CSP on the static HTML too. If the
   proxy serves `web/dist` itself, add the response headers at the proxy.
4. Do not serve a directory listing and do not expose port 8000 to an
   untrusted network. The API binds to `127.0.0.1` by default.
5. Enrol TOTP, then set `DBMON_REQUIRE_TOTP=true` and restart the API.
6. Back up the env file and the field key separately from the database. A
   database copy without the key is not readable.
7. Rotate with `DBMON_FIELD_KEY_OLD` and `DBMON_FIELD_KEY`, then run
   `dbmon secrets rotate`. Confirm the login and one test backup afterwards.
8. Review **Audit log** in the panel. Filter by user, entity, action or date,
   and export CSV.
9. For an agent, use `https://` only, set `DBMON_AGENT_PIN_SHA256`, and keep
   `/var/lib/dbmon/agent.token` at `0600`.
10. Run the checks before a release: `ruff check .`, `pytest`, and
    `python scripts/check_repo_hygiene.py`.

## Dependencies

DBMON keeps the runtime small. The versions below are the bounds in
`pyproject.toml`; the deployment records the exact installed versions with
`pip freeze` in its own release notes.

| Package | Bound | Why it is here |
| --- | --- | --- |
| `fastapi` | `>=0.115,<1` | API and panel |
| `uvicorn` | `>=0.30,<1` | ASGI server |
| `sqlmodel` | `>=0.0.22,<0.1` | models and queries |
| `alembic` | `>=1.13,<2` | schema migrations |
| `argon2-cffi` | `>=23.1,<26` | password hashing |
| `cryptography` | `>=42,<47` | Fernet field encryption and Web Push |
| `pyotp` | `>=2.9,<3` | TOTP |
| `paramiko` | `>=3.4,<5` | SFTP |
| `boto3` | `>=1.34,<2` | S3 |
| `pydantic-settings` | `>=2.4,<3` | environment settings |
| `tzdata` | `>=2024.1` | time zones on every host |
| `oracledb` (extra) | `>=2.0,<4` | Oracle thin driver |

No dependency is added for something the standard library does: the webhook
and Telegram clients use `urllib`, the scheduler uses `zoneinfo`, and the
upload checksum uses `hashlib`.

## Report a problem

Do not open a public issue for a vulnerability. Send a private report to the
repository owner with the steps to reproduce.
