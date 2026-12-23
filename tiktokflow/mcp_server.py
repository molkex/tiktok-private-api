"""Optional stdio MCP server for tiktok-private-api (`pip install "tiktok-private-api[mcp]"`)."""
from __future__ import annotations

import sys
from typing import Any

from .cli import (
    _error_payload,
    fetch_comments,
    fetch_creator_posts,
    fetch_feed,
    fetch_hashtag,
    fetch_managed_comments,
    fetch_managed_profile,
    fetch_managed_transcript,
    fetch_managed_video_detail,
    fetch_music,
    fetch_quota,
    fetch_search,
    fetch_transcript,
    fetch_trending,
    fetch_user,
    fetch_user_posts,
    fetch_video,
)
from .errors import TikTokError


def get_user(
    username: str = "",
    sec_user_id: str = "",
    user_id: str = "",
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch a TikTok user profile by username, sec_user_id, or user_id."""
    try:
        return fetch_user(
            username,
            sec_user_id=sec_user_id,
            user_id=user_id,
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def get_video(
    aweme_id: str,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch TikTok video details and engagement stats by aweme_id."""
    try:
        return fetch_video(
            aweme_id,
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def search_videos(
    query: str,
    count: int = 10,
    offset: int = 0,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Search TikTok videos/users by keyword."""
    try:
        return fetch_search(
            query,
            count=count,
            offset=offset,
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def get_feed(
    count: int = 10,
    pull_type: int = 0,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch TikTok For You feed items."""
    try:
        return fetch_feed(
            count=count,
            pull_type=pull_type,
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def get_user_posts(
    username: str = "",
    sec_user_id: str = "",
    count: int = 10,
    cursor: int = 0,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch public posts for a TikTok creator by username or sec_user_id."""
    try:
        return fetch_user_posts(
            username,
            sec_user_id=sec_user_id,
            count=count,
            max_cursor=cursor,
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def get_comments(
    aweme_id: str,
    cursor: int = 0,
    count: int = 20,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch comments on a TikTok video by aweme_id."""
    try:
        return fetch_comments(
            aweme_id,
            cursor=cursor,
            count=count,
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def creator_posts(
    sec_user_id: str,
    max_cursor: int = 0,
    count: int = 20,
    max_pages: int = 1,
) -> dict[str, Any]:
    """Fetch a TikTok creator's posts via managed read (all plans incl. Free; 2 quota units/page)."""
    try:
        return fetch_creator_posts(
            sec_user_id,
            max_cursor=max_cursor,
            count=count,
            max_pages=max_pages,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def managed_profile(
    username: str = "",
    sec_user_id: str = "",
) -> dict[str, Any]:
    """Fetch a TikTok user profile via managed read (all plans incl. Free; 1 quota unit).

    Provide `username` (with or without a leading `@`) and/or `sec_user_id`.
    Costs 1 quota unit on a successful read; failed reads are not charged.
    Returns `{user, cost}` or an error payload on failure.
    """
    try:
        return fetch_managed_profile(username, sec_user_id=sec_user_id)
    except TikTokError as exc:
        return _error_payload(exc)


def managed_comments(
    aweme_id: str,
    cursor: int = 0,
    count: int = 20,
    limit: int = 20,
    max_pages: int = 1,
) -> dict[str, Any]:
    """Fetch TikTok video comments via managed read (all plans incl. Free; 2 quota units/page).

    `cursor` is the starting cursor, `count` the page size (1-50), `limit` the
    maximum total comments, and `max_pages` the maximum pages fetched. With
    `max_pages=1` (default) one page is fetched with comments(); with
    `max_pages>1` pages are aggregated via iter_comments up to `limit` comments
    and `max_pages` pages (raise `limit` above `count` to fetch multiple pages).
    Each fetched page costs 2 quota units. Returns
    `{aweme_id, comments, cursor, has_more, cost, pages}` or an error payload.
    """
    try:
        return fetch_managed_comments(
            aweme_id,
            cursor=cursor,
            count=count,
            limit=limit,
            max_pages=max_pages,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def managed_video_detail(aweme_id: str) -> dict[str, Any]:
    """Fetch full TikTok video detail via managed read (all plans incl. Free and paid; 1 quota unit).

    ``aweme_id`` is the numeric video aweme_id. Uses ``RemoteSigner.video_detail``
    (``GET /v1/data/video_detail``); costs 1 quota unit on a successful read,
    and failed reads are not charged. Returns the server payload as-is
    (``aweme_id``, ``desc``, ``create_time``, ``author``, ``video``,
    ``statistics``, ``music``, ``text_extra``, ``source``, ``cost``) or an
    error payload on failure.
    """
    try:
        return fetch_managed_video_detail(aweme_id)
    except TikTokError as exc:
        return _error_payload(exc)


def managed_transcript(aweme_id: str, lang: str = "") -> dict[str, Any]:
    """Fetch parsed WebVTT subtitles/transcript via managed read (all plans incl. Free and paid; 1 quota unit).

    ``aweme_id`` is the numeric video aweme_id; optional ``lang`` (e.g.
    ``eng-US``) is sent only when non-empty, otherwise the server auto-selects.
    Uses ``RemoteSigner.transcript`` (``GET /v1/data/transcript``); costs 1 quota
    unit on a successful read, and failed reads are not charged (a video without
    captions returns a valid empty transcript and still costs 1 unit). Returns
    the server payload as-is (``aweme_id``, ``language``, ``format``, ``cues``,
    ``text``, ``tracks``, ``webvtt``, ``source``, ``cost``) or an error payload.
    """
    try:
        return fetch_managed_transcript(aweme_id, lang=lang)
    except TikTokError as exc:
        return _error_payload(exc)


def get_quota() -> dict[str, Any]:
    """Check the active TIKTOKFLOW_API_KEY plan, monthly limit, remaining quota, and reset timestamp."""
    try:
        return fetch_quota()
    except TikTokError as exc:
        return _error_payload(exc)


def get_transcript(
    aweme_id: str,
    lang: str = "",
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch and parse WebVTT subtitles/transcript for a TikTok video by aweme_id."""
    try:
        return fetch_transcript(
            aweme_id,
            lang=lang,
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def get_trending(
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch trending categories and hot music."""
    try:
        return fetch_trending(
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def get_music(
    music_id: str,
    count: int = 20,
    cursor: int = 0,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch TikTok music track details and videos using that music."""
    try:
        return fetch_music(
            music_id,
            count=count,
            cursor=cursor,
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def get_hashtag(
    hashtag: str,
    count: int = 10,
    cursor: int = 0,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch TikTok hashtag/challenge details and videos."""
    try:
        return fetch_hashtag(
            hashtag,
            count=count,
            cursor=cursor,
            platform=platform,
            region=region,
            proxy=proxy,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def build_mcp_server(*, name: str = "tiktokflow") -> Any:
    """Create and register tools on a FastMCP server instance."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise ImportError(
            'MCP server requires the optional "mcp" package. '
            'Install it with: pip install "tiktok-private-api[mcp]"'
        ) from exc

    server = FastMCP(name)
    for fn in (
        get_user,
        get_video,
        search_videos,
        get_feed,
        get_user_posts,
        get_comments,
        get_transcript,
        get_trending,
        get_music,
        get_hashtag,
        get_quota,
        creator_posts,
        managed_profile,
        managed_comments,
        managed_video_detail,
        managed_transcript,
    ):
        server.tool()(fn)
    return server


def main() -> int:
    try:
        server = build_mcp_server()
    except ImportError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
