# ADR 0002: Authenticate with LDAP, not local users

- Status: accepted
- Date: 2026-12-09

## Context

DBMON is an organisation product. Staff already exist in the company
directory. A local user table would create a second identity store and a
second password policy.

## Decision

Login uses the company LDAP directory: a bind plus a group filter. LDAPS is
supported, including an internal CA. LDAP groups map to the roles `admin`,
`operator` and `viewer`. Self-registration is not available.

One optional break-glass local account is allowed. An operator enables it by
hand on the server. Every use is audited.

## Consequences

- DBMON stores no password hashes for normal users.
- Account removal happens in the directory, not in DBMON.
- The deployment must provide LDAP connection settings and a CA bundle.
- The break-glass account is a deliberate, audited exception.
