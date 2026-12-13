"""Remote signing client — calls the signing server instead of local crypto.

Usage:
    from tiktokflow.transport import MobileTransport, RemoteSigner
    signer = RemoteSigner("https://sign.example.com", "sk_abc123...")
    transport = MobileTransport(device, signer=signer)
"""
from __future__ import annotations

import base64

import httpx

from ..errors import AuthError, RateLimitError, ServerError


def _handle_error(resp: httpx.Response) -> None:
    if resp.status_code == 429:
        detail = resp.json().get("detail", "rate limit exceeded") if resp.headers.get("content-type", "").startswith("application/json") else resp.text
        raise RateLimitError(f"signing server: {detail}", http_status=429)
    if resp.status_code == 403:
        raise AuthError("signing server: invalid or revoked API key", http_status=403)
    if resp.status_code >= 500:
        raise ServerError(f"signing server error: {resp.status_code}", http_status=resp.status_code)
    resp.raise_for_status()


class RemoteSigner:
    def __init__(
        self,
        server_url: str,
        api_key: str | None = None,
        *,
        timeout: float = 5.0,
    ):
        self._url = server_url.rstrip("/")
        self._api_key = api_key
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-API-Key"] = api_key
        self._client = httpx.Client(timeout=timeout, headers=headers)

    def sign(
        self,
        *,
        query_string: str = "",
        body: bytes | None = None,
        cookie_string: str = "",
        path: str = "/",
        method: str = "GET",
        full_sign: bool = True,
        skip_app_id: bool = False,
        device_id: str = "",
        install_id: str = "",
        device_type: str = "",
        device_brand: str = "",
        device_platform: str = "",
        os_version: str = "",
        channel: str = "",
        app_version: str = "",
        version_code: str = "",
        manifest_version_code: str = "",
        device_token: str = "",
        dtoken_sign: str = "",
        token: str = "",
        ts_sign: str = "",
        guard_priv_d: str = "",
        mssdk: dict | None = None,
        record: dict | None = None,
        hw_model: str = "",
        sign_count: int = 0,
        mode: str = "default",
        argus_proto: dict | None = None,
    ) -> tuple[dict[str, str], int]:
        """Request signed headers from the signing server.

        Returns (headers_dict, timestamp_used).
        """
        payload = {
            "query_string": query_string,
            "body_b64": base64.b64encode(body).decode() if body else None,
            "cookie_string": cookie_string,
            "path": path,
            "method": method,
            "full_sign": full_sign,
            "skip_app_id": skip_app_id,
            "device_id": device_id,
            "install_id": install_id,
            "device_type": device_type,
            "device_brand": device_brand,
            "channel": channel,
            "app_version": app_version,
            "version_code": version_code,
            "manifest_version_code": manifest_version_code,
            "device_token": device_token,
            "dtoken_sign": dtoken_sign,
            "token": token,
            "ts_sign": ts_sign,
        }
        if device_platform:
            payload["device_platform"] = device_platform
        if os_version:
            payload["os_version"] = os_version
        if guard_priv_d:
            payload["guard_priv_d"] = guard_priv_d
        if mssdk:
            payload["mssdk"] = mssdk
        if record:
            payload["record"] = record
        if mode and mode != "default":
            payload["mode"] = mode
        if argus_proto:
            payload["argus_proto"] = argus_proto
        if hw_model:
            payload["hw_model"] = hw_model
        if sign_count > 0:
            payload["sign_count"] = sign_count
        resp = self._client.post(f"{self._url}/v1/sign", json=payload)
        _handle_error(resp)
        data = resp.json()
        return data["headers"], data["ts"]

    async def ttencrypt(self, data: bytes) -> bytes:
        """Encrypt a raw payload via the signing server's /v1/ttencrypt endpoint."""
        resp = await self._client.post(f"{self._url}/v1/ttencrypt", json={
            "data_b64": base64.b64encode(data).decode(),
        })
        _handle_error(resp)
        return base64.b64decode(resp.json()["encrypted_b64"])

    async def build_mssdk(
        self,
        *,
        endpoint: str,
        device: dict | None = None,
        ts_ms: int | None = None,
    ) -> dict:
        """Build an encrypted Android MSSDK request body via /v1/mssdk/build."""
        body: dict = {"endpoint": endpoint, "device": device or {}}
        if ts_ms is not None:
            body["ts_ms"] = ts_ms
        resp = await self._client.post(f"{self._url}/v1/mssdk/build", json=body)
        _handle_error(resp)
        return resp.json()

    async def parse_mssdk(self, *, data: bytes, endpoint: str = "auto") -> dict:
        """Decrypt and parse a binary MSSDK server response via /v1/mssdk/parse."""
        resp = await self._client.post(f"{self._url}/v1/mssdk/parse", json={
            "body_b64": base64.b64encode(data).decode(),
            "endpoint": endpoint,
        })
        _handle_error(resp)
        return resp.json().get("parsed", {})

    def register(
        self,
        *,
        payload_json: str,
        query_string: str,
        cookie_string: str = "",
    ) -> tuple[bytes, dict[str, str], int]:
        """TTEncrypt + sign for device_register in one call.

        Returns (encrypted_body, sign_headers, timestamp).
        """
        resp = self._client.post(f"{self._url}/v1/register", json={
            "payload_json": payload_json,
            "query_string": query_string,
            "cookie_string": cookie_string,
        })
        _handle_error(resp)
        data = resp.json()
        return (
            base64.b64decode(data["encrypted_body_b64"]),
            data["sign_headers"],
            data["ts"],
        )

    def ttencrypt(self, data: bytes) -> bytes:
        """Encrypt a raw payload via the signing server's /v1/ttencrypt endpoint."""
        resp = self._client.post(f"{self._url}/v1/ttencrypt", json={
            "data_b64": base64.b64encode(data).decode(),
        })
        _handle_error(resp)
        return base64.b64decode(resp.json()["encrypted_b64"])

    def build_mssdk(
        self,
        *,
        endpoint: str,
        device: dict | None = None,
        ts_ms: int | None = None,
    ) -> dict:
        """Build an encrypted Android MSSDK request body via /v1/mssdk/build."""
        body: dict = {"endpoint": endpoint, "device": device or {}}
        if ts_ms is not None:
            body["ts_ms"] = ts_ms
        resp = self._client.post(f"{self._url}/v1/mssdk/build", json=body)
        _handle_error(resp)
        return resp.json()

    def parse_mssdk(self, *, data: bytes, endpoint: str = "auto") -> dict:
        """Decrypt and parse a binary MSSDK server response via /v1/mssdk/parse."""
        resp = self._client.post(f"{self._url}/v1/mssdk/parse", json={
            "body_b64": base64.b64encode(data).decode(),
            "endpoint": endpoint,
        })
        _handle_error(resp)
        return resp.json().get("parsed", {})

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class AsyncRemoteSigner:
    """Async counterpart of :class:`RemoteSigner` backed by ``httpx.AsyncClient``."""

    def __init__(
        self,
        server_url: str,
        api_key: str | None = None,
        *,
        timeout: float = 5.0,
    ):
        self._url = server_url.rstrip("/")
        self._api_key = api_key
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-API-Key"] = api_key
        self._client = httpx.AsyncClient(timeout=timeout, headers=headers)

    async def sign(
        self,
        *,
        query_string: str = "",
        body: bytes | None = None,
        cookie_string: str = "",
        path: str = "/",
        method: str = "GET",
        full_sign: bool = True,
        skip_app_id: bool = False,
        device_id: str = "",
        install_id: str = "",
        device_type: str = "",
        device_brand: str = "",
        device_platform: str = "",
        os_version: str = "",
        channel: str = "",
        app_version: str = "",
        version_code: str = "",
        manifest_version_code: str = "",
        device_token: str = "",
        dtoken_sign: str = "",
        token: str = "",
        ts_sign: str = "",
        guard_priv_d: str = "",
        mssdk: dict | None = None,
        record: dict | None = None,
        hw_model: str = "",
        sign_count: int = 0,
        mode: str = "default",
        argus_proto: dict | None = None,
    ) -> tuple[dict[str, str], int]:
        payload = {
            "query_string": query_string,
            "body_b64": base64.b64encode(body).decode() if body else None,
            "cookie_string": cookie_string,
            "path": path,
            "method": method,
            "full_sign": full_sign,
            "skip_app_id": skip_app_id,
            "device_id": device_id,
            "install_id": install_id,
            "device_type": device_type,
            "device_brand": device_brand,
            "channel": channel,
            "app_version": app_version,
            "version_code": version_code,
            "manifest_version_code": manifest_version_code,
            "device_token": device_token,
            "dtoken_sign": dtoken_sign,
            "token": token,
            "ts_sign": ts_sign,
        }
        if device_platform:
            payload["device_platform"] = device_platform
        if os_version:
            payload["os_version"] = os_version
        if guard_priv_d:
            payload["guard_priv_d"] = guard_priv_d
        if mssdk:
            payload["mssdk"] = mssdk
        if record:
            payload["record"] = record
        if mode and mode != "default":
            payload["mode"] = mode
        if argus_proto:
            payload["argus_proto"] = argus_proto
        if hw_model:
            payload["hw_model"] = hw_model
        if sign_count > 0:
            payload["sign_count"] = sign_count
        resp = await self._client.post(f"{self._url}/v1/sign", json=payload)
        _handle_error(resp)
        data = resp.json()
        return data["headers"], data["ts"]

    async def ttencrypt(self, data: bytes) -> bytes:
        """Encrypt a raw payload via the signing server's /v1/ttencrypt endpoint."""
        resp = await self._client.post(f"{self._url}/v1/ttencrypt", json={
            "data_b64": base64.b64encode(data).decode(),
        })
        _handle_error(resp)
        return base64.b64decode(resp.json()["encrypted_b64"])

    async def build_mssdk(
        self,
        *,
        endpoint: str,
        device: dict | None = None,
        ts_ms: int | None = None,
    ) -> dict:
        """Build an encrypted Android MSSDK request body via /v1/mssdk/build."""
        body: dict = {"endpoint": endpoint, "device": device or {}}
        if ts_ms is not None:
            body["ts_ms"] = ts_ms
        resp = await self._client.post(f"{self._url}/v1/mssdk/build", json=body)
        _handle_error(resp)
        return resp.json()

    async def parse_mssdk(self, *, data: bytes, endpoint: str = "auto") -> dict:
        """Decrypt and parse a binary MSSDK server response via /v1/mssdk/parse."""
        resp = await self._client.post(f"{self._url}/v1/mssdk/parse", json={
            "body_b64": base64.b64encode(data).decode(),
            "endpoint": endpoint,
        })
        _handle_error(resp)
        return resp.json().get("parsed", {})

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()
