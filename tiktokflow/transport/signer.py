"""Remote signing client — calls the signing server instead of local crypto.

Usage:
    from tiktokflow.transport import MobileTransport, RemoteSigner
    signer = RemoteSigner("https://sign.example.com", "sk_abc123...")
    transport = MobileTransport(device, signer=signer)
"""
from __future__ import annotations

import base64
from typing import Any, AsyncIterator, Iterator

import httpx

from ..core.quota import (
    DEFAULT_UPGRADE_URL,
    QuotaStatus,
    raise_for_signer_error,
    record_quota_from_response,
)
from ..errors import InvalidRequest, QuotaExceededError, ServerError


def _handle_error(resp: httpx.Response) -> None:
    raise_for_signer_error(resp, prefix="signing server")


def _safe_response_body(resp: Any) -> dict[str, Any]:
    try:
        data = resp.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _creator_posts_params(sec_user_id: Any, max_cursor: Any, count: Any) -> dict[str, Any]:
    """Validate and build query params for ``GET /v1/data/creator_posts``."""
    sec = sec_user_id.strip() if isinstance(sec_user_id, str) else ""
    if not sec:
        raise InvalidRequest("creator_posts: sec_user_id is required")
    if isinstance(max_cursor, bool):
        raise InvalidRequest("creator_posts: max_cursor must be an integer >= 0")
    try:
        cursor = int(max_cursor)
    except (TypeError, ValueError):
        raise InvalidRequest("creator_posts: max_cursor must be an integer >= 0") from None
    if cursor < 0:
        raise InvalidRequest("creator_posts: max_cursor must be >= 0")
    if isinstance(count, bool):
        raise InvalidRequest("creator_posts: count must be an integer between 1 and 50")
    try:
        page_size = int(count)
    except (TypeError, ValueError):
        raise InvalidRequest("creator_posts: count must be an integer between 1 and 50") from None
    if not 1 <= page_size <= 50:
        raise InvalidRequest("creator_posts: count must be an integer between 1 and 50")
    return {"sec_user_id": sec, "max_cursor": cursor, "count": page_size}


def _raise_for_creator_posts_error(resp: httpx.Response) -> None:
    """Map managed-read errors: 402 plan_required/quota, 503 unavailable, 400/422 detail."""
    status = getattr(resp, "status_code", 200)
    body = _safe_response_body(resp)
    err_code = str(body.get("error") or body.get("code") or "").strip()
    detail = str(body.get("detail") or body.get("message") or "").strip()

    if status == 402 and err_code == "plan_required":
        plan = str(body.get("plan") or "").strip() or "free"
        raw_required = body.get("required_plans")
        required_plans = (
            [str(p) for p in raw_required] if isinstance(raw_required, (list, tuple)) else []
        )
        upgrade_url = str(body.get("upgrade_url") or "").strip() or DEFAULT_UPGRADE_URL
        plans = ", ".join(required_plans) if required_plans else "a paid plan"
        exc = QuotaExceededError(
            f"signing server: creator_posts requires a paid plan (current plan: {plan!r}; "
            f"required plans: {plans}). Upgrade at {upgrade_url}",
            plan=plan,
            limit=None,
            remaining=0,
            reset_at="",
            upgrade_url=upgrade_url,
            code="plan_required",
            http_status=402,
        )
        try:
            exc.required_plans = required_plans  # type: ignore[attr-defined]
        except Exception:
            pass
        raise exc

    if status == 503:
        raw_text = getattr(resp, "text", "")
        text = raw_text.strip() if isinstance(raw_text, str) else ""
        parts = ["signing server: creator_posts unavailable (HTTP 503)"]
        if err_code:
            parts.append(err_code)
        if detail and detail != err_code:
            parts.append(detail)
        elif not detail and text and text != err_code:
            parts.append(text[:200])
        raise ServerError(
            ": ".join(parts),
            code=err_code or "service_unavailable",
            http_status=503,
        )

    if status in (400, 422):
        msg = detail or err_code or f"request rejected (HTTP {status})"
        raise InvalidRequest(
            f"signing server: creator_posts: {msg}",
            code=err_code or None,
            http_status=status,
        )

    _handle_error(resp)


