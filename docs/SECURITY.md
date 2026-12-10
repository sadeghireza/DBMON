# DBMON security model

DBMON is a small, single-operator tool. It has one admin account and no user
list, no roles and no self-registration. This page states what is protected,
what is not, and what the operator must do.

## What is protected

### The admin account

- `dbmon admin create --username <name>` creates the only account and prompts
  for the password twice. The password is stored as an Argon2id hash.
- The password is never returned by an API call and never written to a log.
- There is no way to add a second account in this release.

### Sessions

- `POST /api/auth/login` checks the password, then the optional TOTP code.
- A successful login creates a random 256-bit token. Only its SHA-256 hash is
  stored in `auth_sessions`.
- The cookie is `HttpOnly`, `SameSite=Lax`, and `Secure` when the request is
  HTTPS. It expires after 12 hours absolute and after 60 minutes idle.
- `POST /api/auth/logout` revokes the stored session.
- Every `/api` route except `/api/auth/login` and `/api/health` requires a
  live session. A missing or expired session gets `401`.

### CSRF

- Each session has its own random CSRF token. `GET /api/auth/session` and the
  login response return it.
- Every `POST`, `PUT`, `PATCH` and `DELETE` must send it in `X-CSRF-Token`.
- The token is compared in constant time. A missing or wrong token gets
  `403`, before the route runs.

### Optional TOTP

- `dbmon admin totp` prints the `otpauth://` URI and the secret, then asks for
  one 6-digit code to confirm. The secret is encrypted with
  `DBMON_FIELD_KEY` before it is stored.
- Login asks for the code after the password. One code works once: the time
  step is stored, and a code from that step or an older step is refused.
- Set `DBMON_REQUIRE_TOTP=true` to refuse a password-only login for an admin
  that has not enrolled. The message tells the operator to run
  `dbmon admin totp`.

### Login rate limit

- 5 failed tries per username and 5 per IP in 15 minutes. After that the login
  returns `429` with `Retry-After` and a message that states the wait time.
- Each failure writes one `login_attempts` row and one log line with the
  username and the IP. The password and the code are never logged.
- A successful login clears the failures for that username and IP.

### Secret key

- `DBMON_FIELD_KEY` comes from the environment only (for example
  `/etc/dbmon/dbmon.env`, mode `0600`). The service refuses to start when it is
  missing or is not a valid Fernet key. Older deployments can set the legacy
  `DBMON_SECRET_KEY` instead; this legacy name is deprecated.
- The key encrypts database passwords, destination secrets, SMTP and webhook
  secrets, the Telegram token and TOTP secrets. A key id is stored beside every
  ciphertext.
- Agent tokens are one-way SHA-256 hashes, not encrypted values, because they
  only need verification and never need to be read back.
- Rotate with `DBMON_FIELD_KEY_OLD=<old>` and `DBMON_FIELD_KEY=<new>`, then
  `dbmon secrets rotate`. The command re-encrypts all rows in one transaction.
- A database backup without the env key cannot be decrypted. Back up the env
  file separately, with the same access control.
- Session tokens and CSRF tokens are never logged and never stored in clear
  form (the session token is hashed; the CSRF token stays server-side and is
  sent only to the logged-in panel).

### Response headers

Every response carries:

- `Content-Security-Policy` with `default-src 'self'`, `script-src 'self'`,
  `style-src 'self'`, `frame-ancestors 'none'`.
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: same-origin`
- `X-Frame-Options: DENY`
- `Strict-Transport-Security` when the request arrives over HTTPS (directly or
  with `X-Forwarded-Proto: https`).

## What is not protected

- **No LDAP and no corporate single sign-on in this release.** One local
  admin account only. LDAP is a later piece; the old design note stays in
  `docs/decisions/0002-ldap-instead-of-local-users.md`.
- **No multi-tenant isolation.** Do not share one DBMON instance between
  teams.
- **No TLS in the app.** Run it behind one reverse proxy that terminates TLS
  and forwards to `127.0.0.1:8000`. Restrict the proxy to the office network
  or a VPN. The session cookie is only `Secure` when the proxy sends
  `X-Forwarded-Proto: https`.
- **The audit log is append-only by design.** It has no update or delete
  endpoint. A database administrator with direct write access can still alter
  rows.
- **No per-IP firewall or account lockout beyond the 15-minute window.** A
  long attack on one account is limited, not blocked forever.
- **No protection against a compromised host.** Root on the server can read
  the database and the key.

## Operator steps

1. Set `DBMON_FIELD_KEY` in the environment file. Keep the file `0600` and
   owned by the service user.
2. Run `dbmon admin create --username admin`.
3. Optional but recommended: run `dbmon admin totp`, scan or type the secret
   into an authenticator app, and enter one code. Then set
   `DBMON_REQUIRE_TOTP=true` and restart the API.
4. Put one reverse proxy in front, enable HTTPS and HSTS, and forward only
   `/api` and the built panel.
5. Test: log in, press **Lock**, and confirm that `/api/servers` returns 401
   without a session.
6. Rotate with `DBMON_FIELD_KEY_OLD=<old>` and `DBMON_FIELD_KEY=<new>`, then
   run `dbmon secrets rotate`. Re-entering values is not necessary.
7. Open **Audit log** in the panel to review changes. Filter by user, entity,
   action or date, and export CSV.

## Report a problem

Do not open a public issue for a vulnerability. Send a private report to the
repository owner with the steps to reproduce.
