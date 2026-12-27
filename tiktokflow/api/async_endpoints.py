"""Async endpoint API classes for every Android mobile API surface.

Each class mirrors its sync counterpart (feed.py, user.py, ...) but methods
are ``async def`` and ``await`` the transport. All 12 classes live in one
file because each method is a thin 2-3 line wrapper — no reason to duplicate
12 modules.

Usage::

    transport = AsyncMobileTransport(device)
    feed = AsyncFeedAPI(transport)
    data = await feed.for_you(count=10)
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable, Literal, Mapping, Sequence

from ..core.constants import SEARCH_BASE, USDS_BASE
from ..core.media import (
    extract_caption_tracks,
    extract_video_download_url,
    parse_webvtt,
    validate_video_file,
)
from ..core.media_meta import prepare_photo_bytes, strip_mp4_metadata
from ..errors import AccountSuspendedError, AuthError, InvalidRequest, ServerError, TikTokError
from ..transport.async_base import AsyncMobileTransport
from ..transport.base import _parse_aweme_envelope
from .search import (
    _GENERAL_STREAM_HEADERS,
    _GENERAL_STREAM_PATH,
    _build_general_stream_fields,
)
from .upload import (
    CAMERA_PHOTO_CONTENT_SOURCE,  # noqa: F401 — public re-export
    CAMERA_PHOTO_NOW_MEDIA_TYPE,  # noqa: F401 — public re-export
    CREATE_AWEME,  # noqa: F401 — public re-export
    CREATE_PHOTO,  # noqa: F401 — public re-export
    CREATION_SOURCES,  # noqa: F401 — public re-export
    DEFAULT_PHOTO_CONTENT_SOURCE,  # noqa: F401 — public re-export
    DEFAULT_PHOTO_RECORD_RESULT,  # noqa: F401 — public re-export
    DEFAULT_PHOTO_SHOOT_WAY,  # noqa: F401 — public re-export
    GALLERY_PHOTO_NOW_MEDIA_TYPE,  # noqa: F401 — public re-export
    LIVE_PHOTO_ORIGINAL_SHOOT,  # noqa: F401 — public re-export
    LIVE_PHOTO_ORIGINAL_UPLOAD,  # noqa: F401 — public re-export
    LIVE_PHOTO_TYPE_LIVE,  # noqa: F401 — public re-export
    LIVE_PHOTO_TYPE_LOOP,  # noqa: F401 — public re-export
    LIVE_PHOTO_TYPE_STATIC,  # noqa: F401 — public re-export
    PHOTO_PAYLOAD_MODES,  # noqa: F401 — public re-export
    UPLOAD_AUTHKEY,
    VOD_SERVICE_IMAGEX,
    VOD_SERVICE_VOD,
    LivePhotoSlide,
    _apply_optional_source_overrides,
    _apply_photo_creation_source,
    _apply_video_creation_source,
    _annotate_upload_error,
    _authkey_credentials,
    _authkey_live_photo_credentials,
    _authkey_upload_region,
    _build_commit_body,
    _build_image_item,
    _build_photo_create_params,
    _build_put_object_spec,
    _build_upload_candidates,
    _build_video_create_params,
    _build_vod_request_spec,
    _COMMIT_NOT_FOUND_RETRY_DELAY,
    DEFAULT_VIDEO_FILE_FPS,
    _extract_apply_upload_node,  # noqa: F401 — kept for backward import compatibility
    _extract_video_duration_seconds,
    _extract_vod_ref,
    _is_stale_authkey_error,
    _is_video_not_found_error,
    _normalize_creation_source,
    _normalize_photo_slide,
    _parse_put_object_response,
    _parse_vod_response,
    _photo_create_endpoint,
    _prepare_still_image_bytes,
    _probe_video_metadata_raw,
    _validate_creation_source,
    _validate_photo_payload_mode,
    _video_create_endpoint,
    apply_creation_source_overrides,  # noqa: F401 — public re-export
    build_camera_creation_overrides,  # noqa: F401 — public re-export
    build_video_tracking_events,  # noqa: F401 — public re-export
    build_tracking_events,  # noqa: F401 — public re-export
    inspect_live_photo_aweme,  # noqa: F401 — public re-export
    parse_pvt_bundle,  # noqa: F401 — public re-export
    probe_video_metadata,  # noqa: F401 — public re-export
    verify_live_photo_slide,  # noqa: F401 — public re-export
)
from .user import _has_user_profile, _web_profile_fallback
from .video import (
    _keep_mobile_detail,
    _normalize_posts_page,
    _public_posts_web,
    _public_video_detail,
)


def _uses_ios_483_write(transport: Any) -> bool:
    dev = getattr(transport, "device", None)
    return getattr(dev, "uses_live_483_wire", False) is True


def _read_file_bytes(path: str | Path) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _write_file_bytes(dest: Path, data: bytes) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return dest


def _raw_response_bytes(raw: Any) -> bytes:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    if isinstance(raw, str):
        return raw.encode("utf-8")
    content = getattr(raw, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content)
    text = getattr(raw, "text", None)
    if isinstance(text, str):
        return text.encode("utf-8")
    return b""


# ── Feed ─────────────────────────────────────────────────────────────

class AsyncFeedAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def for_you(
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
        return await self._t.post("/aweme/v2/feed/", params={
            "count": count,
            "pull_type": pull_type,
        }, headers=headers)

    async def following(
        self,
        *,
        count: int = 6,
        pull_type: int = 0,
        max_cursor: int = 0,
        min_cursor: int = 0,
    ) -> dict[str, Any]:
        """/aweme/v2/follow/feed/ — feed of accounts you follow (requires auth)."""
        return await self._t.get("/aweme/v2/follow/feed/", params={
            "count": count,
            "pull_type": pull_type,
            "max_cursor": max_cursor,
            "min_cursor": min_cursor,
        })

    async def friends(self, *, count: int = 6, cursor: int = 0) -> dict[str, Any]:
        """/aweme/v1/friend/feed/ — DEPRECATED by TikTok (returns 'Url does not match')."""
        return await self._t.get("/aweme/v1/friend/feed/", params={
            "count": count,
            "cursor": cursor,
        })

    async def nearby(self, *, count: int = 6, longitude: float = 0, latitude: float = 0) -> dict[str, Any]:
        """/aweme/v1/nearby/feed/ — nearby feed. Often returns 502."""
        return await self._t.get("/aweme/v1/nearby/feed/", params={
            "count": count,
            "longitude": longitude,
            "latitude": latitude,
        })

    async def iter_for_you(
        self,
        *,
        count: int = 6,
        limit: int | None = None,
        max_pages: int = 5,
    ) -> AsyncIterator[dict[str, Any]]:
        """Iterate For You feed pages using pull_type=0 then pull_type=2."""
        yielded = 0
        for page_idx in range(max(0, int(max_pages))):
            if limit is not None and yielded >= limit:
                break
            pull_type = 0 if page_idx == 0 else 2
            page = await self.for_you(count=count, pull_type=pull_type)
            items = (page or {}).get("aweme_list") or []
            if not items:
                break
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if not bool(page.get("has_more") if "has_more" in page else page.get("hasMore")):
                break


# ── User ─────────────────────────────────────────────────────────────

class AsyncUserAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def profile_self(self) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/user/profile/self/")

    async def profile_by_id(self, user_id: str | int) -> dict[str, Any]:
        """/aweme/v1/user/ — lookup by numeric user_id. Works in v46+."""
        return await self._t.get("/aweme/v1/user/", params={"user_id": str(user_id)})

    async def resolve_username(self, username: str, *, web_fallback: bool = True) -> dict[str, Any] | None:
        """Resolve @username to full profile via USDS search + profile_by_id, with web fallback."""
        try:
            search_result = await self._t.get(f"{USDS_BASE}/aweme/v1/general/search/single/", params={
                "keyword": username,
                "count": "5",
                "search_source": "normal_search",
                "query_correct_type": "1",
            })
            for item in search_result.get("data", []):
                if item.get("type") != 4:
                    continue
                for u in item.get("user_list", []):
                    info = u.get("user_info", {})
                    if info.get("unique_id", "").lower() == username.lower():
                        uid = info.get("uid")
                        if uid:
                            result = await self.profile_by_id(uid)
                            if not result.get("_empty"):
                                return result
        except (TikTokError, ServerError):
            pass
        if web_fallback and username:
            from ..web.scraper import user_detail_web
            web = await asyncio.to_thread(user_detail_web, username)
            if web:
                web["_source"] = "web_scraping"
                return web
        return None

    async def profile_other(
        self,
        *,
        user_id: str = "",
        sec_user_id: str = "",
        username: str = "",
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        if user_id:
            try:
                result = await self._t.get("/aweme/v1/user/", params={"user_id": user_id})
                if _has_user_profile(result):
                    return result
            except (TikTokError, ServerError):
                pass
        params: dict[str, Any] = {}
        if user_id:
            params["user_id"] = user_id
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        if params:
            try:
                result = await self._t.get("/aweme/v1/user/profile/other/", params=params)
                if _has_user_profile(result):
                    return result
            except (TikTokError, ServerError):
                pass
        if username:
            resolved = await self.resolve_username(username, web_fallback=web_fallback)
            if _has_user_profile(resolved):
                return resolved
        if web_fallback:
            web = await asyncio.to_thread(
                _web_profile_fallback,
                self._t,
                username=username,
                sec_user_id=sec_user_id,
                user_id=user_id,
            )
            if web:
                return web
        return {}

    async def follower_list(
        self, user_id: str, *, max_time: int = 0, count: int = 20,
        offset: int = 0, sec_user_id: str = "", source_type: int = 1,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "user_id": user_id, "max_time": max_time,
            "count": count, "offset": offset, "source_type": source_type,
        }
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        try:
            result = await self._t.get("/aweme/v1/user/follower/list/", params=params, bare=True)
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if web_fallback and sec_user_id and not (
            result.get("followers") or result.get("followings") or result.get("userList")
        ):
            from ..web.scraper import user_followers_web
            web = await asyncio.to_thread(user_followers_web, sec_user_id, max_cursor=max_time, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    async def following_list(
        self, user_id: str, *, max_time: int = 0, count: int = 20,
        offset: int = 0, sec_user_id: str = "", source_type: int = 1,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "user_id": user_id, "max_time": max_time,
            "count": count, "offset": offset, "source_type": source_type,
        }
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        try:
            result = await self._t.get("/aweme/v1/user/following/list/", params=params, bare=True)
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if web_fallback and sec_user_id and not (
            result.get("followers") or result.get("followings") or result.get("userList")
        ):
            from ..web.scraper import user_following_web
            web = await asyncio.to_thread(user_following_web, sec_user_id, max_cursor=max_time, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    async def _iter_follow_list(
        self,
        fetcher: Any,
        user_id: str,
        *,
        sec_user_id: str,
        count: int,
        limit: int | None,
        max_pages: int,
        primary_key: str,
    ) -> AsyncIterator[dict[str, Any]]:
        max_time = 0
        yielded = 0
        for _ in range(max(0, int(max_pages))):
            if limit is not None and yielded >= limit:
                break
            page = await fetcher(user_id, max_time=max_time, count=count, sec_user_id=sec_user_id)
            if not isinstance(page, dict):
                break
            items = (
                page.get(primary_key)
                or page.get("followers")
                or page.get("followings")
                or page.get("userList")
                or []
            )
            if not items:
                break
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            has_more = bool(page.get("has_more") if "has_more" in page else page.get("hasMore"))
            next_cursor = (
                page.get("min_time")
                if "min_time" in page
                else page.get("minCursor", page.get("max_time"))
            )
            if not has_more or next_cursor in (None, "", max_time, 0):
                break
            max_time = next_cursor

    async def iter_followers(
        self,
        user_id: str = "",
        *,
        sec_user_id: str = "",
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 10,
    ) -> AsyncIterator[dict[str, Any]]:
        """Auto-paginate follower_list() across mobile and web fallback responses."""
        async for item in self._iter_follow_list(
            self.follower_list,
            user_id,
            sec_user_id=sec_user_id,
            count=count,
            limit=limit,
            max_pages=max_pages,
            primary_key="followers",
        ):
            yield item

    async def iter_following(
        self,
        user_id: str = "",
        *,
        sec_user_id: str = "",
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 10,
    ) -> AsyncIterator[dict[str, Any]]:
        """Auto-paginate following_list() across mobile and web fallback responses."""
        async for item in self._iter_follow_list(
            self.following_list,
            user_id,
            sec_user_id=sec_user_id,
            count=count,
            limit=limit,
            max_pages=max_pages,
            primary_key="followings",
        ):
            yield item

    async def block_list(self, *, count: int = 20, offset: int = 0) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/user/block/list/", params={
            "count": count, "offset": offset,
        })

    async def settings(self) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/user/settings/")

    async def check_unique_id(self, unique_id: str) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/unique/id/check/", params={
            "unique_id": unique_id,
        })

    async def data_info(self) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/data/user/info/")

    async def set_settings(self, **settings: Any) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/user/set/settings/", data=settings)

    async def info(
        self,
        *,
        username: str = "",
        sec_user_id: str = "",
        user_id: str = "",
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """Lookup user profile by username, sec_user_id, or numeric user_id."""
        return await self.profile_other(
            user_id=user_id,
            sec_user_id=sec_user_id,
            username=username,
            web_fallback=web_fallback,
        )

    async def _commit_user(self, **field: Any) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/commit/user/", data=field, write=True)

    async def set_nickname(self, nickname: str) -> dict[str, Any]:
        return await self._commit_user(nickname=nickname)

    async def set_signature(self, signature: str) -> dict[str, Any]:
        return await self._commit_user(signature=signature)

    async def set_unique_id(self, unique_id: str) -> dict[str, Any]:
        return await self._commit_user(unique_id=unique_id)

    async def upload_avatar(self, path_or_bytes: str | bytes | bytearray) -> dict[str, Any]:
        import uuid as _uuid

        if isinstance(path_or_bytes, (bytes, bytearray)):
            data = bytes(path_or_bytes)
        else:
            if not os.path.isfile(path_or_bytes):
                raise FileNotFoundError(path_or_bytes)
            with open(path_or_bytes, "rb") as _f:
                data = _f.read()
        if not data:
            raise TikTokError("upload_avatar: empty image data")

        me = (await self.profile_self()).get("user") or {}
        uid = str(me.get("uid") or getattr(self._t.device, "user_id", "") or "")
        sec_uid = me.get("sec_uid", "") or ""
        qp = dict(self._t.device.common_params())
        qp["source"] = "0"
        qp["retry_type"] = "no_retry"
        if uid:
            qp["uid"] = uid
        if sec_uid:
            qp["sec_uid"] = sec_uid

        boundary = str(_uuid.uuid4())
        parts: list[bytes] = []
        for k, v in qp.items():
            vb = str(v).encode("utf-8")
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{k}"\r\n'
                f"Content-Type: text/plain; charset=UTF-8\r\n"
                f"Content-Length: {len(vb)}\r\n"
                f"Content-Transfer-Encoding: binary\r\n\r\n".encode("utf-8")
                + vb + b"\r\n"
            )
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="avatar.png"\r\n'
            f"Content-Type: application/octet-stream\r\n"
            f"Content-Length: {len(data)}\r\n"
            f"Content-Transfer-Encoding: binary\r\n\r\n".encode("utf-8")
            + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        up_res = await self._t.post(
            "/aweme/v1/upload/image/",
            params={"source": "0", "retry_type": "no_retry"},
            content=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            full_sign=True,
            write=True,
        )
        uri = (up_res.get("data") or {}).get("uri") or up_res.get("uri") or ""
        if uri:
            await self._t.post(
                "/aweme/v1/commit/user/",
                data={"page_from": "7", "avatar_source": "1", "avatar_uri": uri},
                full_sign=True,
                write=True,
            )
        return await self.profile_self()

    async def set_who_can_comment(self, value: int) -> dict[str, Any]:
        return await self.set_settings(field="comment", value=value)

    async def set_who_can_duet(self, value: int) -> dict[str, Any]:
        return await self.set_settings(field="duet", value=value)

    async def set_who_can_stitch(self, value: int) -> dict[str, Any]:
        return await self.set_settings(field="stitch", value=value)

    async def set_who_can_download(self, value: int) -> dict[str, Any]:
        return await self.set_settings(field="download_setting", value=value)

    async def set_who_can_react(self, value: int) -> dict[str, Any]:
        return await self.set_settings(field="react", value=value)

    async def set_private_account(self, private: bool) -> dict[str, Any]:
        return await self.set_settings(field="private_account", value=1 if private else 0)

    async def set_dm_privacy(self, value: int) -> dict[str, Any]:
        return await self.set_settings(field="chat_set", value=value)

    async def privacy_settings(self) -> dict[str, Any]:
        settings = await self.settings()
        profile = (await self.profile_self()).get("user", {})
        keys = (
            "comment", "duet", "stitch", "react", "download_setting",
            "download_prompt", "chat_set", "chat_user_type",
            "chat_settings_panel", "chat_setting_open_everyone",
            "sug_to_who_share_link",
        )
        result: dict[str, Any] = {k: settings[k] for k in keys if k in settings}
        result["private_account"] = profile.get("secret")
        return result

    async def account_status(self) -> dict[str, Any]:
        return await self._t.get("/tiktok/account/status/get/v1", full_sign=True)

    async def ban_detail(self) -> dict[str, Any]:
        return await self._t.get("/tiktok/account/ban/detail/get/v1/", full_sign=True)

    async def suspension_status(self) -> dict[str, Any]:
        from ..core.account_standing import summarize_suspension

        profile_resp: Any = None
        profile_error = ""
        try:
            profile_resp = await self.profile_self()
        except AccountSuspendedError as exc:
            profile_resp = {
                "status_code": exc.status_code,
                "status_msg": exc.status_msg,
                "_headers": {"x-tt-logid": exc.log_id} if exc.log_id else {},
            }
        except TikTokError as exc:
            profile_error = type(exc).__name__
        account_resp: Any = None
        try:
            account_resp = await self.account_status()
        except TikTokError as exc:
            account_resp = {"status_code": None, "_error": type(exc).__name__}
        ban_resp: Any = None
        try:
            ban_resp = await self.ban_detail()
        except TikTokError as exc:
            ban_resp = {"status_code": None, "_error": type(exc).__name__}
        summary = summarize_suspension(
            profile_resp=profile_resp,
            account_status_resp=account_resp,
            ban_detail_resp=ban_resp,
        )
        if profile_error:
            summary["profile_error"] = profile_error
        return summary

    async def get_qrcode(self, object_id: str = "", schema_type: int = 1, meta_params: str = "{}") -> dict[str, Any]:
        params: dict[str, Any] = {"schema_type": schema_type, "meta_params": meta_params}
        if object_id:
            params["object_id"] = object_id
        return await self._t.get("/aweme/v1/fancy/qrcode/info/", params=params)

    async def unlink_twitter(self) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/twitter/unbind/")

    async def link_twitter(self, twitter_id: str, twitter_name: str, access_token: str, secret_token: str) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/twitter/bind/", params={
            "twitter_id": twitter_id, "twitter_name": twitter_name,
            "access_token": access_token, "secret_token": secret_token,
        })

    async def unlink_instagram(self) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/instagram/unbind/")

    async def link_instagram(self, instagram_id: str, instagram_name: str, access_token: str) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/instagram/bind/", params={
            "instagram_id": instagram_id, "instagram_name": instagram_name,
            "access_token": access_token,
        })

    async def unlink_youtube(self) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/youtube/unbind/")

    async def link_youtube(self, youtube_id: str, youtube_name: str, access_token: str) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/youtube/bind/", params={
            "youtube_id": youtube_id, "youtube_name": youtube_name,
            "access_token": access_token,
        })


# ── Video ────────────────────────────────────────────────────────────

class AsyncVideoAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def detail(self, aweme_id: str, *, web_fallback: bool = True) -> dict[str, Any]:
        """Return the matching video, optionally checking its public page on missing data or 5xx."""
        try:
            result = await self._t.get("/aweme/v1/aweme/detail/", params={
                "aweme_id": aweme_id,
            }) or {}
        except ServerError:
            if web_fallback:
                web = await asyncio.to_thread(_public_video_detail, self._t, aweme_id)
                if web:
                    return web
            raise
        if _keep_mobile_detail(result, aweme_id) or not web_fallback:
            return result
        return await asyncio.to_thread(_public_video_detail, self._t, aweme_id) or result

    async def multi_detail(self, aweme_ids: list[str]) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/multi/aweme/detail/", data={
            "aweme_ids": json.dumps(aweme_ids),
        })

    async def public_posts(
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
            mobile = await self.my_posts(
                sec_user_id=sec_user_id,
                max_cursor=max_cursor,
                count=count,
            )
            if isinstance(mobile, dict) and mobile.get("aweme_list"):
                return mobile
        return await asyncio.to_thread(
            _public_posts_web,
            self._t,
            username,
            sec_user_id=sec_user_id,
            count=count,
            max_cursor=max_cursor,
        )

    async def my_posts(
        self, user_id: str = "", sec_user_id: str = "",
        *, max_cursor: int = 0, count: int = 20,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"max_cursor": max_cursor, "count": count}
        if user_id:
            params["user_id"] = user_id
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        return await self._t.get("/aweme/v1/aweme/post/", params=params)

    async def iter_my_posts(
        self,
        *,
        sec_user_id: str = "",
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 10,
    ) -> AsyncIterator[dict[str, Any]]:
        """Auto-paginate my_posts() across cursor pages."""
        cursor = 0
        yielded = 0
        for _ in range(max(0, int(max_pages))):
            if limit is not None and yielded >= limit:
                break
            page = await self.my_posts(sec_user_id=sec_user_id, max_cursor=cursor, count=count)
            if not isinstance(page, dict):
                break
            items = page.get("aweme_list") or page.get("itemList") or []
            if not items:
                break
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            has_more = bool(page.get("has_more") if "has_more" in page else page.get("hasMore"))
            next_cursor = page.get("max_cursor", page.get("cursor"))
            if not has_more or next_cursor in (None, "", cursor, 0):
                break
            cursor = next_cursor

    async def iter_public_posts(
        self,
        username: str = "",
        *,
        sec_user_id: str = "",
        count: int = 10,
        limit: int | None = None,
        max_pages: int = 10,
    ) -> AsyncIterator[dict[str, Any]]:
        """Iterate across public posts for ``username`` or ``sec_user_id``."""
        if not username and not sec_user_id:
            raise ValueError("expected a TikTok handle or sec_user_id")

        is_auth = getattr(getattr(self._t, "device", None), "is_authenticated", False) is True
        if is_auth and sec_user_id:
            yielded = 0
            async for item in self.iter_my_posts(
                sec_user_id=sec_user_id,
                count=count,
                limit=limit,
                max_pages=max_pages,
            ):
                yield item
                yielded += 1
            if yielded:
                return

        cursor = 0
        yielded = 0
        for page_idx in range(max(0, int(max_pages))):
            page = await self.public_posts(
                username,
                sec_user_id=sec_user_id,
                count=count,
                max_cursor=cursor,
            )
            items, next_cursor, has_more = _normalize_posts_page(page or {})
            if not items:
                break
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if not sec_user_id and page_idx == 0 and (not has_more or next_cursor is None):
                break
            if not has_more or next_cursor is None or next_cursor == cursor:
                break
            cursor = next_cursor

    async def transcript(self, aweme_id: str, *, lang: str = "") -> dict[str, Any]:
        """Fetch video detail, download best WebVTT caption track, and parse cues."""
        detail = await self.detail(aweme_id)
        tracks = extract_caption_tracks(detail)
        selected: dict[str, Any] | None = None
        if lang:
            target = lang.strip().lower()
            for tr in tracks:
                if tr.get("url") and tr.get("language", "").lower() == target:
                    selected = tr
                    break
            if selected is None:
                for tr in tracks:
                    if tr.get("url") and tr.get("language", "").lower().startswith(target):
                        selected = tr
                        break
        if selected is None:
            for tr in tracks:
                if tr.get("url"):
                    selected = tr
                    break
        if not selected or not selected.get("url"):
            return {
                "aweme_id": aweme_id,
                "language": "",
                "format": "",
                "cues": [],
                "text": "",
                "tracks": tracks,
            }
        raw = await self._t.request("GET", selected["url"], bare=True, raw=True)
        vtt_text = _raw_response_bytes(raw).decode("utf-8", errors="replace")
        cues = parse_webvtt(vtt_text)
        return {
            "aweme_id": aweme_id,
            "language": selected.get("language", ""),
            "format": selected.get("format", "webvtt"),
            "cues": cues,
            "text": " ".join(c["text"] for c in cues if c.get("text")),
            "tracks": tracks,
        }

    async def download(self, aweme_id: str, dest: str | Path | None = None) -> bytes | Path:
        """Download video media bytes via play_addr/download_addr URL."""
        detail = await self.detail(aweme_id)
        url = extract_video_download_url(detail)
        if not url:
            raise InvalidRequest(f"no video URL found for {aweme_id}")
        raw = await self._t.request("GET", url, bare=True, raw=True)
        data = _raw_response_bytes(raw)
        if dest is not None:
            return await asyncio.to_thread(_write_file_bytes, Path(dest), data)
        return data

    async def favorites(
        self, user_id: str = "", sec_user_id: str = "",
        *, max_cursor: int = 0, count: int = 20,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"max_cursor": max_cursor, "count": count}
        if user_id:
            params["user_id"] = user_id
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        return await self._t.get("/aweme/v1/aweme/favorite/", params=params)

    async def collect(self, aweme_id: str, *, action: int = 1) -> dict[str, Any]:
        """/aweme/v1/aweme/collect/ — bookmark (1) or unbookmark (0)."""
        return await self._t.post("/aweme/v1/aweme/collect/", params={
            "aweme_id": aweme_id, "action": action,
        }, full_sign=True)

    async def uncollect(self, aweme_id: str) -> dict[str, Any]:
        return await self.collect(aweme_id, action=0)

    async def list_collections(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/aweme/listcollection/", params={
            "cursor": cursor, "count": count,
        })

    async def delete(self, aweme_id: str) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/aweme/delete/", data={
            "aweme_id": aweme_id,
            "delete_type": "1",
        }, write=True, full_sign=True)

    async def stats(self, aweme_id: str) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/aweme/stats/", params={
            "aweme_id": aweme_id,
        })

    async def private_list(self, *, max_cursor: int = 0, count: int = 20) -> dict[str, Any]:
        result = await self._t.get("/aweme/v1/private/aweme/", params={
            "max_cursor": max_cursor, "count": count,
        })
        if result.get("aweme_list") is None:
            result["aweme_list"] = []
        return result

    async def liked(
        self, user_id: str = "", sec_user_id: str = "",
        *, max_cursor: int = 0, count: int = 20,
    ) -> dict[str, Any]:
        """/aweme/v1/aweme/favorite/ — alias for favorites (liked videos)."""
        return await self.favorites(user_id, sec_user_id, max_cursor=max_cursor, count=count)

    async def watch_history(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/aweme/v1/aweme/history/ — DEPRECATED by TikTok (returns 'Url does not match')."""
        return await self._t.get("/aweme/v1/aweme/history/", params={
            "cursor": cursor, "count": count,
        })

    async def feedback(self, aweme_id: str, feedback_type: int) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/aweme/feedback", data={
            "aweme_id": aweme_id, "feedback_type": feedback_type,
        }, full_sign=True)

    async def related(self, aweme_id: str, *, count: int = 6) -> dict[str, Any]:
        """/aweme/v1/feed/ with type=5 — related videos, with USDS fallback."""
        params = {"count": count, "type": 5, "aweme_id": aweme_id}
        try:
            return await self._t.get("/aweme/v1/feed/", params=params)
        except ServerError:
            return await self._t.get(f"{USDS_BASE}/aweme/v1/feed/", params=params)

    async def insights(
        self,
        aweme_id: str,
        *,
        insight_types: str | list[str] = (
            "video_retention_rate_history_7d",
            "video_like_distrubution_7d",
        ),
    ) -> dict[str, Any]:
        if isinstance(insight_types, str):
            insight_types = [insight_types]
        type_requests = json.dumps([{"aweme_id": aweme_id, "insigh_type": t} for t in insight_types])
        return await self._t.post("/aweme/v1/data/insighs/", data={"type_requests": type_requests}, full_sign=True)

    async def insights_v2(self, aweme_id: str, *, insight_type: str = "video_retention_rate_history_7d") -> dict[str, Any]:
        type_requests = json.dumps([{"aweme_id": aweme_id, "insigh_type": insight_type}])
        return await self._t.get("/aweme/v2/data/insight", params={"type_requests": type_requests})

    async def pin(self, aweme_id: str) -> dict[str, Any]:
        return await self._t.post("/tiktok/user/top_item/create/v1/", params={"item_id": aweme_id}, full_sign=True)

    async def unpin(self, aweme_id: str) -> dict[str, Any]:
        return await self._t.post("/tiktok/user/top_item/delete/v1/", params={"item_id": aweme_id}, full_sign=True)