def _creator_posts_page_items(
    page: Any, current_cursor: int
) -> tuple[list[dict[str, Any]], int | None, bool]:
    """Extract ``(items, next_cursor, has_more)`` from a normalized creator page."""
    if not isinstance(page, dict):
        return [], None, False
    raw_items = page.get("aweme_list")
    items = [it for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
    raw_more = page.get("has_more")
    has_more = raw_more not in (None, False, 0, "0", "", "false", "False")
    raw_cursor = page.get("max_cursor")
    if raw_cursor is None:
        raw_cursor = page.get("cursor")
    try:
        next_cursor = int(raw_cursor) if raw_cursor is not None else None
    except (TypeError, ValueError):
        next_cursor = None
    if next_cursor is None or next_cursor == current_cursor:
        has_more = False
    return items, next_cursor, has_more


def _iter_creator_posts_args(
    sec_user_id: Any,
    max_pages: Any,
    count: Any,
    limit: Any,
    max_cursor: Any,
) -> tuple[str, int, int, int | None, int | None]:
    """Validate ``iter_creator_posts`` arguments and return normalized values."""
    params = _creator_posts_params(sec_user_id, max_cursor, count)
    if max_pages is None:
        pages: int | None = None
    else:
        if isinstance(max_pages, bool):
            raise InvalidRequest("iter_creator_posts: max_pages must be an integer >= 0")
        try:
            pages = int(max_pages)
        except (TypeError, ValueError):
            raise InvalidRequest("iter_creator_posts: max_pages must be an integer >= 0") from None
        if pages < 0:
            raise InvalidRequest("iter_creator_posts: max_pages must be >= 0")
    if limit is None:
        max_items: int | None = None
    else:
        if isinstance(limit, bool):
            raise InvalidRequest("iter_creator_posts: limit must be an integer >= 0")
        try:
            max_items = int(limit)
        except (TypeError, ValueError):
            raise InvalidRequest("iter_creator_posts: limit must be an integer >= 0") from None
        if max_items < 0:
            raise InvalidRequest("iter_creator_posts: limit must be >= 0")
    return (
        params["sec_user_id"],
        int(params["max_cursor"]),
        int(params["count"]),
        pages,
        max_items,
    )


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
        self.last_quota: QuotaStatus | None = None
        self._quota_warned: set[str] = set()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-API-Key"] = api_key
        self._client = httpx.Client(timeout=timeout, headers=headers)

    def _record_quota(self, resp: httpx.Response) -> None:
        record_quota_from_response(self, resp)

    def check_auth(self) -> dict[str, Any]:
        """Check API key validity and current quota via ``GET /v1/auth/check``."""
        resp = self._client.get(f"{self._url}/v1/auth/check")
        self._record_quota(resp)
        _handle_error(resp)
        data = resp.json()
        return data if isinstance(data, dict) else {}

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
        self._record_quota(resp)
        _handle_error(resp)
        data = resp.json()
        return data["headers"], data["ts"]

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
        self._record_quota(resp)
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
        self._record_quota(resp)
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
        self._record_quota(resp)
        _handle_error(resp)
        return resp.json()

    def parse_mssdk(self, *, data: bytes, endpoint: str = "auto") -> dict:
        """Decrypt and parse a binary MSSDK server response via /v1/mssdk/parse."""
        resp = self._client.post(f"{self._url}/v1/mssdk/parse", json={
            "body_b64": base64.b64encode(data).decode(),
            "endpoint": endpoint,
        })
        self._record_quota(resp)
        _handle_error(resp)
        return resp.json().get("parsed", {})

    def creator_posts(
        self,
        sec_user_id: str,
        max_cursor: int = 0,
        count: int = 20,
    ) -> dict[str, Any]:
        """Fetch one page of a creator's posts via ``GET /v1/data/creator_posts``.

        Managed read-only endpoint (paid plans; 2 quota units charged on success).
        Returns the normalized page ``{aweme_list, has_more, max_cursor, cost}``.
        ``402 plan_required`` raises :class:`QuotaExceededError`; ``503`` raises
        :class:`ServerError` with the server's detail; ``last_quota`` is updated
        from ``X-Quota-*`` headers on every response.
        """
        params = _creator_posts_params(sec_user_id, max_cursor, count)
        resp = self._client.get(f"{self._url}/v1/data/creator_posts", params=params)
        self._record_quota(resp)
        _raise_for_creator_posts_error(resp)
        data = _safe_response_body(resp)
        if not data:
            raw_text = getattr(resp, "text", "")
            raw = raw_text.strip()[:200] if isinstance(raw_text, str) else ""
            raise ServerError(
                f"signing server: creator_posts returned an unexpected response: {raw or 'empty body'}",
                http_status=getattr(resp, "status_code", None),
            )
        return data

    def iter_creator_posts(
        self,
        sec_user_id: str,
        max_pages: int | None = 10,
        *,
        count: int = 20,
        limit: int | None = None,
        max_cursor: int = 0,
    ) -> Iterator[dict[str, Any]]:
        """Yield individual posts across pages of :meth:`creator_posts`.

        Follows ``max_cursor`` while ``has_more`` is truthy, stopping at
        ``max_pages`` (``None`` = no page cap), ``limit`` items, an empty page,
        or when the cursor stops advancing. Each fetched page costs 2 quota units.
        """
        sec, start_cursor, page_size, pages, max_items = _iter_creator_posts_args(
            sec_user_id, max_pages, count, limit, max_cursor,
        )
        return self._iter_creator_posts(
            sec,
            max_cursor=start_cursor,
            count=page_size,
            max_pages=pages,
            limit=max_items,
        )

    def _iter_creator_posts(
        self,
        sec_user_id: str,
        *,
        max_cursor: int,
        count: int,
        max_pages: int | None,
        limit: int | None,
    ) -> Iterator[dict[str, Any]]:
        if limit is not None and limit <= 0:
            return
        cursor = max_cursor
        yielded = 0
        page_idx = 0
        while max_pages is None or page_idx < max_pages:
            page = self.creator_posts(sec_user_id, max_cursor=cursor, count=count)
            items, next_cursor, has_more = _creator_posts_page_items(page, cursor)
            page_idx += 1
            if not items:
                return
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if not has_more or next_cursor is None or next_cursor == cursor:
                return
            cursor = next_cursor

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
        self.last_quota: QuotaStatus | None = None
        self._quota_warned: set[str] = set()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-API-Key"] = api_key
        self._client = httpx.AsyncClient(timeout=timeout, headers=headers)

    def _record_quota(self, resp: httpx.Response) -> None:
        record_quota_from_response(self, resp)

    async def check_auth(self) -> dict[str, Any]:
        """Check API key validity and current quota via ``GET /v1/auth/check``."""
        resp = await self._client.get(f"{self._url}/v1/auth/check")
        self._record_quota(resp)
        _handle_error(resp)
        data = resp.json()
        return data if isinstance(data, dict) else {}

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
        self._record_quota(resp)
        _handle_error(resp)
        data = resp.json()
        return data["headers"], data["ts"]

    async def ttencrypt(self, data: bytes) -> bytes:
        """Encrypt a raw payload via the signing server's /v1/ttencrypt endpoint."""
        resp = await self._client.post(f"{self._url}/v1/ttencrypt", json={
            "data_b64": base64.b64encode(data).decode(),
        })
        self._record_quota(resp)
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
        self._record_quota(resp)
        _handle_error(resp)
        return resp.json()

    async def parse_mssdk(self, *, data: bytes, endpoint: str = "auto") -> dict:
        """Decrypt and parse a binary MSSDK server response via /v1/mssdk/parse."""
        resp = await self._client.post(f"{self._url}/v1/mssdk/parse", json={
            "body_b64": base64.b64encode(data).decode(),
            "endpoint": endpoint,
        })
        self._record_quota(resp)
        _handle_error(resp)
        return resp.json().get("parsed", {})

    async def creator_posts(
        self,
        sec_user_id: str,
        max_cursor: int = 0,
        count: int = 20,
    ) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.creator_posts`."""
        params = _creator_posts_params(sec_user_id, max_cursor, count)
        resp = await self._client.get(f"{self._url}/v1/data/creator_posts", params=params)
        self._record_quota(resp)
        _raise_for_creator_posts_error(resp)
        data = _safe_response_body(resp)
        if not data:
            raw_text = getattr(resp, "text", "")
            raw = raw_text.strip()[:200] if isinstance(raw_text, str) else ""
            raise ServerError(
                f"signing server: creator_posts returned an unexpected response: {raw or 'empty body'}",
                http_status=getattr(resp, "status_code", None),
            )
        return data

    def iter_creator_posts(
        self,
        sec_user_id: str,
        max_pages: int | None = 10,
        *,
        count: int = 20,
        limit: int | None = None,
        max_cursor: int = 0,
    ) -> AsyncIterator[dict[str, Any]]:
        """Async counterpart of :meth:`RemoteSigner.iter_creator_posts`."""
        sec, start_cursor, page_size, pages, max_items = _iter_creator_posts_args(
            sec_user_id, max_pages, count, limit, max_cursor,
        )
        return self._iter_creator_posts(
            sec,
            max_cursor=start_cursor,
            count=page_size,
            max_pages=pages,
            limit=max_items,
        )

    async def _iter_creator_posts(
        self,
        sec_user_id: str,
        *,
        max_cursor: int,
        count: int,
        max_pages: int | None,
        limit: int | None,
    ) -> AsyncIterator[dict[str, Any]]:
        if limit is not None and limit <= 0:
            return
        cursor = max_cursor
        yielded = 0
        page_idx = 0
        while max_pages is None or page_idx < max_pages:
            page = await self.creator_posts(sec_user_id, max_cursor=cursor, count=count)
            items, next_cursor, has_more = _creator_posts_page_items(page, cursor)
            page_idx += 1
            if not items:
                return
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if not has_more or next_cursor is None or next_cursor == cursor:
                return
            cursor = next_cursor

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()
