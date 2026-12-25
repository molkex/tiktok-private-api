"""Search endpoints: general, users, hashtags, music, suggestions.

Frida capture shows search endpoints go to search.tiktokv.com (not api19).
Working endpoints (v46.4.3, no login):
  - /aweme/v1/general/search/single/ — structure OK, results require activation
  - /aweme/v1/search/sug/            — autocomplete suggestions (WORKS)
  - /aweme/v1/search/user/sug/       — user suggestions (WORKS)
  - /aweme/v1/challenge/search/      — hashtag search structure

Soft-blocked (need MetaSec/login):
  - /aweme/v1/search/item/     — video search
  - /aweme/v1/music/search/    — music search
  - /aweme/v1/challenge/detail/
  - /aweme/v1/challenge/aweme/
"""
from __future__ import annotations

import random
from typing import Any, Mapping

from ..core.constants import SEARCH_BASE, USDS_BASE
from ..core.region import resolve_search_base_url
from ..errors import AuthError, InvalidRequest, ServerError
from ..transport.base import MobileTransport


def _new_search_session_id() -> str:
    """Return a 19-digit numeric search session id for stream search."""
    return str(random.randint(10**18, 10**19 - 1))


def _build_general_stream_fields(
    keyword: str,
    *,
    offset: int = 0,
    count: int = 10,
    search_source: str = "unknown",
    query_correct_type: int = 1,
    is_filter_search: int = 0,
    search_session_id: str = "",
    extra_fields: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "keyword": keyword,
        "offset": offset,
        "count": count,
        "search_source": search_source,
        "search_session_id": search_session_id or _new_search_session_id(),
        "query_correct_type": query_correct_type,
        "is_filter_search": is_filter_search,
    }
    if extra_fields:
        fields.update({k: v for k, v in extra_fields.items() if v is not None})
    return fields


_GENERAL_STREAM_PATH = "/aweme/v2/search/general/stream/"
_GENERAL_STREAM_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded",
    "x-ttnet-request-api-type": "request_api_type_stream",
    "x-metasec-event-source": "native",
    "x-metasec-tspk-non-native": "1",
    "pns-att-enable": "",
}


class SearchAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    def _search_base(self) -> str:
        dev = getattr(self._t, "device", None)
        store_idc = getattr(dev, "store_idc", "") if dev is not None else ""
        region = getattr(dev, "region", "") if dev is not None else ""
        if not isinstance(store_idc, str):
            store_idc = ""
        if not isinstance(region, str):
            region = ""
        return resolve_search_base_url(store_idc, region=region, default=SEARCH_BASE)

    def _proxy(self) -> str | None:
        p = getattr(self._t, "proxy", None)
        return p if isinstance(p, str) and p else None

    def _search_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        primary = self._search_base()
        try:
            return self._t.get(f"{primary}{path}", params=params)
        except (AuthError, ServerError):
            fallback = SEARCH_BASE if primary != SEARCH_BASE else USDS_BASE
            return self._t.get(f"{fallback}{path}", params=params)

    def _search_post(
        self,
        path: str,
        *,
        data: dict[str, Any],
        headers: dict[str, str],
    ) -> dict[str, Any]:
        primary = self._search_base()
        try:
            return self._t.post(
                f"{primary}{path}",
                data=data,
                headers=headers,
                common_variant="search_stream",
            )
        except (AuthError, ServerError):
            fallback = SEARCH_BASE if primary != SEARCH_BASE else USDS_BASE
            return self._t.post(
                f"{fallback}{path}",
                data=data,
                headers=headers,
                common_variant="search_stream",
            )

    def general_stream(
        self,
        keyword: str,
        *,
        offset: int = 0,
        count: int = 10,
        search_source: str = "unknown",
        query_correct_type: int = 1,
        is_filter_search: int = 0,
        search_session_id: str = "",
        extra_fields: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST /aweme/v2/search/general/stream/ — iOS 48.3.0 search stream."""
        fields = _build_general_stream_fields(
            keyword,
            offset=offset,
            count=count,
            search_source=search_source,
            query_correct_type=query_correct_type,
            is_filter_search=is_filter_search,
            search_session_id=search_session_id,
            extra_fields=extra_fields,
        )
        return self._search_post(
            _GENERAL_STREAM_PATH,
            data=fields,
            headers=dict(_GENERAL_STREAM_HEADERS),
        )

    def general(
        self,
        keyword: str,
        *,
        offset: int = 0,
        count: int = 10,
        search_source: str = "normal_search",
        query_type: int = 0,
        is_filter_search: int = 0,
        endpoint: str = "auto",
        fallback: bool = True,
    ) -> dict[str, Any]:
        """Universal search.

        ``endpoint="auto"`` uses the live iOS 48.3.0 stream endpoint and falls
        back to the legacy ``/aweme/v1/general/search/single/`` GET on failure.
        ``endpoint="legacy"`` / ``endpoint="stream"`` force one path.
        """
        if endpoint not in ("auto", "legacy", "stream"):
            raise InvalidRequest(f"unknown search endpoint: {endpoint!r}")
        dev = getattr(self._t, "device", None)
        use_stream = endpoint == "stream" or (
            endpoint == "auto" and str(getattr(dev, "app_version", "") or "") == "48.3.0"
        )
        if use_stream:
            try:
                return self.general_stream(
                    keyword,
                    offset=offset,
                    count=count,
                    search_source=(
                        "unknown" if search_source == "normal_search" else search_source
                    ),
                    query_correct_type=query_type or 1,
                    is_filter_search=is_filter_search,
                )
            except (AuthError, InvalidRequest, ServerError):
                if not fallback:
                    raise
        return self._search_get("/aweme/v1/general/search/single/", params={
            "keyword": keyword,
            "offset": offset,
            "count": count,
            "search_source": search_source,
            "query_type": query_type,
            "is_filter_search": is_filter_search,
        })

    def discover(self, keyword: str, *, offset: int = 0, count: int = 10) -> dict[str, Any]:
        """/aweme/v1/discover/search/ — requires search host."""
        return self._search_get("/aweme/v1/discover/search/", params={
            "keyword": keyword,
            "offset": offset,
            "count": count,
        })

    def users(
        self,
        keyword: str,
        *,
        offset: int = 0,
        count: int = 10,
    ) -> dict[str, Any]:
        """/aweme/v1/general/search/single/ — search users."""
        res = self.general(keyword, offset=offset, count=count)
        if res.get("data"):
            return res
        return self.user_suggestions(keyword, count=count)

    def videos(
        self,
        keyword: str,
        *,
        offset: int = 0,
        count: int = 10,
        sort_type: int = 0,
        publish_time: int = 0,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """/aweme/v1/search/item/ — search videos only."""
        try:
            result = self._search_get("/aweme/v1/search/item/", params={
                "keyword": keyword,
                "offset": offset,
                "count": count,
                "sort_type": sort_type,
                "publish_time": publish_time,
            }) or {}
        except (AuthError, InvalidRequest, ServerError):
            if not web_fallback:
                raise
            result = {"_empty": True}

        if web_fallback and not (result.get("aweme_list") or result.get("data")):
            from ..web.scraper import _get_json
            from urllib.parse import urlencode

            qs = urlencode({
                "aid": "1988",
                "keyword": keyword,
                "offset": offset,
                "count": count,
            })
            web = _get_json(f"https://www.tiktok.com/api/search/item/full/?{qs}", proxy=self._proxy())
            if isinstance(web, dict) and (web.get("item_list") or web.get("data")):
                web["_source"] = "web_api"
                return web
        return result

    def suggestions(self, keyword: str, *, count: int = 10) -> dict[str, Any]:
        """/aweme/v1/search/sug/ — autocomplete suggestions."""
        return self._search_get("/aweme/v1/search/sug/", params={
            "keyword": keyword,
            "count": count,
        })

    def hot_list(self) -> dict[str, Any]:
        """/aweme/v2/category/list/ — trending/category feed (with USDS fallback)."""
        try:
            return self._t.get("/aweme/v2/category/list/")
        except (InvalidRequest, ServerError):
            return self._t.get(f"{USDS_BASE}/aweme/v2/category/list/")

    def hashtag_search(
        self,
        keyword: str,
        *,
        offset: int = 0,
        count: int = 10,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """/aweme/v1/challenge/search/"""
        try:
            result = self._search_get("/aweme/v1/challenge/search/", params={
                "keyword": keyword,
                "offset": offset,
                "count": count,
            }) or {}
        except (AuthError, InvalidRequest, ServerError):
            if not web_fallback:
                raise
            result = {"_empty": True}

        if web_fallback and not (result.get("challenge_list") or result.get("data")):
            from ..web.scraper import _extract_universal, _get_page

            tag = keyword.lstrip("#").strip()
            if tag:
                html = _get_page(f"https://www.tiktok.com/tag/{tag}", proxy=self._proxy())
                if html:
                    scope = _extract_universal(html)
                    cd = scope.get("webapp.challenge-detail") or {}
                    info = cd.get("challengeInfo") or cd
                    challenge = info.get("challenge") if isinstance(info, dict) else None
                    stats = info.get("stats") if isinstance(info, dict) else {}
                    if isinstance(challenge, dict) and (challenge.get("id") or challenge.get("title")):
                        return {
                            "challenge_list": [{
                                "challenge_info": {
                                    "cid": str(challenge.get("id", "")),
                                    "cha_name": challenge.get("title", tag),
                                    "desc": challenge.get("desc", ""),
                                    "user_count": (stats or {}).get("videoCount", 0),
                                    "view_count": (stats or {}).get("viewCount", 0),
                                },
                            }],
                            "_source": "web_scraping",
                        }
        return result

    hashtags = hashtag_search

    def music(self, keyword: str, *, offset: int = 0, count: int = 10) -> dict[str, Any]:
        """/aweme/v1/music/search/"""
        return self._search_get("/aweme/v1/music/search/", params={
            "keyword": keyword,
            "offset": offset,
            "count": count,
        })

    def hashtag_detail(self, challenge_id: str = "", challenge_name: str = "") -> dict[str, Any]:
        """/aweme/v1/challenge/detail/"""
        params: dict[str, Any] = {}
        if challenge_id:
            params["ch_id"] = challenge_id
        if challenge_name:
            params["challenge_name"] = challenge_name
        return self._t.get("/aweme/v1/challenge/detail/", params=params)

    def hashtag_videos(
        self,
        challenge_id: str,
        *,
        cursor: int = 0,
        count: int = 10,
        sort_type: int = 0,
    ) -> dict[str, Any]:
        """/aweme/v1/challenge/aweme/ — videos under a hashtag."""
        return self._t.get("/aweme/v1/challenge/aweme/", params={
            "ch_id": challenge_id,
            "cursor": cursor,
            "count": count,
            "sort_type": sort_type,
        })

    def user_suggestions(self, keyword: str, *, count: int = 10) -> dict[str, Any]:
        """/aweme/v1/search/user/sug/"""
        return self._search_get("/aweme/v1/search/user/sug/", params={
            "keyword": keyword,
            "count": count,
        })

    def search_history(self) -> dict[str, Any]:
        """/aweme/v1/search/history/ — requires search host."""
        return self._search_get("/aweme/v1/search/history/")
