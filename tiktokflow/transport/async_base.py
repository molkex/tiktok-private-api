"""Async Android mobile API transport (public, hosted-signing).

Async drop-in for :class:`MobileTransport`. All signing is delegated to
:class:`RemoteSigner` running against the hosted signing service — the
mobile signing algorithm never leaves it. :class:`RemoteSigner` is sync
(httpx.Client), so the sign call runs in a worker thread via
``asyncio.to_thread`` to stay non-blocking.
"""
from __future__ import annotations

import asyncio
import inspect
import random
from typing import Any, Mapping
from urllib.parse import urlencode

import httpx

from ..errors import (AuthError, InvalidRequest, RateLimitError, ServerError,
                      TikTokError)
from ..core.constants import API_BASE, YCRU_BASE
from ..core.ratelimit import RateLimiter
from ..core.region import IDC_BASE_URLS, resolve_idc_base_url
from .base import (
    GZIP_FORM_HEADERS,
    _device_common_params,
    _signer_hw_model,
    _device_signing_id_kwargs,
    _ios_483_write_plan,
    _merge_headers,
    _parse_aweme_envelope,
    _prepare_wire_body,
    _parse_retry_after,
    _raw_http_error,
    _strip_ios_483_sign_headers,
)

DEFAULT_TIMEOUT = 30.0
MAX_RETRIES = 3


