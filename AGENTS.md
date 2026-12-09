# DBMON agent rules

Read this file before you change the repository.

## Project

DBMON is a self-hosted database backup manager. It backs up PostgreSQL and
Oracle on a schedule, copies artifacts, checks health and supports approved
restore tests. The panel is React + Vite + TypeScript. The backend is Python
3.11+ with FastAPI, SQLModel, SQLite in WAL mode, Alembic and pytest. Django
is not allowed.

## Layout

```
app/core        pure domain; standard library only
app/adapters    one module per engine and per storage target
app/services    scheduler, backup runner, verifier, restorer, notifier,
                retention, audit and locks
app/models      SQLModel tables
app/api         FastAPI routers
app/cli.py      dbmon command
tests/          pytest suite
web/            React panel
alembic/        migrations
deploy/         systemd units and deployment notes
docs/           architecture, runbook and decision records
```

Do not move code across these layers without a reason. `app.core` must not
import FastAPI, SQLModel, subprocess or a service.

## Code style

- Write in English, including comments and docstrings.
- Use type hints on public functions.
- Keep functions small. Do not create God classes.
- Use absolute imports (`from app.core...`).
- Run `ruff check .` before a commit.
- Keep lines at 100 characters or less.
- Raise errors from `app.core.errors` with stable codes.
- Do not log a password, token or key. Do not include one in an error message.
- Add a short docstring to every public module, class and function.

## Secrets and data

This is a public repository.

- Never commit a password, token, key, `.env` file or customer data.
- Never commit a real host name, IP address, database name or backup file.
- Use `example.com` and `127.0.0.1` in examples and tests.
- Credentials are encrypted with `DBMON_SECRET_KEY` and stored in `secrets`.
- Run `python scripts/check_repo_hygiene.py` to check the tree.

## Tests

Run all checks with:

```bash
ruff check .
pytest
python scripts/check_repo_hygiene.py
```

- Use the fake `CommandRunner` for adapter tests. Use a real process only in
  the CLI tests that use a fake tool.
- A test that needs a real service must skip cleanly when the service is
  not present.
- Every new behavior needs a test for the success path and the failure path.
- Never weaken an assertion or skip a test to make CI pass.

## Database changes

- Add a new Alembic revision. Do not edit an applied revision.
- Update the SQLModel table and the migration in the same commit.
- Keep the migration compatible with SQLite.

## Add an engine

1. Add the engine value to `app/core/enums.py`.
2. Add version-specific tool discovery in `app/adapters/tools.py`.
3. Implement `EngineAdapter` in a new module under `app/adapters/`.
4. Map the engine in `app/services/runtime.py`.
5. Add fake-runner tests for success, non-zero exit, timeout and a small
   artifact.
6. Update `docs/ADDING_AN_ENGINE.md` and `docs/ARCHITECTURE.md`.

## Do not add without a request

Do not add a database, login, analytics, a new UI page or a new mandatory
service. Keep each change inside the requested piece.
