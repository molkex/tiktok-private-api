"""OAuth Direct Post for creator-approved videos. Independent of mobile sessions."""
from __future__ import annotations

import asyncio
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Self

import httpx

from ..errors import AuthError, InvalidRequest, RateLimitError, ServerError, TikTokError

_BASE = "https://open.tiktokapis.com/v2/post/publish/"
_CHUNK_SIZE = 10 * 1024 * 1024
_TYPES = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}
_INTERACTIONS = ("comment", "duet", "stitch")
_PRIVACY = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")


def _raise_for_status(status: int, headers: Mapping[str, str]) -> None:
    """Surface HTTP failures without putting URLs or response bodies in errors."""
    if 200 <= status < 300:
        return
    if status in (401, 403):
        raise AuthError("authorization denied", http_status=status)
    if status == 429:
        delay = next((v for k, v in headers.items() if k.lower() == "retry-after"), None)
        try:
            seconds = float(delay) if delay is not None else None
        except (ValueError, TypeError, OverflowError):
            seconds = None
        if seconds is not None and (not math.isfinite(seconds) or seconds < 0):
            seconds = None
        raise RateLimitError("rate limited", http_status=status, retry_after=seconds)
    if status >= 500:
        raise ServerError("server error", http_status=status)
    raise InvalidRequest(f"unexpected HTTP status {status}", http_status=status)


@dataclass(frozen=True, kw_only=True)
class VideoPost:
    """Creator choices for one video. The app supplies the measured duration in seconds."""

    creator_username: str
    title: str
    privacy_level: str
    duration_sec: float
    consent: bool
    allow_comment: bool = False
    allow_duet: bool = False
    allow_stitch: bool = False
    brand_content_toggle: bool = False
    brand_organic_toggle: bool = False
    is_aigc: bool = False

    def __post_init__(self) -> None:
        if self.consent is not True:
            raise InvalidRequest("Explicit creator consent is required")
        if not isinstance(self.creator_username, str) or not self.creator_username.strip():
            raise InvalidRequest("Select a creator account")
        if self.privacy_level not in _PRIVACY:
            raise InvalidRequest("Select a privacy level")
        if not isinstance(self.title, str) or len(self.title.encode("utf-16-le")) > 4400:
            raise InvalidRequest("Caption must fit in 2200 UTF-16 units")
        if type(self.duration_sec) not in (int, float) or not 0 < self.duration_sec <= 600:
            raise InvalidRequest("Provide a positive video duration of at most 600 seconds")
        for value in (self.allow_comment, self.allow_duet, self.allow_stitch,
                      self.brand_content_toggle, self.brand_organic_toggle, self.is_aigc):
            if type(value) is not bool:
                raise InvalidRequest("Video preferences must be boolean")
        if self.brand_content_toggle and self.privacy_level == "SELF_ONLY":
            raise InvalidRequest("Branded content cannot be private")

    def _options(self, creator: dict[str, Any]) -> dict[str, Any]:
        if creator.get("creator_username") != self.creator_username:
            raise InvalidRequest("The authorized creator differs from the selected account")
        levels = creator.get("privacy_level_options")
        if not isinstance(levels, list) or self.privacy_level not in levels:
            raise InvalidRequest("Privacy level unavailable for this creator")
        limit = creator.get("max_video_post_duration_sec")
        if type(limit) is not int or self.duration_sec > limit:
            raise InvalidRequest("Cannot confirm video duration within the creator limit")
        options = {
            "title": self.title, "privacy_level": self.privacy_level,
            "brand_content_toggle": self.brand_content_toggle,
            "brand_organic_toggle": self.brand_organic_toggle, "is_aigc": self.is_aigc,
        }
        for name in _INTERACTIONS:
            allow = getattr(self, f"allow_{name}")
            if allow and creator.get(f"{name}_disabled") is not False:
                raise InvalidRequest(f"Creator does not allow {name}")
            options[f"disable_{name}"] = not allow
        return options


