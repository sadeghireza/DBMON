# Security policy

## Reporting a vulnerability

Use GitHub private security advisories for this repository. Do not open a
public issue with exploit details or real infrastructure data.

## Repository rules

DBMON is a public repository. Do not commit:

- passwords, API keys, tokens, private keys or `.env` files;
- real host names, IP addresses, database names or customer data;
- backup files or manifests from a real system.

Use example host names in documentation and tests. CI runs a hygiene check
that looks for private keys, common token formats, non-documentation IP
addresses and non-example LDAP or SMTP host names.

## Credential handling

- `DBMON_FIELD_KEY` is read from the environment. It encrypts credentials
  before they are stored in the `secrets` table, and a key id is recorded
  beside every ciphertext. The legacy `DBMON_SECRET_KEY` name still works.
- Clear-text passwords exist only in memory for the duration of one command.
- Rotate with `DBMON_FIELD_KEY_OLD`, a new `DBMON_FIELD_KEY` and
  `dbmon secrets rotate`. The full model is in
  [docs/SECURITY.md](docs/SECURITY.md).
- Passwords are passed to `pg_dump` through `PGPASSWORD`, never through
  command arguments.
- The API does not return credential references or secret values.
- Log files contain progress, byte counts and SHA-256 values, not passwords.

If the key is lost, stored credentials cannot be decrypted. Register the
servers again with a new key.

## Restore safety

A restore is allowed only onto a registered scratch server and only after an
operator approves it. The requester cannot approve their own request. The
engine adapter checks the scratch flag a second time.

## Supported versions

Security fixes apply to the current 0.2.x line until a newer line replaces
it. Database client tools must be installed per supported major version.
Do not use a `latest` symlink for database tools.