# ── Upload ───────────────────────────────────────────────────────────

class AsyncUploadAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def creator_info(self) -> dict[str, Any]:
        """Mobile equivalent of /v2/post/publish/creator_info/query/ via bare authkey."""
        return await self._t.get(UPLOAD_AUTHKEY, bare=True)

    async def upload_video(
        self,
        path: str,
        *,
        title: str,
        hashtags: Iterable[str] = (),
        music_id: str = "",
        privacy: int | str = 0,
        disable_comment: bool = False,
        disable_duet: bool = False,
        disable_stitch: bool = False,
        cover_ts_ms: int = 0,
        validate: bool = False,
        creation_source: str | None = None,
        creation_source_overrides: dict[str, Any] | None = None,
        strip_metadata: bool = False,
        create_endpoint: str | None = None,
        video_parity: bool = False,
        gzip_body: bool = False,
        video_cover_uri: str = "",
    ) -> dict[str, Any]:
        """Full async flow: authkey -> VOD ApplyUploadInner -> POST bytes -> CommitUploadInner -> create/aweme.

        Pass ``creation_source`` (``None``, ``"camera"``/``"shoot"``, or
        ``"gallery"``/``"upload"``) to apply the corresponding video creation
        preset. ``None`` preserves existing legacy defaults verbatim.

        Pass ``strip_metadata=True`` to losslessly scrub ``udta``, ``meta``,
        GPS, encoder, and XMP boxes via ``strip_mp4_metadata`` before upload
        (replacing them in-place with zero-filled ``free`` boxes so
        ``stco``/``co64`` offsets and ``mdat`` stay untouched; non-MP4 or
        malformed streams pass through unchanged). ``False`` (default) uploads
        file bytes unchanged.

        Pass ``create_endpoint`` to explicitly override the publish endpoint
        (defaults to ``/aweme/v1/create/aweme/`` on both iOS and Android).

        ``video_parity=True`` opts into the 48.2.4 skeleton payload superset
        (see :meth:`UploadAPI.upload_video`). ``gzip_body=True`` sends a
        gzip-compressed form body with the app's gzip headers while signing
        the plain body."""
        if not await asyncio.to_thread(os.path.isfile, path):
            raise InvalidRequest(f"no such file: {path}")
        if validate:
            await asyncio.to_thread(validate_video_file, path)
        source = _normalize_creation_source(creation_source, allow_none=True)
        if creation_source_overrides is not None:
            _apply_optional_source_overrides({}, creation_source_overrides)

        creds = await self._authkey()
        auth2, host = _authkey_credentials(creds, service=VOD_SERVICE_VOD)
        upload_region = _authkey_upload_region(creds, service=VOD_SERVICE_VOD)
        if not auth2:
            raise InvalidRequest(f"upload/authkey response missing video_config.authorization2: {creds}")

        data = await asyncio.to_thread(_read_file_bytes, path)
        if strip_metadata:
            data = await asyncio.to_thread(strip_mp4_metadata, data)
        probed_w, probed_h, probed_fps = await asyncio.to_thread(_probe_video_metadata_raw, data)
        vid, meta = await self._vod_upload_file(
            data, auth2, service=VOD_SERVICE_VOD, file_type="video",
            host=host, upload_region=upload_region, refresh_auth=self._authkey,
        )
        data_params = _build_video_create_params(
            vid,
            meta,
            title=title,
            hashtags=hashtags,
            music_id=music_id,
            privacy=privacy,
            disable_comment=disable_comment,
            disable_duet=disable_duet,
            disable_stitch=disable_stitch,
            cover_ts_ms=cover_ts_ms,
            dev=self._t.device if video_parity else None,
            video_parity=video_parity,
            duration=(
                _extract_video_duration_seconds(meta, fallback_bytes=data)
                if video_parity else None
            ),
            video_cover_uri=video_cover_uri,
            probed_width=probed_w,
            probed_height=probed_h,
            file_fps=probed_fps or (DEFAULT_VIDEO_FILE_FPS if (video_parity or source is not None) else None),
        )
        data_params = _apply_video_creation_source(
            data_params,
            creation_source=source,
            music_id=music_id,
            creation_source_overrides=creation_source_overrides,
        )
        endpoint = _video_create_endpoint(create_endpoint)
        if gzip_body:
            return await self._t.post(
                endpoint, data=data_params, write=True, full_sign=True, gzip_body=True,
            )
        return await self._t.post(endpoint, data=data_params, write=True, full_sign=True)

    async def upload_photo(
        self,
        paths: Sequence[str | os.PathLike[str] | LivePhotoSlide | tuple[str, str] | Mapping[str, Any]],
        *,
        title: str,
        hashtags: Iterable[str] = (),
        music_id: str = "",
        privacy: int | str = 0,
        cover_index: int = 0,
        disable_comment: bool = False,
        max_workers: int = 4,
        creation_source: Literal["gallery", "camera", "upload", "shoot"] = "gallery",
        creation_source_overrides: dict[str, Any] | None = None,
        align_exif: bool = False,
        strip_gps: bool = True,
        create_endpoint: str | None = None,
        photo_payload_mode: Literal["default", "v084"] = "default",
        gzip_body: bool = False,
        include_imagex_context: bool | None = None,
        is_pgc: int | None = None,
    ) -> dict[str, Any]:
        """Photo & iOS Live Photo carousel: authkey -> ImageX ApplyImageUpload ->
        POST bytes -> CommitImageUpload per still (plus VOD upload per companion
        motion video), then POST ``/aweme/v1/create/photo/`` (iOS) or
        ``/aweme/v1/create/aweme/`` (Android).

        Accepts regular image paths, ``.pvt`` Live Photo bundle directories,
        :class:`LivePhotoSlide`, ``(still, motion)`` tuples, or mappings with
        ``"still"`` and ``"motion"`` keys. Does not require ``enroll()`` or
        ``refresh_device_guard()``.

        Pass ``photo_payload_mode="v084"`` to opt into the pre-v0.8.5 photo
        create payload shape (omit ``image_post_info``, ``photo_mode`` and an
        empty ``music_id`` key; see :meth:`UploadAPI.upload_photo`).

        Pass ``gzip_body=True`` to gzip-compress the create form body (see
        :meth:`UploadAPI.upload_photo`); default ``False`` keeps plain body."""
        if not paths:
            raise InvalidRequest("upload_photo requires at least one path")
        slides = [await asyncio.to_thread(_normalize_photo_slide, entry) for entry in paths]
        has_live_photo = any(isinstance(s, LivePhotoSlide) for s in slides)
        source = _validate_creation_source(creation_source)
        effective_imagex_context = (
            bool(include_imagex_context)
            if include_imagex_context is not None
            else (source != "camera")
        )
        payload_mode = _validate_photo_payload_mode(photo_payload_mode)
        if creation_source_overrides is not None:
            _apply_optional_source_overrides({}, creation_source_overrides)

        creds = await self._authkey()
        auth2, host = _authkey_credentials(creds, service=VOD_SERVICE_IMAGEX)
        upload_region = _authkey_upload_region(creds, service=VOD_SERVICE_IMAGEX)
        if not auth2:
            raise InvalidRequest(f"upload/authkey response missing photo_upload_config.authorization2: {creds}")

        live_auth2: dict[str, Any] = {}
        live_host = ""
        live_region = ""
        if has_live_photo:
            live_auth2, live_host = _authkey_live_photo_credentials(creds)
            live_region = _authkey_upload_region(creds, service=VOD_SERVICE_VOD)
            if not live_auth2:
                raise InvalidRequest(
                    f"upload/authkey response missing video_config.live_photo_authorization2 / authorization2: {creds}"
                )

        workers = max(1, min(int(max_workers or 1), len(slides)))
        sem = asyncio.Semaphore(workers)

        async def _upload_one(slide: str | LivePhotoSlide) -> dict[str, Any]:
            async with sem:
                still_path = slide.still if isinstance(slide, LivePhotoSlide) else slide
                data = await asyncio.to_thread(_read_file_bytes, still_path)
                data = await asyncio.to_thread(_prepare_still_image_bytes, data, still_path)
                if align_exif:
                    data = prepare_photo_bytes(
                        data,
                        device=self._t.device,
                        align_exif=True,
                        strip_gps=strip_gps,
                    )
                imagex_kw: dict[str, Any] = {}
                if not effective_imagex_context:
                    imagex_kw["include_imagex_context"] = False
                ref, meta = await self._vod_upload_file(
                    data, auth2, service=VOD_SERVICE_IMAGEX, file_type="image",
                    apply_action="ApplyImageUpload", commit_action="CommitImageUpload",
                    host=host, upload_region=upload_region, refresh_auth=self._authkey,
                    **imagex_kw,
                )
                if not isinstance(slide, LivePhotoSlide):
                    return _build_image_item(ref, meta)

                motion_data = await asyncio.to_thread(_read_file_bytes, slide.motion)
                vid, motion_meta = await self._vod_upload_file(
                    motion_data, live_auth2, service=VOD_SERVICE_VOD, file_type="video",
                    apply_action="ApplyUploadInner", commit_action="CommitUploadInner",
                    host=live_host, upload_region=live_region, refresh_auth=self._authkey,
                    prefer_live_photo=True,
                )
                dur = (
                    round(float(slide.duration), 3)
                    if slide.duration is not None and slide.duration > 0
                    else _extract_video_duration_seconds(motion_meta, fallback_bytes=motion_data)
                )
                live_original = (
                    LIVE_PHOTO_ORIGINAL_SHOOT
                    if source == "camera" and slide.original == LIVE_PHOTO_ORIGINAL_UPLOAD
                    else slide.original
                )
                live_photo_obj = {
                    "video_id": vid,
                    "duration": dur,
                    "original": live_original,
                    "live_photo_type": slide.live_photo_type,
                }
                return _build_image_item(ref, meta, alt_text=slide.alt_text, live_photo=live_photo_obj)

        image_items = list(await asyncio.gather(*(_upload_one(s) for s in slides)))
        data_params = _build_photo_create_params(
            self._t.device,
            image_items,
            title=title,
            hashtags=hashtags,
            music_id=music_id,
            privacy=privacy,
            cover_index=cover_index,
            disable_comment=disable_comment,
            photo_payload_mode=payload_mode,
        )
        data_params = _apply_photo_creation_source(
            data_params,
            creation_source=source,
            music_id=music_id,
            creation_source_overrides=creation_source_overrides,
            is_pgc=is_pgc,
        )
        endpoint = _photo_create_endpoint(self._t.device, create_endpoint)
        if gzip_body:
            return await self._t.post(
                endpoint, data=data_params, write=True, full_sign=True, gzip_body=True,
            )
        return await self._t.post(endpoint, data=data_params, write=True, full_sign=True)

    async def _authkey(self) -> dict[str, Any]:
        return await self._t.get(UPLOAD_AUTHKEY, params={}, bare=True)

    async def _vod_upload_file(
        self,
        data: bytes,
        auth2: dict[str, Any],
        *,
        service: str,
        file_type: str,
        apply_action: str = "ApplyUploadInner",
        commit_action: str = "CommitUploadInner",
        host: str = "",
        upload_region: str = "",
        refresh_auth: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        prefer_live_photo: bool = False,
        include_imagex_context: bool = True,
    ) -> tuple[str, dict[str, Any]]:
        space = auth2.get("space_name", "")
        try:
            apply_resp = await self._vod_call(
                apply_action, "GET", auth2, service=service, file_type=file_type,
                host=host, upload_region=upload_region,
                include_imagex_context=include_imagex_context,
            )
        except InvalidRequest as exc:
            # STS keys rotate per region/cluster; a stale one fails Apply with
            # CheckAuthenticationError/100029. Fetch a fresh authkey once and retry.
            if not (refresh_auth and _is_stale_authkey_error(exc)):
                raise
            fresh_creds = await refresh_auth()
            if prefer_live_photo and service == VOD_SERVICE_VOD:
                auth2, host = _authkey_live_photo_credentials(fresh_creds)
            else:
                auth2, host = _authkey_credentials(fresh_creds, service=service)
            upload_region = _authkey_upload_region(fresh_creds, service=service) or upload_region
            if not auth2:
                raise
            space = auth2.get("space_name", "") or space
            apply_resp = await self._vod_call(
                apply_action, "GET", auth2, service=service, file_type=file_type,
                host=host, upload_region=upload_region,
                include_imagex_context=include_imagex_context,
            )

        candidates = _build_upload_candidates(apply_resp, apply_action)
        attempted: list[str] = []
        last_exc: TikTokError | None = None
        commit_resp: dict[str, Any] | None = None

        for upload_host, session_key, store_info, label in candidates:
            attempted.append(label)
            try:
                await self._put_object(data, store_info, upload_host, space=space, file_type=file_type)
            except TikTokError as exc:
                last_exc = exc
                continue

            commit_body = _build_commit_body(session_key, service)
            for attempt in range(2):
                try:
                    commit_resp = await self._vod_call(
                        commit_action, "POST", auth2, service=service, file_type=file_type,
                        body=commit_body, host=host, upload_region=upload_region,
                        include_imagex_context=include_imagex_context,
                    )
                    break
                except InvalidRequest as exc:
                    if not _is_video_not_found_error(exc):
                        raise
                    last_exc = exc
                    if attempt == 0 and _COMMIT_NOT_FOUND_RETRY_DELAY > 0:
                        await asyncio.sleep(_COMMIT_NOT_FOUND_RETRY_DELAY)
            if commit_resp is not None:
                break

        if commit_resp is None:
            raise _annotate_upload_error(
                last_exc or InvalidRequest(f"{commit_action} failed"),
                attempted,
            )
        vid, uri, meta = _extract_vod_ref(commit_resp)
        if not vid and not uri:
            raise InvalidRequest(f"{commit_action} did not return a Vid/Uri: {json.dumps(commit_resp)[:400]}")
        return vid or uri, meta

    async def _vod_call(
        self,
        action: str,
        method: str,
        auth2: dict[str, Any],
        *,
        service: str,
        file_type: str,
        body: bytes = b"",
        host: str = "",
        upload_region: str = "",
        include_imagex_context: bool = True,
    ) -> dict[str, Any]:
        full_url, headers = _build_vod_request_spec(
            self._t, action, method, auth2, service=service, file_type=file_type,
            body=body, host=host, upload_region=upload_region,
            include_imagex_context=include_imagex_context,
        )
        try:
            raw = await self._t.request(
                method, full_url, bare=True, raw=True,
                content=body if body else None, headers=headers,
            )
        except TikTokError as e:
            raise InvalidRequest(f"VOD {action} failed: {e}", code=getattr(e, "code", None)) from e
        return _parse_vod_response(raw, action)

    async def _put_object(
        self,
        data: bytes,
        store_info: dict[str, Any],
        upload_host: str,
        *,
        space: str,
        file_type: str,
    ) -> None:
        url, headers = _build_put_object_spec(
            data, store_info, upload_host, space=space, file_type=file_type,
        )
        resp = await self._t.request("POST", url, content=data, bare=True, raw=True, headers=headers)
        _parse_put_object_response(resp)