@dataclass(frozen=True)
class PostStatus:
    status: str
    public_post_ids: tuple[str, ...] = ()
    fail_reason: str = ""

    @property
    def published(self) -> bool:
        return self.status == "PUBLISH_COMPLETE"


class VideoTransferError(ServerError):
    """Check publish_id before deciding whether to submit the video again."""

    def __init__(self, publish_id: str, *, http_status: int | None = None):
        super().__init__("Video transfer not confirmed. Check the existing job.", http_status=http_status)
        self.publish_id = publish_id


def _check_job(value: Any) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or not value.strip():
        raise InvalidRequest("Missing or invalid publish_id")
    return value


def _status(data: dict[str, Any]) -> PostStatus:
    state = data.get("status")
    if not isinstance(state, str) or not state:
        raise ServerError("Missing publishing status")
    # TikTok documents this field with the spelling 'publicaly'.
    ids = data.get("publicaly_available_post_id", data.get("publicly_available_post_id", []))
    if state != "PUBLISH_COMPLETE" or not isinstance(ids, list):
        ids = []
    reason = data.get("fail_reason")
    return PostStatus(
        state, tuple(str(i) for i in ids if re.fullmatch(r"[1-9][0-9]*", str(i))),
        reason if state == "FAILED" and isinstance(reason, str) else "",
    )


