"""MongoDB engine adapter: archive, oplog run, restore, fingerprint.

The adapter uses the MongoDB tools on the DBMON host:

- ``mongosh`` (or ``mongo`` on 4.4) runs the connect test, the version, the
  hello command, the oplog window and the fingerprint;
- ``mongodump`` writes a gzip archive into the job folder, with ``--oplog``
  when the server is a replica set;
- ``mongorestore`` loads the archive into a scratch database and reads it back.

The password is part of one ``--uri`` argument, never a second argument and
never a value on its own. It is redacted from every error message.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from app.adapters.base import (
    Capabilities,
    EngineAdapter,
    LocationReport,
    ProgressCallback,
    RestoreOutcome,
)
from app.adapters.hashing import sha256_file
from app.adapters.mongo_compat import MongoFamily, family_for_banner, family_for_version
from app.adapters.mongo_location import MIN_FREE_BYTES, folder_report, normalize_folder
from app.adapters.process import CommandResult, CommandRunner
from app.core.domain import (
    BackupArtifact,
    BackupOptions,
    DatabaseCredential,
    DatabaseServer,
    HealthRules,
    Toolchain,
)
from app.core.enums import Engine
from app.core.errors import (
    DbmonError,
    MongoFailed,
    MongoToolMissing,
    RestoreError,
)
from app.core.fingerprint import ObjectFingerprint, SourceFingerprint, TableFingerprint
from app.core.health import HealthReport, check_size, evaluate_artifact

DEFAULT_COMMAND_TIMEOUT_SECONDS = 3600
DEFAULT_MIN_ARTIFACT_BYTES = 1024
SHELL_SETTING = "DBMON_MONGO_SHELL_PATH"
DUMP_SETTING = "DBMON_MONGO_DUMP_PATH"
RESTORE_SETTING = "DBMON_MONGO_RESTORE_PATH"
SCRATCH_PREFIX = "dbmon_verify_"
SAFE_NAME = re.compile(r"[^A-Za-z0-9_]+")
DIFFERENTIAL_REFUSAL = (
    "MongoDB has no differential backup, so DBMON refuses this kind. Use a full "
    "dump plus the oplog kind for point-in-time recovery."
)
OPLOG_OFF = (
    "This MongoDB server is a standalone with no oplog, so DBMON cannot make a "
    "point-in-time backup. Start it as a replica set (set replSetName in "
    "mongod.conf and run rs.initiate()), or use a full dump."
)


def _safe_name(value: str, limit: int = 32) -> str:
    cleaned = SAFE_NAME.sub("_", value).strip("_") or "dbmon"
    return cleaned[:limit]


def _binary(environ: Mapping[str, str], setting: str, names: tuple[str, ...]) -> str:
    value = environ.get(setting, "").strip()
    if value:
        return value
    path = environ.get("PATH", os.environ.get("PATH", ""))
    for name in names:
        found = shutil.which(name, path=path)
        if found:
            return found
    return ""


def redact(text: str, password: str) -> str:
    """Remove a raw or percent-encoded password from tool output."""
    if not password:
        return text
    encoded = quote(password, safe="")
    return text.replace(password, "••••").replace(encoded, "••••")


def _json(output: str) -> object:
    """Read the JSON value that a shell print or an eval returned."""
    text = output.strip()
    first = min(
        (index for index in (text.find("{"), text.find("[")) if index >= 0),
        default=-1,
    )
    if first < 0:
        raise ValueError("The MongoDB shell returned no JSON value.")
    last = max(text.rfind("}"), text.rfind("]"))
    return json.loads(text[first : last + 1])


def _quote_js(value: str) -> str:
    return json.dumps(value)


class MongoAdapter(EngineAdapter):
    """MongoDB adapter, one tool version per row."""

    engine = Engine.MONGODB.value

    def __init__(
        self,
        runner: CommandRunner,
        shell: str = "",
        *,
        dump: str = "",
        restore: str = "",
        version: str = "",
        command_timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
        min_artifact_bytes: int = DEFAULT_MIN_ARTIFACT_BYTES,
        min_free_bytes: int = MIN_FREE_BYTES,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._runner = runner
        self._shell = shell
        self._dump = dump
        self._restore = restore
        self._version = version
        self._timeout = command_timeout_seconds
        self._min_artifact_bytes = min_artifact_bytes
        self._min_free_bytes = min_free_bytes
        self._environ = dict(os.environ if environ is None else environ)
        self._detected = ""
        self._family: MongoFamily | None = None
        self.default_folder = ""
        self.restore_source = ""

    @classmethod
    def for_version(
        cls,
        runner: CommandRunner,
        version: str,
        *,
        environ: Mapping[str, str] | None = None,
        **kwargs: object,
    ) -> MongoAdapter:
        env = os.environ if environ is None else environ
        return cls(
            runner,
            _binary(env, SHELL_SETTING, ("mongosh", "mongo")),
            dump=_binary(env, DUMP_SETTING, ("mongodump",)),
            restore=_binary(env, RESTORE_SETTING, ("mongorestore",)),
            version=version,
            environ=env,
            **kwargs,  # type: ignore[arg-type]
        )

    # -- discovery ---------------------------------------------------------

    def discover_tools(self) -> Toolchain:
        tools = {
            name: path
            for name, path in (
                ("mongosh", self._shell),
                ("mongodump", self._dump),
                ("mongorestore", self._restore),
            )
            if path
        }
        return Toolchain(engine=Engine.MONGODB, version=self._version, tools=tools)

    @property
    def family(self) -> MongoFamily:
        return self._family or family_for_version(self._version)

    @property
    def detected_version(self) -> str:
        return self._detected

    def detect_version(self) -> str:
        return self._detected or self._version

    def capabilities(self) -> Capabilities:
        family = self.family
        return Capabilities(
            engine=self.engine,
            output_format="archive",
            supports_streaming=False,
            supports_parallel_restore=False,
            supports_point_in_time=family.write_support,
            notes=(
                f"{family.label}: mongodump gzip archive, oplog window copy on a "
                "replica set, verified by SHA-256 and a scratch restore. The "
                "password stays inside one --uri argument."
            ),
        )

    # -- tools and shell ---------------------------------------------------

    def _require(self, path: str, setting: str, name: str) -> str:
        if not path:
            raise MongoToolMissing(name, setting)
        return path

    def uri(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        *,
        database: str | None = None,
    ) -> str:
        """Build a connection URI. It holds the password, so never log it."""
        user = quote(credential.username, safe="")
        password = quote(credential.password, safe="")
        target = quote(database or server.database, safe="")
        auth = f"{user}:{password}@" if user else ""
        return f"mongodb://{auth}{server.host}:{server.port}/{target}"

    def _shell_run(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        script: str,
        *,
        timeout_seconds: int = 180,
    ) -> CommandResult:
        shell = self._require(self._shell, SHELL_SETTING, "mongosh")
        argv = [
            shell,
            "--quiet",
            "--uri",
            self.uri(server, credential),
            "--eval",
            script,
        ]
        result = self._runner.run(argv, timeout_seconds=timeout_seconds)
        if result.exit_code != 0:
            detail = redact(
                (result.stderr or result.stdout or "").strip(), credential.password
            )
            raise MongoFailed("mongosh", result.exit_code, " ".join(detail.split())[:500])
        return result

    def _shell_json(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        script: str,
    ) -> object:
        result = self._shell_run(server, credential, script)
        try:
            return _json(redact(result.stdout, credential.password))
        except ValueError as exc:
            raise DbmonError(
                "The MongoDB shell returned a value that DBMON cannot read, so run "
                "the connect test and check the account."
            ) from exc

    def _hello(self, server: DatabaseServer, credential: DatabaseCredential) -> dict:
        script = "print(EJSON.stringify(db.adminCommand({hello: 1})))"
        try:
            value = self._shell_json(server, credential, script)
        except MongoFailed:
            value = self._shell_json(
                server, credential, "print(EJSON.stringify(db.adminCommand({isMaster: 1})))"
            )
        return value if isinstance(value, dict) else {}

    def _learn(self, version: str) -> MongoFamily:
        self._detected = version
        family = family_for_banner(version)
        self._family = family
        return family

    def connect_test(self, server: DatabaseServer, credential: DatabaseCredential) -> str:
        result = self._shell_run(server, credential, "print(db.version())")
        version = redact(result.stdout, credential.password).strip().splitlines()[-1].strip()
        family = self._learn(version)
        return f"MongoDB {version} · family {family.family} · {family.support}"

    # -- backup location ---------------------------------------------------

    def check_location(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        directory: str = "",
    ) -> LocationReport:
        """Check the local dump folder: exists, is a folder, writable, free space."""
        folder, problem = normalize_folder(directory or self.default_folder)
        if problem:
            return LocationReport(ok=False, message=problem)
        return folder_report(folder, min_free_bytes=self._min_free_bytes)

    def _folder_or_raise(self, options: BackupOptions) -> str:
        folder, problem = normalize_folder(options.target_directory or self.default_folder)
        if problem:
            raise DbmonError(problem)
        return folder

    # -- backup ------------------------------------------------------------

    def backup(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        progress: ProgressCallback | None = None,
    ) -> BackupArtifact:
        return self.backup_with_options(
            server, credential, workdir, options=BackupOptions(), progress=progress
        )

    def backup_with_options(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        *,
        options: BackupOptions,
        progress: ProgressCallback | None = None,
    ) -> BackupArtifact:
        family = self.family
        if not family.write_support:
            raise DbmonError(
                f"{family.label} is read-only in DBMON. The compatibility table lists "
                f"what is not supported: {'; '.join(family.not_supported)}."
            )
        kind = options.backup_kind or "full"
        if kind == "differential":
            raise DbmonError(DIFFERENTIAL_REFUSAL)
        if kind not in ("full", "transaction_log"):
            raise DbmonError(f"{family.label} does not support the backup kind {kind}.")
        folder = self._folder_or_raise(options)
        workdir.mkdir(parents=True, exist_ok=True)
        started = datetime.now(UTC)
        stamp = started.strftime("%Y%m%dT%H%M%S")
        base = _safe_name(options.target_prefix or "full", 32)
        if kind == "full":
            return self._full_dump(
                server, credential, workdir, folder, base, stamp, started, progress
            )
        return self._oplog_copy(
            server, credential, workdir, folder, base, stamp, started, progress
        )

    def _full_dump(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        folder: str,
        base: str,
        stamp: str,
        started: datetime,
        progress: ProgressCallback | None,
    ) -> BackupArtifact:
        dump = self._require(self._dump, DUMP_SETTING, "mongodump")
        hello = self._hello(server, credential)
        set_name = str(hello.get("setName") or "")
        name = f"dbmon_{base}_{stamp}.archive"
        target = Path(folder) / name
        argv = [
            dump,
            "--uri",
            self.uri(server, credential),
            "--gzip",
            f"--archive={target}",
            "--quiet",
        ]
        if set_name:
            argv.append("--oplog")
        else:
            argv.extend(["--db", server.database])
        result = self._runner.run(argv, timeout_seconds=self._timeout)
        if result.exit_code != 0:
            target.unlink(missing_ok=True)
            detail = redact(
                (result.stderr or result.stdout or "").strip(), credential.password
            )
            raise MongoFailed("mongodump", result.exit_code, " ".join(detail.split())[:500])
        if not target.is_file():
            raise DbmonError(
                f"mongodump finished, but {target} is not there, so check the dump "
                "folder and the free space."
            )
        artifact_path = workdir / name
        shutil.copyfile(target, artifact_path)
        size_bytes = artifact_path.stat().st_size
        if size_bytes < self._min_artifact_bytes:
            artifact_path.unlink(missing_ok=True)
            raise DbmonError(
                f"The archive {name} has {size_bytes} bytes, which is too small for a "
                "real dump, so check the mongodump error output."
            )
        if progress:
            progress(size_bytes)
        duration = (datetime.now(UTC) - started).total_seconds()
        details: dict[str, object] = {
            "tool": Path(dump).name,
            "family": self.family.family,
            "kind": "full",
            "folder": folder,
            "file": str(target),
            "replica_set": set_name,
            "scope": "instance" if set_name else "database",
            "oplog": bool(set_name),
            "exit_code": result.exit_code,
            "duration_seconds": round(duration, 3),
        }
        if set_name:
            window = self._oplog_window(server, credential)
            details["oplog_ts"] = window.get("last", "")
            details["term"] = hello.get("term", 0)
            self._write_marker(target, set_name, window.get("last", ""), hello)
        return BackupArtifact(
            path=artifact_path,
            size_bytes=size_bytes,
            sha256=sha256_file(artifact_path),
            engine=Engine.MONGODB,
            database=server.database,
            created_at=datetime.now(UTC),
            duration_seconds=duration,
            details=details,
        )

    def _oplog_window(
        self, server: DatabaseServer, credential: DatabaseCredential
    ) -> dict[str, object]:
        """Return the oldest and newest oplog timestamp as extended JSON."""
        script = (
            'var c = db.getSiblingDB("local").oplog.rs; '
            "var last = c.find().sort({$natural: -1}).limit(1).toArray()[0]; "
            "var first = c.find().sort({$natural: 1}).limit(1).toArray()[0]; "
            "print(EJSON.stringify({last: last ? last.ts : null, "
            "first: first ? first.ts : null}));"
        )
        value = self._shell_json(server, credential, script)
        return value if isinstance(value, dict) else {}

    def _marker_path(self, archive: Path) -> Path:
        return archive.with_name(archive.name + ".oplog.json")

    def _write_marker(
        self,
        archive: Path,
        set_name: str,
        oplog_ts: object,
        hello: dict,
    ) -> None:
        marker = self._marker_path(archive)
        payload = {
            "set_name": set_name,
            "oplog_ts": oplog_ts,
            "term": hello.get("term", 0),
            "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        marker.write_text(json.dumps(payload), encoding="utf-8")
        try:
            marker.chmod(0o600)
        except OSError:
            return

    def _latest_marker(self, folder: str, base: str) -> dict[str, object]:
        """Return the newest full-dump marker in the folder, or an empty dict."""
        pattern = f"dbmon_{base}_*.archive.oplog.json"
        markers = sorted(
            Path(folder).glob(pattern), key=lambda item: item.stat().st_mtime
        )
        if not markers:
            return {}
        try:
            value = json.loads(markers[-1].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def _oplog_copy(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        workdir: Path,
        folder: str,
        base: str,
        stamp: str,
        started: datetime,
        progress: ProgressCallback | None,
    ) -> BackupArtifact:
        dump = self._require(self._dump, DUMP_SETTING, "mongodump")
        hello = self._hello(server, credential)
        set_name = str(hello.get("setName") or "")
        if not set_name:
            raise DbmonError(OPLOG_OFF)
        window = self._oplog_window(server, credential)
        end = window.get("last")
        if not end:
            raise DbmonError(
                "The server reports no oplog entries, so check that the account has "
                "clusterMonitor and that the replica set is healthy."
            )
        marker = self._latest_marker(folder, base)
        start = marker.get("oplog_ts") or window.get("first")
        start_source = "newest full dump" if marker.get("oplog_ts") else "oldest oplog entry"
        query = json.dumps({"ts": {"$gt": start}})
        name = f"dbmon_{base}_{stamp}_oplog.archive"
        target = Path(folder) / name
        argv = [
            dump,
            "--uri",
            self.uri(server, credential),
            "--gzip",
            f"--archive={target}",
            "--quiet",
            "--db",
            "local",
            "--collection",
            "oplog.rs",
            "--query",
            query,
        ]
        result = self._runner.run(argv, timeout_seconds=self._timeout)
        if result.exit_code != 0:
            target.unlink(missing_ok=True)
            detail = redact(
                (result.stderr or result.stdout or "").strip(), credential.password
            )
            raise MongoFailed("mongodump", result.exit_code, " ".join(detail.split())[:500])
        if not target.is_file():
            raise DbmonError(
                f"mongodump finished, but {target} is not there, so check the dump "
                "folder and the free space."
            )
        artifact_path = workdir / name
        shutil.copyfile(target, artifact_path)
        size_bytes = artifact_path.stat().st_size
        if size_bytes < self._min_artifact_bytes:
            artifact_path.unlink(missing_ok=True)
            raise DbmonError(
                f"The oplog archive {name} has {size_bytes} bytes, which is too small "
                "for a real copy, so check the mongodump error output."
            )
        if progress:
            progress(size_bytes)
        duration = (datetime.now(UTC) - started).total_seconds()
        details: dict[str, object] = {
            "tool": Path(dump).name,
            "family": self.family.family,
            "kind": "transaction_log",
            "folder": folder,
            "file": str(target),
            "replica_set": set_name,
            "oplog_start": start,
            "oplog_end": end,
            "start_source": start_source,
            "term": hello.get("term", 0),
            "exit_code": result.exit_code,
            "duration_seconds": round(duration, 3),
        }
        return BackupArtifact(
            path=artifact_path,
            size_bytes=size_bytes,
            sha256=sha256_file(artifact_path),
            engine=Engine.MONGODB,
            database=server.database,
            created_at=datetime.now(UTC),
            duration_seconds=duration,
            details=details,
        )

    # -- verify ------------------------------------------------------------

    def verify(self, artifact: Path, rules: HealthRules) -> HealthReport:
        size_bytes = artifact.stat().st_size
        issues = check_size(size_bytes, rules)
        report = evaluate_artifact(
            size_bytes=size_bytes,
            sha256=sha256_file(artifact),
            expected_size_bytes=None,
            expected_sha256=None,
            rules=rules,
        )
        return HealthReport(
            size_bytes=size_bytes,
            sha256=report.sha256,
            issues=tuple(issues) + report.issues,
        )

    # -- fingerprint -------------------------------------------------------

    def fingerprint(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        *,
        database: str | None = None,
    ) -> SourceFingerprint:
        """Read collection names and document counts. Read-only."""
        target = database or server.database
        script = (
            f'var d = db.getSiblingDB({_quote_js(target)}); var out = []; '
            "d.getCollectionNames().sort().forEach(function (n) { "
            "out.push([n, d.getCollection(n).countDocuments({}, {maxTimeMS: 60000})]); }); "
            "print(EJSON.stringify(out));"
        )
        value = self._shell_json(server, credential, script)
        if not isinstance(value, list):
            return SourceFingerprint()
        tables: list[TableFingerprint] = []
        for item in value:
            if not isinstance(item, list) or len(item) < 2:
                continue
            name, count = str(item[0]), item[1]
            if not isinstance(count, int):
                continue
            tables.append(TableFingerprint(f"{target}.{name}", count, ""))
        objects = (
            (ObjectFingerprint(target, "collections", len(tables)),) if tables else ()
        )
        return SourceFingerprint(tables=tuple(tables), objects=objects)

    # -- restore -----------------------------------------------------------

    def restore(
        self,
        artifact: Path,
        target: DatabaseServer,
        credential: DatabaseCredential,
    ) -> RestoreOutcome:
        """Load one archive into a scratch database on the same server."""
        if not target.is_scratch:
            raise RestoreError("A restore is allowed only onto a registered scratch server.")
        if not target.database.lower().startswith(SCRATCH_PREFIX):
            raise RestoreError(
                "A MongoDB restore test needs a scratch database name that starts "
                f"with {SCRATCH_PREFIX}."
            )
        restore = self._require(self._restore, RESTORE_SETTING, "mongorestore")
        argv = [
            restore,
            "--uri",
            self.uri(target, credential, database=target.database),
            "--gzip",
            f"--archive={artifact}",
            "--quiet",
            "--drop",
        ]
        source = (self.restore_source or "").strip()
        if source:
            argv.extend(["--nsFrom", f"{source}.*", "--nsTo", f"{target.database}.*"])
        started = datetime.now(UTC)
        result = self._runner.run(argv, timeout_seconds=self._timeout)
        if result.exit_code != 0:
            detail = redact(
                (result.stderr or result.stdout or "").strip(), credential.password
            )
            raise MongoFailed("mongorestore", result.exit_code, " ".join(detail.split())[:500])
        return RestoreOutcome(
            target_server_id=-1,
            database=target.database,
            duration_seconds=(datetime.now(UTC) - started).total_seconds(),
        )

    def drop_scratch_database(
        self,
        server: DatabaseServer,
        credential: DatabaseCredential,
        name: str,
    ) -> tuple[bool, str]:
        """Drop one scratch database. Return ``(ok, message)`` and never raise."""
        if not name.lower().startswith(SCRATCH_PREFIX):
            return False, "The name does not start with dbmon_verify_."
        script = f"db.getSiblingDB({_quote_js(name)}).dropDatabase()"
        try:
            self._shell_run(server, credential, script, timeout_seconds=600)
        except (DbmonError, OSError) as exc:
            return False, " ".join(str(exc).split())[:300]
        return True, ""


__all__ = [
    "DIFFERENTIAL_REFUSAL",
    "DUMP_SETTING",
    "MongoAdapter",
    "OPLOG_OFF",
    "RESTORE_SETTING",
    "SHELL_SETTING",
    "redact",
]
