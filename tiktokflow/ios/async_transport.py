"""Async iOS mobile API transport backed by curl_cffi AsyncSession (Safari TLS + HTTP/2 pooling)."""
from __future__ import annotations

import asyncio
import inspect
import json as _json
import random
from typing import Any, Mapping
from urllib.parse import urlencode, urlparse

from ..core.ratelimit import RateLimiter
from ..core.region import IDC_BASE_URLS, resolve_idc_base_url
from ..errors import RateLimitError, ServerError, TikTokError
from ..profiles.ios import get_ios_build
from ..transport.base import (
    DEFAULT_TIMEOUT,
    GZIP_FORM_HEADERS,
    MAX_RETRIES,
    WRITE_MAX_RETRIES,
    _device_common_params,
    _ios_483_write_plan,
    _merge_headers,
    _parse_aweme_envelope_raw,
    _parse_retry_after,
    _prepare_wire_body,
    _raw_http_error,
    _strip_ios_483_sign_headers,
)
from .device import API_BASE, IOSDevice


class AsyncIOSTransport:
    """High-concurrency async iOS transport with persistent curl_cffi AsyncSession pooling."""

    def __init__(
        self,
        device: IOSDevice,
        *,
        base_url: str = "",
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = MAX_RETRIES,
        write_retries: int = WRITE_MAX_RETRIES,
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
                "AsyncIOSTransport requires a signer (AsyncRemoteSigner or RemoteSigner)."
            )
        self.device = device
        self._remote_signer = signer
        resolved_base = base_url or resolve_idc_base_url(
            getattr(device, "store_idc", ""),
            default=API_BASE,
        )
        self._custom_base_url = bool(
            base_url
            and base_url.rstrip("/") != API_BASE.rstrip("/")
            and base_url.rstrip("/") not in IDC_BASE_URLS.values()
        )
        self.base_url = resolved_base.rstrip("/")
        self._impersonate = get_ios_build(getattr(device, "app_version", None)).impersonate
        self.max_retries = max_retries
        self.write_retries = write_retries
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

        self._cffi_sessions: dict[str | None, Any] = {}
        if rate_limiter is not None:
            self.rate_limiter = rate_limiter
        elif rate_limit is not None:
            self.rate_limiter = RateLimiter(rate=rate_limit)
        else:
            self.rate_limiter = None

    def _next_proxy(self) -> str | None:
        if not self._proxy_list:
            return None
        if self._proxy_rotate == "random":
            return random.choice(self._proxy_list)
        idx = self._proxy_index % len(self._proxy_list)
        self._proxy_index += 1
        return self._proxy_list[idx]

    def _get_session(self, proxy: str | None) -> Any:
        from curl_cffi.requests import AsyncSession

        sess = self._cffi_sessions.get(proxy)
        if sess is None:
            sess = AsyncSession(impersonate=self._impersonate)
            if proxy:
                sess.proxies = {"http": proxy, "https": proxy}
            self._cffi_sessions[proxy] = sess
        return sess

    async def _reset_session(self, proxy: str | None) -> None:
        sess = self._cffi_sessions.pop(proxy, None)
        if sess is not None:
            try:
                await sess.close()
            except Exception:
                pass

    async def close(self) -> None:
        sessions = list(self._cffi_sessions.values())
        self._cffi_sessions.clear()
        for s in sessions:
            try:
                await s.close()
            except Exception:
                pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    def _harvest_cookies(self, resp_headers: Mapping[str, str]) -> None:
        cookies: dict[str, str] = {}
        set_cookie_values: list[str] = []
        if hasattr(resp_headers, "get_list"):
            set_cookie_values.extend(resp_headers.get_list("set-cookie"))
        elif hasattr(resp_headers, "multi_items"):
            for k, v in resp_headers.multi_items():
                if k.lower() == "set-cookie":
                    set_cookie_values.append(v)
        else:
            for k, v in resp_headers.items():
                if k.lower() == "set-cookie":
                    set_cookie_values.extend(v.split("\n"))

        for raw_sc in set_cookie_values:
            for part in raw_sc.split("\n"):
                name_val = part.split(";")[0].strip()
                if "=" in name_val:
                    cname, cval = name_val.split("=", 1)
                    cookies[cname.strip()] = cval.strip()

        token = ""
        for k, v in resp_headers.items():
            kl = k.lower()
            if kl == "x-tt-store-region" and v and len(v.strip()) == 2 and "store-country-code" not in cookies:
                cookies["store-country-code"] = v.strip().lower()
            elif kl == "x-tt-idc" and v and "store-idc" not in cookies:
                cookies["store-idc"] = v.strip().lower()
            elif kl == "x-tt-token" and v:
                token = str(v).strip()

        # The account token guard arrives in the ``x-tt-token`` response
        # header on login/signup; persist it so authenticated requests
        # send ``x-tt-token`` (otherwise they fail with status_code 8).
        if token:
            try:
                self.device.update_session({"token": token})
            except Exception:
                if hasattr(self.device, "token"):
                    self.device.token = token

        if cookies:
            self.device.update_session(cookies=cookies)
            new_idc = getattr(self.device, "store_idc", "")
            if new_idc and not self._custom_base_url:
                self.base_url = resolve_idc_base_url(new_idc, default=self.base_url).rstrip("/")

    async def _sign_and_guard(
        self,
        *,
        query_string: str,
        body: bytes | None,
        path: str,
        method: str = "GET",
        use_full_sign: bool = True,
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
        hw_model = getattr(getattr(self.device, "hardware_info", None), "hw_model", "") or ""
        sign_kwargs = dict(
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
            device_platform=getattr(self.device, "device_platform", "iphone"),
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
        )
        if inspect.iscoroutinefunction(self._remote_signer.sign):
            hdrs, ts = await self._remote_signer.sign(**sign_kwargs)
        else:
            hdrs, ts = await asyncio.to_thread(self._remote_signer.sign, **sign_kwargs)
        if rec is not None and hasattr(rec, "bump_sign"):
            rec.bump_sign()
        return hdrs, ts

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
            await asyncio.to_thread(
                self.rate_limiter.acquire,
                path if self.rate_limiter.per_endpoint else None,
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
        elif json is not None:
            body_bytes = _json.dumps(json).encode()

        use_full_sign = self.full_sign if full_sign is None else full_sign
        api_path = path.split("?")[0] if "?" in path else path
        if not api_path.startswith("/"):
            api_path = urlparse(api_path).path

        attempts = (self.write_retries if (write and method.upper() == "POST") else self.max_retries + 1)
        last_exc: Exception | None = None
        last_resp = None

        for attempt in range(attempts):
            wire_gzip = gzip_body
            if bare:
                merged_params = {k: str(v) for k, v in (params or {}).items()}
                qs = urlencode(merged_params) if merged_params else ""
                full_url = f"{url}?{qs}" if qs else url
                base_hdrs: dict[str, str] = {
                    "User-Agent": self.device.user_agent,
                    "Accept-Encoding": "gzip, deflate, br",
                }
                cookie = self.device.cookie_string()
                if cookie:
                    base_hdrs["Cookie"] = cookie
                hdrs = _merge_headers(base_hdrs, headers)
            else:
                extra = dict(headers) if headers else {}
                if json is not None and content is None and data is None:
                    extra.setdefault("Content-Type", "application/json")
                plan = _ios_483_write_plan(
                    self.device, api_path, params,
                    body=body_bytes, gzip_body=gzip_body,
                    skip_app_id=skip_app_id, extra_headers=extra,
                ) if (write and method.upper() == "POST") else None
                if plan is not None:
                    qs = plan["signer_query"]
                    full_url = f"{url}?{plan['wire_query']}"
                    sign_hdrs, _ts = await self._sign_and_guard(
                        query_string=qs,
                        body=body_bytes,
                        path=api_path,
                        method=method,
                        use_full_sign=True,
                        skip_app_id=skip_app_id,
                        mode=sign_mode or "default",
                        argus_proto=argus_proto,
                    )
                    sign_hdrs = _strip_ios_483_sign_headers(sign_hdrs)
                    hdrs = _merge_headers(
                        plan["base_headers"], sign_hdrs, plan["extra_headers"],
                    )
                    wire_gzip = plan["use_gzip"]
                else:
                    merged_params = _device_common_params(self.device, common_variant)
                    if skip_app_id:
                        merged_params.pop("aid", None)
                        merged_params.pop("app_name", None)
                    if params:
                        merged_params.update({k: str(v) for k, v in params.items()})
                    qs = urlencode(merged_params)
                    full_url = f"{url}?{qs}"

                    sign_hdrs, _ts = await self._sign_and_guard(
                        query_string=qs,
                        body=body_bytes,
                        path=api_path,
                        method=method,
                        use_full_sign=True if write else use_full_sign,
                        skip_app_id=skip_app_id,
                        mode=sign_mode or "default",
                        argus_proto=argus_proto,
                    )
                    base_hdrs = dict(self.device.headers(method=method))
                    if skip_app_id:
                        base_hdrs.pop("x-ss-dp", None)
                    if gzip_body and body_bytes:
                        extra = _merge_headers(extra, GZIP_FORM_HEADERS)
                    hdrs = _merge_headers(base_hdrs, sign_hdrs, extra)
                if body_bytes is None:
                    for k in list(hdrs.keys()):
                        if k.lower() == "x-ss-stub":
                            hdrs.pop(k, None)

            proxy = self._next_proxy()
            sess = self._get_session(proxy)
            try:
                req_timeout = min(self._timeout, 15.0) if write else self._timeout
                resp = await sess.request(
                    method, full_url, headers=hdrs,
                    content=_prepare_wire_body(body_bytes, wire_gzip), timeout=req_timeout,
                )
                last_resp = resp
                self._harvest_cookies(resp.headers)
            except Exception as e:
                await self._reset_session(proxy)
                last_exc = ServerError(f"transport error: {e}")
                await asyncio.sleep(min(8.0, 0.5 * (2 ** attempt)) + random.random() * 0.25)
                continue

            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp)
                if attempt < attempts - 1:
                    await asyncio.sleep(retry_after or min(8.0, 1.0 * (2 ** attempt)))
                    continue
                raise RateLimitError("rate limited", retry_after=retry_after, http_status=429)

            if 500 <= resp.status_code < 600:
                if attempt < attempts - 1:
                    await asyncio.sleep(1.0)
                    continue
                raise ServerError(f"server error {resp.status_code}", http_status=resp.status_code)

            if resp.status_code == 200 and not resp.content and attempt < attempts - 1:
                await asyncio.sleep(1.0 + random.random() * 0.5 if write else 0.5 * (2 ** attempt))
                continue

            if raw:
                if resp.status_code >= 400:
                    raise _raw_http_error(resp, full_url)
                return resp

            return _parse_aweme_envelope_raw(
                resp.status_code, resp.content, dict(resp.headers), proto_mode=proto_mode,
            )

        if last_resp is not None and last_resp.content:
            if raw:
                return last_resp
            return _parse_aweme_envelope_raw(
                last_resp.status_code, last_resp.content, dict(last_resp.headers), proto_mode=proto_mode,
            )
        if last_exc is not None:
            raise last_exc
        if write:
            return {"_empty": True, "status_code": -1, "_write_bypass_failed": True}
        raise TikTokError("request failed after retries")

    async def get(self, path: str, *, full_sign: bool | None = None, skip_app_id: bool = False, bare: bool = False, **kw) -> Any:
        return await self.request("GET", path, full_sign=full_sign, skip_app_id=skip_app_id, bare=bare, **kw)

    async def post(self, path: str, *, full_sign: bool | None = True, skip_app_id: bool = False, bare: bool = False, write: bool = False, **kw) -> Any:
        return await self.request("POST", path, full_sign=full_sign, skip_app_id=skip_app_id, bare=bare, write=write, **kw)
