"""3-format WebClient (desktop, mobile_ios, mobile_android) built on Adaptive Magic profiles."""
from __future__ import annotations

import itertools
from typing import Any

from ..android.web_scraper import _extract_universal, _web_item_to_aweme
from ..core import geo as _geo
from ..core.audit import AuditIssue, audit_web_headers
from ..core.region import RegionProfile, resolve_region
from ..core.session import SessionBundle
from ..errors import InvalidRequest
from ..profiles.web import WebProfile, get_web_profile


class WebClient:
    """TikTok Web client supporting `desktop`, `mobile_ios`, and `mobile_android` profiles."""

    def __init__(
        self,
        *,
        variant: str = "desktop",
        region: str = "US",
        language: str | None = None,
        locale: str | None = None,
        timezone: str | None = None,
        user_agent: str | None = None,
        proxy: str | None = None,
        proxies: list[str] | None = None,
        session: Any | None = None,
        timeout: float = 15.0,
        auto_geo: bool = False,
        strict_audit: bool = False,
    ) -> None:
        self.profile: WebProfile = get_web_profile(variant)
        self.session: SessionBundle | None = (
            SessionBundle.from_any(session) if session is not None else None
        )
        self._proxies: list[str] = list(proxies) if proxies else ([proxy] if proxy else [])
        self.geo_probe = None

        session_region = (self.session.region if self.session and self.session.region else "").upper()
        explicit_region = (region or "").strip().upper()
        effective_region = session_region or explicit_region or "US"
        effective_tz: str | None = None

        if auto_geo:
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

    def _next_proxy(self) -> str | None:
        if self._proxy_iter is None:
            return None
        return next(self._proxy_iter)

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
        if self.session:
            cookie = self.session.cookie_header()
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

    def fetch_page(self, url: str) -> str:
        proxy = self._next_proxy()
        hdrs = self.headers()
        try:
            from curl_cffi import requests as cr

            kw: dict[str, Any] = {
                "headers": hdrs,
                "impersonate": self.profile.impersonate,
                "timeout": self.timeout,
                "allow_redirects": True,
            }
            if proxy:
                kw["proxies"] = {"http": proxy, "https": proxy}
            resp = cr.get(url, **kw)
        except ImportError:
            import httpx

            with httpx.Client(timeout=self.timeout, follow_redirects=True, proxy=proxy) as c:
                resp = c.get(url, headers=hdrs)
        if resp.status_code != 200:
            return ""
        return resp.text

    @staticmethod
    def extract_universal_data(html: str) -> dict[str, Any]:
        return _extract_universal(html)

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
        handle = unique_id.lstrip("@")
        html = self.fetch_page(f"https://www.tiktok.com/@{handle}")
        if not html:
            return None
        scope = self.extract_universal_data(html)
        item_list = scope.get("webapp.user-detail", {}).get("itemList") or []
        if not item_list:
            return None
        return {
            "aweme_list": [_web_item_to_aweme(it)["aweme_detail"] for it in item_list],
            "_source": "web_scraping",
        }

    def close(self) -> None:
        if self._http is not None:
            try:
                self._http.close()
            finally:
                self._http = None

    def __enter__(self) -> "WebClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
