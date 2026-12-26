"""Live streaming endpoints: rooms, chat, gifts, recommendations (/webcast/*).

Legacy /aweme/v1/live/* room/chat/like/gift/recommend routes return HTTP 502 on
current builds; only /aweme/v1/live/search/ remains on the aweme surface.
Live room/feed/gift/chat endpoints now route through the regional webcast host
(``device.domain_selection.webcast``) under ``/webcast/*``."""
from __future__ import annotations

from typing import Any

from ..transport.base import MobileTransport
from .live_ws import (  # noqa: F401
    AsyncLiveStreamClient,
    LiveEvent,
    WebLiveRoom,
    async_discover_web_rooms,
    discover_web_rooms,
    parse_web_feed,
    parse_web_room,
)

_DEFAULT_WEBCAST_HOST = "https://webcast16-normal-c-useast2a.tiktokv.com"


def _webcast_base(transport: Any) -> str:
    ds = getattr(getattr(transport, "device", None), "domain_selection", None)
    host = getattr(ds, "webcast", "") if ds is not None else ""
    return (host or _DEFAULT_WEBCAST_HOST).rstrip("/")


class LiveAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    def _wc(self) -> str:
        return _webcast_base(self._t)

    # ── room management ──────────────────────────────────────────

    def room_enter(self, room_id: str) -> dict[str, Any]:
        """POST /webcast/room/enter/"""
        return self._t.post(
            f"{self._wc()}/webcast/room/enter/",
            params={"room_id": room_id},
            data={"room_id": room_id},
            full_sign=True,
        )

    def room_leave(self, room_id: str) -> dict[str, Any]:
        """POST /webcast/room/leave/"""
        return self._t.post(
            f"{self._wc()}/webcast/room/leave/",
            data={"room_id": room_id},
            full_sign=True,
        )

    def room_info(self, room_id: str) -> dict[str, Any]:
        """GET /webcast/room/info/"""
        return self._t.get(
            f"{self._wc()}/webcast/room/info/",
            params={"room_id": room_id},
        )

    def room_create(self, title: str, *, live_type: int = 0, cover_uri: str = "") -> dict[str, Any]:
        """POST /webcast/room/create/"""
        data: dict[str, Any] = {"title": title, "live_type": live_type}
        if cover_uri:
            data["cover_uri"] = cover_uri
        return self._t.post(
            f"{self._wc()}/webcast/room/create/",
            data=data,
            full_sign=True,
        )

    def room_finish(self, room_id: str, *, stream_id: str = "") -> dict[str, Any]:
        """POST /webcast/room/ping/anchor/ with status=4 (end broadcast)."""
        data: dict[str, Any] = {"room_id": room_id, "status": 4}
        if stream_id:
            data["stream_id"] = stream_id
        return self._t.post(
            f"{self._wc()}/webcast/room/ping/anchor/",
            data=data,
            full_sign=True,
        )

    def room_audience(
        self,
        room_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
    ) -> dict[str, Any]:
        """GET /webcast/user/ranklist/"""
        return self._t.get(
            f"{self._wc()}/webcast/user/ranklist/",
            params={"room_id": room_id, "cursor": cursor, "count": count},
        )

    # ── live chat ─────────────────────────────────────────────────

    def comment_list(
        self,
        room_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
    ) -> dict[str, Any]:
        """GET /webcast/im/fetch/"""
        return self._t.get(
            f"{self._wc()}/webcast/im/fetch/",
            params={"room_id": room_id, "cursor": cursor, "count": count},
        )

    def comment_send(self, room_id: str, text: str) -> dict[str, Any]:
        """POST /webcast/room/chat/"""
        return self._t.post(
            f"{self._wc()}/webcast/room/chat/",
            data={"room_id": room_id, "content": text},
            full_sign=True,
        )

    # ── interactions ──────────────────────────────────────────────

    def like(self, room_id: str, *, count: int = 1, anchor_id: str = "") -> dict[str, Any]:
        """POST /webcast/room/like/ — like a live room.

        Form body: ``room_id`` + ``count`` (the payload already exercised by the
        live route test). When ``anchor_id`` is supplied it is forwarded as an
        extra form field; it is optional and NOT verified against a live capture,
        so it is omitted by default and the default wire payload is unchanged.
        Live-like availability still depends on the session/account and on the
        room being live (rejected/ended rooms raise InvalidRequest per status)."""
        data: dict[str, Any] = {"room_id": room_id, "count": count}
        if anchor_id:
            data["anchor_id"] = anchor_id
        return self._t.post(
            f"{self._wc()}/webcast/room/like/",
            data=data,
            full_sign=True,
        )

    def gift_send(
        self,
        room_id: str,
        gift_id: str,
        *,
        count: int = 1,
        to_user_id: str = "",
    ) -> dict[str, Any]:
        """POST /webcast/gift/send/"""
        payload: dict[str, Any] = {
            "room_id": room_id,
            "gift_id": gift_id,
            "gift_count": count,
        }
        if to_user_id:
            payload["to_user_id"] = to_user_id
        return self._t.post(
            f"{self._wc()}/webcast/gift/send/",
            data=payload,
            full_sign=True,
        )

    # ── discovery & room utilities ───────────────────────────────

    def recommend(
        self,
        *,
        count: int = 6,
        channel_id: int = 21,
        max_time: int = 0,
        req_from: str = "feed_loadmore",
    ) -> dict[str, Any]:
        """GET /webcast/feed/"""
        return self._t.get(
            f"{self._wc()}/webcast/feed/",
            params={
                "req_from": req_from,
                "channel_id": channel_id,
                "max_time": max_time,
                "is_draw": 1,
                "count": count,
            },
        )

    def check_alive(self, room_ids: str | list[str] | tuple[str, ...]) -> dict[str, Any]:
        """GET /webcast/room/check_alive/"""
        joined = ",".join(str(r) for r in room_ids) if isinstance(room_ids, (list, tuple)) else str(room_ids)
        return self._t.get(
            f"{self._wc()}/webcast/room/check_alive/",
            params={"room_ids": joined},
        )

    def gift_list(self, room_id: str = "") -> dict[str, Any]:
        """GET /webcast/gift/list/"""
        params = {"room_id": room_id} if room_id else {}
        return self._t.get(
            f"{self._wc()}/webcast/gift/list/",
            params=params,
        )

    def search(
        self,
        keyword: str,
        *,
        offset: int = 0,
        count: int = 10,
    ) -> dict[str, Any]:
        """GET /aweme/v1/live/search/"""
        return self._t.get("/aweme/v1/live/search/", params={
            "keyword": keyword,
            "offset": offset,
            "count": count,
        })
