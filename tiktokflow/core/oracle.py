"""OS-agnostic HTTP client for private-core's Hybrid Oracle queue (/oracle/*)."""
from __future__ import annotations

import asyncio
import json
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

    def sync_node(
        self,
        account_uid: str,
        *,
        country: str = "",
        lang: str = "",
        fast_reset: bool = False,
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Synchronize an attached node's locale/timezone/carrier to exit IP."""
        payload = json.dumps(
            {"country": country, "lang": lang, "fast_reset": bool(fast_reset)},
            separators=(",", ":"),
        )
        return self.execute(account_uid, "sync", payload, wait=wait, timeout=timeout)

    def export_session(
        self,
        account_uid: str,
        *,
        fast_reset: bool = False,
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Export current device/session cookies from an attached node."""
        action = "fast_reset_export" if fast_reset else "export_session"
        return self.execute(account_uid, action, "", wait=wait, timeout=timeout)

    def set_proxy(
        self,
        account_uid: str,
        upstream_proxy: str,
        *,
        lang: str = "",
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Bind an explicit upstream HTTP proxy URL to a farm node."""
        target = (
            json.dumps({"upstream_proxy": upstream_proxy, "lang": lang}, separators=(",", ":"))
            if lang
            else upstream_proxy
        )
        return self.execute(account_uid, "set_proxy", target, wait=wait, timeout=timeout)

    def provision_proxy(
        self,
        account_uid: str,
        *,
        country: str = "pl",
        rotation: int = -1,
        package_id: int = 83311,
        lang: str = "",
        reuse_existing: bool = True,
        wait: bool = True,
        timeout: float = 90.0,
    ) -> OracleJobResult:
        """Provision or reuse a residential proxy via Proxy.Market on an attached node."""
        payload = json.dumps(
            {
                "country": country,
                "rotation": int(rotation),
                "package_id": int(package_id),
                "lang": lang,
                "reuse_existing": bool(reuse_existing),
            },
            separators=(",", ":"),
        )
        return self.execute(account_uid, "provision_proxy", payload, wait=wait, timeout=timeout)

    def save_snapshot(
        self,
        account_uid: str,
        name: str = "",
        *,
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Save an account app container snapshot on an iOS farm node."""
        return self.execute(account_uid, "save_snapshot", name or account_uid, wait=wait, timeout=timeout)

    def restore_snapshot(
        self,
        account_uid: str,
        name: str = "",
        *,
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Restore an account app container snapshot on an iOS farm node."""
        return self.execute(account_uid, "restore_snapshot", name or account_uid, wait=wait, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HybridOracleClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class AsyncHybridOracleClient:
    """Async counterpart to :class:`HybridOracleClient` backed by ``httpx.AsyncClient``."""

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
        self._client = httpx.AsyncClient(timeout=timeout)

    async def health(self) -> dict[str, Any]:
        resp = await self._client.get(f"{self.base_url}/oracle/health")
        _raise_for_oracle_error(resp)
        return dict(resp.json())

    async def enqueue(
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

        resp = await self._client.post(f"{self.base_url}/oracle/enqueue", json=payload)
        _raise_for_oracle_error(resp)
        return dict(resp.json())

    async def status(self, job_id: int) -> OracleJobResult:
        resp = await self._client.get(f"{self.base_url}/oracle/status/{int(job_id)}")
        _raise_for_oracle_error(resp)
        data = resp.json()
        return OracleJobResult(
            job_id=int(data["job_id"]),
            status=str(data["status"]),
            result=dict(data.get("result") or {}),
        )

    async def wait(
        self,
        job_id: int,
        *,
        timeout: float = 60.0,
        poll_interval: float = 1.5,
    ) -> OracleJobResult:
        deadline = time.monotonic() + timeout
        last = await self.status(job_id)
        while last.status in ("pending", "queued", "claimed", "executing", "running"):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Hybrid oracle job {job_id} timed out (status={last.status})")
            await asyncio.sleep(poll_interval)
            last = await self.status(job_id)
        return last

    async def execute(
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
        queued = await self.enqueue(account_uid, action, target, auth=auth)
        job_id = int(queued["job_id"])
        if not wait:
            return OracleJobResult(job_id=job_id, status="pending", result=queued)
        return await self.wait(job_id, timeout=timeout, poll_interval=poll_interval)

    async def sync_node(
        self,
        account_uid: str,
        *,
        country: str = "",
        lang: str = "",
        fast_reset: bool = False,
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Synchronize an attached node's locale/timezone/carrier to exit IP."""
        payload = json.dumps(
            {"country": country, "lang": lang, "fast_reset": bool(fast_reset)},
            separators=(",", ":"),
        )
        return await self.execute(account_uid, "sync", payload, wait=wait, timeout=timeout)

    async def export_session(
        self,
        account_uid: str,
        *,
        fast_reset: bool = False,
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Export current device/session cookies from an attached node."""
        action = "fast_reset_export" if fast_reset else "export_session"
        return await self.execute(account_uid, action, "", wait=wait, timeout=timeout)

    async def set_proxy(
        self,
        account_uid: str,
        upstream_proxy: str,
        *,
        lang: str = "",
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Bind an explicit upstream HTTP proxy URL to a farm node."""
        target = (
            json.dumps({"upstream_proxy": upstream_proxy, "lang": lang}, separators=(",", ":"))
            if lang
            else upstream_proxy
        )
        return await self.execute(account_uid, "set_proxy", target, wait=wait, timeout=timeout)

    async def provision_proxy(
        self,
        account_uid: str,
        *,
        country: str = "pl",
        rotation: int = -1,
        package_id: int = 83311,
        lang: str = "",
        reuse_existing: bool = True,
        wait: bool = True,
        timeout: float = 90.0,
    ) -> OracleJobResult:
        """Provision or reuse a residential proxy via Proxy.Market on an attached node."""
        payload = json.dumps(
            {
                "country": country,
                "rotation": int(rotation),
                "package_id": int(package_id),
                "lang": lang,
                "reuse_existing": bool(reuse_existing),
            },
            separators=(",", ":"),
        )
        return await self.execute(account_uid, "provision_proxy", payload, wait=wait, timeout=timeout)

    async def save_snapshot(
        self,
        account_uid: str,
        name: str = "",
        *,
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Save an account app container snapshot on an iOS farm node."""
        return await self.execute(account_uid, "save_snapshot", name or account_uid, wait=wait, timeout=timeout)

    async def restore_snapshot(
        self,
        account_uid: str,
        name: str = "",
        *,
        wait: bool = True,
        timeout: float = 60.0,
    ) -> OracleJobResult:
        """Restore an account app container snapshot on an iOS farm node."""
        return await self.execute(account_uid, "restore_snapshot", name or account_uid, wait=wait, timeout=timeout)

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "AsyncHybridOracleClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()