class AsyncMobileTransport:
    """Async variant of :class:`MobileTransport`.

    Mirrors the sync API surface: endpoint classes can ``await
    self._t.get(...)`` / ``await self._t.post(...)`` with the same args.
    """

    def __init__(
        self,
        device: Any,
        *,
        base_url: str = API_BASE,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = MAX_RETRIES,
        client: httpx.AsyncClient | None = None,
        full_sign: bool = True,
        rate_limiter: RateLimiter | None = None,
        rate_limit: float | None = None,
        proxy: str | None = None,
        proxies: list[str] | None = None,
        proxy_rotate: str = "round_robin",
        signer: Any | None = None,
        **_ignored: Any,
    ):
        if signer is None:
            raise ValueError(
                "AsyncMobileTransport requires a signer (RemoteSigner). "
                "Use tiktokflow.TikTokAPI(api_key=..., signing_server=...) "
                "to construct a client with a wired-up signer."
            )
        self.device = device
        self._remote_signer = signer
        self._custom_base_url = bool(
            base_url
            and base_url.rstrip("/") != API_BASE.rstrip("/")
            and base_url.rstrip("/") != YCRU_BASE.rstrip("/")
            and base_url.rstrip("/") not in IDC_BASE_URLS.values()
        )
        if base_url == API_BASE:
            default_url = YCRU_BASE if getattr(device, "is_authenticated", False) else API_BASE
            base_url = resolve_idc_base_url(getattr(device, "store_idc", ""), default=default_url)
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.full_sign = full_sign
        self._timeout = timeout
        self._proxy_rotate = proxy_rotate
        self._proxy_index = 0

        if proxies:
            self._proxy_list: list[str] = list(proxies)
        elif proxy:
            self._proxy_list = [proxy]
        else:
            self._proxy_list = []

        self._clients: dict[str | None, httpx.AsyncClient] = {}
        if client is not None:
            self._clients[None] = client
        else:
            kw: dict[str, Any] = {"timeout": timeout, "headers": device.headers()}
            if len(self._proxy_list) == 1:
                kw["proxy"] = self._proxy_list[0]
                self._clients[self._proxy_list[0]] = httpx.AsyncClient(**kw)
            else:
                self._clients[None] = httpx.AsyncClient(**kw)

        if rate_limiter is not None:
            self.rate_limiter = rate_limiter
        elif rate_limit is not None:
            self.rate_limiter = RateLimiter(rate=rate_limit)
        else:
            self.rate_limiter = None

    # ------------------------------------------------------------------
    # Proxy management
    # ------------------------------------------------------------------

    def set_proxy(self, proxy: str | None) -> None:
        self._proxy_list = [proxy] if proxy else []
        self._proxy_index = 0

    def set_proxies(self, proxies: list[str]) -> None:
        self._proxy_list = list(proxies)
        self._proxy_index = 0

    def _next_proxy(self) -> str | None:
        if not self._proxy_list:
            return None
        if self._proxy_rotate == "random":
            return random.choice(self._proxy_list)
        idx = self._proxy_index % len(self._proxy_list)
        self._proxy_index += 1
        return self._proxy_list[idx]

    def _get_client(self, proxy: str | None) -> httpx.AsyncClient:
        try:
            return self._clients[proxy]
        except KeyError:
            kw: dict[str, Any] = {
                "timeout": self._timeout,
                "headers": self.device.headers(),
            }
            if proxy is not None:
                kw["proxy"] = proxy
            client = httpx.AsyncClient(**kw)
            self._clients[proxy] = client
            return client

    @property
    def _client(self) -> httpx.AsyncClient:
        if None in self._clients:
            return self._clients[None]
        return next(iter(self._clients.values()))

    async def close(self) -> None:
        for c in self._clients.values():
            await c.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    # ------------------------------------------------------------------
    # Hosted signing (run sync RemoteSigner in a thread)
    # ------------------------------------------------------------------

    async def _sign_and_guard(
        self,
        *,
        query_string: str,
        body: bytes | None,
        path: str,
        method: str,
        use_full_sign: bool,
        skip_app_id: bool = False,
        mode: str = "default",
        argus_proto: dict[str, Any] | None = None,
    ) -> tuple[dict[str, str], int]:
        api_path = path.split("?")[0] if "?" in path else path
        mssdk_obj = getattr(self.device, "mssdk", None)
        mssdk_payload = (
            mssdk_obj.to_dict()
            if hasattr(mssdk_obj, "to_dict")
            else (mssdk_obj if isinstance(mssdk_obj, dict) else None)
        )
        rec = getattr(self.device, "record", None)
        sign_count = getattr(rec, "sign_count", 0) if rec is not None else 0
        record_payload = (
            rec.to_sign_dict()
            if rec is not None and hasattr(rec, "to_sign_dict")
            else (rec if isinstance(rec, dict) else None)
        )
        hw_model = _signer_hw_model(self.device)

        def _sign_kwargs() -> dict[str, Any]:
            return dict(
                query_string=query_string,
                body=body,
                cookie_string=self.device.cookie_string(),
                path=api_path,
                method=method,
                full_sign=use_full_sign,
                skip_app_id=skip_app_id,
                device_id=self.device.device_id,
                install_id=self.device.install_id,
                device_type=self.device.device_type,
                device_brand=self.device.device_brand,
                device_platform=getattr(self.device, "device_platform", ""),
                os_version=getattr(self.device, "os_version", ""),
                channel=self.device.channel,
                app_version=self.device.app_version,
                version_code=self.device.version_code,
                manifest_version_code=self.device.manifest_version_code,
                device_token=self.device.device_token,
                dtoken_sign=self.device.dtoken_sign,
                token=self.device.token,
                ts_sign=self.device.ts_sign,
                guard_priv_d=getattr(self.device, "guard_priv_d", ""),
                mssdk=mssdk_payload,
                record=record_payload,
                hw_model=hw_model,
                sign_count=sign_count,
                mode=mode,
                argus_proto=argus_proto,
                **_device_signing_id_kwargs(self.device),
            )

        if inspect.iscoroutinefunction(self._remote_signer.sign):
            hdrs, ts = await self._remote_signer.sign(**_sign_kwargs())
        else:
            hdrs, ts = await asyncio.to_thread(lambda: self._remote_signer.sign(**_sign_kwargs()))
        if rec is not None and hasattr(rec, "bump_sign"):
            rec.bump_sign()
        return hdrs, ts

    # ------------------------------------------------------------------
    # Core request
    # ------------------------------------------------------------------

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any | None = None,
        data: Any | None = None,
        content: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        raw: bool = False,
        full_sign: bool | None = None,
        skip_app_id: bool = False,
        bare: bool = False,
        write: bool = False,
        proto_mode: str = "feed",
        sign_mode: str | None = None,
        argus_proto: dict[str, Any] | None = None,
        gzip_body: bool = False,
        common_variant: str = "",
    ) -> Any:
        if self.rate_limiter is not None:
            await self.rate_limiter.async_acquire(
                path if self.rate_limiter.per_endpoint else None
            )

        url = path if path.startswith("http") else f"{self.base_url}{path}"

        body_bytes: bytes | None = None
        if content is not None:
            body_bytes = content
        elif data is not None:
            if isinstance(data, str):
                body_bytes = data.encode()
            elif isinstance(data, bytes):
                body_bytes = data
            else:
                body_bytes = urlencode(data).encode()

        wire_gzip = gzip_body
        if bare:
            merged_params: dict[str, str] = {}
            if params:
                merged_params.update({k: str(v) for k, v in params.items()})
            query_string = urlencode(merged_params) if merged_params else ""
            full_url = f"{url}?{query_string}" if query_string else url
            base_hdrs: dict[str, str] = {
                "User-Agent": self.device.user_agent,
                "Accept-Encoding": "gzip, deflate",
            }
            cookie = self.device.cookie_string()
            if cookie:
                base_hdrs["Cookie"] = cookie
            hdrs = _merge_headers(base_hdrs, headers)
        else:
            use_full_sign = self.full_sign if full_sign is None else full_sign
            api_path = path.split("?")[0] if "?" in path else path
            if not api_path.startswith("/"):
                from urllib.parse import urlparse
                api_path = urlparse(api_path).path
            plan = _ios_483_write_plan(
                self.device, api_path, params,
                body=body_bytes, gzip_body=gzip_body,
                skip_app_id=skip_app_id, extra_headers=headers,
            ) if (write and method.upper() == "POST") else None
            if plan is not None:
                query_string = plan["signer_query"]
                full_url = f"{url}?{plan['wire_query']}"
                sign_headers, _ts = await self._sign_and_guard(
                    mode=sign_mode or getattr(self, "_sign_mode", "default") or "default",
                    argus_proto=argus_proto,
                    query_string=query_string,
                    body=body_bytes,
                    path=api_path,
                    method=method,
                    use_full_sign=use_full_sign,
                    skip_app_id=skip_app_id,
                )
                sign_headers = _strip_ios_483_sign_headers(sign_headers)
                hdrs = _merge_headers(
                    plan["base_headers"], sign_headers, plan["extra_headers"],
                )
                wire_gzip = plan["use_gzip"]
            else:
                merged_params = _device_common_params(self.device, common_variant)
                if skip_app_id:
                    merged_params.pop("aid", None)
                    merged_params.pop("app_name", None)
                if params:
                    merged_params.update({k: str(v) for k, v in params.items()})
                query_string = urlencode(merged_params)
                full_url = f"{url}?{query_string}"

                sign_headers, _ts = await self._sign_and_guard(
                    mode=sign_mode or getattr(self, "_sign_mode", "default") or "default",
                    argus_proto=argus_proto,
                    query_string=query_string,
                    body=body_bytes,
                    path=api_path,
                    method=method,
                    use_full_sign=use_full_sign,
                    skip_app_id=skip_app_id,
                )
                if getattr(self.device, "uses_live_483_wire", False) is True:
                    sign_headers = _strip_ios_483_sign_headers(sign_headers)

                base_hdrs = dict(self.device.headers(method=method))
                if skip_app_id:
                    base_hdrs.pop("x-ss-dp", None)
                if gzip_body and body_bytes:
                    headers = _merge_headers(headers, GZIP_FORM_HEADERS)
                hdrs = _merge_headers(base_hdrs, sign_headers, headers)
            if body_bytes is None and json is None:
                for k in list(hdrs.keys()):
                    if k.lower() == "x-ss-stub":
                        hdrs.pop(k, None)

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            proxy_tries = max(len(self._proxy_list), 1)
            resp: httpx.Response | None = None
            for _ in range(proxy_tries):
                proxy = self._next_proxy()
                client = self._get_client(proxy)
                try:
                    resp = await client.request(
                        method, full_url,
                        json=json if body_bytes is None and json is not None else None,
                        content=_prepare_wire_body(body_bytes, wire_gzip),
                        headers=hdrs,
                    )
                    break
                except httpx.TransportError as e:
                    last_exc = ServerError(f"transport error: {e}")
                    continue

            if resp is None:
                await self._sleep(attempt, None)
                continue

            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp)
                if attempt < self.max_retries:
                    await self._sleep(attempt, retry_after)
                    continue
                raise RateLimitError("rate limited", retry_after=retry_after, http_status=429)

            if 500 <= resp.status_code < 600:
                if attempt < self.max_retries:
                    await self._sleep(attempt, None)
                    continue
                raise ServerError(f"server error {resp.status_code}", http_status=resp.status_code)

            if raw:
                if resp.status_code >= 400:
                    raise _raw_http_error(resp, full_url)
                return resp

            return _parse_aweme_envelope(resp, proto_mode=proto_mode)

        raise last_exc or TikTokError("request failed after retries")

    async def get(self, path: str, *, full_sign: bool | None = None, **kw) -> Any:
        return await self.request("GET", path, full_sign=full_sign, **kw)

    async def post(self, path: str, *, full_sign: bool | None = True, write: bool = False, **kw) -> Any:
        return await self.request("POST", path, full_sign=full_sign, write=write, **kw)

    async def _sleep(self, attempt: int, retry_after: float | None) -> None:
        if retry_after is not None:
            await asyncio.sleep(retry_after)
            return
        await asyncio.sleep(min(8.0, 0.5 * (2 ** attempt)) + random.random() * 0.25)


# Suppress "imported but unused" lint for symbols we re-export via transport.
_ = (AuthError, InvalidRequest)
