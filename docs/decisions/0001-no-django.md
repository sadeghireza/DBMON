# ADR 0001: Use FastAPI and SQLModel, not Django

- Status: accepted
- Date: 2026-12-09

## Context

DBMON is a small self-hosted service. It needs a JSON API, a background
worker, a CLI and a separately built React panel. The team does not need the
Django admin, template engine or ORM conventions.

## Decision

Use FastAPI for the API, SQLModel for tables, Alembic for migrations and a
React + Vite + TypeScript panel. The domain core is plain Python and has no
framework dependency.

## Consequences

- The API and the CLI share the same services.
- The domain can be tested without a web server or a database.
- We write our own auth and admin screens in later pieces.
- We must keep the SQLModel models and the Alembic migrations in sync by
  hand.
