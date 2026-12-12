"""Music endpoints: detail, search, videos by music, collections.

/aweme/v1/music/detail/ — информация о треке.
/aweme/v1/music/aweme/ — видео с этим треком.
/aweme/v1/music/search/ — поиск музыки.
/aweme/v1/music/collect/ — добавить/убрать трек в избранное.
/aweme/v1/music/list/ — рекомендованные треки.
/aweme/v1/hot/music/ — трендовые треки."""
from __future__ import annotations

from typing import Any

from ..core.constants import USDS_BASE
from ..errors import ServerError, TikTokError
from ..transport.base import MobileTransport


class MusicAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    def _get_with_usds_fallback(self, path: str, *, params: dict[str, Any] | None = None, bare: bool = False) -> dict[str, Any]:
        try:
            return self._t.get(path, params=params, bare=bare)
        except ServerError:
            return self._t.get(f"{USDS_BASE}{path}", params=params, bare=bare)

    def detail(self, music_id: str, *, web_fallback: bool = True) -> dict[str, Any]:
        """/aweme/v1/music/detail/ with USDS + web scraping / music.videos fallback."""
        try:
            result = self._get_with_usds_fallback("/aweme/v1/music/detail/", params={"music_id": music_id}, bare=True)
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if not result.get("music_info") and web_fallback:
            from ..web.scraper import music_detail_web
            web = music_detail_web(music_id)
            if web:
                return {"music_info": web, "_source": "web_scraping"}
            try:
                vids = self.videos(music_id, count=1)
                aweme_list = vids.get("aweme_list", [])
                if aweme_list:
                    music = aweme_list[0].get("music", {})
                    if music:
                        return {"music_info": music, "status_code": 0, "_source": "music_videos"}
            except (TikTokError, ServerError):
                pass
        return result

    def videos(
        self,
        music_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        sort_type: int = 0,
    ) -> dict[str, Any]:
        """/aweme/v1/music/aweme/ — videos using this music."""
        return self._get_with_usds_fallback("/aweme/v1/music/aweme/", params={
            "music_id": music_id,
            "cursor": cursor,
            "count": count,
            "sort_type": sort_type,
        })

    def search(
        self,
        keyword: str,
        *,
        offset: int = 0,
        count: int = 20,
    ) -> dict[str, Any]:
        """/aweme/v1/music/search/"""
        return self._get_with_usds_fallback("/aweme/v1/music/search/", params={
            "keyword": keyword,
            "offset": offset,
            "count": count,
        })

    def collect(self, music_id: str, *, action: int = 1) -> dict[str, Any]:
        """/aweme/v1/music/collect/ — DEPRECATED (returns 'url doesn't match').
        1=save, 0=remove."""
        return self._t.post("/aweme/v1/music/collect/", data={
            "music_id": music_id,
            "type": action,
        }, full_sign=True)

    def recommended(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/aweme/v1/music/choices/ — recommended music list."""
        return self._get_with_usds_fallback("/aweme/v1/music/choices/", params={
            "cursor": cursor,
            "count": count,
        })

    def hot(self) -> dict[str, Any]:
        """/aweme/v1/hot/music/ — trending music (USDS host)."""
        return self._t.get(f"{USDS_BASE}/aweme/v1/hot/music/")

    def collection(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/aweme/v1/music/collection/ — saved music."""
        return self._t.get("/aweme/v1/music/collection/", params={
            "cursor": cursor,
            "count": count,
        })

    def user_collected(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/aweme/v1/user/music/collect/ — user's saved music."""
        return self._t.get("/aweme/v1/user/music/collect/", params={
            "cursor": cursor,
            "count": count,
        })
