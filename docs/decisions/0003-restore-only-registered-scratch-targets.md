# ADR 0003: Restore only onto registered scratch targets

- Status: accepted
- Date: 2026-12-09

## Context

A restore overwrites data. A mistake can destroy a production database. The
source server must never be the restore target.

## Decision

A restore request may target only a server that is registered in DBMON with
`is_scratch = true`. An operator must approve the request, and the requester
cannot approve their own request. The service checks the approval and the
scratch flag. The engine adapter checks the scratch flag again before it runs
the restore command.

## Consequences

- Operators must register a separate scratch server before the first restore
  test.
- Restore automation cannot point at a production host by accident, even if
  a request is malformed.
- The audit trail is stored on the restore request row.
