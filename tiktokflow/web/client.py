"""WebClient (desktop, mobile_ios, mobile_android) with WebDeviceContext, signing, and Web APIs."""
from __future__ import annotations

import itertools
import json as _json
import logging
import re
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from ..core import geo as _geo
from ..core.audit import AuditIssue, audit_web_headers
from ..core.media import (
    extract_caption_tracks,
    extract_video_download_url,
    parse_webvtt,
)
from ..core.region import RegionProfile, resolve_region
from ..core.session import SessionBundle, merge_raw_cookies
from ..errors import InvalidRequest, ServerError, WebUnavailableError
from ..profiles.web import (
    WebDeviceContext,
    WebProfile,
    build_web_device,
    get_web_profile,
)
from .scraper import (
    _extract_universal,
    _web_item_to_aweme,
    comment_replies_web,
    comments_web,
    creator_posts_web,
    is_maintenance_html,
    music_detail_web,
    user_followers_web,
    user_following_web,
    user_posts_web,
)
from .signer import WebSignature, WebSigner

_logger = logging.getLogger(__name__)
_CNN_USER_ID = "6971822573634978822"
_SAFE_DIAG_HEADER_NAMES = ("x-tt-logid", "tt-ticket-guard-result", "tt-orcas-res")
_CHALLENGE_HEADER_NAMES = ("bdturing-verify", "x-vc-bdturing-parameters")
_CHALLENGE_BODY_KEYS = ("verify_code", "verify_info", "captcha", "challenge_code", "decision_conf")


def _has_captcha_challenge(payload: dict[str, Any], diag_headers: dict[str, str]) -> bool:
    """Return True when response body or headers indicate a captcha/verify challenge."""
    if any(diag_headers.get(h) for h in _CHALLENGE_HEADER_NAMES):
        return True
    if any(payload.get(k) for k in _CHALLENGE_BODY_KEYS):
        return True
    extra = payload.get("extra")
    if isinstance(extra, dict) and any(extra.get(k) for k in ("captcha", "verify_info")):
        return True
    msg = str(payload.get("status_msg") or "").lower()
    if "captcha" in msg or "verify" in msg:
        return True
    return False


def _append_query_params(url: str, params: dict[str, Any] | None) -> str:
    if not params:
        return url
    parsed = urlparse(url)
    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    for k, v in params.items():
        if v is not None:
            existing[str(k)] = str(v)
    return urlunparse(parsed._replace(query=urlencode(existing)))


