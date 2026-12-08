"""OS-agnostic HTTP client for private-core's Hybrid Oracle queue (/oracle/*)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..errors import AuthError, InvalidRequest, ServerError

CONFIRM_TOKEN = "I_UNDERSTAND_THIS_IS_HYBRID"


@dataclass(frozen=True)
class OracleJobResult:
    """Status and payload for a queued or finished hybrid oracle write job."""

    job_id: int
    status: str
    result: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == "done" and bool(self.result.get("ok", True))


def _raise_for_oracle_error(resp: httpx.Response) -> None:
    if resp.status_code == 400:
        raise InvalidRequest(f"hybrid oracle rejected request: {resp.text}", http_status=400)
    if resp.status_code in (401, 403):
        raise AuthError("hybrid oracle: invalid or missing API key", http_status=resp.status_code)
    if resp.status_code == 404:
        raise InvalidRequest(f"hybrid oracle job not found: {resp.text}", http_status=404)
    if resp.status_code >= 500:
        raise ServerError(f"hybrid oracle error: {resp.status_code}", http_status=resp.status_code)
    resp.raise_for_status()


class HybridOracleClient:
    """Thin client for /oracle/health, /oracle/enqueue, and /oracle/status/{job_id}."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8920",
        *,
        api_key: str = "",
        timeout: float = 15.0,
        confirm: str = CONFIRM_TOKEN,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._confirm = confirm
        self._client = httpx.Client(timeout=timeout)

    def health(self) -> dict[str, Any]:
        resp = self._client.get(f"{self.base_url}/oracle/health")
        _raise_for_oracle_error(resp)
        return dict(resp.json())

    def enqueue(
        self,
        account_uid: str,
        action: str,
        target: str,
        *,
        auth: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "account_uid": str(account_uid),
            "action": str(action),
            "target": str(target),
            "confirm": self._confirm,
        }
        merged_auth = dict(auth) if auth else {}
        if self._api_key and "api_key" not in merged_auth:
            merged_auth["api_key"] = self._api_key
        if merged_auth:
            payload["auth"] = merged_auth

        resp = self._client.post(f"{self.base_url}/oracle/enqueue", json=payload)
        _raise_for_oracle_error(resp)
        return dict(resp.json())

    def status(self, job_id: int) -> OracleJobResult:
        resp = self._client.get(f"{self.base_url}/oracle/status/{int(job_id)}")
        _raise_for_oracle_error(resp)
        data = resp.json()
        return OracleJobResult(
            job_id=int(data["job_id"]),
            status=str(data["status"]),
            result=dict(data.get("result") or {}),
        )

    def wait(
        self,
        job_id: int,
        *,
        timeout: float = 60.0,
        poll_interval: float = 1.5,
    ) -> OracleJobResult:
        deadline = time.monotonic() + timeout
        last = self.status(job_id)
        while last.status in ("pending", "queued", "claimed", "executing", "running"):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Hybrid oracle job {job_id} timed out (status={last.status})")
            time.sleep(poll_interval)
            last = self.status(job_id)
        return last

    def execute(
        self,
        account_uid: str,
        action: str,
        target: str,
        *,
        auth: dict[str, Any] | None = None,
        wait: bool = True,
        timeout: float = 60.0,
        poll_interval: float = 1.5,
    ) -> OracleJobResult:
        queued = self.enqueue(account_uid, action, target, auth=auth)
        job_id = int(queued["job_id"])
        if not wait:
            return OracleJobResult(job_id=job_id, status="pending", result=queued)
        return self.wait(job_id, timeout=timeout, poll_interval=poll_interval)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HybridOracleClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
