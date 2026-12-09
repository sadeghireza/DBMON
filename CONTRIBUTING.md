# Contributing to DBMON

## Set up

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Generate a key for `DBMON_SECRET_KEY`:

```bash
python -c "from app.services.secrets import SecretCipher; print(SecretCipher.generate_key())"
```

Install the panel dependencies only when you change `web/`:

```bash
cd web && npm install
```

## Make a change

1. Read [AGENTS.md](AGENTS.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
2. Keep the domain core free of web, SQL and subprocess code.
3. Add or update a test for the behavior.
4. Run the checks.
5. Write a commit message that says why the change is needed.

```bash
ruff check .
pytest
python scripts/check_repo_hygiene.py
```

For a panel change, also run:

```bash
cd web && npm run build
```

## Pull requests

- One topic per pull request.
- Describe the user-visible effect and the tests you ran.
- Do not include a generated database, backup file, `.env` file or log.
- Do not include a real host name, IP address or customer data.
- Schema changes need an Alembic migration and a migration test.
- A new database engine needs the adapter contract and a fake-runner test.

## Security

Do not report a vulnerability in a public issue. Use the process in
[SECURITY.md](SECURITY.md). Do not paste a secret in a pull request, a
comment or a test.
