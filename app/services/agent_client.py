"""Outbound-only HTTPS client used by the DBMON agent."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Mapping

from app.core.errors import DbmonError

TIMEOUT_SECONDS = 30


class AgentHttpError(DbmonError):
    code = "agent_http_error"

    def __init__(self, status: int, detail: str) -> None:
        self.status = status
        self.detail = detail
        super().__init__(f"DBMON returned {status}: {detail}")


class AgentClient:
    """Small JSON client. Every call is outbound; nothing listens."""

    def __init__(self, server_url: str, token: str = "", *, version: str = "") -> None:
        self.server_url = server_url.rstrip("/")
        self.token = token
        self.version = version

    def _call(
        self,
        method: str,
        path: str,
        payload: Mapping[str, object] | None = None,
        *,
        token: str | None = None,
        auth: bool = True,
    ) -> object:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json", "User-Agent": "DBMON-agent"}
        if self.version:
            headers["X-DBMON-Agent-Version"] = self.version
        if auth:
            headers["Authorization"] = f"Bearer {token if token is not None else self.token}"
        request = urllib.request.Request(
            self.server_url + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise AgentHttpError(exc.code, detail) from exc
        except OSError as exc:
            raise AgentHttpError(0, type(exc).__name__) from exc
        return json.loads(body) if body else None

    def pair(self, pairing_token: str) -> str:
        """Exchange a pairing token for the agent credential."""
        result = self._call(
            "POST",
            "/api/agent/pair",
            {"token": pairing_token, "version": self.version},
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
        """Create the run row and return its id."""
        result = self._call("POST", "/api/agent/runs", {"job_id": job_id})
        if not isinstance(result, dict) or not isinstance(result.get("run_id"), int):
            raise AgentHttpError(0, "The start answer has no run id.")
        return int(result["run_id"])

    def report(self, payload: Mapping[str, object]) -> dict:
        """Send the result for one run and return the cleanup plan."""
        result = self._call("POST", "/api/agent/report", payload)
        return result if isinstance(result, dict) else {}

    def cleanup_done(self, run_ids: list[int]) -> None:
        """Tell the server that the agent host deleted these files."""
        self._call("POST", "/api/agent/cleanup", {"run_ids": run_ids})


__all__ = ["AgentClient", "AgentHttpError"]