def _data(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if not isinstance(code, str) or not re.fullmatch(r"[a-z0-9_]{1,80}", code):
        code = None
    try:
        _raise_for_status(response.status_code, response.headers)
    except TikTokError as exc:
        if code != "ok":
            exc.code = code
        raise
    if not code:
        raise ServerError("Missing Direct Post error code")
    if code != "ok":
        raise InvalidRequest("Direct Post rejected", code=code)
    if response.status_code != 200 or not isinstance(body.get("data"), dict):
        raise ServerError("Incomplete Direct Post response")
    return body["data"]


class _Video:
    def __init__(self, stream: BinaryIO):
        self.stream = stream
        self.mime = _TYPES.get(Path(stream.name).suffix.lower())
        self.size = os.fstat(stream.fileno()).st_size
        if not self.mime or not 0 < self.size <= 4 * 1024**3:
            raise InvalidRequest("Expected a non-empty MP4, MOV or WebM up to 4 GB")
        self.chunk_size = min(self.size, _CHUNK_SIZE)
        # TikTok requires floor division. Any remainder belongs in the last PUT.
        self.count = self.size // self.chunk_size

    def payload(self, post: VideoPost, creator: dict[str, Any]) -> dict[str, Any]:
        return {
            "post_info": post._options(creator),
            "source_info": {
                "source": "FILE_UPLOAD", "video_size": self.size,
                "chunk_size": self.chunk_size, "total_chunk_count": self.count,
            },
        }

    def start(self, data: dict[str, Any]) -> None:
        self.job = _check_job(data.get("publish_id"))
        try:
            self.url = httpx.URL(data.get("upload_url") or "")
        except (TypeError, UnicodeError, httpx.InvalidURL):
            raise VideoTransferError(self.job) from None
        if (self.url.scheme != "https" or self.url.raw_host != b"open-upload.tiktokapis.com"
                or self.url.port not in (None, 443) or self.url.userinfo or self.url.fragment):
            raise VideoTransferError(self.job)

    def chunk(self, index: int) -> httpx.Request:
        start = index * self.chunk_size
        end = self.size if index == self.count - 1 else start + self.chunk_size
        content = self.stream.read(end - start)
        if len(content) != end - start:
            raise VideoTransferError(self.job)
        return httpx.Request("PUT", self.url, content=content, headers={
            "Content-Type": self.mime,
            "Content-Length": str(len(content)),
            "Content-Range": f"bytes {start}-{end - 1}/{self.size}",
        })

    def confirm(self, index: int, response: httpx.Response) -> None:
        expected = 201 if index == self.count - 1 else 206
        if response.status_code != expected:
            raise VideoTransferError(self.job, http_status=response.status_code)


class _DirectPost:
    def __init__(self, access_token: str, timeout: float):
        if not isinstance(access_token, str) or not re.fullmatch(r"[!-~]+", access_token):
            raise AuthError("An OAuth user access token with video.publish is required")
        self._token = access_token
        self._timeout = httpx.Timeout(timeout)

    def _api(self, path: str, body: dict[str, Any]) -> httpx.Request:
        return httpx.Request("POST", _BASE + path, json=body, headers={
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json; charset=UTF-8",
        })


class DirectPostAPI(_DirectPost):
    """HTTP-only, without cookie sharing, redirect following or request replays."""

    def __init__(self, access_token: str, *, timeout: float = 60, transport: httpx.BaseTransport | None = None):
        super().__init__(access_token, timeout)
        self._transport = transport or httpx.HTTPTransport()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        self._transport.close()

    def _send(self, request: httpx.Request) -> httpx.Response:
        # Use the transport directly to avoid logging the signed upload URL at INFO.
        request.extensions["timeout"] = self._timeout.as_dict()
        try:
            response = self._transport.handle_request(request)
            try:
                response.read()
                return response
            finally:
                response.close()
        except httpx.HTTPError:
            raise ServerError("Direct Post request failed. Outcome unknown.") from None

    def creator_info(self) -> dict[str, Any]:
        return _data(self._send(self._api("creator_info/query/", {})))

    def publish_video(self, path: str | Path, *, post: VideoPost) -> str:
        """Submit once. Use the returned publish_id with get_status to confirm publication."""
        with open(path, "rb") as stream:
            video = _Video(stream)
            payload = video.payload(post, self.creator_info())
            video.start(_data(self._send(self._api("video/init/", payload))))
            for index in range(video.count):
                try:
                    response = self._send(video.chunk(index))
                except (TikTokError, OSError):
                    raise VideoTransferError(video.job) from None
                video.confirm(index, response)
            return video.job

    def get_status(self, publish_id: str) -> PostStatus:
        request = self._api("status/fetch/", {"publish_id": _check_job(publish_id)})
        return _status(_data(self._send(request)))


class AsyncDirectPostAPI(_DirectPost):
    """Async Direct Post client. File reads run off the event loop."""

    def __init__(self, access_token: str, *, timeout: float = 60, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(access_token, timeout)
        self._transport = transport or httpx.AsyncHTTPTransport()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def _send(self, request: httpx.Request) -> httpx.Response:
        request.extensions["timeout"] = self._timeout.as_dict()
        try:
            response = await self._transport.handle_async_request(request)
            try:
                await response.aread()
                return response
            finally:
                await response.aclose()
        except httpx.HTTPError:
            raise ServerError("Direct Post request failed. Outcome unknown.") from None

    async def creator_info(self) -> dict[str, Any]:
        return _data(await self._send(self._api("creator_info/query/", {})))

    async def publish_video(self, path: str | Path, *, post: VideoPost) -> str:
        """Return the publish_id after all chunks have been accepted."""
        stream = await asyncio.to_thread(open, path, "rb")
        try:
            video = await asyncio.to_thread(_Video, stream)
            payload = video.payload(post, await self.creator_info())
            video.start(_data(await self._send(self._api("video/init/", payload))))
            for index in range(video.count):
                try:
                    request = await asyncio.to_thread(video.chunk, index)
                    response = await self._send(request)
                except (TikTokError, OSError):
                    raise VideoTransferError(video.job) from None
                video.confirm(index, response)
            return video.job
        finally:
            await asyncio.to_thread(stream.close)

    async def get_status(self, publish_id: str) -> PostStatus:
        request = self._api("status/fetch/", {"publish_id": _check_job(publish_id)})
        return _status(_data(await self._send(request)))
