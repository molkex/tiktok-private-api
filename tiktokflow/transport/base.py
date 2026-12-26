"""Android mobile API transport (public, hosted-signing).

Every request is signed by the hosted signing service through
:class:`RemoteSigner` — the mobile signing algorithm is kept server-side
and never leaves it. This public transport is a thin HTTP wrapper that:

  1. merges device params into the query string,
  2. asks the signing server for the request headers,
  3. sends the request through httpx (reads) or curl_cffi (writes), and
  4. parses TikTok's JSON/protobuf envelopes.

A :class:`RemoteSigner` is required — pass it via the ``signer=`` kwarg
(the :func:`tiktokflow.TikTokAPI` factory wires one up for you).
"""
from __future__ import annotations

import gzip as _gzip
import json as _json
import random
import threading
import time
from typing import Any, Mapping
from urllib.parse import urlencode, urlparse

import httpx

from ..errors import (AccountSuspendedError, AuthError, InvalidRequest, RateLimitError, ServerError,
                      TikTokError)
from ..core.constants import (
    API_BASE,
    TIKTOK_AID,
    YCRU_BASE,
    normalize_aid,
    normalize_license_id,
)
from ..core.ratelimit import RateLimiter
from ..core.region import IDC_BASE_URLS, resolve_idc_base_url

DEFAULT_TIMEOUT = 30.0
MAX_RETRIES = 3
WRITE_MAX_RETRIES = 10

# Response-header keys that must never surface in the dict returned to callers
# or in exception messages. Cookies are still captured for the session via
# _harvest_cookies (which reads the raw response headers directly), so dropping
# them here does not affect login/session state.
_SENSITIVE_RESPONSE_HEADERS = frozenset({
    "set-cookie",
    "cookie",
    "authorization",
    "proxy-authorization",
    "x-tt-token",
    "x-ms-token",
    "x-tt-passport-csrf-token",
    "x-tt-passport-session-id",
})