class WebClient:
    """TikTok Web client supporting `desktop`, `mobile_ios`, and `mobile_android` profiles."""

    def __init__(
        self,
        *,
        variant: str = "desktop",
        region: str = "",
        language: str | None = None,
        locale: str | None = None,
        timezone: str | None = None,
        user_agent: str | None = None,
        proxy: str | None = None,
        proxies: list[str] | None = None,
        session: Any | None = None,
        timeout: float = 15.0,
        auto_geo: bool | None = None,
        strict_audit: bool = False,
        raise_on_block: bool = False,
        web_signer: WebSigner | Any | None = None,
        device_context: WebDeviceContext | dict[str, Any] | None = None,
    ) -> None:
        self.profile: WebProfile = get_web_profile(variant)
        self.raise_on_block: bool = bool(raise_on_block)
        self.last_block_reason: str | None = None
        self._last_response_status: int | None = None
        self._last_diag_headers: dict[str, str] = {}
        self.session: SessionBundle | None = (
            SessionBundle.from_any(session) if session is not None else None
        )
        self._proxies: list[str] = list(proxies) if proxies else ([proxy] if proxy else [])
        self.geo_probe = None

        session_region = (self.session.region if self.session and self.session.region else "").upper()
        explicit_region = (region or "").strip().upper()
        effective_region = session_region or explicit_region or "US"
        effective_tz: str | None = None

        should_probe_geo = (
            auto_geo is True
            or (
                auto_geo is None
                and bool(self._proxies)
                and not session_region
                and not explicit_region
            )
        )
        if should_probe_geo:
            probe = _geo.detect_geo_from_proxy(self._proxies[0] if self._proxies else None)
            self.geo_probe = probe
            if probe is not None:
                if not session_region and not explicit_region:
                    effective_region = probe.country_code
                    effective_tz = probe.tz_name
                elif strict_audit and effective_region != probe.country_code.upper():
                    raise InvalidRequest(
                        f"proxy_geo_mismatch: proxy IP {probe.ip} is in {probe.country_code}, "
                        f"but session/region is {effective_region}"
                    )

        eff_tz_override = (timezone or "").strip() or effective_tz
        eff_lang_override = (language or "").strip() or (
            self.session.language if self.session and self.session.language else ""
        ) or None
        self.region_profile: RegionProfile = resolve_region(
            effective_region,
            tz_name=eff_tz_override,
            language=eff_lang_override,
        )
        self.region: str = self.region_profile.code
        self.custom_user_agent: str = (user_agent or "").strip()
        eff_locale = (locale or "").strip()
        if eff_locale:
            lang_part = self.region_profile.language or eff_locale.split("-")[0]
            self.accept_language: str = f"{eff_locale},{lang_part};q=0.9,en;q=0.7"
        else:
            self.accept_language = self.region_profile.accept_language
        self.timeout: float = float(timeout)
        self._proxy_iter = itertools.cycle(self._proxies) if self._proxies else None
        self._http: Any = None
        self.web_signer: WebSigner | Any | None = web_signer

        if device_context is None:
            self.device_context: WebDeviceContext = build_web_device(self.profile.variant)
        else:
            self.device_context = WebDeviceContext.from_dict(device_context)

        self._web_cookies: dict[str, str] = {}
        if self.session:
            self._web_cookies.update(self.session.cookies)
            if self.session.device_id and not self.device_context.device_id:
                self.device_context.device_id = self.session.device_id
        if self._web_cookies.get("msToken") and not self.device_context.mssdk.ms_token:
            self.device_context.mssdk.ms_token = self._web_cookies["msToken"]
        elif self.device_context.mssdk.ms_token and not self._web_cookies.get("msToken"):
            self._web_cookies["msToken"] = self.device_context.mssdk.ms_token
        cookie_csrf = self._web_cookies.get("tt_csrf_token") or self._web_cookies.get("passport_csrf_token")
        if cookie_csrf and not self.device_context.mssdk.csrf_token:
            self.device_context.mssdk.csrf_token = cookie_csrf

    def _next_proxy(self) -> str | None:
        if self._proxy_iter is None:
            return None
        return next(self._proxy_iter)

    def _cookie_header(self) -> str:
        base = self.session.cookie_header() if self.session else ""
        if self._web_cookies:
            return merge_raw_cookies(base, self._web_cookies)
        return base

    def headers(self) -> dict[str, str]:
        hdrs: dict[str, str] = {
            "User-Agent": self.custom_user_agent or self.profile.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": self.accept_language,
        }
        if self.profile.sec_ch_ua:
            hdrs["sec-ch-ua"] = self.profile.sec_ch_ua
            hdrs["sec-ch-ua-mobile"] = self.profile.sec_ch_ua_mobile
            hdrs["sec-ch-ua-platform"] = self.profile.sec_ch_ua_platform
        cookie = self._cookie_header()
        if cookie:
            hdrs["Cookie"] = cookie
        return hdrs

    def audit(self) -> list[AuditIssue]:
        return audit_web_headers(
            self.headers(),
            variant=self.profile.variant,
            region=self.region,
            language=self.region_profile.language,
        )

    def _harvest_web_cookies(self, resp_headers: Any) -> dict[str, str]:
        """Extract Set-Cookie values into device_context.mssdk and self.session."""
        if not resp_headers:
            return {}
        set_cookies: list[str] = []
        if hasattr(resp_headers, "get_list"):
            set_cookies.extend(resp_headers.get_list("set-cookie"))
        elif hasattr(resp_headers, "multi_items"):
            for k, v in resp_headers.multi_items():
                if k.lower() == "set-cookie":
                    set_cookies.append(str(v))
        else:
            for k, v in dict(resp_headers).items():
                if str(k).lower() == "set-cookie":
                    set_cookies.append(str(v))

        parsed: dict[str, str] = {}
        for raw in set_cookies:
            jar = SimpleCookie()
            jar.load(raw)
            for name, morsel in jar.items():
                if morsel.value:
                    parsed[name] = morsel.value

        if not parsed:
            return {}

        self._web_cookies.update(parsed)
        if parsed.get("msToken"):
            self.device_context.mssdk.ms_token = parsed["msToken"]
        csrf = parsed.get("tt_csrf_token") or parsed.get("passport_csrf_token")
        if csrf:
            self.device_context.mssdk.csrf_token = csrf
        if self.session is not None:
            self.session.cookies.update(parsed)
            self.session.raw_cookie_header = merge_raw_cookies(self.session.raw_cookie_header, parsed)
        return parsed

    def _send_raw(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: bytes | str | None = None,
    ) -> tuple[int, dict[str, str], str]:
        proxy = self._next_proxy()
        req_headers = self.headers()
        if headers:
            req_headers.update(headers)
        try:
            from curl_cffi import requests as cr

            kw: dict[str, Any] = {
                "headers": req_headers,
                "impersonate": self.profile.impersonate,
                "timeout": self.timeout,
                "allow_redirects": True,
            }
            if proxy:
                kw["proxies"] = {"http": proxy, "https": proxy}
            if data is not None:
                kw["data"] = data
            resp = cr.request(method.upper(), url, **kw)
            resp_headers = resp.headers
            status = resp.status_code
            text = resp.text
        except ImportError:
            import httpx

            with httpx.Client(timeout=self.timeout, follow_redirects=True, proxy=proxy) as c:
                resp = c.request(method.upper(), url, headers=req_headers, content=data)
            resp_headers = resp.headers
            status = resp.status_code
            text = resp.text

        self._harvest_web_cookies(resp_headers)
        return status, dict(resp_headers), text

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: Any | None = None,
        headers: dict[str, str] | None = None,
        sign: bool = False,
    ) -> dict[str, Any]:
        target_url = _append_query_params(url, params)
        req_headers: dict[str, str] = {"Accept": "application/json, text/plain, */*"}
        if headers:
            req_headers.update(headers)

        body_str = ""
        body_payload: bytes | str | None = None
        if isinstance(data, dict):
            if req_headers.get("Content-Type", "").startswith("application/json"):
                body_str = _json.dumps(data, separators=(",", ":"))
            else:
                req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")
                body_str = urlencode({k: v for k, v in data.items() if v is not None})
            body_payload = body_str
        elif isinstance(data, bytes):
            body_payload = data
            body_str = data.decode("utf-8", errors="replace")
        elif isinstance(data, str):
            body_payload = data
            body_str = data

        if sign:
            if self.web_signer is not None:
                ua = self.custom_user_agent or self.profile.user_agent
                sig: WebSignature = self.web_signer.sign(
                    target_url,
                    body=body_str,
                    user_agent=ua,
                    canvas_value=self.device_context.canvas,
                )
                if sig.signed_url:
                    target_url = sig.signed_url
                if sig.ms_token:
                    self.device_context.mssdk.ms_token = sig.ms_token
                    self._web_cookies["msToken"] = sig.ms_token
            else:
                _logger.warning(
                    "WebClient %s %s requested signing without a configured web_signer; sending unsigned",
                    method.upper(),
                    url,
                )

        self._last_response_status = None
        self._last_diag_headers = {}
        status, resp_hdrs, text = self._send_raw(method, target_url, headers=req_headers, data=body_payload)
        self._last_response_status = status
        lower_hdrs = {str(k).lower(): str(v) for k, v in (resp_hdrs or {}).items()}
        diag: dict[str, str] = {}
        for name in _SAFE_DIAG_HEADER_NAMES:
            if lower_hdrs.get(name):
                diag[name] = lower_hdrs[name]
        for name in _CHALLENGE_HEADER_NAMES:
            if lower_hdrs.get(name):
                diag[name] = "present"
        self._last_diag_headers = diag
        if not text:
            if status == 200:
                self.last_block_reason = "empty_response"
                _logger.warning("WebClient %s %s returned empty HTTP 200 response", method.upper(), url)
                if self.raise_on_block:
                    raise WebUnavailableError(
                        f"TikTok web endpoint returned an empty HTTP 200 response: {url}",
                        code="empty_response",
                        http_status=status,
                        url=url,
                        reason="empty_response",
                    )
                return {
                    "status_code": status,
                    "_empty": True,
                    "_blocked": True,
                    "_reason": "empty_response",
                }
            self.last_block_reason = f"http_{status}"
            return {"status_code": status, "_empty": True}
        try:
            parsed = _json.loads(text)
            self.last_block_reason = None
            if isinstance(parsed, dict):
                return parsed
            return {"data": parsed, "status_code": status}
        except ValueError:
            if is_maintenance_html(text):
                self.last_block_reason = "site_maintenance"
                _logger.warning(
                    "WebClient %s %s returned Site Maintenance HTML (%d bytes)",
                    method.upper(),
                    url,
                    len(text),
                )
                if self.raise_on_block:
                    raise WebUnavailableError(
                        f"TikTok web endpoint returned Site Maintenance HTML: {url}",
                        code="site_maintenance",
                        http_status=status,
                        url=url,
                        reason="site_maintenance",
                    )
                return {
                    "status_code": status,
                    "_raw": text,
                    "_maintenance": True,
                    "_blocked": True,
                    "_reason": "site_maintenance",
                }
            self.last_block_reason = "non_json" if status == 200 else f"http_{status}"
            return {"status_code": status, "_raw": text}

    def fetch_page(self, url: str) -> str:
        status, _hdrs, text = self._send_raw("GET", url)
        if status != 200:
            self.last_block_reason = f"http_{status}"
            return ""
        if not text:
            self.last_block_reason = "empty_response"
            _logger.warning("WebClient GET %s returned empty HTTP 200 response", url)
            if self.raise_on_block:
                raise WebUnavailableError(
                    f"TikTok web page returned an empty HTTP 200 response: {url}",
                    code="empty_response",
                    http_status=status,
                    url=url,
                    reason="empty_response",
                )
            return ""
        if is_maintenance_html(text):
            self.last_block_reason = "site_maintenance"
            _logger.warning("WebClient GET %s returned Site Maintenance HTML (%d bytes)", url, len(text))
            if self.raise_on_block:
                raise WebUnavailableError(
                    f"TikTok web page returned Site Maintenance HTML: {url}",
                    code="site_maintenance",
                    http_status=status,
                    url=url,
                    reason="site_maintenance",
                )
            return ""
        self.last_block_reason = None
        return text

    @staticmethod
    def extract_universal_data(html: str) -> dict[str, Any]:
        return _extract_universal(html)

    # ------------------------------------------------------------------
    # Web device lifecycle & auth helpers
    # ------------------------------------------------------------------

    def device_register(self) -> dict[str, Any]:
        """Fetch https://www.tiktok.com/login and hydrate nonce/csrf_token/encrypted_webid/device_id."""
        status, _hdrs, html = self._send_raw("GET", "https://www.tiktok.com/login")
        if html:
            nonce_m = re.search(r'"?nonce"?\s*[:=]\s*["\']([A-Za-z0-9_-]{8,})["\']', html)
            if nonce_m:
                self.device_context.mssdk.nonce = nonce_m.group(1)
            csrf_m = re.search(r'"?(?:csrfToken|csrf_token)"?\s*[:=]\s*["\']([^"\']+)["\']', html)
            if csrf_m:
                self.device_context.mssdk.csrf_token = csrf_m.group(1)
            wid_m = re.search(
                r'"?(?:encryptedWebId|encrypted_webid|wid)"?\s*[:=]\s*["\']([^"\']+)["\']',
                html,
            )
            if wid_m:
                self.device_context.mssdk.encrypted_webid = wid_m.group(1)
            did_m = re.search(r'"?(?:deviceId|device_id)"?\s*[:=]\s*["\'](\d{10,})["\']', html)
            if did_m:
                self.device_context.device_id = did_m.group(1)
        out = self.device_context.to_dict()
        out["http_status"] = status
        return out

    def ri_report(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST https://mssdk-va.tiktok.com/web/report to obtain/refresh msToken."""
        body = payload if payload is not None else {
            "device_id": self.device_context.device_id,
            "canvas": self.device_context.canvas,
            "gpu": self.device_context.gpu.to_dict(),
            "navigator": self.device_context.navigator.to_dict(),
        }
        return self._request_json(
            "POST",
            "https://mssdk-va.tiktok.com/web/report",
            params={
                "aid": self.device_context.aid,
                "msToken": self.device_context.mssdk.ms_token or None,
            },
            data=body,
            headers={"Content-Type": "application/json"},
            sign=False,
        )

    def store_region(self) -> dict[str, Any]:
        """POST https://www.tiktok.com/passport/web/store_region/ to bind region."""
        return self._request_json(
            "POST",
            "https://www.tiktok.com/passport/web/store_region/",
            params={"aid": "1459", "app_language": self.region_profile.language},
            data={"region": self.region.lower()},
            sign=False,
        )

    def qr_get(self, *, aid: str = "1459") -> dict[str, Any]:
        """GET https://web-va.tiktok.com/passport/web/get_qrcode/ for QR session login."""
        return self._request_json(
            "GET",
            "https://web-va.tiktok.com/passport/web/get_qrcode/",
            params={"aid": aid, "service": "https://www.tiktok.com"},
            sign=False,
        )

    def qr_check(self, token: str, *, aid: str = "1459") -> dict[str, Any]:
        """GET https://web-va.tiktok.com/passport/web/check_qrconnect/ to poll QR status."""
        return self._request_json(
            "GET",
            "https://web-va.tiktok.com/passport/web/check_qrconnect/",
            params={"aid": aid, "token": token, "service": "https://www.tiktok.com"},
            sign=False,
        )

    # ------------------------------------------------------------------
    # Signed Web API & scraping endpoints
    # ------------------------------------------------------------------

    def _engagement_headers(self, referer: str = "https://www.tiktok.com/") -> dict[str, str]:
        hdrs: dict[str, str] = {
            "Origin": "https://www.tiktok.com",
            "Referer": referer,
        }
        csrf = (
            self.device_context.mssdk.csrf_token
            or self._web_cookies.get("tt_csrf_token")
            or self._web_cookies.get("passport_csrf_token")
            or ""
        )
        if csrf:
            hdrs["x-secsdk-csrf-token"] = csrf
        return hdrs

    def user_self(self) -> dict[str, Any]:
        """GET https://www.tiktok.com/passport/web/account/info/ (signed)."""
        hdrs: dict[str, str] = {"Referer": "https://www.tiktok.com/"}
        csrf = (
            self.device_context.mssdk.csrf_token
            or self._web_cookies.get("tt_csrf_token")
            or self._web_cookies.get("passport_csrf_token")
            or ""
        )
        if csrf:
            hdrs["x-secsdk-csrf-token"] = csrf
        return self._request_json(
            "GET",
            "https://www.tiktok.com/passport/web/account/info/",
            params={"aid": self.device_context.aid},
            headers=hdrs,
            sign=True,
        )

    def like_video(self, aweme_id: str, *, unlike: bool = False) -> dict[str, Any]:
        """POST https://www.tiktok.com/api/commit/item/digg/ (signed)."""
        return self._request_json(
            "POST",
            "https://www.tiktok.com/api/commit/item/digg/",
            params={
                "aid": "1988",
                "aweme_id": aweme_id,
                "type": 0 if unlike else 1,
            },
            headers=self._engagement_headers(f"https://www.tiktok.com/@_/video/{aweme_id}"),
            sign=True,
        )

    def follow_user(self, user_id: str, sec_uid: str, *, unfollow: bool = False) -> dict[str, Any]:
        """POST https://www.tiktok.com/api/commit/follow/user/ (signed)."""
        if str(user_id).strip() == _CNN_USER_ID:
            raise ValueError(
                f"Inviolable constraint: cannot modify relationship with @cnn (uid {_CNN_USER_ID})"
            )
        return self._request_json(
            "POST",
            "https://www.tiktok.com/api/commit/follow/user/",
            params={
                "aid": "1988",
                "user_id": user_id,
                "sec_user_id": sec_uid,
                "type": 0 if unfollow else 1,
            },
            headers=self._engagement_headers(),
            sign=True,
        )

    def publish_comment(self, aweme_id: str, text: str) -> dict[str, Any]:
        """POST https://www.tiktok.com/api/comment/publish/ (signed).

        Augments the response dict with ``persisted`` (bool) and ``comment_id``
        (``str | None``), and classifies captcha/verify challenges, non-zero
        ``status_code``, and silent drops (missing ``comment.cid``) without
        removing any fields returned by TikTok.
        """
        url = "https://www.tiktok.com/api/comment/publish/"
        res = self._request_json(
            "POST",
            url,
            params={
                "aid": "1988",
                "aweme_id": aweme_id,
                "text": text,
            },
            headers=self._engagement_headers(f"https://www.tiktok.com/@_/video/{aweme_id}"),
            sign=True,
        )
        diag = self._last_diag_headers
        if diag.get("x-tt-logid"):
            res.setdefault("log_id", diag["x-tt-logid"])
        if diag.get("tt-ticket-guard-result"):
            res.setdefault("ticket_guard_result", diag["tt-ticket-guard-result"])
        if diag.get("tt-orcas-res"):
            res.setdefault("orcas_res", diag["tt-orcas-res"])

        comment = res.get("comment")
        comment_id = (
            str(comment["cid"])
            if isinstance(comment, dict) and comment.get("cid")
            else None
        )
        is_blocked = bool(res.get("_blocked"))
        is_empty = bool(res.get("_empty"))
        status_code = res.get("status_code")
        captcha = _has_captcha_challenge(res, diag)

        persisted = (
            bool(comment_id)
            and not is_blocked
            and not is_empty
            and not captcha
            and status_code in (None, 0)
        )
        res["persisted"] = persisted
        res["comment_id"] = comment_id

        if captcha:
            res["_captcha"] = True
            res["_blocked"] = True
            res.setdefault("_reason", "captcha_challenge")
            self.last_block_reason = "captcha_challenge"
            _logger.warning("WebClient publish_comment hit captcha/verify challenge for aweme_id=%s", aweme_id)
            if self.raise_on_block:
                raise WebUnavailableError(
                    f"TikTok web comment publish hit captcha/verify challenge: {url}",
                    code="captcha_challenge",
                    http_status=self._last_response_status,
                    url=url,
                    reason="captcha_challenge",
                    log_id=diag.get("x-tt-logid"),
                )
        elif not persisted:
            if res.get("_reason"):
                pass
            elif is_empty:
                res["_reason"] = f"http_{status_code}" if status_code is not None else "empty_response"
            elif status_code not in (None, 0):
                res["_reason"] = f"status_{status_code}"
            elif not comment_id:
                res["_reason"] = "missing_comment_id"
                _logger.warning(
                    "WebClient publish_comment returned status_code=%s without comment.cid for aweme_id=%s",
                    status_code,
                    aweme_id,
                )

        return res

    def video_detail(self, aweme_id: str) -> dict[str, Any] | None:
        html = self.fetch_page(f"https://www.tiktok.com/@_/video/{aweme_id}")
        if not html:
            return None
        scope = self.extract_universal_data(html)
        item = scope.get("webapp.video-detail", {}).get("itemInfo", {}).get("itemStruct")
        if not item:
            return None
        return _web_item_to_aweme(item)

    def user_profile(self, unique_id: str) -> dict[str, Any] | None:
        handle = unique_id.lstrip("@")
        html = self.fetch_page(f"https://www.tiktok.com/@{handle}")
        if not html:
            return None
        scope = self.extract_universal_data(html)
        info = scope.get("webapp.user-detail", {}).get("userInfo")
        if not info:
            return None
        user = info.get("user", {})
        stats = info.get("stats", {})
        return {
            "user": {
                "uid": user.get("id", ""),
                "unique_id": user.get("uniqueId", ""),
                "nickname": user.get("nickname", ""),
                "sec_uid": user.get("secUid", ""),
                "avatar_thumb": {"url_list": [user.get("avatarThumb", "")]},
                "signature": user.get("signature", ""),
                "verified": user.get("verified", False),
                "follower_count": stats.get("followerCount", 0),
                "following_count": stats.get("followingCount", 0),
                "aweme_count": stats.get("videoCount", 0),
                "total_favorited": stats.get("heartCount", 0),
            }
        }

    def user_posts(self, unique_id: str) -> dict[str, Any] | None:
        """Public posts from profile HTML or a partial selection from the creator card."""
        handle = unique_id.lstrip("@")
        html = self.fetch_page(f"https://www.tiktok.com/@{handle}")
        if not html:
            return None
        scope = self.extract_universal_data(html)
        profile = scope.get("webapp.user-detail") or {}
        item_list = profile.get("itemList") or []
        if not item_list:
            user = (profile.get("userInfo") or {}).get("user") or {}
            if user.get("privateAccount") or str(user.get("uniqueId", "")).lower() != handle.lower():
                return None
            posts = creator_posts_web(handle, proxy=self._next_proxy(), timeout=self.timeout)
            if posts and str(user.get("id")) == posts["aweme_list"][0]["author"]["uid"]:
                return posts
            return None
        return {
            "aweme_list": [_web_item_to_aweme(it)["aweme_detail"] for it in item_list],
            "_source": "web_scraping",
        }

    def comments(
        self,
        aweme_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        use_session: bool = False,
    ) -> dict[str, Any] | None:
        """Fetch comments for a video via TikTok web API using client proxy.

        When ``use_session=True``, routes through ``_request_json`` so session
        cookies, ``msToken``, and ``web_signer`` (if configured) are included.
        """
        if not use_session:
            return comments_web(
                aweme_id,
                cursor=cursor,
                count=count,
                proxy=self._next_proxy(),
            )
        params: dict[str, Any] = {
            "aid": "1988",
            "aweme_id": aweme_id,
            "cursor": cursor,
            "count": count,
        }
        if self.device_context.mssdk.ms_token:
            params["msToken"] = self.device_context.mssdk.ms_token
        return self._request_json(
            "GET",
            "https://www.tiktok.com/api/comment/list/",
            params=params,
            headers={"Referer": f"https://www.tiktok.com/@_/video/{aweme_id}"},
            sign=self.web_signer is not None,
        )

    def comment_replies(
        self,
        aweme_id: str,
        comment_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        use_session: bool = False,
    ) -> dict[str, Any] | None:
        """Fetch replies to a comment via TikTok web API using client proxy.

        When ``use_session=True``, routes through ``_request_json`` so session
        cookies, ``msToken``, and ``web_signer`` (if configured) are included.
        """
        if not use_session:
            return comment_replies_web(
                aweme_id,
                comment_id,
                cursor=cursor,
                count=count,
                proxy=self._next_proxy(),
            )
        params: dict[str, Any] = {
            "aid": "1988",
            "item_id": aweme_id,
            "comment_id": comment_id,
            "cursor": cursor,
            "count": count,
        }
        if self.device_context.mssdk.ms_token:
            params["msToken"] = self.device_context.mssdk.ms_token
        return self._request_json(
            "GET",
            "https://www.tiktok.com/api/comment/list/reply/",
            params=params,
            headers={"Referer": f"https://www.tiktok.com/@_/video/{aweme_id}"},
            sign=self.web_signer is not None,
        )

    def followers(
        self,
        sec_uid: str,
        *,
        count: int = 30,
        min_cursor: int = 0,
    ) -> dict[str, Any] | None:
        """Fetch followers via TikTok web API using client proxy."""
        return user_followers_web(
            sec_uid,
            min_cursor=min_cursor,
            max_cursor=min_cursor,
            count=count,
            proxy=self._next_proxy(),
        )

    def following(
        self,
        sec_uid: str,
        *,
        count: int = 30,
        min_cursor: int = 0,
    ) -> dict[str, Any] | None:
        """Fetch following list via TikTok web API using client proxy."""
        return user_following_web(
            sec_uid,
            min_cursor=min_cursor,
            max_cursor=min_cursor,
            count=count,
            proxy=self._next_proxy(),
        )

    def search_videos(
        self,
        keyword: str,
        *,
        count: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search TikTok videos via web search endpoint."""
        return self._request_json(
            "GET",
            "https://www.tiktok.com/api/search/item/full/",
            params={
                "aid": "1988",
                "keyword": keyword,
                "offset": offset,
                "count": count,
            },
            headers=self._engagement_headers("https://www.tiktok.com/search"),
            sign=True,
        )

    def hashtag_info(self, hashtag: str) -> dict[str, Any] | None:
        """Fetch public hashtag/challenge metadata from tiktok.com/tag/<name>."""
        tag = hashtag.lstrip("#").strip()
        if not tag:
            return None
        html = self.fetch_page(f"https://www.tiktok.com/tag/{tag}")
        if not html:
            return None
        scope = self.extract_universal_data(html)
        cd = scope.get("webapp.challenge-detail") or {}
        info = cd.get("challengeInfo") or cd
        challenge = info.get("challenge") if isinstance(info, dict) else None
        stats = info.get("stats") if isinstance(info, dict) else {}
        if not isinstance(challenge, dict) or not (challenge.get("id") or challenge.get("title")):
            return None
        return {
            "ch_info": {
                "cid": str(challenge.get("id", "")),
                "cha_name": challenge.get("title", tag),
                "desc": challenge.get("desc", ""),
                "user_count": (stats or {}).get("videoCount", 0),
                "view_count": (stats or {}).get("viewCount", 0),
            },
            "_source": "web_scraping",
        }

    def music_info(self, music_id: str) -> dict[str, Any] | None:
        """Fetch public music detail from tiktok.com/music/-<id>."""
        info = music_detail_web(music_id, proxy=self._next_proxy())
        if not info:
            return None
        return {"music_info": info, "_source": "web_scraping"}

    def transcript(self, aweme_id: str, *, lang: str = "") -> dict[str, Any]:
        """Fetch and parse WebVTT subtitles/transcript for a video."""
        detail = self.video_detail(aweme_id) or {}
        tracks = extract_caption_tracks(detail)
        usable = [t for t in tracks if t.get("url")]
        selected = None
        if usable:
            if lang:
                want = lang.strip().lower()
                for t in usable:
                    if (t.get("language") or "").lower() == want:
                        selected = t
                        break
                if selected is None:
                    prefix = want.split("-", 1)[0]
                    for t in usable:
                        if (t.get("language") or "").lower().split("-", 1)[0] == prefix:
                            selected = t
                            break
            if selected is None:
                selected = usable[0]
        if selected is None:
            out: dict[str, Any] = {
                "aweme_id": aweme_id,
                "language": lang,
                "format": "",
                "cues": [],
                "text": "",
                "tracks": tracks,
            }
            if not detail and self.last_block_reason in ("site_maintenance", "empty_response"):
                out["_blocked"] = True
                out["_reason"] = self.last_block_reason
            return out
        status, _hdrs, raw_text = self._send_raw("GET", selected["url"])
        cues = parse_webvtt(raw_text) if status == 200 and raw_text else []
        return {
            "aweme_id": aweme_id,
            "language": selected.get("language") or lang,
            "format": selected.get("format") or "webvtt",
            "cues": cues,
            "text": " ".join(c["text"] for c in cues if c.get("text")),
            "tracks": tracks,
        }

    def download_video(self, aweme_id: str, dest: str | Path | None = None) -> bytes | Path:
        """Download video media bytes (or save to `dest`) from `video_detail(aweme_id)`."""
        detail = self.video_detail(aweme_id) or {}
        url = extract_video_download_url(detail)
        if not url:
            if not detail and self.last_block_reason in ("site_maintenance", "empty_response"):
                raise WebUnavailableError(
                    f"TikTok web front unavailable ({self.last_block_reason}) while fetching video detail for aweme_id={aweme_id}",
                    code=self.last_block_reason,
                    http_status=200,
                    url=f"https://www.tiktok.com/@_/video/{aweme_id}",
                    reason=self.last_block_reason,
                )
            raise InvalidRequest(f"No playable/downloadable video URL found for aweme_id={aweme_id}")

        proxy = self._next_proxy()
        req_headers = self.headers()
        req_headers["Referer"] = f"https://www.tiktok.com/@_/video/{aweme_id}"
        try:
            from curl_cffi import requests as cr

            kw: dict[str, Any] = {
                "headers": req_headers,
                "impersonate": self.profile.impersonate,
                "timeout": self.timeout,
                "allow_redirects": True,
            }
            if proxy:
                kw["proxies"] = {"http": proxy, "https": proxy}
            resp = cr.get(url, **kw)
            status = resp.status_code
            content = resp.content
        except ImportError:
            import httpx

            with httpx.Client(timeout=self.timeout, follow_redirects=True, proxy=proxy) as c:
                resp = c.get(url, headers=req_headers)
            status = resp.status_code
            content = resp.content

        if status != 200 or not content:
            raise ServerError(f"Failed to download video media for aweme_id={aweme_id}")
        payload = bytes(content)
        if dest is not None:
            out_path = Path(dest)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(payload)
            return out_path
        return payload

    def iter_user_posts(
        self,
        username: str,
        *,
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 5,
    ) -> Iterator[dict[str, Any]]:
        """Iterate across public posts for `username` via web API pagination."""
        handle = username.lstrip("@").strip()
        profile = self.user_profile(handle) or {}
        sec_uid = ((profile.get("user") or {}).get("sec_uid") or "").strip()
        yielded = 0
        if not sec_uid:
            res = self.user_posts(handle) or {}
            for item in res.get("aweme_list") or []:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            return

        cursor = 0
        for _ in range(max_pages):
            page = user_posts_web(sec_uid, cursor=cursor, count=count, proxy=self._next_proxy()) or {}
            raw_items = page.get("aweme_list") or []
            if not raw_items and isinstance(page.get("itemList"), list):
                raw_items = [_web_item_to_aweme(it)["aweme_detail"] for it in page["itemList"] if isinstance(it, dict)]
            if not raw_items:
                break
            for item in raw_items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            has_more = bool(page.get("hasMore") if "hasMore" in page else page.get("has_more"))
            next_cursor_raw = page.get("cursor") if "cursor" in page else page.get("max_cursor")
            next_cursor = int(next_cursor_raw) if next_cursor_raw is not None else None
            if not has_more or next_cursor is None or next_cursor == cursor:
                break
            cursor = next_cursor

    def close(self) -> None:
        if self.web_signer is not None and hasattr(self.web_signer, "close"):
            try:
                self.web_signer.close()
            except Exception:
                pass
        if self._http is not None:
            try:
                self._http.close()
            finally:
                self._http = None

    def __enter__(self) -> "WebClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
