"""Asynchronous wrapper around `WebClient` using `asyncio.to_thread`."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, AsyncIterator

from ..core.audit import AuditIssue
from ..profiles.web import WebDeviceContext
from .client import WebClient
from .signer import WebSigner


class AsyncWebClient:
    """Async counterpart to `WebClient` supporting all read, write, and media helpers."""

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
        client: WebClient | None = None,
    ) -> None:
        self._sync = client if client is not None else WebClient(
            variant=variant,
            region=region,
            language=language,
            locale=locale,
            timezone=timezone,
            user_agent=user_agent,
            proxy=proxy,
            proxies=proxies,
            session=session,
            timeout=timeout,
            auto_geo=auto_geo,
            strict_audit=strict_audit,
            raise_on_block=raise_on_block,
            web_signer=web_signer,
            device_context=device_context,
        )

    @property
    def profile(self) -> Any:
        return self._sync.profile

    @property
    def session(self) -> Any:
        return self._sync.session

    @property
    def region(self) -> str:
        return self._sync.region

    @property
    def region_profile(self) -> Any:
        return self._sync.region_profile

    @property
    def device_context(self) -> WebDeviceContext:
        return self._sync.device_context

    @property
    def web_signer(self) -> Any:
        return self._sync.web_signer

    @property
    def geo_probe(self) -> Any:
        return self._sync.geo_probe

    @property
    def raise_on_block(self) -> bool:
        return self._sync.raise_on_block

    @raise_on_block.setter
    def raise_on_block(self, value: bool) -> None:
        self._sync.raise_on_block = bool(value)

    @property
    def last_block_reason(self) -> str | None:
        return self._sync.last_block_reason

    @staticmethod
    def extract_universal_data(html: str) -> dict[str, Any]:
        return WebClient.extract_universal_data(html)

    def headers(self) -> dict[str, str]:
        return self._sync.headers()

    def audit(self) -> list[AuditIssue]:
        return self._sync.audit()

    async def fetch_page(self, url: str) -> str:
        return await asyncio.to_thread(self._sync.fetch_page, url)

    async def device_register(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.device_register)

    async def ri_report(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.ri_report, payload)

    async def store_region(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.store_region)

    async def qr_get(self, *, aid: str = "1459") -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.qr_get, aid=aid)

    async def qr_check(self, token: str, *, aid: str = "1459") -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.qr_check, token, aid=aid)

    async def user_self(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.user_self)

    async def like_video(self, aweme_id: str, *, unlike: bool = False) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.like_video, aweme_id, unlike=unlike)

    async def follow_user(self, user_id: str, sec_uid: str, *, unfollow: bool = False) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.follow_user, user_id, sec_uid, unfollow=unfollow)

    async def publish_comment(self, aweme_id: str, text: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.publish_comment, aweme_id, text)

    async def video_detail(self, aweme_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._sync.video_detail, aweme_id)

    async def user_profile(self, unique_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._sync.user_profile, unique_id)

    async def user_posts(self, unique_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._sync.user_posts, unique_id)

    async def comments(
        self,
        aweme_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        use_session: bool = False,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._sync.comments, aweme_id, cursor=cursor, count=count, use_session=use_session,
        )

    async def comment_replies(
        self,
        aweme_id: str,
        comment_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        use_session: bool = False,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._sync.comment_replies,
            aweme_id,
            comment_id,
            cursor=cursor,
            count=count,
            use_session=use_session,
        )

    async def followers(
        self,
        sec_uid: str,
        *,
        count: int = 30,
        min_cursor: int = 0,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._sync.followers, sec_uid, count=count, min_cursor=min_cursor,
        )

    async def following(
        self,
        sec_uid: str,
        *,
        count: int = 30,
        min_cursor: int = 0,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._sync.following, sec_uid, count=count, min_cursor=min_cursor,
        )

    async def search_videos(
        self,
        keyword: str,
        *,
        count: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.search_videos, keyword, count=count, offset=offset)

    async def hashtag_info(self, hashtag: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._sync.hashtag_info, hashtag)

    async def music_info(self, music_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._sync.music_info, music_id)

    async def transcript(self, aweme_id: str, *, lang: str = "") -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.transcript, aweme_id, lang=lang)

    async def download_video(self, aweme_id: str, dest: str | Path | None = None) -> bytes | Path:
        return await asyncio.to_thread(self._sync.download_video, aweme_id, dest)

    async def iter_user_posts(
        self,
        username: str,
        *,
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 5,
    ) -> AsyncIterator[dict[str, Any]]:
        items = await asyncio.to_thread(
            lambda: list(self._sync.iter_user_posts(username, count=count, limit=limit, max_pages=max_pages))
        )
        for item in items:
            yield item

    async def close(self) -> None:
        await asyncio.to_thread(self._sync.close)

    async def __aenter__(self) -> "AsyncWebClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()
