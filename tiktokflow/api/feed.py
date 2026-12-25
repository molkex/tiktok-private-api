"""Feed endpoints: For You, Following, Friends, Nearby.

/aweme/v1/feed/ — основная лента (For You). Возвращает список aweme_list[].
/aweme/v2/feed/ — v2 ленты.
/aweme/v1/follow/feed/ — лента подписок.
/aweme/v1/friend/feed/ — лента друзей.
/aweme/v1/nearby/feed/ — лента рядом."""
from __future__ import annotations

from typing import Any, Iterator

from ..transport.base import MobileTransport


class FeedAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    def for_you(
        self,
        *,
        count: int = 6,
        pull_type: int = 0,
    ) -> dict[str, Any]:
        """/aweme/v2/feed/ — For You page (protobuf response)."""
        headers = {
            "Content-Type": "application/x-protobuf",
            "get-svc": "1",
        }
        dev = getattr(self._t, "device", None)
        if str(getattr(dev, "app_version", "") or "") == "48.3.0":
            headers["x-ttnet-request-api-type"] = "request_api_type_binary"
        return self._t.post("/aweme/v2/feed/", params={
            "count": count,
            "pull_type": pull_type,
        }, headers=headers)

    def following(
        self,
        *,
        count: int = 6,
        pull_type: int = 0,
        max_cursor: int = 0,
        min_cursor: int = 0,
    ) -> dict[str, Any]:
        """/aweme/v2/follow/feed/ — feed of accounts you follow (requires auth)."""
        return self._t.get("/aweme/v2/follow/feed/", params={
            "count": count,
            "pull_type": pull_type,
            "max_cursor": max_cursor,
            "min_cursor": min_cursor,
        }, bare=True)

    def friends(self, *, count: int = 6, cursor: int = 0) -> dict[str, Any]:
        """/aweme/v1/friend/feed/ — DEPRECATED by TikTok (returns 'Url does not match')."""
        return self._t.get("/aweme/v1/friend/feed/", params={
            "count": count,
            "cursor": cursor,
        })

    def nearby(self, *, count: int = 6, longitude: float = 0, latitude: float = 0) -> dict[str, Any]:
        """/aweme/v1/nearby/feed/ — nearby feed. Often returns 502."""
        return self._t.get("/aweme/v1/nearby/feed/", params={
            "count": count,
            "longitude": longitude,
            "latitude": latitude,
        })

    def iter_for_you(
        self,
        *,
        count: int = 6,
        limit: int | None = None,
        max_pages: int = 5,
    ) -> Iterator[dict[str, Any]]:
        """Iterate across For You feed pages (`pull_type=0` first, `2` subsequent)."""
        yielded = 0
        for page_idx in range(max_pages):
            pull_type = 0 if page_idx == 0 else 2
            page = self.for_you(count=count, pull_type=pull_type)
            items = list((page or {}).get("aweme_list") or [])
            if not items:
                break
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            has_more_raw = page.get("has_more") if "has_more" in page else page.get("hasMore")
            has_more = bool(has_more_raw) and has_more_raw not in (0, "0", "false", False)
            if not has_more:
                break