def _scrub_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of ``headers`` with session/cookie values stripped."""
    out: dict[str, str] = {}
    for k, v in headers.items():
        if k.lower() in _SENSITIVE_RESPONSE_HEADERS:
            continue
        out[k] = v
    return out


# Headers sent with gzip-compressed form bodies, matching the real app
# create/aweme capture (application/x-www-form-urlencoded; charset=UTF-8,
# Content-Encoding: gzip, x-bd-content-encoding: gzip). Signing still happens
# over the plain form body so X-SS-STUB remains MD5(plain), as observed on wire.
GZIP_FORM_HEADERS: dict[str, str] = {
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "Content-Encoding": "gzip",
    "x-bd-content-encoding": "gzip",
}

# iOS 48.3.0 live write wire (W69/W72): TTNet moves all 28 common query
# params into ``x-common-params-v2`` and leaves the HTTP :path query empty
# (trailing "?"), gzip-compresses follow/comment form bodies with only
# ``x-bd-content-encoding: gzip`` (no Content-Encoding), uses
# ``x-tt-request-tag: n=0;s=-1``, and omits tt-device-guard / ObjC-only headers.
IOS_483_REQUEST_TAG = "n=0;s=-1"
IOS_483_GZIP_WRITE_PREFIXES = (
    "/aweme/v1/commit/follow/",
    "/aweme/v1/comment/",
    "/tiktok/comment/",
)
IOS_483_OPTI_UT_PREFIXES = (
    "/aweme/v1/commit/item/digg/",
)
IOS_483_GZIP_HEADERS: dict[str, str] = {
    "x-bd-content-encoding": "gzip",
}


def _is_ios_483_write_device(device: Any) -> bool:
    """True only for an explicit iOS 48.3.0 device (never a mock/other platform)."""
    try:
        return getattr(device, "uses_live_483_wire", False) is True
    except Exception:
        return False


def _ios_483_common_v2(device: Any) -> str:
    fn = getattr(device, "common_params_v2", None)
    if callable(fn):
        try:
            return str(fn())
        except TypeError:
            pass
    return ""


def _ios_483_should_gzip(device: Any, path: str, gzip_body: bool) -> bool:
    if not _is_ios_483_write_device(device):
        return gzip_body
    if gzip_body:
        return True
    return any(path.startswith(prefix) for prefix in IOS_483_GZIP_WRITE_PREFIXES)


def _header_set(headers: dict[str, str], name: str, value: str) -> None:
    for key in list(headers):
        if key.lower() == name.lower():
            headers.pop(key, None)
    headers[name] = value


def _header_pop(headers: dict[str, str], name: str) -> None:
    for key in list(headers):
        if key.lower() == name.lower():
            headers.pop(key, None)


def _ios_483_write_base_headers(device: Any, *, path: str) -> dict[str, str]:
    """Build the wire header set observed on iOS 48.3.0 writes."""
    hdrs = dict(device.headers(method="POST"))
    for key in list(hdrs):
        kl = key.lower()
        if kl.startswith("x-metasec-") or kl in (
            "x-ttnet-request-api-type",
            "x-ss-cookie",
            "tt-request-time",
            "x-opti-ut",
        ):
            hdrs.pop(key, None)

    _header_set(hdrs, "accept-encoding", "gzip, deflate, br")
    _header_set(hdrs, "content-type", "application/x-www-form-urlencoded")
    _header_set(hdrs, "x-ss-dp", TIKTOK_AID)
    _header_set(hdrs, "x-bd-kmsv", "0")
    _header_set(hdrs, "x-tt-request-tag", IOS_483_REQUEST_TAG)
    # NOTE: no `rpc-persist-pyxis-policy-1` here — genuine 48.3.0 creates only
    # send `rpc-persist-pyxis-policy-v-tnc`; adding policy-1 triggers publish 403.
    _header_set(hdrs, "rpc-persist-pyxis-policy-v-tnc", "1")
    store_region = str(getattr(device, "store_country_code", "") or "").lower()
    if store_region:
        _header_set(hdrs, "x-tt-store-region", store_region)
        _header_set(
            hdrs,
            "x-tt-store-region-src",
            "uid" if getattr(device, "is_authenticated", False) else "did",
        )
    trace_hex = f"{random.getrandbits(128):032x}"
    _header_set(hdrs, "x-tt-trace-id", f"00-{trace_hex}-{trace_hex[:16]}-01")

    opti_ut = str(getattr(device, "opti_ut", "") or "")
    if opti_ut and any(path.startswith(prefix) for prefix in IOS_483_OPTI_UT_PREFIXES):
        _header_set(hdrs, "x-opti-ut", opti_ut)
    return hdrs


def _strip_ios_483_sign_headers(sign_headers: Mapping[str, str] | None) -> dict[str, str]:
    """Drop tt-device-guard-* which is absent on iOS 48.3.0 writes."""
    out: dict[str, str] = {}
    for key, value in (sign_headers or {}).items():
        if key.lower().startswith("tt-device-guard"):
            continue
        out[key] = value
    return out


def _ios_483_write_plan(
    device: Any,
    path: str,
    query_params: Mapping[str, Any] | None,
    *,
    body: bytes | None,
    gzip_body: bool,
    skip_app_id: bool,
    extra_headers: Mapping[str, str] | None,
) -> dict[str, Any] | None:
    """Return the iOS 48.3.0 write wire plan, or None for other platforms/builds."""
    if not _is_ios_483_write_device(device):
        return None
    params = {key: str(value) for key, value in (query_params or {}).items()}
    if skip_app_id:
        params.pop("aid", None)
        params.pop("app_name", None)
    wire_query = urlencode(params) if params else ""
    common_v2 = _ios_483_common_v2(device)
    use_gzip = _ios_483_should_gzip(device, path, gzip_body)
    base_hdrs = _ios_483_write_base_headers(device, path=path)
    if skip_app_id:
        _header_pop(base_hdrs, "x-ss-dp")

    extra = dict(extra_headers or {})
    if common_v2:
        _header_set(extra, "x-common-params-v2", common_v2)
    if use_gzip and body:
        extra = _merge_headers(extra, IOS_483_GZIP_HEADERS)

    return {
        "wire_query": wire_query,
        "signer_query": wire_query + common_v2,
        "use_gzip": use_gzip,
        "base_headers": base_hdrs,
        "extra_headers": extra,
    }


def _prepare_wire_body(body: bytes | None, gzip_body: bool) -> bytes | None:
    """Return the bytes actually sent on the wire for ``body``."""
    if gzip_body and body:
        return _gzip.compress(body)
    return body


def _merge_headers(base: Mapping[str, str], *overlays: Mapping[str, str] | None) -> dict[str, str]:
    """Case-insensitive header merge preventing duplicate HTTP/2 headers (e.g. content-type + Content-Type)."""
    merged: dict[str, str] = {}
    lower_to_key: dict[str, str] = {}
    for src in (base, *overlays):
        if not src:
            continue
        for k, v in src.items():
            kl = k.lower()
            prev = lower_to_key.get(kl)
            if prev is not None and prev != k:
                merged.pop(prev, None)
            merged[k] = v
            lower_to_key[kl] = k
    return merged


def _signer_hw_model(device: Any) -> str:
    """Return the model string the signing server must put into X-Argus f23.1.

    Genuine Android 48.x captures carry Build.MODEL (``device_type``, e.g.
    ``Pixel 4`` / ``SM-A546B``) in f23.1, never the SoC codename from
    ``hardware_info.hw_model`` (``flame`` / ``a54x``). iOS keeps its hardware
    identifier.
    """
    platform = str(getattr(device, "device_platform", "") or "android").lower()
    if platform in ("iphone", "ios"):
        return getattr(getattr(device, "hardware_info", None), "hw_model", "") or ""
    return str(getattr(device, "device_type", "") or "")


def _device_common_params(device: Any, variant: str = "") -> dict[str, str]:
    """Return common params, allowing endpoint-specific variants on newer devices."""
    if variant:
        try:
            return device.common_params(variant=variant)
        except TypeError:
            pass
    return device.common_params()


def _device_signing_id_kwargs(device: Any) -> dict[str, Any]:
    """Return optional ``aid`` / ``license_id`` kwargs when set on ``device``.

    Omits ``aid`` when unset or equal to the default ``"1233"`` and omits
    ``license_id`` when unset, preserving exact backwards compatibility for
    existing signers and default payloads.
    """
    out: dict[str, Any] = {}
    raw_aid = getattr(device, "aid", None)
    if raw_aid is not None and raw_aid != "":
        norm_aid = normalize_aid(raw_aid)
        if norm_aid != TIKTOK_AID:
            out["aid"] = norm_aid
    raw_license_id = getattr(device, "license_id", None)
    if raw_license_id is not None and raw_license_id != "":
        out["license_id"] = normalize_license_id(raw_license_id)
    return out


class MobileTransport:
    def __init__(
        self,
        device: Any,
        *,
        base_url: str = API_BASE,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = MAX_RETRIES,
        client: httpx.Client | None = None,
        full_sign: bool = True,
        rate_limiter: RateLimiter | None = None,
        rate_limit: float | None = None,
        proxy: str | None = None,
        proxies: list[str] | None = None,
        proxy_rotate: str = "round_robin",
        write_retries: int = WRITE_MAX_RETRIES,
        signer: Any | None = None,
        **_ignored: Any,
    ):
        if signer is None:
            raise ValueError(
                "MobileTransport requires a signer (RemoteSigner). "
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
            default_url = YCRU_BASE if device.is_authenticated else API_BASE
            base_url = resolve_idc_base_url(getattr(device, "store_idc", ""), default=default_url)
        self.base_url = base_url.rstrip("/")
        _plat = str(getattr(device, "device_platform", "") or "").lower()
        self._impersonate = "safari18_0_ios" if _plat in ("iphone", "ios") else "chrome_android"
        self.max_retries = max_retries
        self.write_retries = write_retries
        self.full_sign = full_sign
        self._timeout = timeout
        self._proxy_rotate = proxy_rotate
        self._proxy_lock = threading.Lock()
        self._proxy_index = 0

        if proxies:
            self._proxy_list: list[str] = list(proxies)
        elif proxy:
            self._proxy_list = [proxy]
        else:
            self._proxy_list = []

        self._clients: dict[str | None, httpx.Client] = {}
        self._cffi_sessions: dict[str | None, Any] = {}
        self._cffi_lock = threading.Lock()
        if client is not None:
            self._clients[None] = client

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
        with self._proxy_lock:
            self._proxy_list = [proxy] if proxy else []
            self._proxy_index = 0

    def set_proxies(self, proxies: list[str]) -> None:
        with self._proxy_lock:
            self._proxy_list = list(proxies)
            self._proxy_index = 0

    def _next_proxy(self) -> str | None:
        if not self._proxy_list:
            return None
        with self._proxy_lock:
            if self._proxy_rotate == "random":
                return random.choice(self._proxy_list)
            idx = self._proxy_index % len(self._proxy_list)
            self._proxy_index += 1
            return self._proxy_list[idx]

    def _get_client(self, proxy: str | None) -> httpx.Client:
        try:
            return self._clients[proxy]
        except KeyError:
            base_hdrs = {"User-Agent": self.device.user_agent, "Accept-Encoding": "gzip, deflate"}
            kw: dict[str, Any] = {"timeout": self._timeout, "headers": base_hdrs}
            if proxy is not None:
                kw["proxy"] = proxy
            client = httpx.Client(**kw)
            self._clients[proxy] = client
            return client

    @property
    def _client(self) -> httpx.Client:
        if None in self._clients:
            return self._clients[None]
        return next(iter(self._clients.values()))

    def _get_cffi_session(self, proxy: str | None) -> Any:
        from curl_cffi.requests import Session as CffiSession

        with self._cffi_lock:
            sess = self._cffi_sessions.get(proxy)
            if sess is None:
                sess = CffiSession(impersonate=self._impersonate)
                if proxy:
                    sess.proxies = {"http": proxy, "https": proxy}
                self._cffi_sessions[proxy] = sess
            return sess

    def _reset_cffi_session(self, proxy: str | None) -> None:
        with self._cffi_lock:
            sess = self._cffi_sessions.pop(proxy, None)
        if sess is not None:
            try:
                sess.close()
            except Exception:
                pass

    def close(self) -> None:
        for c in self._clients.values():
            c.close()
        with self._cffi_lock:
            sessions = list(self._cffi_sessions.values())
            self._cffi_sessions.clear()
        for s in sessions:
            try:
                s.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------
    # Signing via the hosted service
    # ------------------------------------------------------------------

    def _sign_and_guard(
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
        """Ask the signing server for the full set of request headers."""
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
        hdrs, ts = self._remote_signer.sign(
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
        if rec is not None and hasattr(rec, "bump_sign"):
            rec.bump_sign()
        return hdrs, ts

    # ------------------------------------------------------------------
    # Cookie harvesting
    # ------------------------------------------------------------------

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

        # Passport login/signup answers carry the account token guard in the
        # ``x-tt-token`` response header (never in the JSON body). Without it
        # authenticated calls are rejected as logged-out (status_code 8).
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

    # ------------------------------------------------------------------
    # curl_cffi read request (TLS fingerprint match)
    # ------------------------------------------------------------------

    def _cffi_read(self, method: str, url: str, hdrs: dict, body: bytes | None, json_data: Any = None):
        proxy = self._next_proxy()
        sess = self._get_cffi_session(proxy)
        content = body
        if content is None and json_data is not None:
            content = _json.dumps(json_data).encode()
            hdrs = _merge_headers(hdrs, {"Content-Type": "application/json"})
        try:
            resp = sess.request(method, url, headers=hdrs, content=content, timeout=self._timeout)
            self._harvest_cookies(resp.headers)
            return resp
        except Exception:
            self._reset_cffi_session(proxy)
            raise

    # ------------------------------------------------------------------
    # Write path via curl_cffi (TLS impersonation)
    # ------------------------------------------------------------------

    def _write_request_cffi(
        self,
        method: str,
        path: str,
        *,
        query_params: dict[str, str],
        body: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
        skip_app_id: bool = False,
        max_retries: int | None = None,
        proto_mode: str = "feed",
        sign_mode: str = "",
        argus_proto: dict[str, Any] | None = None,
        raw: bool = False,
        gzip_body: bool = False,
        common_variant: str = "",
    ) -> Any:
        from curl_cffi.requests import Session as CffiSession

        retries = max_retries if max_retries is not None else self.write_retries
        is_abs = path.startswith("http://") or path.startswith("https://")
        if is_abs:
            api_path = path.split("?", 1)[0].split("//", 1)[-1]
            api_path = "/" + api_path.split("/", 1)[1] if "/" in api_path else "/"
        else:
            api_path = path.split("?")[0] if "?" in path else path

        last_resp = None
        for attempt in range(retries):
            plan = _ios_483_write_plan(
                self.device, api_path, query_params,
                body=body, gzip_body=gzip_body,
                skip_app_id=skip_app_id, extra_headers=extra_headers,
            )
            if plan is not None:
                qs = plan["signer_query"]
                full_url = (
                    f"{path}?{plan['wire_query']}"
                    if is_abs
                    else f"{self.base_url}{path}?{plan['wire_query']}"
                )
                sign_hdrs, _ts = self._sign_and_guard(
                    query_string=qs, body=body, path=api_path,
                    method=method, use_full_sign=True, skip_app_id=skip_app_id,
                    mode=sign_mode or "default", argus_proto=argus_proto,
                )
                sign_hdrs = _strip_ios_483_sign_headers(sign_hdrs)
                hdrs = _merge_headers(
                    plan["base_headers"], sign_hdrs, plan["extra_headers"],
                )
                use_gzip = plan["use_gzip"]
            else:
                merged = _device_common_params(self.device, common_variant)
                if skip_app_id:
                    merged.pop("aid", None)
                    merged.pop("app_name", None)
                merged.update(query_params)
                qs = urlencode(merged)
                full_url = f"{path}?{qs}" if is_abs else f"{self.base_url}{path}?{qs}"

                sign_hdrs, _ts = self._sign_and_guard(
                    query_string=qs, body=body, path=api_path,
                    method=method, use_full_sign=True, skip_app_id=skip_app_id,
                    mode=sign_mode or "default", argus_proto=argus_proto,
                )
                if _is_ios_483_write_device(self.device):
                    sign_hdrs = _strip_ios_483_sign_headers(sign_hdrs)
                base_hdrs = dict(self.device.headers(method=method))
                if skip_app_id:
                    base_hdrs.pop("x-ss-dp", None)
                if gzip_body and body:
                    extra_headers = _merge_headers(extra_headers, GZIP_FORM_HEADERS)
                hdrs = _merge_headers(base_hdrs, sign_hdrs, extra_headers)
                use_gzip = gzip_body
            if body is None:
                for k in list(hdrs.keys()):
                    if k.lower() == "x-ss-stub":
                        hdrs.pop(k, None)

            wire_body = _prepare_wire_body(body, use_gzip)
            _wproxy = self._next_proxy()
            sess = self._get_cffi_session(_wproxy)
            try:
                write_timeout = min(self._timeout, 15.0)
                if method.upper() == "POST":
                    resp = sess.post(full_url, headers=hdrs, content=wire_body, timeout=write_timeout)
                else:
                    resp = sess.get(full_url, headers=hdrs, timeout=write_timeout)
                last_resp = resp
                self._harvest_cookies(resp.headers)

                if resp.status_code == 200 and resp.content:
                    if raw:
                        return resp
                    return _parse_aweme_envelope_raw(
                        resp.status_code, resp.content, dict(resp.headers), proto_mode=proto_mode)

                if resp.status_code == 429:
                    time.sleep(min(8.0, 1.0 * (2 ** attempt)))
                    continue
                if resp.status_code >= 500:
                    time.sleep(1.0)
                    continue
                time.sleep(1.0 + random.random() * 0.5)
                continue
            except Exception:
                self._reset_cffi_session(_wproxy)
                time.sleep(1.0)
                continue

        if last_resp is not None and last_resp.content:
            if raw:
                return last_resp
            return _parse_aweme_envelope_raw(
                last_resp.status_code, last_resp.content,
                dict(last_resp.headers), proto_mode=proto_mode)
        return {"_empty": True, "status_code": -1, "_write_bypass_failed": True}

    # ------------------------------------------------------------------
    # Main request method
    # ------------------------------------------------------------------

    def request(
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
        sign_mode: str = "",
        argus_proto: dict[str, Any] | None = None,
        gzip_body: bool = False,
        common_variant: str = "",
    ) -> Any:
        if self.rate_limiter is not None:
            self.rate_limiter.acquire(path if self.rate_limiter.per_endpoint else None)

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

        if not bare and write and method.upper() == "POST":
            write_params: dict[str, str] = {}
            if params:
                write_params.update({k: str(v) for k, v in params.items()})
            return self._write_request_cffi(
                method, path if not path.startswith("http") else path,
                query_params=write_params,
                body=body_bytes,
                extra_headers=dict(headers) if headers else None,
                skip_app_id=skip_app_id,
                proto_mode=proto_mode,
                sign_mode=sign_mode,
                argus_proto=argus_proto,
                raw=raw,
                gzip_body=gzip_body,
                common_variant=common_variant,
            )

        use_full_sign = self.full_sign if full_sign is None else full_sign
        api_path = path.split("?")[0] if "?" in path else path
        if not api_path.startswith("/"):
            from urllib.parse import urlparse
            api_path = urlparse(api_path).path

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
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
                merged_params = _device_common_params(self.device, common_variant)
                if skip_app_id:
                    merged_params.pop("aid", None)
                    merged_params.pop("app_name", None)
                if params:
                    merged_params.update({k: str(v) for k, v in params.items()})
                query_string = urlencode(merged_params)
                full_url = f"{url}?{query_string}"

                sign_headers, _ts = self._sign_and_guard(
                    mode=sign_mode or "default",
                    argus_proto=argus_proto,
                    query_string=query_string,
                    body=body_bytes,
                    path=api_path,
                    method=method,
                    use_full_sign=use_full_sign,
                    skip_app_id=skip_app_id,
                )
                if _is_ios_483_write_device(self.device):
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

            try:
                resp = self._cffi_read(
                    method, full_url, hdrs, _prepare_wire_body(body_bytes, gzip_body), json
                )
            except Exception as e:
                last_exc = ServerError(f"transport error: {e}")
                self._sleep(attempt, None)
                continue

            if resp is None:
                self._sleep(attempt, None)
                continue

            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp)
                if attempt < self.max_retries:
                    self._sleep(attempt, retry_after)
                    continue
                raise RateLimitError("rate limited", retry_after=retry_after, http_status=429)

            if 500 <= resp.status_code < 600:
                if attempt < self.max_retries:
                    self._sleep(attempt, None)
                    continue
                raise ServerError(f"server error {resp.status_code}", http_status=resp.status_code)

            if (resp.status_code == 200 and not resp.content
                    and attempt < self.max_retries):
                self._sleep(attempt, None)
                continue

            if raw:
                if resp.status_code >= 400:
                    raise _raw_http_error(resp, full_url)
                return resp

            return _parse_aweme_envelope_raw(
                resp.status_code, resp.content, dict(resp.headers), proto_mode=proto_mode)

        raise last_exc or TikTokError("request failed after retries")

    def get(self, path: str, *, full_sign: bool | None = None, skip_app_id: bool = False, bare: bool = False, **kw) -> Any:
        return self.request("GET", path, full_sign=full_sign, skip_app_id=skip_app_id, bare=bare, **kw)

    def post(self, path: str, *, full_sign: bool | None = True, skip_app_id: bool = False, bare: bool = False, write: bool = False, **kw) -> Any:
        return self.request("POST", path, full_sign=full_sign, skip_app_id=skip_app_id, bare=bare, write=write, **kw)

    def _sleep(self, attempt: int, retry_after: float | None) -> None:
        if retry_after is not None:
            time.sleep(retry_after)
            return
        time.sleep(min(8.0, 0.5 * (2 ** attempt)) + random.random() * 0.25)


def _parse_retry_after(resp: Any) -> float | None:
    v = resp.headers.get("Retry-After") if hasattr(resp, "headers") else None
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _parse_aweme_envelope_raw(status_code: int, content: bytes, headers: dict[str, str], *, proto_mode: str = "feed") -> Any:
    """Parse TikTok's JSON/protobuf response envelope."""
    ct = ""
    for k, v in headers.items():
        if k.lower() == "content-type":
            ct = v
            break

    if "protobuf" in ct.lower():
        if status_code >= 400:
            raise _map_http(status_code, "")
        if not content:
            raise TikTokError("empty protobuf response", http_status=status_code)
        if proto_mode == "generic":
            from ..core.proto_decode import decode_generic
            body = decode_generic(content)
        else:
            from ..core.proto_decode import parse_feed_response
            body = parse_feed_response(content)
        if isinstance(body, dict):
            body.setdefault("_headers", _scrub_headers(headers))
            body.setdefault("_http_status", status_code)
            if not body.get("log_id"):
                for k, v in headers.items():
                    if k.lower() == "x-tt-logid" and v:
                        body["log_id"] = v
                        break
        return body

    try:
        body = _json.loads(content)
    except ValueError:
        if status_code >= 400:
            raise _map_http(status_code, "")
        if not content:
            return {
                "_empty": True,
                "status_code": -1,
                "_http_status": status_code,
                "_headers": _scrub_headers(headers),
            }
        raise TikTokError(f"non-JSON response ({status_code})", http_status=status_code)

    if not isinstance(body, dict):
        return body

    body.setdefault("_headers", _scrub_headers(headers))
    body.setdefault("_http_status", status_code)

    sc = body.get("status_code")

    if status_code in (401, 403) or sc in (2154, 2096):
        msg = body.get("status_msg") or body.get("message") or f"auth error {status_code}"
        raise AuthError(msg, http_status=status_code, code=str(sc or ""))

    if status_code == 429 or sc == 6:
        raise RateLimitError(
            body.get("status_msg") or "rate limited",
            http_status=status_code,
            code=str(sc or ""),
        )

    if status_code >= 500:
        raise ServerError(
            body.get("status_msg") or f"server error {status_code}",
            http_status=status_code,
        )

    if status_code >= 400:
        raise _map_http(status_code, body.get("status_msg") or "")

    if sc is not None and sc != 0:
        msg = body.get("status_msg") or body.get("message") or f"status_code={sc}"
        if sc == 2146:
            raise InvalidRequest(f"app version too old: {msg}", code="2146", http_status=status_code)
        if sc == 8:
            raise AuthError(msg or "login expired", http_status=status_code, code="8")
        if sc == 9:
            log_id = ""
            for k, v in headers.items():
                if str(k).lower() == "x-tt-logid" and v:
                    log_id = str(v)
                    break
            raise AccountSuspendedError(
                msg,
                status_msg=msg,
                log_id=log_id,
                http_status=status_code,
                code="9",
            )
        raise InvalidRequest(msg, code=str(sc), http_status=status_code)

    return body


