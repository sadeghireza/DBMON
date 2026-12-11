"""Outbound-only HTTPS client used by the DBMON agent.

Every call goes out. Nothing listens. The certificate is verified against the
system trust store, and an optional pinned SHA-256 fingerprint must match too.
The client reports the peer fingerprint it saw, so the panel can show a tell
when it differs from the pin.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import random
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping

from app.core.errors import DbmonError

TIMEOUT_SECONDS = 30


class AgentHttpError(DbmonError):
    code = "agent_http_error"

    def __init__(self, status: int, detail: str) -> None:
        self.status = status
        self.detail = detail
        super().__init__(f"DBMON returned {status}: {detail}")


class CertificateMismatch(AgentHttpError):
    code = "agent_certificate_mismatch"

    def __init__(self, expected: str, seen: str) -> None:
        self.expected = expected
        self.seen = seen
        super().__init__(
            0,
            "The server certificate fingerprint does not match the pin. "
            f"Expected {expected[:16]}..., saw {seen[:16]}... .",
        )


def fingerprint_of(der: bytes) -> str:
    """Return the SHA-256 of a DER certificate as lowercase hex."""
    return hashlib.sha256(der).hexdigest()


def normalize_fingerprint(value: str) -> str:
    return value.replace(":", "").replace(" ", "").lower().strip()


class _CaptureConnection(http.client.HTTPSConnection):
    """Remember the peer certificate so the caller can compare a pin."""

    peer_der: bytes = b""

    def connect(self) -> None:  # type: ignore[override]
        super().connect()
        der = self.sock.getpeercert(binary_form=True) if self.sock else b""
        self.peer_der = der or b""


class _CaptureHandler(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext) -> None:
        super().__init__(context=context)
        self.last_der = b""

    def https_open(self, req):  # type: ignore[override]
        handler = self

        class Connection(_CaptureConnection):
            def connect(self) -> None:
                super().connect()
                handler.last_der = self.peer_der

        return self.do_open(Connection, req)


def backoff_delay(
    attempt: int, *, base: float = 5.0, cap: float = 300.0, jitter: float = 0.2
) -> float:
    """Return the wait before the next try. Never a tight loop."""
    raw = min(cap, base * (2 ** max(0, attempt)))
    spread = raw * jitter
    return max(base, raw + random.uniform(-spread, spread))


class AgentClient:
    """Small JSON client. Every call is outbound; nothing listens."""

    def __init__(
        self,
        server_url: str,
        token: str = "",
        *,
        version: str = "",
        pin_sha256: str = "",
        opener: Callable[[urllib.request.Request, int], tuple[bytes, str]] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.token = token
        self.version = version
        self.pin_sha256 = normalize_fingerprint(pin_sha256)
        self.peer_fingerprint = ""
        self._sleep = sleep
        self._transport = opener or self._https_call

    # -- transport ---------------------------------------------------------

    def _https_call(self, request: urllib.request.Request, timeout: int) -> tuple[bytes, str]:
        context = ssl.create_default_context()
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        handler = _CaptureHandler(context)
        opener = urllib.request.build_opener(handler)
        with opener.open(request, timeout=timeout) as response:
            body = response.read()
        seen = fingerprint_of(handler.last_der) if handler.last_der else ""
        return body, seen

    def _call(
        self,
        method: str,
        path: str,
        payload: Mapping[str, object] | None = None,
        *,
        token: str | None = None,
        auth: bool = True,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        data = body
        if data is None and payload is not None:
            data = json.dumps(payload).encode("utf-8")
        merged = {"Content-Type": "application/json", "User-Agent": "DBMON-agent"}
        if self.version:
            merged["X-DBMON-Agent-Version"] = self.version
        if self.pin_sha256 and self.peer_fingerprint:
            merged["X-DBMON-TLS-Fingerprint"] = self.peer_fingerprint
        if headers:
            merged.update(headers)
        if auth:
            merged["Authorization"] = f"Bearer {token if token is not None else self.token}"
        request = urllib.request.Request(
            self.server_url + path, data=data, headers=merged, method=method
        )
        try:
            raw, seen = self._transport(request, TIMEOUT_SECONDS)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise AgentHttpError(exc.code, detail) from exc
        except ssl.SSLCertVerificationError as exc:
            raise AgentHttpError(0, "The server certificate did not verify.") from exc
        except OSError as exc:
            raise AgentHttpError(0, type(exc).__name__) from exc
        if seen:
            self._check_pin(seen)
        return json.loads(raw) if raw else None

    def _check_pin(self, seen: str) -> None:
        self.peer_fingerprint = seen
        if self.pin_sha256 and normalize_fingerprint(seen) != self.pin_sha256:
            raise CertificateMismatch(self.pin_sha256, seen)

    # -- calls -------------------------------------------------------------

    def pair(self, pairing_token: str, host_name: str = "") -> str:
        """Exchange an enrolment token for the agent credential."""
        result = self._call(
            "POST",
            "/api/agent/pair",
            {"token": pairing_token, "version": self.version, "host_name": host_name},
            auth=False,
        )
        if not isinstance(result, dict) or not result.get("credential"):
            raise AgentHttpError(0, "The pair answer has no credential.")
        return str(result["credential"])

    def jobs(self) -> list[dict]:
        """Read the jobs assigned to this agent."""
        result = self._call("GET", "/api/agent/jobs")
        if not isinstance(result, list):
            raise AgentHttpError(0, "The jobs answer is not a list.")
        return [item for item in result if isinstance(item, dict)]

    def start_run(self, job_id: int) -> int:
        """Claim the job and return its run id."""
        result = self._call("POST", "/api/agent/runs", {"job_id": job_id})
        if not isinstance(result, dict) or not isinstance(result.get("run_id"), int):
            raise AgentHttpError(0, "The start answer has no run id.")
        return int(result["run_id"])

    def progress(self, run_id: int, bytes_written: int) -> str:
        """Send byte progress and return the stop or kill request."""
        result = self._call(
            "POST",
            "/api/agent/progress",
            {"run_id": run_id, "bytes_written": bytes_written},
        )
        if not isinstance(result, dict):
            return ""
        return str(result.get("stop_requested") or "")

    def report(self, payload: Mapping[str, object]) -> dict:
        """Send the result for one run and return the cleanup plan."""
        result = self._call("POST", "/api/agent/report", payload)
        return result if isinstance(result, dict) else {}

    def cleanup_done(self, run_ids: list[int]) -> None:
        """Tell the server that the agent host deleted these files."""
        self._call("POST", "/api/agent/cleanup", {"run_ids": run_ids})

    def create_upload(
        self, run_id: int, name: str, size_bytes: int, sha256: str
    ) -> dict:
        result = self._call(
            "POST",
            "/api/agent/uploads",
            {
                "run_id": run_id,
                "artifact_name": name,
                "size_bytes": size_bytes,
                "sha256": sha256,
            },
        )
        if not isinstance(result, dict) or not result.get("upload_id"):
            raise AgentHttpError(0, "The upload answer has no id.")
        return result

    def upload_offset(self, upload_id: str) -> int:
        result = self._call("GET", f"/api/agent/uploads/{upload_id}")
        return int(result.get("offset", 0)) if isinstance(result, dict) else 0

    def upload_chunk(self, upload_id: str, offset: int, payload: bytes) -> int:
        result = self._call(
            "PUT",
            f"/api/agent/uploads/{upload_id}",
            body=payload,
            headers={
                "Content-Type": "application/octet-stream",
                "X-DBMON-Offset": str(offset),
            },
        )
        if not isinstance(result, dict) or not isinstance(result.get("offset"), int):
            raise AgentHttpError(0, "The chunk answer has no offset.")
        return int(result["offset"])

    def complete_upload(self, upload_id: str, manifest: dict | None) -> dict:
        result = self._call(
            "POST",
            f"/api/agent/uploads/{upload_id}/complete",
            {"manifest": manifest},
        )
        return result if isinstance(result, dict) else {}

    def upload_artifact(
        self,
        run_id: int,
        path,
        sha256: str,
        manifest: dict | None,
        *,
        chunk_size: int = 4 * 1024 * 1024,
        attempts: int = 3,
    ) -> dict:
        """Send one file in chunks. Resume from the server offset on a retry."""
        from pathlib import Path

        local = Path(path)
        size_bytes = local.stat().st_size
        upload = self.create_upload(run_id, local.name, size_bytes, sha256)
        upload_id = str(upload["upload_id"])
        offset = int(upload.get("offset", 0))
        for attempt in range(attempts + 1):
            try:
                with local.open("rb") as handle:
                    handle.seek(offset)
                    while offset < size_bytes:
                        chunk = handle.read(chunk_size)
                        if not chunk:
                            break
                        offset = self.upload_chunk(upload_id, offset, chunk)
                return self.complete_upload(upload_id, manifest)
            except AgentHttpError as exc:
                if attempt >= attempts:
                    raise
                if exc.status not in (0, 409, 500, 502, 503, 504):
                    raise
                self._sleep(backoff_delay(attempt, base=1.0, cap=30.0))
                offset = self.upload_offset(upload_id)
        raise AgentHttpError(0, "The upload did not finish.")


__all__ = [
    "AgentClient",
    "AgentHttpError",
    "CertificateMismatch",
    "backoff_delay",
    "fingerprint_of",
    "normalize_fingerprint",
]
