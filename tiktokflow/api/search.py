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

from typing import Any

from ..core.constants import SEARCH_BASE, USDS_BASE
from ..errors import AuthError, InvalidRequest, ServerError
from ..transport.base import MobileTransport


class SearchAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    def _search_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            return self._t.get(f"{SEARCH_BASE}{path}", params=params)
        except (AuthError, ServerError):
            return self._t.get(f"{USDS_BASE}{path}", params=params)

    def general(
        self,
        keyword: str,
        *,
        offset: int = 0,
        count: int = 10,
        search_source: str = "normal_search",
        query_type: int = 0,
        is_filter_search: int = 0,
    ) -> dict[str, Any]:
        """/aweme/v1/general/search/single/ — universal search."""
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
    ) -> dict[str, Any]:
        """/aweme/v1/search/item/ — search videos only."""
        return self._search_get("/aweme/v1/search/item/", params={
            "keyword": keyword,
            "offset": offset,
            "count": count,
            "sort_type": sort_type,
            "publish_time": publish_time,
        })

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

    def hashtag_search(self, keyword: str, *, offset: int = 0, count: int = 10) -> dict[str, Any]:
        """/aweme/v1/challenge/search/"""
        return self._search_get("/aweme/v1/challenge/search/", params={
            "keyword": keyword,
            "offset": offset,
            "count": count,
        })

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