def _parse_aweme_envelope(resp: httpx.Response, *, proto_mode: str = "feed") -> Any:
    """httpx.Response variant of :func:`_parse_aweme_envelope_raw`."""
    return _parse_aweme_envelope_raw(
        resp.status_code, resp.content, dict(resp.headers), proto_mode=proto_mode,
    )


def _extract_host_path(url: str) -> str:
    if not isinstance(url, str) or not url:
        return ""
    try:
        parsed = urlparse(url)
    except Exception:
        return ""
    host = parsed.netloc or ""
    path = parsed.path or ""
    if host and path:
        return f"{host}{path}"
    return host or path


def _extract_raw_error_detail(resp: Any) -> tuple[str, str | None, str | None]:
    """Return ``(detail, code, log_id)`` from an HTTP >= 400 raw response."""
    headers = getattr(resp, "headers", None)
    log_id: str | None = None
    if isinstance(headers, Mapping):
        for k, v in headers.items():
            if isinstance(k, str) and k.lower() == "x-tt-logid" and isinstance(v, str) and v.strip():
                log_id = v.strip()
                break

    content = getattr(resp, "content", None)
    raw_text = ""
    if isinstance(content, (bytes, bytearray)) and content:
        try:
            raw_text = bytes(content).decode("utf-8", errors="replace").strip()
        except Exception:
            raw_text = ""
    else:
        txt = getattr(resp, "text", None)
        if isinstance(txt, str):
            raw_text = txt.strip()

    detail = ""
    err_code: str | None = None
    if raw_text:
        try:
            body = _json.loads(raw_text)
        except Exception:
            body = None
        if isinstance(body, dict):
            for key in ("status_msg", "message", "error", "detail"):
                val = body.get(key)
                if isinstance(val, str) and val.strip():
                    detail = val.strip()
                    break
            for key in ("tt_block", "status_code", "error_code", "code"):
                val = body.get(key)
                if val is not None and not isinstance(val, (dict, list, bool)):
                    sval = str(val).strip()
                    if sval:
                        err_code = sval
                        break
        else:
            low = raw_text[:64].lower()
            if low.startswith("<!doctype") or low.startswith("<html") or "<html" in low:
                detail = "html error page"
            else:
                collapsed = " ".join(raw_text.split())
                if collapsed and all(ch.isprintable() for ch in collapsed[:120]):
                    detail = collapsed[:120]

    if len(detail) > 120:
        detail = detail[:117] + "..."
    return detail, err_code, log_id


def _raw_http_error(resp: Any, url: str = "") -> TikTokError:
    """Build a diagnostic TikTokError for a ``raw=True`` HTTP >= 400 response."""
    status = int(getattr(resp, "status_code", 0) or 0)
    resp_url = getattr(resp, "url", "")
    target = _extract_host_path(url) or _extract_host_path(resp_url if isinstance(resp_url, str) else "")
    detail, err_code, log_id = _extract_raw_error_detail(resp)
    parts = [f"HTTP {status}"]
    if target:
        parts.append(f"from {target}")
    msg = " ".join(parts)
    if detail:
        msg = f"{msg}: {detail}"
    return _map_http(status, msg, code=err_code, log_id=log_id)


def _map_http(
    status: int,
    text: str,
    *,
    code: str | None = None,
    log_id: str | None = None,
) -> TikTokError:
    if status in (401, 403):
        return AuthError(text or "unauthorized", http_status=status, code=code, log_id=log_id)
    if status == 429:
        return RateLimitError(text or "rate limited", http_status=status, code=code, log_id=log_id)
    if status >= 500:
        return ServerError(text or "server error", http_status=status, code=code, log_id=log_id)
    return InvalidRequest(text or f"http {status}", http_status=status, code=code, log_id=log_id)