# ── Search ───────────────────────────────────────────────────────────

class AsyncSearchAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    def _search_base(self) -> str:
        from ..core.region import resolve_search_base_url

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

    async def _search_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        primary = self._search_base()
        try:
            return await self._t.get(f"{primary}{path}", params=params)
        except (AuthError, ServerError):
            fallback = SEARCH_BASE if primary != SEARCH_BASE else USDS_BASE
            return await self._t.get(f"{fallback}{path}", params=params)

    async def _search_post(
        self,
        path: str,
        *,
        data: dict[str, Any],
        headers: dict[str, str],
    ) -> dict[str, Any]:
        primary = self._search_base()
        try:
            return await self._t.post(
                f"{primary}{path}",
                data=data,
                headers=headers,
                common_variant="search_stream",
            )
        except (AuthError, ServerError):
            fallback = SEARCH_BASE if primary != SEARCH_BASE else USDS_BASE
            return await self._t.post(
                f"{fallback}{path}",
                data=data,
                headers=headers,
                common_variant="search_stream",
            )

    async def general_stream(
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
        return await self._search_post(
            _GENERAL_STREAM_PATH,
            data=fields,
            headers=dict(_GENERAL_STREAM_HEADERS),
        )

    async def general(
        self, keyword: str, *, offset: int = 0, count: int = 10,
        search_source: str = "normal_search", query_type: int = 0,
        is_filter_search: int = 0, endpoint: str = "auto",
        fallback: bool = True,
    ) -> dict[str, Any]:
        if endpoint not in ("auto", "legacy", "stream"):
            raise InvalidRequest(f"unknown search endpoint: {endpoint!r}")
        dev = getattr(self._t, "device", None)
        use_stream = endpoint == "stream" or (
            endpoint == "auto" and str(getattr(dev, "app_version", "") or "") == "48.3.0"
        )
        if use_stream:
            try:
                return await self.general_stream(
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
        return await self._search_get("/aweme/v1/general/search/single/", params={
            "keyword": keyword, "offset": offset, "count": count,
            "search_source": search_source, "query_type": query_type,
            "is_filter_search": is_filter_search,
        })

    async def discover(self, keyword: str, *, offset: int = 0, count: int = 10) -> dict[str, Any]:
        return await self._search_get("/aweme/v1/discover/search/", params={
            "keyword": keyword, "offset": offset, "count": count,
        })

    async def users(self, keyword: str, *, offset: int = 0, count: int = 10) -> dict[str, Any]:
        res = await self.general(keyword, offset=offset, count=count)
        if res.get("data"):
            return res
        return await self.user_suggestions(keyword, count=count)

    async def music(self, keyword: str, *, offset: int = 0, count: int = 10) -> dict[str, Any]:
        return await self._search_get("/aweme/v1/music/search/", params={
            "keyword": keyword, "offset": offset, "count": count,
        })

    async def videos(
        self, keyword: str, *, offset: int = 0, count: int = 10,
        sort_type: int = 0, publish_time: int = 0,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        try:
            result = await self._search_get("/aweme/v1/search/item/", params={
                "keyword": keyword, "offset": offset, "count": count,
                "sort_type": sort_type, "publish_time": publish_time,
            }) or {}
        except (AuthError, InvalidRequest, ServerError):
            if not web_fallback:
                raise
            result = {"_empty": True}

        if web_fallback and not (result.get("aweme_list") or result.get("data")):
            from urllib.parse import urlencode

            from ..web.scraper import _get_json

            qs = urlencode({
                "aid": "1988",
                "keyword": keyword,
                "offset": offset,
                "count": count,
            })
            web = await asyncio.to_thread(
                _get_json, f"https://www.tiktok.com/api/search/item/full/?{qs}", proxy=self._proxy()
            )
            if isinstance(web, dict) and (web.get("item_list") or web.get("data")):
                web["_source"] = "web_api"
                return web
        return result

    async def suggestions(self, keyword: str, *, count: int = 10) -> dict[str, Any]:
        return await self._search_get("/aweme/v1/search/sug/", params={
            "keyword": keyword, "count": count,
        })

    async def hot_list(self) -> dict[str, Any]:
        try:
            return await self._t.get("/aweme/v2/category/list/")
        except (InvalidRequest, ServerError):
            return await self._t.get(f"{USDS_BASE}/aweme/v2/category/list/")

    async def hashtag_search(
        self, keyword: str, *, offset: int = 0, count: int = 10,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        try:
            result = await self._search_get("/aweme/v1/challenge/search/", params={
                "keyword": keyword, "offset": offset, "count": count,
            }) or {}
        except (AuthError, InvalidRequest, ServerError):
            if not web_fallback:
                raise
            result = {"_empty": True}

        if web_fallback and not (result.get("challenge_list") or result.get("data")):
            from ..web.scraper import _extract_universal, _get_page

            tag = keyword.lstrip("#").strip()
            if tag:
                html = await asyncio.to_thread(_get_page, f"https://www.tiktok.com/tag/{tag}", proxy=self._proxy())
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

    async def hashtags(
        self, keyword: str, *, offset: int = 0, count: int = 10,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        return await self.hashtag_search(
            keyword, offset=offset, count=count, web_fallback=web_fallback,
        )

    async def hashtag_detail(self, challenge_id: str = "", challenge_name: str = "") -> dict[str, Any]:
        params: dict[str, Any] = {}
        if challenge_id:
            params["ch_id"] = challenge_id
        if challenge_name:
            params["challenge_name"] = challenge_name
        return await self._t.get("/aweme/v1/challenge/detail/", params=params)

    async def hashtag_videos(
        self, challenge_id: str, *, cursor: int = 0, count: int = 10,
        sort_type: int = 0,
    ) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/challenge/aweme/", params={
            "ch_id": challenge_id, "cursor": cursor,
            "count": count, "sort_type": sort_type,
        })

    async def user_suggestions(self, keyword: str, *, count: int = 10) -> dict[str, Any]:
        return await self._search_get("/aweme/v1/search/user/sug/", params={
            "keyword": keyword, "count": count,
        })

    async def search_history(self) -> dict[str, Any]:
        return await self._search_get("/aweme/v1/search/history/")


# ── Comment ──────────────────────────────────────────────────────────

class _AsyncOracleMixin:
    _oracle: Any | None
    _oracle_account: str

    def _should_use_oracle(self, via_oracle: bool | None) -> bool:
        if via_oracle is True:
            if self._oracle is None:
                raise InvalidRequest(
                    "via_oracle=True requested, but no HybridOracleClient is configured on this client"
                )
            return True
        if via_oracle is False:
            return False
        return self._oracle is not None

    async def _run_oracle(
        self,
        action: str,
        target: str,
        *,
        account_uid: str = "",
        wait: bool = True,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        acct = str(account_uid or self._oracle_account or "default")
        fn = self._oracle.execute
        if inspect.iscoroutinefunction(fn):
            res = await fn(acct, action, str(target), wait=wait, timeout=timeout)
        else:
            res = await asyncio.to_thread(
                lambda: fn(acct, action, str(target), wait=wait, timeout=timeout)
            )
        return {
            "ok": bool(res.ok),
            "status_code": 0 if res.ok else -1,
            "via": "hybrid_oracle",
            "job_id": res.job_id,
            "status": res.status,
            "result": dict(res.result),
        }


class AsyncCommentAPI(_AsyncOracleMixin):
    def __init__(
        self,
        transport: AsyncMobileTransport,
        *,
        oracle: Any | None = None,
        oracle_account: str = "",
    ):
        self._t = transport
        self._oracle = oracle
        self._oracle_account = oracle_account

    async def list(
        self,
        aweme_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        try:
            result = await self._t.get("/aweme/v2/comment/list/", params={
                "aweme_id": aweme_id, "cursor": cursor, "count": count,
            }, bare=True)
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if web_fallback and not result.get("comments"):
            from ..web.scraper import comments_web
            web = await asyncio.to_thread(comments_web, aweme_id, cursor=cursor, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    async def iter_list(
        self,
        aweme_id: str,
        *,
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 10,
    ) -> AsyncIterator[dict[str, Any]]:
        """Auto-paginate comment list() across cursor pages."""
        cursor = 0
        yielded = 0
        for _ in range(max(0, int(max_pages))):
            if limit is not None and yielded >= limit:
                break
            page = await self.list(aweme_id, cursor=cursor, count=count)
            if not isinstance(page, dict):
                break
            items = page.get("comments") or []
            if not items:
                break
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            has_more = bool(page.get("has_more") if "has_more" in page else page.get("hasMore"))
            next_cursor = page.get("cursor")
            if not has_more or next_cursor in (None, "", cursor):
                break
            cursor = next_cursor

    async def replies(
        self, aweme_id: str, comment_id: str, *, cursor: int = 0, count: int = 20,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        try:
            result = await self._t.get("/aweme/v1/comment/list/reply/", params={
                "item_id": aweme_id, "comment_id": comment_id,
                "cursor": cursor, "count": count,
            })
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if web_fallback and not result.get("comments"):
            from ..web.scraper import comment_replies_web
            web = await asyncio.to_thread(comment_replies_web, aweme_id, comment_id, cursor=cursor, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    async def publish(
        self,
        aweme_id: str,
        text: str,
        *,
        reply_id: str = "",
        via_oracle: bool | None = None,
        account_uid: str = "",
        oracle_wait: bool = True,
        oracle_timeout: float = 60.0,
    ) -> dict[str, Any]:
        """/aweme/v1/comment/publish/ — post a comment (or reply).

        Routes through HybridOracleClient when configured (or via_oracle=True);
        otherwise posts directly via AsyncMobileTransport."""
        if self._should_use_oracle(via_oracle):
            return await self._run_oracle(
                "comment",
                f"{aweme_id}|{text}",
                account_uid=account_uid,
                wait=oracle_wait,
                timeout=oracle_timeout,
            )
        params: dict[str, Any] = {"aweme_id": aweme_id}
        if reply_id:
            params["reply_id"] = reply_id
        if _uses_ios_483_write(self._t):
            fields: dict[str, Any] = {"aweme_id": aweme_id, "text": text}
            if reply_id:
                fields["reply_id"] = reply_id
            return await self._t.post(
                "/aweme/v1/comment/publish/",
                data=fields,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
                gzip_body=True,
            )
        return await self._t.post(
            "/aweme/v1/comment/publish/",
            params=params,
            data={"text": text, "aweme_id": aweme_id},
            write=True,
            full_sign=True,
        )

    async def delete(self, aweme_id: str, comment_id: str) -> dict[str, Any]:
        """/aweme/v1/comment/delete/ — the POST body field must be named
        ``cid``, NOT ``comment_id`` (query params still use ``comment_id``);
        see comment.py:delete for the full rationale."""
        if _uses_ios_483_write(self._t):
            return await self._t.post(
                "/aweme/v1/comment/delete/",
                data={"aweme_id": aweme_id, "cid": comment_id},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
                gzip_body=True,
            )
        return await self._t.post("/aweme/v1/comment/delete/", params={
            "aweme_id": aweme_id, "comment_id": comment_id,
        }, data={"aweme_id": aweme_id, "cid": comment_id}, write=True, full_sign=True)

    async def digg(self, aweme_id: str, comment_id: str, *, digg_type: int = 1) -> dict[str, Any]:
        if _uses_ios_483_write(self._t):
            return await self._t.post(
                "/aweme/v1/comment/digg/",
                data={
                    "aweme_id": aweme_id, "comment_id": comment_id, "digg_type": digg_type,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
                gzip_body=True,
            )
        return await self._t.post("/aweme/v1/comment/digg/", params={
            "aweme_id": aweme_id, "comment_id": comment_id, "digg_type": digg_type,
        }, data={
            "aweme_id": aweme_id, "comment_id": comment_id, "digg_type": digg_type,
        }, write=True, full_sign=True)

    async def pin(self, aweme_id: str, comment_id: str, *, op: int = 1) -> dict[str, Any]:
        if _uses_ios_483_write(self._t):
            return await self._t.post(
                "/tiktok/comment/pin/v1",
                data={"item_id": aweme_id, "comment_id": comment_id, "op": str(op)},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
                gzip_body=True,
            )
        return await self._t.post("/tiktok/comment/pin/v1", params={
            "item_id": aweme_id, "comment_id": comment_id, "op": op,
        }, data={
            "item_id": aweme_id, "comment_id": comment_id, "op": str(op),
        }, write=True, full_sign=True)

    async def unpin(self, aweme_id: str, comment_id: str) -> dict[str, Any]:
        return await self.pin(aweme_id, comment_id, op=2)


# ── Social ───────────────────────────────────────────────────────────

class AsyncSocialAPI(_AsyncOracleMixin):
    def __init__(
        self,
        transport: AsyncMobileTransport,
        *,
        oracle: Any | None = None,
        oracle_account: str = "",
    ):
        self._t = transport
        self._oracle = oracle
        self._oracle_account = oracle_account

    async def follow(
        self,
        user_id: str,
        *,
        action: int = 1,
        sec_user_id: str = "",
        channel_id: int = 3,
        from_page: int = 19,
        from_pre: int = 0,
        item_id: str = "",
        raw: bool = False,
        via_oracle: bool | None = None,
        account_uid: str = "",
        username: str = "",
        oracle_wait: bool = True,
        oracle_timeout: float = 60.0,
    ) -> dict[str, Any]:
        """/aweme/v1/commit/follow/user/ — action params go in the form body
        (not the query string), matching social.py and the genuine 48.2.4 app."""
        if str(user_id) == "6971822573634978822":
            raise ValueError("Inviolable constraint: cannot modify relationship with @cnn (uid 6971822573634978822)")
        if self._should_use_oracle(via_oracle):
            oracle_action = "follow" if int(action) == 1 else "unfollow"
            target = (username or str(user_id)).lstrip("@")
            return await self._run_oracle(
                oracle_action,
                target,
                account_uid=account_uid,
                wait=oracle_wait,
                timeout=oracle_timeout,
            )
        import time
        from urllib.parse import urlencode

        if _uses_ios_483_write(self._t):
            form_data = {
                "action_time": str(int(time.time() * 1000)),
                "channel_id": str(channel_id),
                "from": str(from_page),
                "from_pre": str(from_pre),
                "is_network_available": "true",
            }
            if item_id:
                form_data["item_id"] = str(item_id)
            if sec_user_id:
                form_data["sec_user_id"] = sec_user_id
            form_data["type"] = str(action)
            form_data["user_id"] = str(user_id)
            body = urlencode(form_data).encode("utf-8")
            return await self._t.post(
                "/aweme/v1/commit/follow/user/",
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
                gzip_body=True,
                raw=raw,
            )
        form_data = {
            "action_time": str(int(time.time() * 1000)),
            "channel_id": str(channel_id),
            "from": str(from_page),
            "from_pre": str(from_pre),
            "is_network_available": "true",
            "previous_page": "",
            "type": str(action),
            "user_id": str(user_id),
        }
        if sec_user_id:
            form_data["sec_user_id"] = sec_user_id
        body = urlencode(form_data).encode("utf-8")
        return await self._t.post(
            "/aweme/v1/commit/follow/user/",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            write=True,
            full_sign=True,
            raw=raw,
        )

    async def unfollow(
        self,
        user_id: str,
        *,
        sec_user_id: str = "",
        raw: bool = False,
        via_oracle: bool | None = None,
        account_uid: str = "",
        username: str = "",
        oracle_wait: bool = True,
        oracle_timeout: float = 60.0,
    ) -> dict[str, Any]:
        if str(user_id) == "6971822573634978822":
            raise ValueError("Inviolable constraint: cannot modify relationship with @cnn (uid 6971822573634978822)")
        return await self.follow(
            user_id,
            action=0,
            sec_user_id=sec_user_id,
            raw=raw,
            via_oracle=via_oracle,
            account_uid=account_uid,
            username=username,
            oracle_wait=oracle_wait,
            oracle_timeout=oracle_timeout,
        )

    async def like(
        self,
        aweme_id: str,
        *,
        action: int = 1,
        enter_from: str = "homepage_hot",
        channel_id: int = 0,
        via_oracle: bool | None = None,
        account_uid: str = "",
        oracle_wait: bool = True,
        oracle_timeout: float = 60.0,
    ) -> dict[str, Any]:
        if self._should_use_oracle(via_oracle):
            oracle_action = "like" if int(action) == 1 else "unlike"
            return await self._run_oracle(
                oracle_action,
                str(aweme_id),
                account_uid=account_uid,
                wait=oracle_wait,
                timeout=oracle_timeout,
            )
        if _uses_ios_483_write(self._t):
            from urllib.parse import urlencode as _ue
            fields: dict[str, str] = {
                "aweme_id": str(aweme_id),
                "channel_id": str(channel_id),
            }
            if int(action) == 1:
                fields["dm_share_scene"] = "0"
            fields["enter_from"] = enter_from
            fields["type"] = str(action)
            return await self._t.post(
                "/aweme/v1/commit/item/digg/",
                data=_ue(fields).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
            )
        return await self._t.post("/aweme/v1/commit/item/digg/", params={
            "aweme_id": aweme_id,
            "enter_from": enter_from,
            "friends_upvote": "false",
            "type": action,
            "channel_id": channel_id,
        }, content=b"body=null", write=True, full_sign=True)

    async def unlike(
        self,
        aweme_id: str,
        *,
        via_oracle: bool | None = None,
        account_uid: str = "",
        oracle_wait: bool = True,
        oracle_timeout: float = 60.0,
    ) -> dict[str, Any]:
        return await self.like(
            aweme_id,
            action=0,
            via_oracle=via_oracle,
            account_uid=account_uid,
            oracle_wait=oracle_wait,
            oracle_timeout=oracle_timeout,
        )

    async def dislike(self, aweme_id: str) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/commit/dislike/item/", params={
            "aweme_id": aweme_id,
        }, full_sign=True)

    async def block(self, user_id: str, *, action: int = 1) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/user/block/", params={
            "user_id": user_id, "type": action,
        }, write=True, full_sign=True)

    async def unblock(self, user_id: str) -> dict[str, Any]:
        return await self.block(user_id, action=0)

    async def remove_follower(self, user_id: str) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/remove/follower/", params={
            "user_id": user_id,
        }, write=True, full_sign=True)

    async def friend_list(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/social/friend/", params={
            "cursor": cursor, "count": count,
        })

    async def digg_list(self, aweme_id: str, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/aweme/v1/digg/list/ — DEPRECATED server-side; see social.py:digg_list."""
        return await self._t.get("/aweme/v1/digg/list/", params={
            "aweme_id": aweme_id, "cursor": cursor, "count": count, "digg_type": 1,
        })

    async def recommend_users(self, *, count: int = 20) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/recommend/user/", params={
            "count": count,
        })

    async def repost(self, aweme_id: str, *, repost_type: int = 1) -> dict[str, Any]:
        """/tiktok/v1/upvote/publish/ — repost (upvote) a video."""
        return await self._t.post("/tiktok/v1/upvote/publish/", params={
            "item_id": aweme_id,
            "repost_type": repost_type,
        }, write=True, full_sign=True)

    async def unrepost(self, aweme_id: str) -> dict[str, Any]:
        """/tiktok/v1/upvote/delete/ — remove a previously created repost."""
        return await self._t.post("/tiktok/v1/upvote/delete/", params={
            "item_id": aweme_id,
        }, write=True, full_sign=True)


# ── Music ────────────────────────────────────────────────────────────

class AsyncMusicAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def _get_with_usds_fallback(
        self, path: str, *, params: dict[str, Any] | None = None, bare: bool = False,
    ) -> dict[str, Any]:
        try:
            return await self._t.get(path, params=params, bare=bare)
        except ServerError:
            return await self._t.get(f"{USDS_BASE}{path}", params=params, bare=bare)

    async def detail(self, music_id: str, *, web_fallback: bool = True) -> dict[str, Any]:
        try:
            result = await self._get_with_usds_fallback(
                "/aweme/v1/music/detail/", params={"music_id": music_id}, bare=True,
            )
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if not result.get("music_info") and web_fallback:
            from ..web.scraper import music_detail_web
            web = await asyncio.to_thread(music_detail_web, music_id)
            if web:
                return {"music_info": web, "_source": "web_scraping"}
            try:
                vids = await self.videos(music_id, count=1)
                aweme_list = vids.get("aweme_list", [])
                if aweme_list:
                    music = aweme_list[0].get("music", {})
                    if music:
                        return {"music_info": music, "status_code": 0, "_source": "music_videos"}
            except (TikTokError, ServerError):
                pass
        return result

    async def videos(
        self, music_id: str, *, cursor: int = 0, count: int = 20,
        sort_type: int = 0,
    ) -> dict[str, Any]:
        return await self._get_with_usds_fallback("/aweme/v1/music/aweme/", params={
            "music_id": music_id, "cursor": cursor,
            "count": count, "sort_type": sort_type,
        })

    async def search(self, keyword: str, *, offset: int = 0, count: int = 20) -> dict[str, Any]:
        return await self._get_with_usds_fallback("/aweme/v1/music/search/", params={
            "keyword": keyword, "offset": offset, "count": count,
        })

    async def collect(self, music_id: str, *, action: int = 1) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/music/collect/", data={
            "music_id": music_id, "type": action,
        }, full_sign=True)

    async def recommended(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/aweme/v1/music/choices/ — recommended music (video-creation music
        picker)."""
        return await self._get_with_usds_fallback("/aweme/v1/music/choices/", params={
            "cursor": cursor, "count": count,
        })

    async def hot(self) -> dict[str, Any]:
        return await self._t.get(f"{USDS_BASE}/aweme/v1/hot/music/")

    async def collection(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/music/collection/", params={
            "cursor": cursor, "count": count,
        })

    async def user_collected(self, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/user/music/collect/", params={
            "cursor": cursor, "count": count,
        })


# ── Notice ───────────────────────────────────────────────────────────

class AsyncNoticeAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def multi(
        self, *, max_time: int = 0, count: int = 20, notice_group: int = 32,
    ) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/notice/multi/", params={
            "max_time": max_time, "count": count, "notice_group": notice_group,
        })

    async def count(self) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/notice/count/")

    async def inbox(
        self, *, cursor: int = 0, count: int = 20, fallback: bool = True,
    ) -> dict[str, Any]:
        """/aweme/v1/inbox/agg_list/ — DEPRECATED server-side. With
        ``fallback=True`` (default) falls back to ``multi()``, the working
        replacement; see notice.py:inbox for the full rationale."""
        try:
            return await self._t.get("/aweme/v1/inbox/agg_list/", params={
                "cursor": cursor, "count": count,
            })
        except TikTokError:
            if not fallback:
                raise
            result = await self.multi(max_time=cursor, count=count)
            if isinstance(result, dict):
                result["_source"] = "notice_multi_fallback"
            return result

    async def delete(self, notice_id: str) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/notice/del/", data={
            "notice_id": notice_id,
        }, full_sign=True)

    async def shield(self, notice_type: int, *, action: int = 1) -> dict[str, Any]:
        return await self._t.post("/aweme/v1/notice/shield/", data={
            "notice_type": notice_type, "type": action,
        }, full_sign=True)


