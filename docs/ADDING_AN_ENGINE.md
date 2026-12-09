# Adding a database engine

An engine adapter turns one database version into dump, verify and restore
commands. Keep the adapter small. Put policy in services and domain rules in
`app/core`.

## The contract

`app/adapters/base.py` defines `EngineAdapter`:

```python
discover_tools() -> Toolchain
detect_version() -> str
capabilities() -> Capabilities
backup(server, credential, workdir, progress) -> BackupArtifact
verify(artifact, rules) -> HealthReport
restore(artifact, target, credential) -> RestoreOutcome
```

Rules:

- Bind one adapter to one tool version. Never use a `latest` symlink.
- Report progress in real bytes written, not a timer or a guess.
- Enforce the command timeout through `CommandRunner`.
- Pass the password in the environment, never in `argv`.
- Remove a partial artifact when a command fails or times out.
- Refuse a restore when `target.is_scratch` is false.
- Raise `ToolNotFoundError`, `BackupFailed`, `BackupTimeout`,
  `ArtifactTooSmall` or `RestoreError` from `app.core.errors`.

## Tool discovery

Add a resolver to `app/adapters/tools.py`. Use one environment variable per
engine and version:

```
DBMON_PG_DUMP_PATH_16=/usr/lib/postgresql/16/bin/pg_dump
DBMON_ORACLE_EXPDP_PATH_19C=/opt/oracle/19c/bin/expdp
```

The suffix is the version with non-alphanumeric characters removed and
uppercase applied. Tests inject `which` so they never depend on the host.

## Worked example: MySQL

This example is documentation only. It is not shipped, because piece 1 and
piece 2 support PostgreSQL and Oracle.

1. Add the enum value:

```python
class Engine(StrEnum):
    POSTGRESQL = "postgresql"
    ORACLE = "oracle"
    MYSQL = "mysql"
```

2. Add the tool resolver:

```python
def mysql_dump_path(
    version: str,
    env: Mapping[str, str] | None = None,
    which: Which = shutil.which,
) -> str:
    environment = os.environ if env is None else env
    return _resolve(
        "mysqldump",
        f"DBMON_MYSQL_DUMP_PATH_{version_key(version)}",
        version,
        environment,
        which,
    )
```

3. Write the adapter:

```python
class MysqlAdapter(EngineAdapter):
    """MySQL adapter bound to one mysqldump version."""

    engine = "mysql"

    def __init__(self, runner: CommandRunner, dump_path: str, version: str) -> None:
        self._runner = runner
        self._dump_path = dump_path
        self._version = version

    def discover_tools(self) -> Toolchain:
        return Toolchain(
            engine=Engine.MYSQL,
            version=self._version,
            tools={"mysqldump": self._dump_path},
        )

    def detect_version(self) -> str:
        result = self._runner.run([self._dump_path, "--version"], timeout_seconds=30)
        if result.exit_code != 0:
            raise BackupFailed(result.exit_code, result.stderr)
        return result.stdout.split()[4]

    def capabilities(self) -> Capabilities:
        return Capabilities(
            engine=self.engine,
            output_format="sql",
            supports_streaming=True,
            supports_parallel_restore=False,
            supports_point_in_time=False,
        )

    def backup(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        progress: ProgressCallback | None = None,
    ) -> BackupArtifact:
        started = datetime.now(UTC)
        path = workdir / f"{server.database}_{started:%Y%m%dT%H%M%SZ}.sql"
        argv = [
            self._dump_path,
            "--single-transaction",
            "--host", server.host,
            "--port", str(server.port),
            "--user", credential.username,
            "--databases", server.database,
        ]
        result = self._runner.run_streaming(
            argv,
            stdout_path=path,
            timeout_seconds=3600,
            env={"MYSQL_PWD": credential.password},
            on_progress=progress,
        )
        if result.exit_code != 0:
            path.unlink(missing_ok=True)
            raise BackupFailed(result.exit_code, result.stderr)
        size = path.stat().st_size
        if size < 1024:
            path.unlink(missing_ok=True)
            raise ArtifactTooSmall(size, 1024)
        return BackupArtifact(
            path=path,
            size_bytes=size,
            sha256=sha256_file(path),
            engine=Engine.MYSQL,
            database=server.database,
            created_at=datetime.now(UTC),
            duration_seconds=result.duration_seconds,
        )
```

Implement `verify`, `restore` and `capabilities` in the same style. Use
`evaluate_artifact` from `app.core.health` for size and checksum checks.

4. Register the adapter in `app/services/runtime.py`:

```python
if server.engine == Engine.MYSQL.value:
    return MysqlAdapter(SubprocessCommandRunner(), mysql_dump_path(server.version))
```

5. Add tests with `FakeCommandRunner`:

- success: file, size and SHA-256
- non-zero exit: error and no partial file
- timeout: `BackupTimeout` and no partial file
- too small: `ArtifactTooSmall`
- progress: increasing byte counts
- password is not in `argv`
- restore on a non-scratch target is refused
- tool discovery for each version

6. Add the new environment variables to `.env.example` and document them in
`docs/ARCHITECTURE.md`.

## Checklist

- [ ] The adapter is one module and one engine version.
- [ ] The password never appears in a command or a log.
- [ ] A timeout kills the process group.
- [ ] The partial artifact is removed on failure.
- [ ] The restore requires a scratch target.
- [ ] Tests use the fake runner and skip cleanly with no real database.
- [ ] `ruff check .`, `pytest` and the hygiene script pass.
