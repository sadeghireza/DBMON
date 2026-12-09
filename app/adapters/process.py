"""Command execution used by engine adapters.

The adapter depends on the :class:`CommandRunner` protocol, not on
``subprocess`` directly. Tests use a fake runner; production uses
:class:`SubprocessCommandRunner`.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.core.errors import BackupTimeout, ToolNotFoundError

ProgressCallback = Callable[[int], None]
KILL_GRACE_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class CommandResult:
    argv: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    duration_seconds: float


class CommandRunner(Protocol):
    """Run external commands with a hard timeout."""

    def run(
        self,
        argv: Sequence[str],
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        """Run a command and capture its text output."""
        ...

    def run_streaming(
        self,
        argv: Sequence[str],
        stdout_path: Path,
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> CommandResult:
        """Run a command, write stdout to a file and report written bytes."""
        ...


def _merged_env(env: Mapping[str, str] | None) -> dict[str, str]:
    merged = dict(os.environ)
    if env:
        merged.update(env)
    return merged


class SubprocessCommandRunner:
    """Real command runner with process-group termination on timeout."""

    def __init__(self, poll_interval_seconds: float = 0.1) -> None:
        self._poll_interval = poll_interval_seconds

    def run(
        self,
        argv: Sequence[str],
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        started = time.monotonic()
        try:
            completed = subprocess.run(
                list(argv),
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                env=_merged_env(env),
                check=False,
            )
        except FileNotFoundError as exc:
            raise ToolNotFoundError(Path(argv[0]).name) from exc
        except subprocess.TimeoutExpired as exc:
            raise BackupTimeout(timeout_seconds) from exc
        return CommandResult(
            argv=tuple(argv),
            exit_code=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            duration_seconds=time.monotonic() - started,
        )

    def run_streaming(
        self,
        argv: Sequence[str],
        stdout_path: Path,
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> CommandResult:
        started = time.monotonic()
        stdout_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(mode="w+b") as stderr_file:
            try:
                process = subprocess.Popen(
                    list(argv),
                    stdout=subprocess.PIPE,
                    stderr=stderr_file,
                    env=_merged_env(env),
                    start_new_session=True,
                )
            except FileNotFoundError as exc:
                raise ToolNotFoundError(Path(argv[0]).name) from exc
            assert process.stdout is not None
            timed_out = False
            try:
                with stdout_path.open("wb") as sink:
                    while True:
                        chunk = process.stdout.read(256 * 1024)
                        if chunk:
                            sink.write(chunk)
                            sink.flush()
                            if on_progress:
                                on_progress(sink.tell())
                            continue
                        if process.poll() is not None:
                            break
                        if time.monotonic() - started > timeout_seconds:
                            timed_out = True
                            self._terminate(process)
                            break
                if not timed_out and process.poll() is None:
                    process.wait(timeout=max(1, timeout_seconds))
            finally:
                process.stdout.close()
                if process.poll() is None:
                    self._terminate(process)
            stderr_file.seek(0)
            stderr = stderr_file.read().decode("utf-8", errors="replace")
        if timed_out:
            raise BackupTimeout(timeout_seconds)
        return CommandResult(
            argv=tuple(argv),
            exit_code=process.returncode if process.returncode is not None else -1,
            stdout="",
            stderr=stderr,
            duration_seconds=time.monotonic() - started,
        )

    @staticmethod
    def _terminate(process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=KILL_GRACE_SECONDS)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=KILL_GRACE_SECONDS)