# ── Passport ─────────────────────────────────────────────────────────

class AsyncPassportAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def _login_request(
        self,
        path: str,
        data: dict[str, Any],
        *,
        sign_mode: str = "login",
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        # iOS 48.3.0 must keep aid/app_name (and the aid inside X-Argus):
        # skip_app_id=True makes Passport answer 1011 "Account doesn't exist"
        # for existing accounts on the live iOS 48.3.0 wire.
        from .passport import _android_482_passport_headers, _is_android_482_wire

        is_ios_483 = getattr(self._t.device, "uses_live_483_wire", False) is True
        is_android_482 = _is_android_482_wire(self._t.device)
        if is_android_482:
            headers = {**(headers or {}), **_android_482_passport_headers(self._t.device)}
        kw: dict[str, Any] = {
            "data": data,
            "raw": True,
            "skip_app_id": not (is_ios_483 or is_android_482),
            "sign_mode": sign_mode,
        }
        if headers:
            kw["headers"] = headers
        resp = await self._t.post(self._p(path), **kw)
        cookies = dict(resp.cookies)
        body = _parse_aweme_envelope(resp)
        response_data = body.get("data") if isinstance(body, dict) else None
        self._t.device.update_session(response_data, cookies)
        if isinstance(body, dict):
            from .passport import _log_idv_warning, parse_idv_challenge

            idv = parse_idv_challenge(body)
            if idv:
                _log_idv_warning(idv)
                body.setdefault("idv", idv)
        return body

    @staticmethod
    async def raise_if_idv(resp: Any) -> Any:
        """Raise IdentityVerificationRequired when ``resp`` is 2135 IDV."""
        from .passport import idv_error_from_response

        err = idv_error_from_response(resp)
        if err is not None:
            raise err
        return resp

    async def idv_challenges(self, passport_ticket: str, *, api_domain: str = "") -> dict[str, Any]:
        """GET /passport/aaas/challenges/ for an IDV passport_ticket (read-only)."""
        from .passport import _idv_api_base

        return await self._t.get(
            f"{_idv_api_base(api_domain)}/passport/aaas/challenges/",
            params={"passport_ticket": passport_ticket, "skip_handler": "error_handler"},
            full_sign=True,
        )

    async def idv_authenticate(
        self,
        passport_ticket: str | dict[str, Any],
        pseudo_id: str,
        challenge_type: int,
        action: int,
        *,
        code: str | None = None,
        password: str | None = None,
        pin: str | None = None,
        questions: Any = None,
        record_id: str | None = None,
        aid: str | None = None,
        credential_assertion_data: str | None = None,
        webauthn_ticket: str | None = None,
        passkey: str | None = None,
        platform: str | None = None,
        access_token: str | None = None,
        access_token_secret: str | None = None,
        id_token: str | None = None,
        platform_app_id: str | None = None,
        nonce: str | None = None,
        skip_handler: str | None = "error_handler",
        api_domain: str = "",
        extra_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST /passport/aaas/authenticate/ — complete an IDV factor (async mirror)."""
        from .passport import (
            _idv_api_base,
            _log_idv_authenticate,
            build_idv_authenticate_payload,
        )

        payload = build_idv_authenticate_payload(
            passport_ticket,
            pseudo_id,
            challenge_type,
            action,
            code=code,
            password=password,
            pin=pin,
            questions=questions,
            record_id=record_id,
            aid=aid,
            credential_assertion_data=credential_assertion_data,
            webauthn_ticket=webauthn_ticket,
            passkey=passkey,
            platform=platform,
            access_token=access_token,
            access_token_secret=access_token_secret,
            id_token=id_token,
            platform_app_id=platform_app_id,
            nonce=nonce,
            skip_handler=skip_handler,
            extra_params=extra_params,
        )
        resp = await self._t.post(
            f"{_idv_api_base(api_domain)}/passport/aaas/authenticate/",
            data=payload,
            params=payload,
            full_sign=True,
        )
        _log_idv_authenticate(int(action), int(challenge_type), resp)
        return resp

    async def replay_login(
        self,
        *,
        email: str | None = None,
        mobile: str | None = None,
        username: str | None = None,
        account: str | None = None,
        password: str | None = None,
        base_data: dict[str, Any] | None = None,
        passport_ticket: str | None = None,
        verify_ticket: str | None = None,
        use_passport_ticket: bool | str | None = None,
        passport_ticket_field: str = "passport_ticket",
        verify_ticket_field: str = "verify_ticket",
        use_passport_ticket_field: str = "use_passport_ticket",
        login_path: str = "/passport/user/login/",
        extra_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Replay the login after IDV success (async mirror of PassportAPI.replay_login)."""
        from .passport import InvalidRequest, _coerce_idv_passport_ticket, _mix

        if base_data is not None:
            data: dict[str, Any] = dict(base_data)
        else:
            if not password:
                raise InvalidRequest("replay_login requires password (or base_data with the original login body)")
            if not any((email, mobile, username, account)):
                raise InvalidRequest(
                    "replay_login requires one of email/mobile/username/account (or base_data)"
                )
            data = {"password": _mix(password), "mix_mode": "1"}
            if email:
                data["email"] = email
            if mobile:
                data["mobile"] = mobile
            if username:
                data["username"] = username.lower()
            if account:
                data["account"] = account

        ticket = _coerce_idv_passport_ticket(passport_ticket)
        if ticket:
            data[passport_ticket_field] = ticket
        if verify_ticket:
            data[verify_ticket_field] = verify_ticket
        if use_passport_ticket:
            data[use_passport_ticket_field] = use_passport_ticket if isinstance(use_passport_ticket, str) else "1"
        if extra_params:
            for key, value in extra_params.items():
                if value is not None:
                    data[str(key)] = value
        if not ticket and not verify_ticket and not extra_params:
            raise InvalidRequest(
                "replay_login requires passport_ticket and/or verify_ticket (or extra_params)"
            )

        from .passport import _logger

        identifier = next(
            (k for k, v in (("email", email), ("mobile", mobile), ("username", username), ("account", account)) if v),
            "base_data" if base_data is not None else "-",
        )
        _logger.info(
            "Passport IDV replay login: identifier=%s passport_ticket=%s verify_ticket=%s "
            "use_passport_ticket=%s path=%s",
            identifier,
            "present" if ticket else "missing",
            "present" if verify_ticket else "missing",
            "yes" if use_passport_ticket else "no",
            login_path,
        )
        return await self._login_request(login_path, data)

    async def account_info(self) -> dict[str, Any]:
        return await self._t.get("/passport/account/info/v2/", full_sign=True)

    async def token_beat(self) -> dict[str, Any]:
        return await self._t.get("/passport/token/beat/v2/", full_sign=True)

    async def email_login(self, email: str, password: str) -> dict[str, Any]:
        from .passport import _mix

        return await self._login_request("/passport/email/login/", {
            "mix_mode": "1",
            "email": email,
            "password": _mix(password),
            "account_sdk_source": "app",
        })

    async def sms_login(self, mobile: str, code: str) -> dict[str, Any]:
        return await self._login_request("/passport/mobile/sms_login/", {
            "mobile": mobile, "code": code,
        })

    async def send_sms_code(
        self,
        mobile: str,
        *,
        scene: str = "register",
        type_: int | None = None,
        captcha: str | None = None,
        auto_captcha: bool = True,
    ) -> dict[str, Any]:
        from .passport import _mix

        if type_ is None:
            type_ = 24 if scene == "register" else 1
        data: dict[str, Any] = {
            "mobile": _mix(mobile),
            "type": _mix(str(type_)),
            "unbind_exist": _mix("0"),
            "mix_mode": "1",
            "is6Digits": "1",
            "auto_read": "0",
        }
        if scene == "register":
            data["check_register"] = "1"
        elif scene == "login":
            data["check_register"] = "0"
        if captcha:
            data["captcha"] = captcha
        from .passport import _android_482_passport_headers, _is_android_482_wire

        kw: dict[str, Any] = {
            "data": data,
            "full_sign": True,
            "sign_mode": "sms" if scene == "login" else "register",
        }
        if _is_android_482_wire(self._t.device):
            kw["skip_app_id"] = False
            hdrs = _android_482_passport_headers(self._t.device)
            if hdrs:
                kw["headers"] = hdrs
        return await self._t.post(self._p("/passport/mobile/send_code/v1/"), **kw)

    async def send_phone_bind_code(
        self,
        mobile: str,
        *,
        type_: int = 42,
        captcha: str | None = None,
    ) -> dict[str, Any]:
        """Async counterpart of ``PassportAPI.send_phone_bind_code`` (type 42 bind gate)."""
        from .passport import _mix

        data: dict[str, Any] = {
            "auto_read": "0",
            "account_sdk_source": "app",
            "unbind_exist": _mix("0"),
            "mix_mode": "1",
            "mobile": _mix(mobile),
            "is6Digits": "1",
            "multi_login": "1",
            "type": _mix(str(type_)),
        }
        if captcha:
            data["captcha"] = captcha
        from .passport import _android_482_passport_headers, _is_android_482_wire

        kw: dict[str, Any] = {
            "data": data,
            "full_sign": True,
            "sign_mode": "register",
        }
        if _is_android_482_wire(self._t.device):
            kw["skip_app_id"] = False
            hdrs = _android_482_passport_headers(self._t.device)
            if hdrs:
                kw["headers"] = hdrs
        return await self._t.post(self._p("/passport/mobile/send_code/v1/"), **kw)

    async def send_email_code(
        self,
        email: str,
        *,
        scene: str = "login",
        captcha: str | None = None,
        auto_captcha: bool = True,
    ) -> dict[str, Any]:
        from .passport import _email_send_code_data

        is_ios_483 = getattr(self._t.device, "uses_live_483_wire", False) is True
        data: dict[str, Any] = _email_send_code_data(email, scene)
        if captcha:
            data["captcha"] = captcha
        return await self._t.post(
            self._p("/passport/email/send_code/"),
            data=data,
            full_sign=True,
            skip_app_id=not is_ios_483,
            sign_mode="register" if scene == "register" else "login",
        )

    async def email_register(
        self,
        email: str,
        password: str,
        code: str,
        *,
        recaptcha_token: str = "",
        captcha: str | None = None,
        auto_captcha: bool = True,
    ) -> dict[str, Any]:
        from .passport import _mix

        data: dict[str, Any] = {
            "email": _mix(email),
            "password": _mix(password),
            "code": _mix(code),
            "mix_mode": "1",
            "fixed_mix_mode": "1",
            "type": "34",
        }
        if recaptcha_token:
            data["recaptcha_token"] = recaptcha_token
        if captcha:
            data["captcha"] = captcha
        return await self._login_request("/passport/email/register/v2/", data, sign_mode="register")

    async def logout(self) -> dict[str, Any]:
        return await self._t.post("/passport/user/logout/", full_sign=True)

    async def check_email(self, email: str, code: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"email": email}
        if code:
            params["code"] = code
        return await self._t.get("/passport/email/check_code/", params=params, full_sign=True)

    async def account_set(self, **fields: Any) -> dict[str, Any]:
        return await self._t.post("/passport/account/set/", data=fields, full_sign=True)

    async def available_ways(self) -> dict[str, Any]:
        return await self._t.get("/passport/auth/available_ways/", full_sign=True)

    async def raise_if_suspended(self, resp: Any) -> Any:
        from ..core.account_standing import raise_if_suspended
        return raise_if_suspended(resp)

    async def password_check(self) -> dict[str, Any]:
        return await self._t.get("/passport/password/check/", full_sign=True)

    async def user_settings(self) -> dict[str, Any]:
        return await self._t.get("/passport/user/setting/", full_sign=True)

    async def switch_account(self) -> dict[str, Any]:
        return await self._t.post("/passport/account/switch/v2/", full_sign=True)

    def _p(self, path: str) -> str:
        from .passport import _passport_base_for
        if path.startswith(("http://", "https://")):
            return path
        base = _passport_base_for(getattr(self._t, "device", None))
        return f"{base}{path if path.startswith('/') else '/' + path}"

    async def user_login(
        self,
        *,
        email: str | None = None,
        mobile: str | None = None,
        username: str | None = None,
        account: str | None = None,
        password: str,
        token: str | None = None,
        captcha: str | None = None,
        scene: int | None = None,
    ) -> dict[str, Any]:
        from .passport import _mix
        data: dict[str, Any] = {"password": _mix(password), "mix_mode": "1"}
        if email:
            data["email"] = email
        if mobile:
            data["mobile"] = mobile
        if username:
            data["username"] = username.lower()
        if account:
            data["account"] = account
        if token:
            data["token"] = token
        if captcha:
            data["captcha"] = captcha
        if scene:
            data["scene"] = str(scene)
        return await self._login_request("/passport/user/login/", data)

    async def check_mobile_code48(
        self,
        mobile: str,
        code: str,
        *,
        type_: int = 24,
        x_flow_key: str | None = None,
        account_sdk_source: str = "app",
        multi_login: Any = 1,
        mix_mode: str = "1",
        fixed_mix_mode: str = "1",
        **extra: Any,
    ) -> dict[str, Any]:
        """Async mobile signup code check (``/passport/mobile/check_code/``)."""
        from .passport import _mix

        enc = _mix if str(mix_mode) == "1" else (lambda v: v)
        data: dict[str, Any] = {
            "account_sdk_source": account_sdk_source,
            "fixed_mix_mode": fixed_mix_mode,
            "mix_mode": mix_mode,
            "multi_login": str(multi_login),
            "mobile": enc(mobile),
            "code": enc(code),
            "type": enc(str(type_)),
        }
        if x_flow_key:
            data["x_flow_key"] = x_flow_key
        data.update({k: v for k, v in extra.items() if v is not None})
        return await self._login_request(
            "/passport/mobile/check_code/", data, sign_mode="register",
        )

    async def sms_login_continue(
        self,
        mobile: str,
        sms_code_key: str,
        birthday: str,
        *,
        type_: int = 24,
        account_sdk_source: str = "app",
        multi_login: Any = 1,
        mix_mode: str = "1",
        fixed_mix_mode: str = "1",
        **extra: Any,
    ) -> dict[str, Any]:
        """Async ``/passport/mobile/sms_login_continue/`` (mobile signup finish)."""
        from .passport import _mix

        enc = _mix if str(mix_mode) == "1" else (lambda v: v)
        data: dict[str, Any] = {
            "account_sdk_source": account_sdk_source,
            "birthday": birthday,
            "fixed_mix_mode": fixed_mix_mode,
            "mix_mode": mix_mode,
            "multi_login": str(multi_login),
            "mobile": enc(mobile),
            "sms_code_key": sms_code_key,
            "type": enc(str(type_)),
        }
        data.update({k: v for k, v in extra.items() if v is not None})
        return await self._login_request(
            "/passport/mobile/sms_login_continue/", data, sign_mode="register",
        )

    async def mobile_login(
        self, mobile: str, password: str, *, captcha: str | None = None, scene: int | None = None,
    ) -> dict[str, Any]:
        return await self.user_login(mobile=mobile, password=password, captcha=captcha, scene=scene)

    async def username_login(
        self, username: str, password: str, *, captcha: str | None = None,
    ) -> dict[str, Any]:
        return await self.user_login(username=username, password=password, captcha=captcha)

    async def email_code_login(
        self,
        email: str,
        code: str,
        *,
        type_: int = 13,
        account_sdk_source: str | None = None,
        mix_mode: str = "1",
        enable_account_selection: Any = None,
        multi_login: Any = None,
        scene: Any = None,
        captcha: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        # Live 48.2.4 capture: with mix_mode=1 both email and code are
        # XOR0x05+hex encoded (matching the sync PassportAPI.email_code_login).
        from .passport import _mix

        enc = _mix if str(mix_mode) == "1" else (lambda v: v)
        data: dict[str, Any] = {
            "email": enc(email),
            "code": enc(code),
            "type": str(type_),
            "mix_mode": mix_mode,
        }
        if account_sdk_source is not None:
            data["account_sdk_source"] = account_sdk_source
        if enable_account_selection is not None:
            data["enable_account_selection"] = str(enable_account_selection)
        if multi_login is not None:
            data["multi_login"] = str(multi_login)
        if scene is not None:
            data["scene"] = str(scene)
        if captcha:
            data["captcha"] = captcha
        data.update({k: v for k, v in extra.items() if v is not None})
        return await self._login_request("/passport/app/email/code_login/", data)

    @staticmethod
    def _oauth_params(
        platform: str, access_token: str | None, code: str | None,
        expires_in: int | None, platform_app_id: str | None, extra: dict[str, str] | None,
    ) -> dict[str, str]:
        data: dict[str, str] = {"platform": platform}
        if access_token:
            data["access_token"] = access_token
        if expires_in:
            data["expires_in"] = str(expires_in)
        if code:
            data["code"] = code
        if platform_app_id:
            data["platform_app_id"] = platform_app_id
        if extra:
            data.update(extra)
        return data

    async def oauth_login(
        self, platform: str, *, access_token: str | None = None, code: str | None = None,
        expires_in: int | None = None, platform_app_id: str | None = None, extra: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return await self._login_request(
            "/passport/auth/login/",
            self._oauth_params(platform, access_token, code, expires_in, platform_app_id, extra),
        )

    async def oauth_login_only(
        self, platform: str, *, access_token: str | None = None, code: str | None = None,
        expires_in: int | None = None, platform_app_id: str | None = None, extra: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return await self._login_request(
            "/passport/auth/login_only/",
            self._oauth_params(platform, access_token, code, expires_in, platform_app_id, extra),
        )

    async def qr_get_qrcode(self, *, service: str | None = "https://www.tiktok.com") -> dict[str, Any]:
        data = {"scene": "0", "use_native": "0"}
        if service:
            data["service"] = service
        return await self._t.post("/passport/mobile/get_qrcode/", data=data, full_sign=True)

    async def qr_check_qrconnect(self, token: str, *, service: str | None = "https://www.tiktok.com") -> dict[str, Any]:
        data = {"token": token, "scene": "0", "use_native": "0"}
        if service:
            data["service"] = service
        return await self._login_request("/passport/mobile/check_qrconnect/", data)

    get_qrcode = qr_get_qrcode

    async def qr_confirm(self, token: str, csrf_token: str, *, approve: bool = True) -> dict[str, Any]:
        return await self._t.post("/passport/mobile/confirm_qrcode/", data={
            "token": token, "decision": "0" if approve else "1", "csrf_token": csrf_token,
        }, full_sign=True)

    async def refresh_session(self) -> dict[str, Any]:
        return await self.token_beat()

    async def mobile_register(
        self, mobile: str, code: str, *, password: str | None = None, captcha: str | None = None,
    ) -> dict[str, Any]:
        from .passport import _mix
        data: dict[str, Any] = {
            "mobile": _mix(mobile), "code": _mix(code), "mix_mode": "1", "fixed_mix_mode": "1",
        }
        if password:
            data["password"] = _mix(password)
        if captcha:
            data["captcha"] = captcha
        return await self._login_request("/passport/mobile/register/", data, sign_mode="register")

    async def username_register(self, username: str, password: str) -> dict[str, Any]:
        return await self._login_request("/passport/username/register/", {
            "username": username, "password": password, "mix_mode": "1",
        })

    async def set_login_name(self, username: str) -> dict[str, Any]:
        return await self._t.post("/passport/login_name/update/", data={
            "login_name": username, "mix_mode": "1",
        }, full_sign=True)

    async def verify_email_code(self, code: str, *, type_: int) -> dict[str, Any]:
        return await self._t.post("/passport/email/verify/", data={
            "type": str(type_), "code": code, "mix_mode": "1",
        }, full_sign=True)

    async def validate_mobile_code(
        self, code: str, type_: int, *, need_ticket: bool = True,
        scene: int | None = None, shark_ticket: str | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "code": code, "type": str(type_),
            "need_ticket": "1" if need_ticket else "0",
            "mix_mode": "1", "fixed_mix_mode": "1",
        }
        if scene:
            data["scene"] = str(scene)
        if shark_ticket:
            data["shark_ticket"] = shark_ticket
        return await self._t.post("/passport/mobile/validate_code/v1/", data=data, full_sign=True)

    async def check_mobile_code(self, mobile: str, code: str, *, type_: int) -> dict[str, Any]:
        return await self._t.post("/passport/mobile/check_code/", data={
            "mobile": mobile, "code": code, "type": str(type_),
            "mix_mode": "1", "fixed_mix_mode": "1",
        }, full_sign=True)

    async def reset_password_by_email_ticket(self, password: str, ticket: str) -> dict[str, Any]:
        return await self._login_request("/passport/password/reset_by_email_ticket/", {
            "password": password, "ticket": ticket, "mix_mode": "1",
        })

    async def reset_password_by_ticket(self, password: str, ticket: str) -> dict[str, Any]:
        return await self._login_request("/passport/password/reset_by_ticket/", {
            "password": password, "ticket": ticket, "mix_mode": "1",
        })

    async def change_password(self, current_password: str, new_password: str) -> dict[str, Any]:
        return await self._t.post("/passport/password/update/", data={
            "current_password": current_password, "password": new_password, "mix_mode": "1",
        }, full_sign=True)

    async def change_password_v2(
        self, new_password: str, *, rule_strategies: str | None = None, passport_ticket: str | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {"password": new_password, "mix_mode": "1"}
        if rule_strategies:
            data["rule_strategies"] = rule_strategies
        else:
            data["rules_version"] = "v2"
        if passport_ticket:
            data["passport_ticket"] = passport_ticket
        return await self._t.post("/passport/password/change/v2/", data=data, full_sign=True)

    async def set_password(self, password: str) -> dict[str, Any]:
        return await self._t.post("/passport/password/set/", data={
            "password": password, "mix_mode": "1",
        }, full_sign=True)

    async def verify_password(self, password: str) -> dict[str, Any]:
        from .passport import _mix
        return await self._t.post("/passport/password/check/", data={
            "password": _mix(password), "mix_mode": "1",
        }, full_sign=True)

    async def change_mobile(
        self, mobile: str, code: str, *, captcha: str | None = None, ticket: str | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {"mobile": mobile, "code": code, "mix_mode": "1"}
        if captcha:
            data["captcha"] = captcha
        if ticket:
            data["ticket"] = ticket
        return await self._t.post("/passport/mobile/change/v1/", data=data, full_sign=True)

    def _csrf_headers(self) -> dict[str, str]:
        tok = getattr(self._t.device, "passport_csrf_token", "")
        return {"x-tt-passport-csrf-token": tok} if tok else {}

    async def totp_status(self) -> dict[str, Any]:
        return await self._t.get(self._p("/passport/totp/status/"), headers=self._csrf_headers(), full_sign=True)

    async def totp_register(self, *, ticket: str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {"aid": getattr(self._t.device, "aid", "") or "1233", "device_id": self._t.device.device_id}
        if ticket:
            data["verify_ticket"] = ticket
        return await self._t.post(self._p("/passport/totp/register/v2/"), data=data, headers=self._csrf_headers(), full_sign=True)

    async def totp_bind_verify(self, code: str, *, ticket: str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {"aid": getattr(self._t.device, "aid", "") or "1233", "code": code}
        if ticket:
            data["verify_ticket"] = ticket
        return await self._t.post(self._p("/passport/totp/bind_verify/"), data=data, headers=self._csrf_headers(), full_sign=True)

    async def totp_enable_2sv(self) -> dict[str, Any]:
        return await self._t.post(
            self._p("/passport/safe/two_step_verification/add_verification/v2/"),
            data={"verify_way": "totp", "is_default": "1"},
            headers=self._csrf_headers(),
            full_sign=True,
        )

    async def totp_verify(self, code: str, *, ticket: str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {"aid": getattr(self._t.device, "aid", "") or "1233", "code": code}
        if ticket:
            data["ticket"] = ticket
        return await self._login_request("/passport/totp/verify/", data, headers=self._csrf_headers())

    async def two_step_verification_list(self) -> dict[str, Any]:
        return await self._t.get(
            self._p("/passport/safe/two_step_verification/get_verification_list/"),
            headers=self._csrf_headers(),
            full_sign=True,
        )

    async def verify_age(
        self,
        birthday: str,
        *,
        update_birthdate_type: Any = 1,
        session_registered: Any = 1,
        is_guest: Any = "false",
        birthday_confidence: Any = 0,
        reg_store_region: str | None = None,
        user_selected_region: Any = None,
        **params: Any,
    ) -> dict[str, Any]:
        from .passport import _ios_483_passport_headers, _merge_ios_passport_params

        q: dict[str, Any] = {
            "birthday": birthday,
            "update_birthdate_type": str(update_birthdate_type),
            "session_registered": str(session_registered),
            "is_guest": str(is_guest).lower() if isinstance(is_guest, bool) else str(is_guest),
            "birthday_confidence": str(birthday_confidence),
        }
        if reg_store_region:
            q["reg_store_region"] = str(reg_store_region).lower()
        if user_selected_region is not None:
            q["user_selected_region"] = str(user_selected_region)
        for k, v in params.items():
            q[k] = v if isinstance(v, str) else str(v)
        headers = None
        if getattr(self._t.device, "uses_live_483_wire", False) is True:
            q = _merge_ios_passport_params(self._t.device, q) or q
            headers = _ios_483_passport_headers(self._t.device)
        kw: dict[str, Any] = {"params": q, "full_sign": True, "content": b""}
        if headers:
            kw["headers"] = headers
        return await self._t.post("/aweme/v3/verification/age/", **kw)

    async def record_consent(
        self,
        *,
        birthday: str | None = None,
        records: Any = None,
        coll_point_id: str = "747248640772",
        flow: str = "age_gate_pass",
        entity_key: str = "conditions-policy-device-consent",
        status: int = 1,
        sdk_version: str = "",
        sdk_name: str = "pns_consent_sdk",
        **fields: Any,
    ) -> dict[str, Any]:
        import hashlib
        from urllib.parse import urlencode

        from .passport import CONSENT_SDK_VERSION, build_consent_data

        del birthday  # not a consent API field
        if fields:
            return await self._t.post(
                "/consent/api/record/create/v2", data=fields, full_sign=True,
            )
        data = build_consent_data(
            records=records, coll_point_id=coll_point_id, flow=flow,
            entity_key=entity_key, status=status,
            sdk_version=sdk_version or CONSENT_SDK_VERSION, sdk_name=sdk_name,
        )
        stub = hashlib.md5(urlencode(data).encode()).hexdigest().upper()
        return await self._t.post(
            "/consent/api/record/create/v2", data=data, full_sign=True,
            gzip_body=True, headers={"x-ss-stub": stub},
        )

    async def register_verify_login(
        self,
        email: str,
        email_code_key: str,
        *,
        birthday: str | None = None,
        type_: int = 3433,
        account_sdk_source: str = "app",
        mix_mode: str = "1",
        fixed_mix_mode: str = "1",
        multi_login: Any = 1,
        captcha: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        from .passport import _mix

        data: dict[str, Any] = {
            "email_code_key": email_code_key,
            "fixed_mix_mode": fixed_mix_mode,
            "account_sdk_source": account_sdk_source,
            "mix_mode": mix_mode,
            "multi_login": str(multi_login),
            "type": str(type_),
            "email": _mix(email),
        }
        if birthday is not None:
            data["birthday"] = birthday
        if captcha:
            data["captcha"] = captcha
        data.update({k: v for k, v in extra.items() if v is not None})
        return await self._login_request("/passport/email/register_verify_login/", data, sign_mode="register")

    async def conditional_bind_login(
        self,
        email: str,
        email_code_key: str,
        mobile: str,
        sms_code: str,
        *,
        birthday: str | None = None,
        verify_logic_type: Any = 1,
        phone_number_source: Any = 15,
        type_: int = 42,
        mix_mode: str = "1",
        fixed_mix_mode: str = "1",
        account_sdk_source: str = "app",
        multi_login: Any = 1,
        **extra: Any,
    ) -> dict[str, Any]:
        from .passport import _mix

        data: dict[str, Any] = {
            "email_code_key": email_code_key,
            "fixed_mix_mode": fixed_mix_mode,
            "account_sdk_source": account_sdk_source,
            "mix_mode": mix_mode,
            "multi_login": str(multi_login),
            "type": _mix(str(type_)),
            "email": _mix(email),
        }
        if birthday is not None:
            data["birthday"] = birthday
        data.update({
            "mobile": _mix(mobile),
            "sms_code": _mix(sms_code),
            "verify_logic_type": str(verify_logic_type),
            "phone_number_source": str(phone_number_source),
        })
        data.update({k: v for k, v in extra.items() if v is not None})
        return await self._login_request(
            "/passport/mobile/conditional_bind_login/", data, sign_mode="register",
        )

    async def bind_mobile(
        self,
        mobile: str,
        code: str,
        *,
        phone_number_source: Any = 15,
        unbind_exist: Any = "0",
        mix_mode: str = "1",
        **extra: Any,
    ) -> dict[str, Any]:
        from .passport import _mix

        data: dict[str, Any] = {
            "mobile": _mix(mobile),
            "code": _mix(code),
            "unbind_exist": _mix(str(unbind_exist)),
            "phone_number_source": str(phone_number_source),
            "mix_mode": mix_mode,
        }
        data.update({k: v for k, v in extra.items() if v is not None})
        return await self._login_request(
            "/passport/mobile/bind/v1/", data, sign_mode="register",
        )

    # aliases
    age_verify = verify_age
    verification_age = verify_age
    check_age = verify_age
    age_verification = verify_age
    consent_record = record_consent
    create_consent = record_consent
    consent_create = record_consent
    record_consent_v2 = record_consent
    email_register_verify_login = register_verify_login
    email_verify_register_login = register_verify_login
    register_verify = register_verify_login



# ── Live ─────────────────────────────────────────────────────────────

class AsyncLiveAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    def _wc(self) -> str:
        from .live import _webcast_base
        return _webcast_base(self._t)

    async def room_enter(self, room_id: str) -> dict[str, Any]:
        return await self._t.post(
            f"{self._wc()}/webcast/room/enter/",
            params={"room_id": room_id},
            data={"room_id": room_id},
            full_sign=True,
        )

    async def room_leave(self, room_id: str) -> dict[str, Any]:
        return await self._t.post(
            f"{self._wc()}/webcast/room/leave/",
            data={"room_id": room_id},
            full_sign=True,
        )

    async def room_info(self, room_id: str) -> dict[str, Any]:
        return await self._t.get(
            f"{self._wc()}/webcast/room/info/",
            params={"room_id": room_id},
        )

    async def room_create(self, title: str, *, live_type: int = 0, cover_uri: str = "") -> dict[str, Any]:
        data: dict[str, Any] = {"title": title, "live_type": live_type}
        if cover_uri:
            data["cover_uri"] = cover_uri
        return await self._t.post(
            f"{self._wc()}/webcast/room/create/",
            data=data,
            full_sign=True,
        )

    async def room_finish(self, room_id: str, *, stream_id: str = "") -> dict[str, Any]:
        data: dict[str, Any] = {"room_id": room_id, "status": 4}
        if stream_id:
            data["stream_id"] = stream_id
        return await self._t.post(
            f"{self._wc()}/webcast/room/ping/anchor/",
            data=data,
            full_sign=True,
        )

    async def room_audience(
        self, room_id: str, *, cursor: int = 0, count: int = 20,
    ) -> dict[str, Any]:
        return await self._t.get(
            f"{self._wc()}/webcast/user/ranklist/",
            params={"room_id": room_id, "cursor": cursor, "count": count},
        )

    async def comment_list(
        self, room_id: str, *, cursor: int = 0, count: int = 20,
    ) -> dict[str, Any]:
        return await self._t.get(
            f"{self._wc()}/webcast/im/fetch/",
            params={"room_id": room_id, "cursor": cursor, "count": count},
        )

    async def comment_send(self, room_id: str, text: str) -> dict[str, Any]:
        return await self._t.post(
            f"{self._wc()}/webcast/room/chat/",
            data={"room_id": room_id, "content": text},
            full_sign=True,
        )

    async def like(self, room_id: str, *, count: int = 1, anchor_id: str = "") -> dict[str, Any]:
        """POST /webcast/room/like/ — async mirror of LiveAPI.like.

        Sends ``room_id`` + ``count``; optional ``anchor_id`` is forwarded only
        when supplied (not verified against a live capture, omitted by default)."""
        data: dict[str, Any] = {"room_id": room_id, "count": count}
        if anchor_id:
            data["anchor_id"] = anchor_id
        return await self._t.post(
            f"{self._wc()}/webcast/room/like/",
            data=data,
            full_sign=True,
        )

    async def gift_send(
        self, room_id: str, gift_id: str, *, count: int = 1,
        to_user_id: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "room_id": room_id, "gift_id": gift_id, "gift_count": count,
        }
        if to_user_id:
            payload["to_user_id"] = to_user_id
        return await self._t.post(
            f"{self._wc()}/webcast/gift/send/",
            data=payload,
            full_sign=True,
        )

    async def recommend(
        self,
        *,
        count: int = 6,
        channel_id: int = 21,
        max_time: int = 0,
        req_from: str = "feed_loadmore",
    ) -> dict[str, Any]:
        return await self._t.get(
            f"{self._wc()}/webcast/feed/",
            params={
                "req_from": req_from,
                "channel_id": channel_id,
                "max_time": max_time,
                "is_draw": 1,
                "count": count,
            },
        )

    async def check_alive(self, room_ids: str | list[str] | tuple[str, ...]) -> dict[str, Any]:
        joined = ",".join(str(r) for r in room_ids) if isinstance(room_ids, (list, tuple)) else str(room_ids)
        return await self._t.get(
            f"{self._wc()}/webcast/room/check_alive/",
            params={"room_ids": joined},
        )

    async def gift_list(self, room_id: str = "") -> dict[str, Any]:
        params = {"room_id": room_id} if room_id else {}
        return await self._t.get(
            f"{self._wc()}/webcast/gift/list/",
            params=params,
        )

    async def search(
        self, keyword: str, *, offset: int = 0, count: int = 10,
    ) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/live/search/", params={
            "keyword": keyword, "offset": offset, "count": count,
        })


# ── DM ───────────────────────────────────────────────────────────────

class AsyncDMAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def conversations(
        self,
        *,
        cursor: int = 0,
        count: int = 20,
        inbox_type: int = 0,
    ) -> dict[str, Any]:
        from .dm import (
            _CMD_GET_MESSAGES_BY_USER_INIT_V2,
            _IM_HEADERS,
            _build_im_request,
            _decode_init_v2_response,
        )
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_MESSAGES_BY_USER_INIT_V2,
            body_field=_CMD_GET_MESSAGES_BY_USER_INIT_V2,
            body_fields={1: cursor, 2: count},
            inbox_type=inbox_type,
        )
        return _decode_init_v2_response(await self._t.post(
            "/v1/message/get_by_user_init/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    async def conversation_detail(
        self,
        conversation_id: str,
        *,
        conversation_short_id: int = 0,
        conversation_type: int = 1,
        inbox_type: int = 0,
    ) -> dict[str, Any]:
        from .dm import (
            _CMD_GET_CONVERSATION_INFO_V2,
            _IM_HEADERS,
            _build_conversation_info_v2_body,
            _build_im_request,
            _decode_conversation_info_v2_response,
        )
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_CONVERSATION_INFO_V2,
            body_field=_CMD_GET_CONVERSATION_INFO_V2,
            body_fields=_build_conversation_info_v2_body(
                conversation_id,
                conversation_short_id=conversation_short_id,
                conversation_type=conversation_type,
            ),
            inbox_type=inbox_type,
        )
        return _decode_conversation_info_v2_response(await self._t.post(
            "/v1/conversation/get_info_v2/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    async def create_conversation(self, to_user_id: str) -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.post("/v2/conversation/create/", data={
            "user_id": to_user_id,
        }, full_sign=True, proto_mode="generic"))

    async def create_group_conversation(self, to_user_ids: list[str], *, name: str = "") -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.post("/v2/conversation/create/", data={
            "to_user_ids": json.dumps(list(to_user_ids)),
            "conversation_type": 2,
            "conversation_name": name,
        }, full_sign=True, proto_mode="generic"))

    async def delete_conversation(self, conversation_id: str) -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.post("/v1/conversation/delete/", data={
            "conversation_id": conversation_id,
        }, full_sign=True, proto_mode="generic"))

    async def leave_conversation(self, conversation_id: str) -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.post("/v1/conversation/leave/", data={
            "conversation_id": conversation_id,
        }, full_sign=True, proto_mode="generic"))

    async def block_conversation(self, conversation_id: str, *, action: int = 1) -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.post("/v1/conversation/block_conversation/", data={
            "conversation_id": conversation_id, "type": action,
        }, full_sign=True, proto_mode="generic"))

    async def mute(self, conversation_id: str, *, action: int = 1) -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.post("/v1/conversation/set_setting_info/", data={
            "conversation_id": conversation_id, "mute_status": action,
        }, full_sign=True, proto_mode="generic"))

    async def mark_read(self, conversation_id: str, *, read_index: str = "") -> dict[str, Any]:
        from .dm import _normalize_im_response
        payload: dict[str, Any] = {"conversation_id": conversation_id}
        if read_index:
            payload["read_index"] = read_index
        return _normalize_im_response(await self._t.post("/v3/conversation/mark_read/", data=payload, full_sign=True, proto_mode="generic"))

    async def unread_count(self, *, inbox_type: int = 0) -> dict[str, Any]:
        from .dm import (
            _CMD_GET_MESSAGES_BY_USER_INIT_V2,
            _IM_HEADERS,
            _build_im_request,
            _decode_unread_response,
        )
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_MESSAGES_BY_USER_INIT_V2,
            body_field=_CMD_GET_MESSAGES_BY_USER_INIT_V2,
            body_fields={1: 0},
            inbox_type=inbox_type,
        )
        return _decode_unread_response(await self._t.post(
            "/v1/message/get_by_user_init/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    async def messages(
        self,
        conversation_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        conversation_short_id: int = 0,
        conversation_type: int = 1,
        direction: int = 1,
        inbox_type: int = 0,
    ) -> dict[str, Any]:
        from .dm import (
            _CMD_GET_MESSAGES_BY_CONVERSATION,
            _IM_HEADERS,
            _build_im_request,
            _build_messages_in_conv_body,
            _decode_messages_in_conv_response,
        )
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_MESSAGES_BY_CONVERSATION,
            body_field=_CMD_GET_MESSAGES_BY_CONVERSATION,
            body_fields=_build_messages_in_conv_body(
                conversation_id,
                conversation_short_id=conversation_short_id,
                conversation_type=conversation_type,
                direction=direction,
                cursor=cursor,
                count=count,
            ),
            inbox_type=inbox_type,
        )
        return _decode_messages_in_conv_response(await self._t.post(
            "/v1/message/get_by_conversation/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    async def send(
        self,
        conversation_id: str,
        text: str,
        *,
        conversation_type: int = 1,
        conversation_short_id: int = 0,
        to_user_id: str = "",
        message_type: int = 1,
        ticket: str = "",
        client_message_id: str = "",
    ) -> dict[str, Any]:
        """/v1/message/send — send a text message using the confirmed protobuf envelope.

        Matches :meth:`DMAPI.send`: wraps ``SendMessageRequestBody`` inside
        ``Request{1: cmd, 8: RequestBody{1: ...}}`` and unwraps the reply via
        :func:`_decode_send_response`. ``to_user_id`` is accepted for backward
        compatibility and unused on the wire (``conversation_id`` is required).
        """
        from ..core.crypto import ProtoBuf
        from .dm import (
            _CMD_SEND_MESSAGE,
            _REQUESTBODY_FIELD_SEND_MESSAGE,
            _decode_send_response,
            _is_send_ok,
            _new_client_message_id,
            _raw_first,
        )

        _ = to_user_id
        if not ticket:
            try:
                detail = await self.conversation_detail(
                    conversation_id,
                    conversation_short_id=conversation_short_id,
                    conversation_type=conversation_type,
                )
                conv = detail.get("conversation") if isinstance(detail, dict) else None
                draw = detail.get("_raw", {}) if isinstance(detail, dict) else {}
                raw_ticket = (
                    conv.get("ticket")
                    if isinstance(conv, dict) and conv.get("ticket") is not None
                    else _raw_first(draw, 4)
                )
                if isinstance(raw_ticket, str):
                    ticket = raw_ticket
                if not conversation_short_id:
                    sid = (
                        conv.get("conversation_short_id")
                        if isinstance(conv, dict) and conv.get("conversation_short_id") is not None
                        else _raw_first(draw, 2)
                    )
                    if isinstance(sid, int) and not isinstance(sid, bool):
                        conversation_short_id = sid
            except Exception:
                pass

        if not client_message_id:
            client_message_id = _new_client_message_id()

        send_fields: dict[int, Any] = {
            1: conversation_id,
            2: conversation_type,
            4: text,
            6: message_type,
            8: client_message_id,
        }
        if conversation_short_id:
            send_fields[3] = conversation_short_id
        if ticket:
            send_fields[7] = ticket

        send_message_body = ProtoBuf(send_fields).to_buf()
        request_body = ProtoBuf({_REQUESTBODY_FIELD_SEND_MESSAGE: send_message_body}).to_buf()
        request = ProtoBuf({1: _CMD_SEND_MESSAGE, 8: request_body}).to_buf()

        result = await self._t.post(
            "/v1/message/send/",
            content=request,
            write=True,
            full_sign=True,
            proto_mode="generic",
        )
        decoded = _decode_send_response(result if isinstance(result, dict) else {})
        decoded["ok"] = _is_send_ok(decoded)
        return decoded

    async def send_media(
        self,
        conversation_id: str,
        media_url: str,
        *,
        message_type: int,
        width: int = 0,
        height: int = 0,
        **send_kwargs: Any,
    ) -> dict[str, Any]:
        """Send an image (message_type=2) or video (message_type=3) DM attachment."""
        content = json.dumps({
            ("image_url" if message_type == 2 else "video_url"): media_url,
            "width": width,
            "height": height,
        })
        return await self.send(conversation_id, content, message_type=message_type, **send_kwargs)

    async def send_image(self, conversation_id: str, image_url: str, *, width: int = 0, height: int = 0, **kw: Any) -> dict[str, Any]:
        return await self.send_media(conversation_id, image_url, message_type=2, width=width, height=height, **kw)

    async def send_video(self, conversation_id: str, video_url: str, *, width: int = 0, height: int = 0, **kw: Any) -> dict[str, Any]:
        return await self.send_media(conversation_id, video_url, message_type=3, width=width, height=height, **kw)

    async def delete_message(self, conversation_id: str, message_id: str) -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.post("/v1/message/delete/", data={
            "conversation_id": conversation_id, "message_id": message_id,
        }, full_sign=True, proto_mode="generic"))

    async def recall_message(self, conversation_id: str, message_id: str) -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.post("/v1/message/recall/", data={
            "conversation_id": conversation_id, "message_id": message_id,
        }, full_sign=True, proto_mode="generic"))

    async def stranger_conversations(
        self,
        *,
        cursor: int = 0,
        count: int = 20,
        inbox_type: int = 0,
    ) -> dict[str, Any]:
        from .dm import (
            _CMD_GET_STRANGER_CONVERSATIONS,
            _IM_HEADERS,
            _REQUESTBODY_FIELD_GET_STRANGER_CONVERSATIONS,
            _build_im_request,
            _decode_stranger_list_response,
        )
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_STRANGER_CONVERSATIONS,
            body_field=_REQUESTBODY_FIELD_GET_STRANGER_CONVERSATIONS,
            body_fields={1: cursor, 2: count},
            inbox_type=inbox_type,
        )
        return _decode_stranger_list_response(await self._t.post(
            "/v1/stranger/get_conversation_list/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    async def stranger_messages(
        self, conversation_id: str, *, cursor: int = 0, count: int = 20,
    ) -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.get("/v1/stranger/get_messages/", params={
            "conversation_id": conversation_id, "cursor": cursor, "count": count,
        }, proto_mode="generic"))

    async def delete_stranger_conversation(self, conversation_id: str) -> dict[str, Any]:
        from .dm import _normalize_im_response
        return _normalize_im_response(await self._t.post("/v1/stranger/delete_conversation/", data={
            "conversation_id": conversation_id,
        }, full_sign=True, proto_mode="generic"))

    async def cloud_token(self) -> dict[str, Any]:
        return await self._t.get("/aweme/v1/im/cloud/token/", proto_mode="generic")


# ── Effect / Sticker ────────────────────────────────────────────────

class AsyncEffectAPI:
    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def detail(self, *effect_ids: str) -> dict[str, Any]:
        """/aweme/v1/sticker/detail/ — effect info by one or more IDs."""
        ids = ",".join(effect_ids)
        params = {"sticker_ids": ids}
        try:
            return await self._t.get("/aweme/v1/sticker/detail/", params=params)
        except ServerError:
            return await self._t.get(f"{USDS_BASE}/aweme/v1/sticker/detail/", params=params)

    async def videos(
        self, effect_id: str, *, count: int = 20, cursor: int = 0,
    ) -> dict[str, Any]:
        params = {"sticker_id": effect_id, "count": count, "cursor": cursor}
        try:
            return await self._t.get("/aweme/v1/sticker/aweme/", params=params)
        except ServerError:
            return await self._t.get(f"{USDS_BASE}/aweme/v1/sticker/aweme/", params=params)
