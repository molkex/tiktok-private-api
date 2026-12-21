"""Video endpoints: detail, create, delete, stats, collections.

/aweme/v1/aweme/detail/ — полная информация о видео.
/aweme/v1/multi/aweme/detail/ — batch detail нескольких видео.
/aweme/v1/aweme/post/ — свои посты.
/aweme/v1/aweme/favorite/ — свои лайкнутые.
/aweme/v1/aweme/collect/ — добавить в закладки.
/aweme/v1/aweme/delete/ — удалить видео.
/aweme/v1/aweme/stats/ — статистика видео.
/aweme/v1/private/aweme/ — приватные видео.
/aweme/v1/aweme/listcollection/ — все коллекции.
/aweme/v1/feed/ (type=5) — related/you-may-like videos for an aweme.
/aweme/v1/data/insighs/ — creator video analytics/insights (retention curve,
    like distribution, follower/live history). TikTok's own typo in the path
    ("insighs") and in one JSON field ("distrubution") — verified against
    v46, not our bug.
/tiktok/user/top_item/create/v1/, /tiktok/user/top_item/delete/v1/ — pin/
    unpin a video to the top of your own profile."""
from __future__ import annotations

import json
from typing import Any

from ..core.constants import USDS_BASE
from ..errors import ServerError, TikTokError
from ..transport.base import MobileTransport
from ._response import has_error


def _matches_video(detail: Any, aweme_id: str) -> bool:
    return (
        isinstance(detail, dict)
        and bool(detail.get("aweme_id"))
        and str(detail["aweme_id"]) == str(aweme_id)
    )


def _keep_mobile_detail(result: dict[str, Any], aweme_id: str) -> bool:
    """Keep mobile data and explicit errors. Only missing detail needs a fallback."""
    detail = result.get("aweme_detail")
    if detail:
        if not _matches_video(detail, aweme_id):
            raise TikTokError("Video detail does not match the requested ID")
        return True
    if result.get("_http_status", 200) == 200:
        fields = result.keys() - {"_headers", "_http_status"}
        if not fields or (fields <= {"_empty", "status_code"} and result.get("_empty")):
            return result.get("status_code") not in (None, -1, 0, "0")
    return has_error(result)


def _public_video_detail(transport: Any, aweme_id: str) -> dict[str, Any] | None:
    from ..web.scraper import video_detail_web

    proxies = getattr(transport, "_proxy_list", ())
    if isinstance(proxies, (list, tuple)) and len(proxies) > 1:
        return None
    if isinstance(proxies, (list, tuple)) and len(proxies) == 1:
        proxy = proxies[0]
        if not isinstance(proxy, str) or not proxy.strip():
            return None
        web = video_detail_web(aweme_id, proxy=proxy)
    else:
        web = video_detail_web(aweme_id)
    if isinstance(web, dict) and not has_error(web) and _matches_video(web.get("aweme_detail"), aweme_id):
        return web
    return None


def _public_posts_proxy_and_timeout(transport: Any) -> tuple[str | None, float]:
    proxy_fn = getattr(transport, "_next_proxy", None)
    proxy = proxy_fn() if callable(proxy_fn) else None
    if not isinstance(proxy, str):
        proxy = None
    raw_timeout = getattr(transport, "_timeout", 15.0)
    timeout = float(raw_timeout) if isinstance(raw_timeout, (int, float)) else 15.0
    return proxy, timeout


def _public_posts_web(
    transport: Any,
    username: str = "",
    *,
    sec_user_id: str = "",
    count: int = 10,
    max_cursor: int = 0,
) -> dict[str, Any] | None:
    from ..web.scraper import (
        creator_posts_web,
        user_detail_by_sec_uid_web,
        user_posts_web,
    )

    proxy, timeout = _public_posts_proxy_and_timeout(transport)
    if username:
        res = creator_posts_web(username, proxy=proxy, timeout=timeout)
        if isinstance(res, dict) and res.get("aweme_list") and count > 0:
            res = {**res, "aweme_list": res["aweme_list"][:count]}
        return res
    if sec_user_id:
        web = user_posts_web(sec_user_id, cursor=max_cursor, count=count, proxy=proxy)
        if isinstance(web, dict) and (web.get("itemList") or web.get("aweme_list")):
            web["_source"] = "web_api"
            return web
        prof = user_detail_by_sec_uid_web(sec_user_id, proxy=proxy)
        handle = ((prof or {}).get("user") or {}).get("unique_id", "")
        if handle:
            res = creator_posts_web(handle, proxy=proxy, timeout=timeout)
            if isinstance(res, dict) and res.get("aweme_list") and count > 0:
                res = {**res, "aweme_list": res["aweme_list"][:count]}
            return res
    return None


class VideoAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    def detail(self, aweme_id: str, *, web_fallback: bool = True) -> dict[str, Any]:
        """Return the matching video, optionally checking its public page on missing data or 5xx."""
        try:
            result = self._t.get("/aweme/v1/aweme/detail/", params={
                "aweme_id": aweme_id,
            }) or {}
        except ServerError:
            web = _public_video_detail(self._t, aweme_id) if web_fallback else None
            if web:
                return web
            raise
        if _keep_mobile_detail(result, aweme_id) or not web_fallback:
            return result
        return _public_video_detail(self._t, aweme_id) or result

    def multi_detail(self, aweme_ids: list[str], *, web_fallback: bool = True) -> dict[str, Any]:
        """/aweme/v1/multi/aweme/detail/ — batch fetch multiple videos."""
        try:
            result = self._t.post("/aweme/v1/multi/aweme/detail/", data={
                "aweme_ids": json.dumps(aweme_ids),
            }, bare=True)
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if result.get("_empty") and web_fallback:
            from ..web.scraper import multi_detail_web
            web = multi_detail_web(aweme_ids)
            if web:
                return web
        return result

    def public_posts(
        self,
        username: str = "",
        *,
        sec_user_id: str = "",
        count: int = 10,
        max_cursor: int = 0,
    ) -> dict[str, Any] | None:
        """Public creator posts by handle or sec_user_id (mobile if authenticated, else creator embed)."""
        if not username and not sec_user_id:
            raise ValueError("expected a TikTok handle or sec_user_id")
        is_auth = getattr(getattr(self._t, "device", None), "is_authenticated", False) is True
        if is_auth and sec_user_id:
            mobile = self.my_posts(
                sec_user_id=sec_user_id,
                max_cursor=max_cursor,
                count=count,
                web_fallback=False,
            )
            if isinstance(mobile, dict) and mobile.get("aweme_list"):
                return mobile
        return _public_posts_web(
            self._t,
            username,
            sec_user_id=sec_user_id,
            count=count,
            max_cursor=max_cursor,
        )

    def my_posts(
        self,
        user_id: str = "",
        sec_user_id: str = "",
        *,
        max_cursor: int = 0,
        count: int = 20,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """/aweme/v1/aweme/post/ — user's posted videos."""
        params: dict[str, Any] = {
            "max_cursor": max_cursor,
            "count": count,
        }
        if user_id:
            params["user_id"] = user_id
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        try:
            result = self._t.get("/aweme/v1/aweme/post/", params=params, bare=True)
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if result.get("_empty") and web_fallback and sec_user_id:
            from ..web.scraper import user_posts_web
            web = user_posts_web(sec_user_id, cursor=max_cursor, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    def favorites(
        self,
        user_id: str = "",
        sec_user_id: str = "",
        *,
        max_cursor: int = 0,
        count: int = 20,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """/aweme/v1/aweme/favorite/ — liked videos."""
        params: dict[str, Any] = {
            "max_cursor": max_cursor,
            "count": count,
        }
        if user_id:
            params["user_id"] = user_id
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        result = self._t.get("/aweme/v1/aweme/favorite/", params=params, bare=False)
        if result.get("_empty") and web_fallback and sec_user_id:
            from ..web.scraper import user_favorites_web
            web = user_favorites_web(sec_user_id, cursor=max_cursor, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    def collect(self, aweme_id: str, *, action: int = 1) -> dict[str, Any]:
        """/aweme/v1/aweme/collect/ — bookmark (1) or unbookmark (0).
        CDN path-level blocked: returns empty body regardless of bypass."""
        return self._t.post("/aweme/v1/aweme/collect/", params={
            "aweme_id": aweme_id,
            "action": action,
        }, full_sign=True)

    def uncollect(self, aweme_id: str) -> dict[str, Any]:
        return self.collect(aweme_id, action=0)

    def list_collections(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/aweme/v1/aweme/listcollection/ — bookmarked videos."""
        return self._t.get("/aweme/v1/aweme/listcollection/", params={
            "cursor": cursor,
            "count": count,
        }, bare=True)

    def delete(self, aweme_id: str) -> dict[str, Any]:
        """/aweme/v1/aweme/delete/"""
        return self._t.post("/aweme/v1/aweme/delete/", data={
            "aweme_id": aweme_id,
        }, full_sign=True)

    def stats(self, aweme_id: str, *, web_fallback: bool = True) -> dict[str, Any]:
        """/aweme/v1/aweme/stats/ with video_detail fallback for stats extraction."""
        result = self._t.get("/aweme/v1/aweme/stats/", params={
            "aweme_id": aweme_id,
        }, bare=True)
        if result.get("_empty") and web_fallback:
            detail = self.detail(aweme_id)
            aweme = detail.get("aweme_detail", {})
            s = aweme.get("statistics")
            if s:
                return {"aweme_id": aweme_id, "statistics": s, "status_code": 0, "_source": "video_detail"}
        return result

    def private_list(self, *, max_cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/aweme/v1/private/aweme/ — own private videos."""
        result = self._t.get("/aweme/v1/private/aweme/", params={
            "max_cursor": max_cursor,
            "count": count,
        })
        if result.get("aweme_list") is None:
            result["aweme_list"] = []
        return result

    def liked(
        self,
        user_id: str = "",
        sec_user_id: str = "",
        *,
        max_cursor: int = 0,
        count: int = 20,
    ) -> dict[str, Any]:
        """/aweme/v1/aweme/favorite/ — alias for favorites (liked videos)."""
        return self.favorites(user_id, sec_user_id, max_cursor=max_cursor, count=count)

    def watch_history(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/aweme/v1/aweme/history/ — DEPRECATED by TikTok (returns 'Url does not match')."""
        return self._t.get("/aweme/v1/aweme/history/", params={
            "cursor": cursor,
            "count": count,
        })

    def feedback(self, aweme_id: str, feedback_type: int) -> dict[str, Any]:
        """/aweme/v1/aweme/feedback — report or feedback on a video."""
        return self._t.post("/aweme/v1/aweme/feedback", data={
            "aweme_id": aweme_id,
            "feedback_type": feedback_type,
        }, full_sign=True)

    # ── analytics / insights ─────────────────────────────────────

    # Confirmed working insigh_type values (v46, verified on emulator via
    # TTNet bridge). Requesting an unrecognized type is silently ignored
    # (no error, just no matching key in the response) rather than failing,
    # so this list is a floor, not a hard whitelist.
    INSIGHT_TYPE_RETENTION_7D = "video_retention_rate_history_7d"
    INSIGHT_TYPE_LIKE_DISTRIBUTION_7D = "video_like_distrubution_7d"  # sic — TikTok's typo, not ours

    def insights(
        self,
        aweme_id: str,
        *,
        insight_types: str | list[str] = (
            "video_retention_rate_history_7d",
            "video_like_distrubution_7d",
        ),
    ) -> dict[str, Any]:
        """/aweme/v1/data/insighs/ — creator video analytics (audience
        retention curve, like distribution, plus follower/live counters
        when present). POST, form-encoded ``type_requests`` = JSON list of
        ``{"aweme_id": ..., "insigh_type": ...}`` objects (note both typos —
        "insighs" in the path and "insigh_type" in the field name — these
        are verbatim from TikTok's own Retrofit interface
        (InterfaceC09980iYk / IAnalyticsDetailService in the v46 APK), not
        transcription errors here).

        Verified live on the emulator (v46): returns status_code=0 with the
        real InsightTypeResponse schema (comment_history, like_history,
        pv_history, share_history, follower_num_history,
        follower_active_history_days/hours, user_live_*_history,
        video_retention_rate_history_7d, video_like_distrubution_7d, ...) —
        this is NOT the gateway false-positive trap (which returns only
        {log_pb, status_code, status_msg} with no other keys).

        IMPORTANT: values only populate for videos the authenticated user
        owns. On someone else's aweme_id every requested metric comes back
        as ``{"status": 2, "value": None}`` (not eligible) — still a real,
        differentiated response, just empty because you don't have access.

        Multiple insight_types can be requested in one call; the response
        merges all recognized keys together. Two confirmed-working types
        are used by default (INSIGHT_TYPE_RETENTION_7D /
        INSIGHT_TYPE_LIKE_DISTRIBUTION_7D). "video_retention_rate_realtime"
        and "video_like_distribution_realtime" were probed and accepted
        without error but never returned a populated key on this account —
        UNVERIFIED, may need a currently-live video or different eligibility.
        """
        if isinstance(insight_types, str):
            insight_types = [insight_types]
        type_requests = json.dumps([
            {"aweme_id": aweme_id, "insigh_type": t} for t in insight_types
        ])
        return self._t.post("/aweme/v1/data/insighs/", data={
            "type_requests": type_requests,
        }, full_sign=True)

    def insights_v2(self, aweme_id: str, *, insight_type: str = "video_retention_rate_history_7d") -> dict[str, Any]:
        """/aweme/v2/data/insight — UNVERIFIED newer sibling of insights().
        GET with query param ``type_requests`` (same JSON shape). The route
        is real (confirmed via v46 InterfaceC09980iYk decompile) and
        distinguishes itself from the gateway trap by returning
        status_code=5 "Invalid parameters" instead of the trap's
        status_code=0 "url doesn't match" — but the exact parameter
        contract it wants beyond type_requests was not found before this
        returned code=5, so it never produced real data in testing. Prefer
        insights() (v1), which is confirmed working."""
        type_requests = json.dumps([{"aweme_id": aweme_id, "insigh_type": insight_type}])
        return self._t.get("/aweme/v2/data/insight", params={
            "type_requests": type_requests,
        })

    # ── pin (top) video on own profile ───────────────────────────────
    # Confirmed via static string extraction (work/all_strings.txt) — the
    # literal path constants "/tiktok/user/top_item/create/v1/" and
    # "/tiktok/user/top_item/delete/v1/" both exist verbatim, and the
    # profile/aweme response schema carries "is_top_item"/"top_item" field
    # names elsewhere in the same string table, matching TikTok's own
    # internal name for "pin to top of profile".

    def pin(self, aweme_id: str) -> dict[str, Any]:
        """/tiktok/user/top_item/create/v1/ — pin one of your own videos to
        the top of your profile.

        VERIFIED live against the emulator (@1232140499y, v46): POST with
        {item_id: aweme_id} reaches real business logic and returns a
        stable status_code=4 "status_code=13 code=13" for both of this
        account's own videos — NOT the gateway false-positive trap (GET on
        the same path returns the trap's status_code=0/"url doesn't match"
        with no other keys; this only responds over POST, and code=13 is
        specific/reproducible, unlike the trap's generic code=0). The field
        name matters: {aweme_id: ...} instead of {item_id: ...} returns
        "Invalid parameters code=5" (rejected before reaching business
        logic) — item_id is confirmed correct.

        Could not observe a real success response: code=13 was reproduced
        against both aweme_ids this account owns, and comment.publish()
        against the same two videos separately returns "This video does
        not exist code=2209" — both symptoms point at these being
        synthetic/placeholder seed videos on this throwaway account rather
        than a problem with this method's request shape. code=13's exact
        meaning (ineligible video, pin-limit reached, or something else)
        is unconfirmed."""
        return self._t.post("/tiktok/user/top_item/create/v1/", params={
            "item_id": aweme_id,
        }, write=True, full_sign=True)

    def unpin(self, aweme_id: str) -> dict[str, Any]:
        """/tiktok/user/top_item/delete/v1/ — unpin a previously pinned
        video.

        VERIFIED live: {item_id: aweme_id} against this account's own
        (never-actually-pinned, per pin()'s code=13) video returned
        status_code=0 with no error — a real success response, not the
        gateway trap (trap only fires over GET; this only responds over
        POST). Like unrepost()/collect() elsewhere in this codebase,
        unpin() appears unconditionally successful even when nothing was
        pinned."""
        return self._t.post("/tiktok/user/top_item/delete/v1/", params={
            "item_id": aweme_id,
        }, write=True, full_sign=True)

    def related(self, aweme_id: str, *, count: int = 6) -> dict[str, Any]:
        """/aweme/v1/feed/ with type=5 — related videos, with USDS fallback."""
        params = {"count": count, "type": 5, "aweme_id": aweme_id}
        try:
            return self._t.get("/aweme/v1/feed/", params=params)
        except ServerError:
            return self._t.get(f"{USDS_BASE}/aweme/v1/feed/", params=params)
