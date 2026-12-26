"""Command-line interface for tiktok-private-api (JSON stdout)."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Sequence

from . import DEFAULT_SIGNING_SERVER, SIGNING_SERVER_ENV, TikTokAPI
from .errors import (
    AuthError,
    InvalidRequest,
    ManagedReadUnavailableError,
    QuotaExceededError,
    ServerError,
    TikTokError,
)
from .api.direct_post import DirectPostAPI, VideoPost, VideoTransferError
from .api.direct_post_oauth import (
    OAuthTokenStore,
    resolve_accounts_file,
    resolve_direct_post_token as _resolve_oauth_token,
)
from .transport.signer import RemoteSigner

DIRECT_POST_PRIVACY_LEVELS = (
    "PUBLIC_TO_EVERYONE",
    "MUTUAL_FOLLOW_FRIENDS",
    "FOLLOWER_OF_CREATOR",
    "SELF_ONLY",
)


def _resolve_auth(api_key: str = "", signing_server: str = "") -> tuple[str, str]:
    key = (api_key or os.environ.get("TIKTOKFLOW_API_KEY") or "").strip()
    server = (
        signing_server
        or os.environ.get(SIGNING_SERVER_ENV)
        or DEFAULT_SIGNING_SERVER
    ).strip()
    return key, server


def _open_client(
    *,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> Any:
    key, server = _resolve_auth(api_key, signing_server)
    if platform != "web" and not key:
        raise AuthError(
            "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY "
            "(get a free key via @tiktok_private_api_bot).",
            http_status=401,
        )
    kwargs: dict[str, Any] = {
        "api_key": key,
        "signing_server": server,
        "platform": platform,
    }
    if proxy:
        kwargs["proxy"] = proxy
    if region:
        kwargs["region"] = region
    return TikTokAPI(**kwargs)


def fetch_user(
    username: str = "",
    *,
    sec_user_id: str = "",
    user_id: str = "",
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        if platform == "web":
            if not username:
                raise InvalidRequest("web platform user lookup requires username")
            return client.user_profile(username) or {}
        return client.user.info(
            username=username,
            sec_user_id=sec_user_id,
            user_id=user_id,
        )


def fetch_video(
    aweme_id: str,
    *,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        if platform == "web":
            return client.video_detail(aweme_id) or {}
        return client.video.detail(aweme_id)


def fetch_search(
    keyword: str,
    *,
    count: int = 10,
    offset: int = 0,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    if platform == "web":
        raise InvalidRequest("search requires platform='android' or 'ios'")
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        return client.search.general(keyword, count=count, offset=offset)


def fetch_feed(
    *,
    count: int = 10,
    pull_type: int = 0,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    if platform == "web":
        raise InvalidRequest("feed requires platform='android' or 'ios'")
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        return client.feed.for_you(count=count, pull_type=pull_type)


def fetch_user_posts(
    username: str = "",
    *,
    sec_user_id: str = "",
    count: int = 10,
    max_cursor: int = 0,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    if not (username or sec_user_id):
        raise InvalidRequest("Provide username or --sec-uid")
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        if platform == "web":
            if not username:
                from .web.scraper import user_posts_web
                return user_posts_web(sec_user_id, cursor=max_cursor, count=count, proxy=proxy or None) or {}
            res = client.user_posts(username) or {}
            if res.get("aweme_list") and count > 0:
                res = {**res, "aweme_list": res["aweme_list"][:count]}
            return res
        return client.video.public_posts(
            username,
            sec_user_id=sec_user_id,
            count=count,
            max_cursor=max_cursor,
        ) or {}


def fetch_comments(
    aweme_id: str,
    *,
    cursor: int = 0,
    count: int = 20,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        if platform == "web":
            from .web.scraper import comments_web
            return comments_web(aweme_id, cursor=cursor, count=count, proxy=proxy or None) or {}
        return client.comment.list(aweme_id, cursor=cursor, count=count)


def fetch_creator_posts(
    sec_user_id: str,
    *,
    max_cursor: int = 0,
    count: int = 20,
    max_pages: int = 1,
    api_key: str = "",
    signing_server: str = "",
) -> dict[str, Any]:
    """Fetch a creator's posts via ``GET /v1/data/creator_posts`` (all plans incl. Free).

    Costs 2 quota units per fetched page. With ``max_pages=1`` the server page
    is returned as-is; multiple pages are aggregated into ``aweme_list`` with
    ``pages``/``page_count``/total ``cost``.
    """
    key, server = _resolve_auth(api_key, signing_server)
    if not key:
        raise AuthError(
            "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY "
            "(get a free key via @tiktok_private_api_bot).",
            http_status=401,
        )
    sec = sec_user_id.strip() if isinstance(sec_user_id, str) else ""
    if not sec:
        raise InvalidRequest("Provide a sec_user_id or @handle")
    if sec.startswith("@"):
        from .web import WebClient

        profile = WebClient().user_profile(sec)
        resolved = str(((profile or {}).get("user") or {}).get("sec_uid") or "").strip()
        if not resolved:
            raise InvalidRequest(f"Could not resolve TikTok handle {sec!r} to a sec_user_id")
        sec = resolved
    if isinstance(max_pages, bool) or not isinstance(max_pages, int):
        raise InvalidRequest("--max-pages must be an integer >= 1")
    if max_pages < 1:
        raise InvalidRequest("--max-pages must be >= 1")

    with RemoteSigner(server, key) as signer:
        pages: list[dict[str, Any]] = []
        items: list[Any] = []
        cursor = max_cursor
        page_cursor = max_cursor
        has_more = False
        total_cost = 0
        for page_idx in range(max_pages):
            page = signer.creator_posts(sec, max_cursor=cursor, count=count)
            if page_idx == 0 and max_pages == 1:
                return page
            pages.append(page)
            page_items = page.get("aweme_list")
            if isinstance(page_items, list):
                items.extend(page_items)
            raw_cost = page.get("cost")
            if isinstance(raw_cost, int) and not isinstance(raw_cost, bool):
                total_cost += raw_cost
            raw_cursor = page.get("max_cursor")
            try:
                next_cursor = int(raw_cursor) if raw_cursor is not None else None
            except (TypeError, ValueError):
                next_cursor = None
            page_cursor = next_cursor if next_cursor is not None else cursor
            raw_more = page.get("has_more")
            has_more = raw_more not in (None, False, 0, "0", "", "false", "False")
            if not has_more or next_cursor is None or next_cursor == cursor:
                break
            cursor = next_cursor
        return {
            "sec_user_id": sec,
            "aweme_list": items,
            "has_more": 1 if has_more else 0,
            "max_cursor": page_cursor,
            "cost": total_cost,
            "page_count": len(pages),
            "pages": pages,
        }


def _validate_managed_pagination_args(
    *,
    max_pages: int | None,
    max_items: int | None = None,
    min_max_pages: int = 0,
) -> None:
    if max_pages is not None:
        if isinstance(max_pages, bool) or not isinstance(max_pages, int):
            raise InvalidRequest(f"--max-pages must be an integer >= {min_max_pages}")
        if max_pages < min_max_pages:
            raise InvalidRequest(f"--max-pages must be >= {min_max_pages}")
    if max_items is not None:
        if isinstance(max_items, bool) or not isinstance(max_items, int):
            raise InvalidRequest("--max-items must be an integer >= 0")
        if max_items < 0:
            raise InvalidRequest("--max-items must be >= 0")


def fetch_all_creator_posts(
    sec_user_id: str,
    *,
    max_cursor: int = 0,
    count: int = 20,
    max_pages: int | None = 50,
    max_items: int | None = None,
    api_key: str = "",
    signing_server: str = "",
) -> dict[str, Any]:
    """Fetch creator posts across pages via ``RemoteSigner.all_creator_posts``.

    Accepts a ``sec_user_id`` (``MS4wLjAB...``) or a TikTok ``@handle``/username
    (resolved via managed ``GET /v1/data/user_profile`` before fetching posts:
    1 quota unit for handle resolution + 2 quota units per fetched page).
    Returns ``{identifier, aweme_list, post_count}``.
    """
    key, server = _resolve_auth(api_key, signing_server)
    if not key:
        raise AuthError(
            "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY "
            "(get a free key via @tiktok_private_api_bot).",
            http_status=401,
        )
    ident = sec_user_id.strip() if isinstance(sec_user_id, str) else ""
    if not ident:
        raise InvalidRequest("Provide a sec_user_id or @handle")
    _validate_managed_pagination_args(
        max_pages=max_pages, max_items=max_items, min_max_pages=0,
    )
    with RemoteSigner(server, key) as signer:
        posts = signer.all_creator_posts(
            ident,
            max_pages=max_pages,
            count=count,
            max_items=max_items,
            max_cursor=max_cursor,
        )
    return {
        "identifier": ident,
        "aweme_list": posts,
        "post_count": len(posts),
    }


def fetch_full_profile(
    identifier: str,
    *,
    max_pages: int | None = 50,
    count: int = 20,
    max_items: int | None = None,
    max_cursor: int = 0,
    raw_profile: bool = False,
    api_key: str = "",
    signing_server: str = "",
) -> dict[str, Any]:
    """Fetch a creator's profile and paginated posts via ``RemoteSigner.full_profile_with_posts``.

    Available on all plans including Free; costs 1 quota unit for the profile
    call plus 2 quota units per fetched posts page. Accepts a ``@handle``,
    username, or ``sec_user_id`` (``MS4wLjAB...``) and returns
    ``{user, sec_user_id, posts, post_count, pages_fetched, has_more,
    next_cursor, cost}``.
    """
    key, server = _resolve_auth(api_key, signing_server)
    if not key:
        raise AuthError(
            "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY "
            "(get a free key via @tiktok_private_api_bot).",
            http_status=401,
        )
    ident = identifier.strip() if isinstance(identifier, str) else ""
    if not ident:
        raise InvalidRequest("Provide a TikTok @handle, username, or sec_user_id")
    _validate_managed_pagination_args(
        max_pages=max_pages, max_items=max_items, min_max_pages=0,
    )
    with RemoteSigner(server, key) as signer:
        return signer.full_profile_with_posts(
            ident,
            max_pages=max_pages,
            count=count,
            max_items=max_items,
            max_cursor=max_cursor,
            raw_profile=raw_profile,
        )


def _managed_int_or(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _managed_has_more(value: Any) -> bool:
    return value not in (None, False, 0, "0", "", "false", "False")


def fetch_managed_profile(
    identifier: str = "",
    *,
    sec_user_id: str = "",
    api_key: str = "",
    signing_server: str = "",
) -> dict[str, Any]:
    """Fetch a profile via managed `GET /v1/data/user_profile`.

    Available on all plans including Free; costs 1 quota unit per successful
    call. `identifier` may be a `@handle`/username or a `sec_user_id`
    (`MS4w...`); `sec_user_id` can also be passed explicitly and combined
    with a username. Returns the normalized `{user, cost}` payload.
    """
    key, server = _resolve_auth(api_key, signing_server)
    if not key:
        raise AuthError(
            "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY "
            "(get a free key via @tiktok_private_api_bot).",
            http_status=401,
        )
    ident = identifier.strip() if isinstance(identifier, str) else ""
    sec = sec_user_id.strip() if isinstance(sec_user_id, str) else ""
    username = ""
    if ident.startswith("@"):
        username = ident.lstrip("@").strip()
    elif ident:
        if ident.startswith("MS4w"):
            if sec and sec != ident:
                raise InvalidRequest(
                    "Provide the sec_user_id either positionally or via --sec-user-id, not both"
                )
            sec = ident
        else:
            username = ident
    if not username and not sec:
        raise InvalidRequest("Provide a TikTok username/@handle or --sec-user-id")
    with RemoteSigner(server, key) as signer:
        return signer.user_profile(username=username, sec_user_id=sec)


def _collect_managed_comments(
    signer: Any,
    aweme_id: str,
    *,
    cursor: int,
    count: int,
    limit: int,
    max_pages: int,
) -> tuple[list[Any], list[tuple[int, dict[str, Any]]]]:
    """Iterate `iter_comments` while recording each fetched page and its cursor."""
    pages: list[tuple[int, dict[str, Any]]] = []
    original_comments = signer.comments

    def _recording_comments(*args: Any, **kwargs: Any) -> Any:
        page = original_comments(*args, **kwargs)
        start = kwargs.get("cursor")
        if start is None:
            start = args[1] if len(args) > 1 else cursor
        start_cursor = _managed_int_or(start, cursor)
        if isinstance(page, dict):
            pages.append((start_cursor, page))
        return page

    signer.comments = _recording_comments
    try:
        items = list(
            signer.iter_comments(
                aweme_id,
                max_pages=max_pages,
                count=count,
                limit=limit,
                cursor=cursor,
            )
        )
    finally:
        signer.comments = original_comments
    return items, pages


def fetch_managed_comments(
    aweme_id: str,
    *,
    cursor: int = 0,
    count: int = 20,
    limit: int = 20,
    max_pages: int = 1,
    api_key: str = "",
    signing_server: str = "",
) -> dict[str, Any]:
    """Fetch comments via managed `GET /v1/data/comments` (Free+paid, 2 units/page).

    With `max_pages=1` (default) one page is fetched with `RemoteSigner.comments`;
    the returned `comments` list is truncated to `limit` items while `cursor`,
    `has_more` and `cost` keep the server page values. With `max_pages > 1`
    pages are aggregated via `RemoteSigner.iter_comments` until `limit` comments
    or `max_pages` pages are reached (raise `limit` above `count` to read more
    than one page). Every fetched page costs 2 quota units. Returns
    `{aweme_id, comments, cursor, has_more, cost, pages}` where `pages` is the
    number of pages fetched.
    """
    key, server = _resolve_auth(api_key, signing_server)
    if not key:
        raise AuthError(
            "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY "
            "(get a free key via @tiktok_private_api_bot).",
            http_status=401,
        )
    aweme = aweme_id.strip() if isinstance(aweme_id, str) else ""
    if not aweme:
        raise InvalidRequest("aweme_id is required")
    if isinstance(max_pages, bool) or not isinstance(max_pages, int):
        raise InvalidRequest("--max-pages must be an integer >= 1")
    if max_pages < 1:
        raise InvalidRequest("--max-pages must be >= 1")
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise InvalidRequest("--limit must be an integer >= 1")
    if limit < 1:
        raise InvalidRequest("--limit must be >= 1")

    with RemoteSigner(server, key) as signer:
        if max_pages == 1:
            page = signer.comments(aweme, cursor=cursor, count=count)
            page_dict = page if isinstance(page, dict) else {}
            raw_items = page_dict.get("comments")
            comments = list(raw_items) if isinstance(raw_items, list) else []
            if len(comments) > limit:
                comments = comments[:limit]
            raw_cost = page_dict.get("cost")
            out: dict[str, Any] = {"aweme_id": aweme}
            out.update(page_dict)
            out["aweme_id"] = aweme
            out["comments"] = comments
            out["cursor"] = _managed_int_or(page_dict.get("cursor"), cursor)
            out["has_more"] = 1 if _managed_has_more(page_dict.get("has_more")) else 0
            out["cost"] = (
                raw_cost
                if isinstance(raw_cost, int) and not isinstance(raw_cost, bool)
                else 2
            )
            out["pages"] = 1
            return out

        items, seen = _collect_managed_comments(
            signer,
            aweme,
            cursor=cursor,
            count=count,
            limit=limit,
            max_pages=max_pages,
        )
        comments = items[:limit] if len(items) > limit else items
        if seen:
            start_cursor, last_page = seen[-1]
            next_cursor = _managed_int_or(last_page.get("cursor"), start_cursor)
            last_items = last_page.get("comments")
            has_more = (
                _managed_has_more(last_page.get("has_more"))
                and next_cursor != start_cursor
                and isinstance(last_items, list)
                and bool(last_items)
            )
            total_cost = 0
            for _, page in seen:
                raw_cost = page.get("cost")
                if isinstance(raw_cost, int) and not isinstance(raw_cost, bool):
                    total_cost += raw_cost
                else:
                    total_cost += 2
            page_count = len(seen)
        else:
            # Fallback for custom/mocked signers whose iter_comments does not call comments().
            next_cursor = _managed_int_or(cursor, 0)
            has_more = False
            page_count = (len(comments) + count - 1) // count if comments else 0
            total_cost = 2 * page_count
        return {
            "aweme_id": aweme,
            "comments": comments,
            "cursor": next_cursor,
            "has_more": 1 if has_more else 0,
            "cost": total_cost,
            "pages": page_count,
        }


def _managed_aweme_id(aweme_id: Any) -> str:
    if isinstance(aweme_id, bool):
        raise InvalidRequest("aweme_id must be a non-empty string or integer")
    if isinstance(aweme_id, int):
        value = str(aweme_id).strip()
    elif isinstance(aweme_id, str):
        value = aweme_id.strip()
    else:
        raise InvalidRequest("aweme_id must be a non-empty string or integer")
    if not value:
        raise InvalidRequest("aweme_id is required")
    return value


def fetch_managed_video_detail(
    aweme_id: str,
    *,
    api_key: str = "",
    signing_server: str = "",
) -> dict[str, Any]:
    """Fetch full video detail via managed ``GET /v1/data/video_detail``.

    Available on all plans including Free and paid; costs 1 quota unit on a
    successful call (failed reads are not charged). Returns the server JSON
    payload as-is: ``{aweme_id, desc, create_time, author, video, statistics,
    music, text_extra, source, cost}``.
    """
    key, server = _resolve_auth(api_key, signing_server)
    if not key:
        raise AuthError(
            "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY "
            "(get a free key via @tiktok_private_api_bot).",
            http_status=401,
        )
    aweme = _managed_aweme_id(aweme_id)
    with RemoteSigner(server, key) as signer:
        return signer.video_detail(aweme)


def fetch_managed_transcript(
    aweme_id: str,
    *,
    lang: str = "",
    api_key: str = "",
    signing_server: str = "",
) -> dict[str, Any]:
    """Fetch parsed WebVTT transcript via managed ``GET /v1/data/transcript``.

    Available on all plans including Free and paid; costs 1 quota unit on a
    successful call (failed reads are not charged; a video without captions
    returns a valid empty transcript and still costs 1 unit). Optional ``lang``
    (e.g. ``eng-US``) is forwarded only when non-empty. Returns the server JSON
    payload as-is: ``{aweme_id, language, format, cues, text, tracks, webvtt,
    source, cost}``.
    """
    key, server = _resolve_auth(api_key, signing_server)
    if not key:
        raise AuthError(
            "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY "
            "(get a free key via @tiktok_private_api_bot).",
            http_status=401,
        )
    aweme = _managed_aweme_id(aweme_id)
    with RemoteSigner(server, key) as signer:
        return signer.transcript(aweme, lang=lang)


def fetch_transcript(
    aweme_id: str,
    *,
    lang: str = "",
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        if platform == "web":
            from .api.video import (
                _extract_caption_tracks,
                _parse_webvtt,
                _select_caption_track,
            )
            detail = client.video_detail(aweme_id) or {}
            tracks = _extract_caption_tracks(detail)
            selected = _select_caption_track(tracks, lang=lang)
            if selected is None:
                return {
                    "aweme_id": aweme_id,
                    "language": lang,
                    "format": "",
                    "cues": [],
                    "text": "",
                    "tracks": tracks,
                }
            raw_text = ""
            for url in selected.get("url_list") or ([selected["url"]] if selected.get("url") else []):
                status, _hdrs, text = client._send_raw("GET", url)
                if status == 200 and text:
                    raw_text = text
                    break
            cues = _parse_webvtt(raw_text) if raw_text else []
            return {
                "aweme_id": aweme_id,
                "language": selected.get("lang") or lang,
                "format": selected.get("format") or "webvtt",
                "cues": cues,
                "text": " ".join(c["text"] for c in cues if c.get("text")),
                "tracks": tracks,
            }
        return client.video.transcript(aweme_id, lang=lang)


def fetch_trending(
    *,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    if platform == "web":
        raise InvalidRequest("trending requires platform='android' or 'ios'")
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        categories = client.search.hot_list()
        hot_music: dict[str, Any] = {}
        try:
            hot_music = client.music.hot()
        except TikTokError:
            hot_music = {}
        out = dict(categories) if isinstance(categories, dict) else {"categories": categories}
        if isinstance(hot_music, dict) and hot_music.get("music_list"):
            out["music_list"] = hot_music["music_list"]
        return out


def fetch_music(
    music_id: str,
    *,
    count: int = 20,
    cursor: int = 0,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        if platform == "web":
            from .web.scraper import music_detail_web
            info = music_detail_web(music_id, proxy=proxy or None)
            return {"music_info": info} if info else {}
        detail = client.music.detail(music_id)
        videos = client.music.videos(music_id, cursor=cursor, count=count)
        out = dict(detail) if isinstance(detail, dict) else {}
        if isinstance(videos, dict) and "aweme_list" in videos:
            out["aweme_list"] = videos["aweme_list"]
            if "cursor" in videos:
                out["cursor"] = videos["cursor"]
            if "has_more" in videos:
                out["has_more"] = videos["has_more"]
        return out


def fetch_hashtag(
    name_or_id: str,
    *,
    count: int = 10,
    cursor: int = 0,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    if platform == "web":
        raise InvalidRequest("hashtag requires platform='android' or 'ios'")
    target = name_or_id.lstrip("#").strip()
    if not target:
        raise InvalidRequest("Provide a hashtag name or challenge_id")
    with _open_client(
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
    ) as client:
        if target.isdigit():
            detail = client.search.hashtag_detail(challenge_id=target)
        else:
            detail = client.search.hashtag_detail(challenge_name=target)
        ch_info = (detail or {}).get("ch_info") or {}
        cid = str(ch_info.get("cid") or (target if target.isdigit() else ""))
        out = dict(detail) if isinstance(detail, dict) else {}
        if cid:
            videos = client.search.hashtag_videos(cid, cursor=cursor, count=count)
            if isinstance(videos, dict) and "aweme_list" in videos:
                out["aweme_list"] = videos["aweme_list"]
                if "cursor" in videos:
                    out["cursor"] = videos["cursor"]
                if "has_more" in videos:
                    out["has_more"] = videos["has_more"]
        return out


def _call_shop(
    action: str,
    *,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
    call_kwargs: dict[str, Any],
) -> dict[str, Any]:
    if platform == "web":
        raise InvalidRequest("TikTok Shop endpoints require platform='android' or 'ios'")
    try:
        with _open_client(
            api_key=api_key,
            signing_server=signing_server,
            platform=platform,
            proxy=proxy,
            region=region,
        ) as client:
            shop = getattr(client, "shop", None)
            if shop is None:
                from .api.shop import ShopAPI

                shop = ShopAPI(client.transport)
            return getattr(shop, action)(**call_kwargs)
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc


def fetch_shop_search(
    keyword: str,
    *,
    cursor: int = 0,
    size: int = 20,
    sort_type: int = 0,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    """Search TikTok Shop products via ``ShopAPI.search_products``."""
    return _call_shop(
        "search_products",
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
        call_kwargs={
            "keyword": keyword,
            "cursor": cursor,
            "size": size,
            "sort_type": sort_type,
            "region": region or None,
        },
    )


def fetch_shop_product(
    product_id: str,
    *,
    source_type: int = 0,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    """Fetch TikTok Shop product detail (PDP) via ``ShopAPI.product_detail``."""
    return _call_shop(
        "product_detail",
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
        call_kwargs={
            "product_id": product_id,
            "source_type": source_type,
            "region": region or None,
        },
    )


def fetch_shop_reviews(
    product_id: str,
    *,
    cursor: int = 0,
    size: int = 20,
    sort_type: int = 1,
    filter_type: int = 0,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    """Fetch paginated TikTok Shop product reviews via ``ShopAPI.product_reviews``."""
    return _call_shop(
        "product_reviews",
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
        call_kwargs={
            "product_id": product_id,
            "cursor": cursor,
            "size": size,
            "sort_type": sort_type,
            "filter_type": filter_type,
            "region": region or None,
        },
    )


def fetch_shop_seller(
    seller_id: str,
    *,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    """Fetch TikTok Shop seller/storefront info via ``ShopAPI.seller_info``."""
    return _call_shop(
        "seller_info",
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
        call_kwargs={
            "seller_id": seller_id,
            "region": region or None,
        },
    )


def fetch_shop_seller_products(
    seller_id: str,
    *,
    cursor: int = 0,
    size: int = 20,
    sort_field: int = 0,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
) -> dict[str, Any]:
    """List paginated products for a TikTok Shop seller via ``ShopAPI.seller_products``."""
    return _call_shop(
        "seller_products",
        api_key=api_key,
        signing_server=signing_server,
        platform=platform,
        proxy=proxy,
        region=region,
        call_kwargs={
            "seller_id": seller_id,
            "cursor": cursor,
            "size": size,
            "sort_field": sort_field,
            "region": region or None,
        },
    )


def _resolve_direct_post_token(
    *,
    token_env: str = "TIKTOK_ACCESS_TOKEN",
    access_token_file: str = "",
    accounts_file: str = "",
    account: str = "",
) -> str:
    """Read the OAuth user token from a file/env or owner-only account store.

    The token value is never logged. When an accounts file/account is selected, an
    expired access token is refreshed with the stored refresh_token using the
    ``TIKTOK_CLIENT_KEY`` / ``TIKTOK_CLIENT_SECRET`` env vars (and the refreshed
    token is persisted back to the store).
    """
    return _resolve_oauth_token(
        token_env=token_env,
        access_token_file=access_token_file,
        accounts_file=accounts_file,
        account=account,
    )


def _open_direct_post(
    *,
    token_env: str = "TIKTOK_ACCESS_TOKEN",
    access_token_file: str = "",
    accounts_file: str = "",
    account: str = "",
    timeout: float = 60.0,
) -> DirectPostAPI:
    token = _resolve_direct_post_token(
        token_env=token_env,
        access_token_file=access_token_file,
        accounts_file=accounts_file,
        account=account,
    )
    if timeout <= 0:
        raise InvalidRequest("--timeout must be > 0")
    return DirectPostAPI(token, timeout=timeout)


def list_direct_post_accounts(
    *,
    accounts_file: str = "",
    now: float | None = None,
) -> dict[str, Any]:
    """List stored OAuth Direct Post accounts with masked tokens only."""
    path = resolve_accounts_file(accounts_file)
    if not path:
        raise InvalidRequest(
            "Missing accounts file: pass --accounts-file or set TIKTOK_DIRECT_POST_ACCOUNTS_FILE"
        )
    store = OAuthTokenStore(path)
    return {"accounts_file": str(store.path), "accounts": store.summary(now=now)}


def fetch_direct_post_creator_info(
    *,
    token_env: str = "TIKTOK_ACCESS_TOKEN",
    access_token_file: str = "",
    timeout: float = 60.0,
    account: str = "",
    accounts_file: str = "",
) -> dict[str, Any]:
    """Fetch the authorized creator's Direct Post info (privacy options, limits)."""
    with _open_direct_post(
        token_env=token_env,
        access_token_file=access_token_file,
        accounts_file=accounts_file,
        account=account,
        timeout=timeout,
    ) as api:
        return api.creator_info()


def fetch_direct_post_status(
    publish_id: str,
    *,
    token_env: str = "TIKTOK_ACCESS_TOKEN",
    access_token_file: str = "",
    timeout: float = 60.0,
    account: str = "",
    accounts_file: str = "",
) -> dict[str, Any]:
    """Fetch the current status for an existing Direct Post publish_id."""
    with _open_direct_post(
        token_env=token_env,
        access_token_file=access_token_file,
        accounts_file=accounts_file,
        account=account,
        timeout=timeout,
    ) as api:
        status = api.get_status(publish_id)
    return {
        "publish_id": publish_id,
        "status": status.status,
        "published": status.published,
        "public_post_ids": list(status.public_post_ids),
        "fail_reason": status.fail_reason,
    }


def publish_direct_post_video(
    video_path: str,
    *,
    title: str,
    privacy_level: str,
    duration_sec: float,
    consent: bool = False,
    creator_username: str = "",
    allow_comment: bool = False,
    allow_duet: bool = False,
    allow_stitch: bool = False,
    brand_content_toggle: bool = False,
    brand_organic_toggle: bool = False,
    is_aigc: bool = False,
    token_env: str = "TIKTOK_ACCESS_TOKEN",
    access_token_file: str = "",
    timeout: float = 60.0,
    account: str = "",
    accounts_file: str = "",
) -> dict[str, Any]:
    """Submit one creator-approved video via OAuth Direct Post and return its publish_id."""
    if consent is not True:
        raise InvalidRequest("Explicit creator consent is required")
    path = Path(video_path).expanduser()
    with _open_direct_post(
        token_env=token_env,
        access_token_file=access_token_file,
        accounts_file=accounts_file,
        account=account,
        timeout=timeout,
    ) as api:
        username = creator_username.strip() if isinstance(creator_username, str) else ""
        if not username:
            creator = api.creator_info()
            if not isinstance(creator, dict):
                raise ServerError("creator_info returned no data")
            username = str(creator.get("creator_username") or "").strip()
            if not username:
                raise InvalidRequest("creator_info did not include creator_username; pass --creator")
        post = VideoPost(
            creator_username=username,
            title=title,
            privacy_level=privacy_level,
            duration_sec=duration_sec,
            consent=consent,
            allow_comment=allow_comment,
            allow_duet=allow_duet,
            allow_stitch=allow_stitch,
            brand_content_toggle=brand_content_toggle,
            brand_organic_toggle=brand_organic_toggle,
            is_aigc=is_aigc,
        )
        try:
            publish_id = api.publish_video(path, post=post)
        except OSError:
            raise InvalidRequest(f"Could not read video file: {path}") from None
    return {
        "publish_id": publish_id,
        "creator_username": post.creator_username,
        "privacy_level": post.privacy_level,
        "duration_sec": post.duration_sec,
        "title": post.title,
    }


def fetch_quota(
    *,
    api_key: str = "",
    signing_server: str = "",
) -> dict[str, Any]:
    key, server = _resolve_auth(api_key, signing_server)
    if not key:
        raise AuthError(
            "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY "
            "(get a free key via @tiktok_private_api_bot).",
            http_status=401,
        )
    with RemoteSigner(server, key) as signer:
        data = signer.check_auth()
        out = dict(data) if isinstance(data, dict) else {}
        if signer.last_quota is not None:
            for k, v in signer.last_quota.to_dict().items():
                out.setdefault(k, v)
        out.setdefault("server", server)
        return out


MANAGED_READ_ROUTES = (
    "/v1/data/creator_posts",
    "/v1/data/user_profile",
    "/v1/data/comments",
)
_PRICING_COST_KEYS = {
    "/v1/data/creator_posts": "creator_posts_cost",
    "/v1/data/user_profile": "user_profile_cost",
    "/v1/data/comments": "comments_cost",
}


def _route_status_entry(
    route: str,
    *,
    in_openapi: bool | None,
    in_pricing: bool | None,
    cost: float | None,
) -> dict[str, Any]:
    if in_openapi is True or in_pricing is True:
        status = "advertised"
        advertised: bool | None = True
    elif in_openapi is False:
        status = "missing"
        advertised = False
    else:
        status = "unknown"
        advertised = None
    sources: list[str] = []
    if in_openapi is True:
        sources.append("openapi")
    if in_pricing is True:
        sources.append("pricing")
    return {
        "route": route,
        "status": status,
        "advertised": advertised,
        "openapi": in_openapi,
        "pricing": in_pricing,
        "cost": cost,
        "source": sources,
        "probed": False,
    }


def _unknown_data_routes() -> list[dict[str, Any]]:
    return [
        _route_status_entry(route, in_openapi=None, in_pricing=None, cost=None)
        for route in MANAGED_READ_ROUTES
    ]


def _signer_get_json(signer: Any, url: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Fetch a free JSON document through the signer's existing HTTP client."""
    client = getattr(signer, "_client", None)
    get = getattr(client, "get", None)
    if not callable(get):
        return None, {"ok": False, "http_status": None, "error": "HTTP client unavailable"}
    try:
        resp = get(url)
    except Exception as exc:
        return None, {"ok": False, "http_status": None, "error": type(exc).__name__}
    status = getattr(resp, "status_code", None)
    if not isinstance(status, int) or isinstance(status, bool):
        return None, {
            "ok": False,
            "http_status": None,
            "error": "unexpected response from HTTP client",
        }
    if status != 200:
        return None, {"ok": False, "http_status": status, "error": f"HTTP {status}"}
    try:
        data = resp.json()
    except Exception:
        return None, {"ok": False, "http_status": status, "error": "malformed JSON"}
    if not isinstance(data, dict):
        return None, {"ok": False, "http_status": status, "error": "unexpected JSON type"}
    return data, {"ok": True, "http_status": status}


def _pricing_cost(pricing: Any, route: str) -> float | None:
    if not isinstance(pricing, dict):
        return None
    key = _PRICING_COST_KEYS.get(route)
    if key is None:
        key = f"{route.rsplit('/', 1)[-1]}_cost"
    value = pricing.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _collect_data_routes(
    signer: Any, server: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Derive ``/v1/data/*`` route status from free docs only (never paid calls)."""
    base = (server or "").rstrip("/")
    openapi_data, openapi_doc = _signer_get_json(signer, f"{base}/openapi.json")
    pricing_data, pricing_doc = _signer_get_json(signer, f"{base}/pricing")

    openapi_paths: set[str] | None = None
    if openapi_data is not None:
        raw_paths = openapi_data.get("paths")
        if isinstance(raw_paths, dict):
            openapi_paths = {str(path) for path in raw_paths}
        else:
            openapi_doc = {
                "ok": False,
                "http_status": openapi_doc.get("http_status"),
                "error": "missing paths object",
            }
            openapi_data = None
    if pricing_data is not None and not pricing_data:
        pricing_doc = {
            "ok": False,
            "http_status": pricing_doc.get("http_status"),
            "error": "empty pricing response",
        }
        pricing_data = None

    routes: list[str] = list(MANAGED_READ_ROUTES)
    if openapi_paths is not None:
        routes.extend(
            sorted(
                path
                for path in openapi_paths
                if path.startswith("/v1/data/") and path not in routes
            )
        )

    entries: list[dict[str, Any]] = []
    for route in routes:
        in_openapi: bool | None = None
        if openapi_paths is not None:
            in_openapi = route in openapi_paths
        in_pricing: bool | None = None
        cost: int | float | None = None
        if pricing_data is not None:
            cost = _pricing_cost(pricing_data, route)
            in_pricing = cost is not None
        entries.append(
            _route_status_entry(
                route,
                in_openapi=in_openapi,
                in_pricing=in_pricing,
                cost=cost,
            )
        )

    docs = {
        "openapi": {"path": "/openapi.json", **openapi_doc},
        "pricing": {"path": "/pricing", **pricing_doc},
        "paid_routes_called": False,
    }
    return entries, docs


def _data_docs_hints(docs: dict[str, Any]) -> list[str]:
    openapi_doc = docs.get("openapi") if isinstance(docs, dict) else None
    pricing_doc = docs.get("pricing") if isinstance(docs, dict) else None
    openapi_ok = bool(openapi_doc.get("ok")) if isinstance(openapi_doc, dict) else False
    pricing_ok = bool(pricing_doc.get("ok")) if isinstance(pricing_doc, dict) else False
    if openapi_ok and pricing_ok:
        return []
    if not openapi_ok and not pricing_ok:
        return [
            (
                "Could not read /openapi.json or /pricing; /v1/data/* route status is unknown "
                "(these docs checks are free and spend no quota)."
            )
        ]
    if not openapi_ok:
        return [
            (
                "Could not read /openapi.json; /v1/data/* route status is based on /pricing only "
                "(free docs check, no quota spent)."
            )
        ]
    return [
        (
            "Could not read /pricing; /v1/data/* costs are unknown "
            "(free docs check, no quota spent)."
        )
    ]


def decode_live_frame(
    source: str = "-",
    *,
    is_hex: bool = False,
    room_id: str = "",
) -> dict[str, Any]:
    """Decode a Webcast ``PushFrame`` offline using pure Python (no API key or network).

    Reads raw binary bytes from ``source`` (file path or ``"-"`` for stdin), or
    decodes a hex string when ``is_hex=True`` (reading hex text from stdin when
    ``source`` is empty or ``"-"``).
    """
    from .api.live_ws import decode_frame_events

    if is_hex:
        raw_text = sys.stdin.read() if (not source or source == "-") else source
        cleaned = raw_text.strip()
        if cleaned.startswith(("0x", "0X")):
            cleaned = cleaned[2:]
        cleaned = "".join(cleaned.split())
        if not cleaned:
            raise InvalidRequest("Empty PushFrame hex input")
        try:
            raw_bytes = bytes.fromhex(cleaned)
        except ValueError as exc:
            raise InvalidRequest(f"Invalid hex PushFrame input: {exc}") from exc
    else:
        if not source or source == "-":
            raw_bytes = sys.stdin.buffer.read()
        else:
            path = Path(source)
            if not path.is_file():
                raise InvalidRequest(f"PushFrame file not found: {source}")
            raw_bytes = path.read_bytes()

    if not raw_bytes:
        raise InvalidRequest("Empty PushFrame input")

    try:
        frame, response, events = decode_frame_events(raw_bytes, default_room_id=room_id)
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc

    response_payload: dict[str, Any] | None = None
    if response is not None:
        response_payload = {
            "cursor": response.cursor,
            "fetch_interval": response.fetch_interval,
            "now": response.now,
            "internal_ext": response.internal_ext,
            "fetch_type": response.fetch_type,
            "heartbeat_duration": response.heartbeat_duration,
            "need_ack": response.need_ack,
            "push_server": response.push_server,
            "live_cursor": response.live_cursor,
            "history_no_more": response.history_no_more,
            "message_count": len(response.messages),
        }

    return {
        "frame": {
            "seq_id": frame.seq_id,
            "log_id": frame.log_id,
            "service": frame.service,
            "method": frame.method,
            "headers": dict(frame.headers),
            "payload_encoding": frame.payload_encoding,
            "payload_type": frame.payload_type,
            "payload_size": len(frame.payload),
        },
        "response": response_payload,
        "events": [asdict(ev) for ev in events],
    }


def run_doctor(
    *,
    api_key: str = "",
    signing_server: str = "",
    platform: str = "android",
    proxy: str = "",
    region: str = "",
    skip_live: bool = False,
) -> dict[str, Any]:
    """Run end-to-end API key, signing quota, and optional live read diagnostics.

    Managed-read route status comes only from the free ``GET /openapi.json`` and
    ``GET /pricing`` documents plus ``GET /v1/auth/check``. Doctor never calls
    paid ``/v1/data/*`` routes and never spends quota on them: ``data_routes``
    entries are ``advertised``/``missing``/``unknown`` and ``probed`` is always
    ``False``.
    """
    key, server = _resolve_auth(api_key, signing_server)
    checks: dict[str, Any] = {}
    hints: list[str] = []
    data_routes: list[dict[str, Any]] = _unknown_data_routes()
    data_docs: dict[str, Any] = {
        "openapi": {"path": "/openapi.json", "ok": False, "http_status": None, "error": "not checked"},
        "pricing": {"path": "/pricing", "ok": False, "http_status": None, "error": "not checked"},
        "paid_routes_called": False,
    }
    auth_latency_ms: float | None = None
    plan: Any = ""
    limit: Any = None
    remaining: Any = None
    reset_at: Any = ""

    if not key:
        checks["api_key"] = {"ok": False, "error": "missing"}
        hints.append(
            "Set TIKTOKFLOW_API_KEY or pass --api-key. Get a free key via @tiktok_private_api_bot (/key)."
        )
        return {
            "ok": False,
            "server": server,
            "platform": platform,
            "plan": plan,
            "limit": limit,
            "remaining": remaining,
            "reset_at": reset_at,
            "auth_latency_ms": auth_latency_ms,
            "data_routes": data_routes,
            "data_docs": data_docs,
            "checks": checks,
            "hints": hints,
            "_exit_code": 2,
        }

    checks["api_key"] = {"ok": True, "prefix": key[:8] + "..." if len(key) > 8 else "***"}
    auth_ok = False
    exit_code = 0
    try:
        with RemoteSigner(server, key) as signer:
            try:
                data_routes, data_docs = _collect_data_routes(signer, server)
            except Exception as exc:
                data_routes = _unknown_data_routes()
                data_docs = {
                    "openapi": {"path": "/openapi.json", "ok": False, "http_status": None, "error": type(exc).__name__},
                    "pricing": {"path": "/pricing", "ok": False, "http_status": None, "error": type(exc).__name__},
                    "paid_routes_called": False,
                }
            started = time.perf_counter()
            try:
                auth_data = signer.check_auth()
            except Exception:
                auth_latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
                raise
            auth_latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            quota_info = dict(auth_data) if isinstance(auth_data, dict) else {}
            if signer.last_quota is not None:
                for k, v in signer.last_quota.to_dict().items():
                    quota_info.setdefault(k, v)
        checks["auth"] = {
            "ok": True,
            "plan": quota_info.get("plan", ""),
            "limit": quota_info.get("limit"),
            "remaining": quota_info.get("remaining"),
            "reset_at": quota_info.get("reset_at", ""),
        }
        plan = quota_info.get("plan", "")
        limit = quota_info.get("limit")
        remaining = quota_info.get("remaining")
        reset_at = quota_info.get("reset_at", "")
        auth_ok = True
    except QuotaExceededError as exc:
        checks["auth"] = {
            "ok": False,
            "error": "QuotaExceededError",
            "plan": exc.plan,
            "limit": exc.limit,
            "remaining": exc.remaining,
            "reset_at": exc.reset_at,
            "upgrade_url": exc.upgrade_url,
        }
        plan = exc.plan
        limit = exc.limit
        remaining = exc.remaining
        reset_at = exc.reset_at
        hints.append(f"Monthly quota exhausted on plan {exc.plan or 'free'}. Upgrade via /upgrade in @tiktok_private_api_bot.")
        exit_code = 2
    except AuthError as exc:
        checks["auth"] = {"ok": False, "error": "AuthError", "message": str(exc)}
        hints.append("API key is invalid or revoked. Generate a fresh key with /key in @tiktok_private_api_bot.")
        exit_code = 2
    except Exception as exc:
        checks["auth"] = {"ok": False, "error": type(exc).__name__, "message": str(exc)}
        hints.append(f"Could not reach signing server {server}. Check network/DNS or TIKTOKFLOW_SIGNING_SERVER.")
        exit_code = 1

    hints.extend(_data_docs_hints(data_docs))

    if skip_live or not auth_ok:
        if skip_live and auth_ok:
            checks["feed"] = {"skipped": True}
            checks["profile"] = {"skipped": True}
        return {
            "ok": auth_ok,
            "server": server,
            "platform": platform,
            "plan": plan,
            "limit": limit,
            "remaining": remaining,
            "reset_at": reset_at,
            "auth_latency_ms": auth_latency_ms,
            "data_routes": data_routes,
            "data_docs": data_docs,
            "checks": checks,
            "hints": hints,
            "_exit_code": exit_code,
        }

    live_ok = True
    try:
        with _open_client(
            api_key=key,
            signing_server=server,
            platform=platform,
            proxy=proxy,
            region=region,
        ) as client:
            if platform == "web":
                checks["feed"] = {"skipped": True, "reason": "web platform has no mobile feed"}
            else:
                try:
                    feed_res = client.feed.for_you(count=1)
                    items = (feed_res or {}).get("aweme_list") or []
                    has_feed = bool(items)
                    checks["feed"] = {"ok": has_feed, "count": len(items)}
                    if not has_feed:
                        live_ok = False
                        hints.append("feed.for_you(count=1) returned 0 items. Try passing --proxy or --region US.")
                except Exception as exc:
                    live_ok = False
                    checks["feed"] = {"ok": False, "error": type(exc).__name__, "message": str(exc)}
                    hints.append("feed.for_you(count=1) failed. Check proxy connectivity or try --region US.")

            try:
                if platform == "web":
                    prof_res = client.user_profile("tiktok") or {}
                else:
                    prof_res = client.user.profile_other(username="tiktok")
                user_obj = (prof_res or {}).get("user") or {}
                has_prof = bool(user_obj.get("uid") or user_obj.get("unique_id"))
                checks["profile"] = {
                    "ok": has_prof,
                    "unique_id": user_obj.get("unique_id", ""),
                    "source": (prof_res or {}).get("_source", "mobile"),
                }
                if not has_prof:
                    live_ok = False
                    hints.append("user.profile_other(username='tiktok') returned empty data. Check proxy/network access to tiktok.com.")
            except Exception as exc:
                live_ok = False
                checks["profile"] = {"ok": False, "error": type(exc).__name__, "message": str(exc)}
                hints.append("user.profile_other(username='tiktok') failed. Check proxy/network access to tiktok.com.")
    except Exception as exc:
        live_ok = False
        checks["client"] = {"ok": False, "error": type(exc).__name__, "message": str(exc)}
        hints.append("Client initialization failed. Check --proxy URL and --region code.")

    return {
        "ok": auth_ok and live_ok,
        "server": server,
        "platform": platform,
        "plan": plan,
        "limit": limit,
        "remaining": remaining,
        "reset_at": reset_at,
        "auth_latency_ms": auth_latency_ms,
        "data_routes": data_routes,
        "data_docs": data_docs,
        "checks": checks,
        "hints": hints,
        "_exit_code": 0 if (auth_ok and live_ok) else 1,
    }


def _build_parser() -> argparse.ArgumentParser:
    def _add_common_flags(p: argparse.ArgumentParser, *, use_suppress: bool) -> None:
        d = argparse.SUPPRESS if use_suppress else ""
        p.add_argument("--api-key", default=d, help="Signing API key (or TIKTOKFLOW_API_KEY)")
        p.add_argument("--signing-server", default=d, help="Signing server URL (or TIKTOKFLOW_SIGNING_SERVER)")
        p.add_argument(
            "--platform",
            default=argparse.SUPPRESS if use_suppress else "android",
            choices=("android", "ios", "web"),
            help="Client platform",
        )
        p.add_argument("--proxy", default=d, help="HTTP/SOCKS5 proxy URL")
        p.add_argument("--region", default=d, help="ISO country code (e.g. US, GB, DE)")

    common_sub = argparse.ArgumentParser(add_help=False)
    _add_common_flags(common_sub, use_suppress=True)

    parser = argparse.ArgumentParser(
        prog="tiktokflow",
        description="CLI for tiktok-private-api (outputs JSON to stdout).",
    )
    _add_common_flags(parser, use_suppress=False)
    sub = parser.add_subparsers(dest="command", required=True)

    p_user = sub.add_parser("user", parents=[common_sub], help="Fetch a TikTok user profile")
    p_user.add_argument("username", nargs="?", default="", help="TikTok @username")
    p_user.add_argument("--sec-uid", default="", help="sec_user_id")
    p_user.add_argument("--user-id", default="", help="Numeric user_id")

    p_video = sub.add_parser("video", parents=[common_sub], help="Fetch TikTok video details")
    p_video.add_argument("aweme_id", help="Video aweme_id")

    p_search = sub.add_parser("search", parents=[common_sub], help="Search TikTok content")
    p_search.add_argument("query", help="Search keyword")
    p_search.add_argument("--count", type=int, default=10, help="Number of results")
    p_search.add_argument("--offset", type=int, default=0, help="Pagination offset")

    p_feed = sub.add_parser("feed", parents=[common_sub], help="Fetch For You feed")
    p_feed.add_argument("--count", type=int, default=10, help="Number of videos")
    p_feed.add_argument("--pull-type", type=int, default=0, help="Feed pull_type")

    p_uposts = sub.add_parser("user-posts", parents=[common_sub], help="Fetch a creator's public posts")
    p_uposts.add_argument("username", nargs="?", default="", help="TikTok @username")
    p_uposts.add_argument("--sec-uid", default="", help="sec_user_id")
    p_uposts.add_argument("--count", type=int, default=10, help="Max posts to return")
    p_uposts.add_argument("--cursor", type=int, default=0, help="Pagination cursor")

    p_cposts = sub.add_parser(
        "creator-posts",
        parents=[common_sub],
        help="Fetch a creator's posts via managed read (all plans incl. Free; 2 quota units/page)",
    )
    p_cposts.add_argument("sec_user_id", help="Creator sec_user_id (MS4wLjABAAAA...) or @handle")
    p_cposts.add_argument(
        "--all",
        dest="fetch_all",
        action="store_true",
        help=(
            "Paginate via RemoteSigner.all_creator_posts (resolves @handle via managed "
            "user_profile: 1 unit + 2 units/page; default --max-pages 50)"
        ),
    )
    p_cposts.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Maximum pages to fetch (default: 1, or 50 with --all; 0 allowed with --all)",
    )
    p_cposts.add_argument(
        "--max-items",
        type=int,
        default=None,
        help="Maximum total posts to return (requires --all)",
    )
    p_cposts.add_argument("--count", type=int, default=20, help="Posts per page (1-50, default: 20)")
    p_cposts.add_argument(
        "--cursor", "--max-cursor", dest="cursor", type=int, default=0, help="Pagination max_cursor",
    )

    p_fprofile = sub.add_parser(
        "full-profile",
        parents=[common_sub],
        help=(
            "Fetch a creator's profile and paginated posts via managed read "
            "(all plans incl. Free and paid; 1 unit + 2 units/page)"
        ),
        description=(
            "Fetch a TikTok creator profile together with paginated posts via "
            "RemoteSigner.full_profile_with_posts (all plans incl. Free and paid; "
            "1 quota unit for user_profile + 2 quota units per creator_posts page)."
        ),
    )
    p_fprofile.add_argument(
        "identifier",
        help="Creator @handle, username, or sec_user_id (MS4wLjABAAAA...)",
    )
    p_fprofile.add_argument(
        "--max-pages",
        type=int,
        default=50,
        help="Maximum post pages to fetch (default: 50; 0 = profile only)",
    )
    p_fprofile.add_argument(
        "--max-items",
        type=int,
        default=None,
        help="Maximum total posts to return",
    )
    p_fprofile.add_argument("--count", type=int, default=20, help="Posts per page (1-50, default: 20)")
    p_fprofile.add_argument(
        "--cursor", "--max-cursor", dest="cursor", type=int, default=0, help="Starting pagination max_cursor",
    )
    p_fprofile.add_argument(
        "--raw-profile",
        action="store_true",
        help="Keep raw unnormalized user_profile payload",
    )

    p_mprofile = sub.add_parser(
        "managed-profile",
        parents=[common_sub],
        help="Fetch a profile via managed read (all plans incl. Free and paid; 1 quota unit)",
        description=(
            "Fetch a TikTok profile via the managed read endpoint "
            "GET /v1/data/user_profile (all plans incl. Free and paid; "
            "1 quota unit per successful call)."
        ),
    )
    p_mprofile.add_argument(
        "identifier",
        nargs="?",
        default="",
        help="TikTok @handle, username, or sec_user_id (MS4w...)",
    )
    p_mprofile.add_argument(
        "--sec-user-id", default="", help="sec_user_id (MS4w...); may be combined with a username",
    )

    p_mcomments = sub.add_parser(
        "managed-comments",
        parents=[common_sub],
        help="Fetch comments via managed read (all plans incl. Free and paid; 2 quota units/page)",
        description=(
            "Fetch TikTok video comments via the managed read endpoint "
            "GET /v1/data/comments (all plans incl. Free and paid; "
            "2 quota units per fetched page). Single page uses comments(); "
            "--max-pages > 1 aggregates pages via iter_comments."
        ),
    )
    p_mcomments.add_argument("aweme_id", help="Video aweme_id")
    p_mcomments.add_argument("--cursor", type=int, default=0, help="Pagination cursor (default: 0)")
    p_mcomments.add_argument(
        "--count", type=int, default=20, help="Comments per page (1-50, default: 20)"
    )
    p_mcomments.add_argument(
        "--limit", type=int, default=20, help="Maximum total comments to return (default: 20)"
    )
    p_mcomments.add_argument(
        "--max-pages",
        type=int,
        default=1,
        help="Maximum pages to fetch (default: 1; >1 aggregates pages via iter_comments)",
    )

    p_mvideo = sub.add_parser(
        "managed-video-detail",
        parents=[common_sub],
        help="Fetch video detail via managed read (all plans incl. Free and paid; 1 quota unit)",
        description=(
            "Fetch full TikTok video detail via the managed read endpoint "
            "GET /v1/data/video_detail (all plans incl. Free and paid; "
            "1 quota unit per successful call). Returns the server payload "
            "with desc, create_time, author, video, statistics, music, "
            "text_extra, source and cost."
        ),
    )
    p_mvideo.add_argument("aweme_id", help="Video aweme_id")

    p_mtranscript = sub.add_parser(
        "managed-transcript",
        parents=[common_sub],
        help="Fetch WebVTT transcript via managed read (all plans incl. Free and paid; 1 quota unit)",
        description=(
            "Fetch parsed WebVTT subtitles/transcript via the managed read "
            "endpoint GET /v1/data/transcript (all plans incl. Free and paid; "
            "1 quota unit per successful call). Returns the server payload "
            "with webvtt, cues, text, tracks, language, format and cost."
        ),
    )
    p_mtranscript.add_argument("aweme_id", help="Video aweme_id")
    p_mtranscript.add_argument(
        "--lang", default="", help="Optional language code (e.g. eng-US); omitted = auto-select"
    )

    p_comments = sub.add_parser("comments", parents=[common_sub], help="Fetch comments for a video")
    p_comments.add_argument("aweme_id", help="Video aweme_id")
    p_comments.add_argument("--cursor", type=int, default=0, help="Pagination cursor")
    p_comments.add_argument("--count", type=int, default=20, help="Number of comments")

    p_transcript = sub.add_parser("transcript", parents=[common_sub], help="Fetch parsed WebVTT transcript for a video")
    p_transcript.add_argument("aweme_id", help="Video aweme_id")
    p_transcript.add_argument("--lang", default="", help="Preferred language code (e.g. eng-US)")

    sub.add_parser("trending", parents=[common_sub], help="Fetch trending categories and hot music")

    p_music = sub.add_parser("music", parents=[common_sub], help="Fetch music details and videos")
    p_music.add_argument("music_id", help="Music ID")
    p_music.add_argument("--cursor", type=int, default=0, help="Pagination cursor")
    p_music.add_argument("--count", type=int, default=20, help="Number of videos")

    p_hashtag = sub.add_parser("hashtag", parents=[common_sub], help="Fetch hashtag details and videos")
    p_hashtag.add_argument("hashtag", help="Hashtag name or numeric challenge ID")
    p_hashtag.add_argument("--cursor", type=int, default=0, help="Pagination cursor")
    p_hashtag.add_argument("--count", type=int, default=10, help="Number of videos")

    p_shop_search = sub.add_parser(
        "shop-search",
        parents=[common_sub],
        help="Search TikTok Shop products (region-dependent: US/UK/SEA)",
    )
    p_shop_search.add_argument("keyword", help="Product search keyword")
    p_shop_search.add_argument("--cursor", type=int, default=0, help="Pagination cursor (default: 0)")
    p_shop_search.add_argument("--size", type=int, default=20, help="Products per page (1-100, default: 20)")
    p_shop_search.add_argument("--sort-type", type=int, default=0, help="Sort type (default: 0)")

    p_shop_product = sub.add_parser(
        "shop-product",
        parents=[common_sub],
        help="Fetch TikTok Shop product detail (region-dependent: US/UK/SEA)",
    )
    p_shop_product.add_argument("product_id", help="TikTok Shop product ID")
    p_shop_product.add_argument("--source-type", type=int, default=0, help="Request source type (default: 0)")

    p_shop_reviews = sub.add_parser(
        "shop-reviews",
        parents=[common_sub],
        help="Fetch TikTok Shop product reviews (region-dependent: US/UK/SEA)",
    )
    p_shop_reviews.add_argument("product_id", help="TikTok Shop product ID")
    p_shop_reviews.add_argument("--cursor", type=int, default=0, help="Pagination cursor (default: 0)")
    p_shop_reviews.add_argument("--size", type=int, default=20, help="Reviews per page (1-100, default: 20)")
    p_shop_reviews.add_argument("--sort-type", type=int, default=1, help="Sort type (default: 1)")
    p_shop_reviews.add_argument("--filter-type", type=int, default=0, help="Filter type (default: 0)")

    p_shop_seller = sub.add_parser(
        "shop-seller",
        parents=[common_sub],
        help="Fetch TikTok Shop seller/storefront info (region-dependent: US/UK/SEA)",
    )
    p_shop_seller.add_argument("seller_id", help="TikTok Shop seller ID")

    p_shop_seller_products = sub.add_parser(
        "shop-seller-products",
        parents=[common_sub],
        help="List products for a TikTok Shop seller (region-dependent: US/UK/SEA)",
    )
    p_shop_seller_products.add_argument("seller_id", help="TikTok Shop seller ID")
    p_shop_seller_products.add_argument("--cursor", type=int, default=0, help="Pagination cursor (default: 0)")
    p_shop_seller_products.add_argument("--size", type=int, default=20, help="Products per page (1-100, default: 20)")
    p_shop_seller_products.add_argument("--sort-field", type=int, default=0, help="Sort field (default: 0)")

    sub.add_parser("quota", parents=[common_sub], help="Check API key plan and remaining quota")

    p_live_decode = sub.add_parser(
        "live-decode",
        help="Decode a TikTok Live Webcast PushFrame offline (pure Python, no API key)",
        description=(
            "Decode a raw or gzip-compressed Webcast PushFrame protobuf envelope "
            "into JSON events using tiktokflow.api.live_ws (pure Python, offline; "
            "no websockets dependency or API key required)."
        ),
    )
    p_live_decode.add_argument(
        "source",
        nargs="?",
        default="-",
        help="Binary PushFrame file path, hex string (with --hex), or '-' for stdin",
    )
    p_live_decode.add_argument(
        "--hex",
        dest="is_hex",
        action="store_true",
        help="Interpret SOURCE (or stdin) as a hex-encoded PushFrame",
    )
    p_live_decode.add_argument(
        "--room-id",
        default="",
        help="Fallback room_id when omitted from decoded message headers",
    )

    p_doctor = sub.add_parser("doctor", parents=[common_sub], help="Diagnose API key, quota, proxy, and live reads")
    p_doctor.add_argument("--skip-live", action="store_true", help="Check API key/quota only without live TikTok requests")

    def _add_direct_post_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--token-env",
            default="TIKTOK_ACCESS_TOKEN",
            metavar="VAR",
            help="Environment variable holding the OAuth user token (default: TIKTOK_ACCESS_TOKEN)",
        )
        p.add_argument(
            "--access-token-file",
            default="",
            metavar="PATH",
            help="Read the OAuth user token from a file (takes precedence over the env var)",
        )
        p.add_argument(
            "--account",
            default="",
            metavar="ACCOUNT",
            help="Account id or username from --accounts-file (env: TIKTOK_DIRECT_POST_ACCOUNT)",
        )
        p.add_argument(
            "--accounts-file",
            default="",
            metavar="PATH",
            help=(
                "Owner-only (chmod 600) JSON OAuth account/token store "
                "(env: TIKTOK_DIRECT_POST_ACCOUNTS_FILE); refreshes expired tokens"
            ),
        )
        p.add_argument(
            "--timeout",
            type=float,
            default=60.0,
            metavar="SECONDS",
            help="HTTP timeout per Direct Post call (default: 60)",
        )

    p_dp_info = sub.add_parser(
        "direct-post-creator-info",
        help="Query authorized creator info for OAuth Direct Post (creator_info/query)",
    )
    _add_direct_post_flags(p_dp_info)

    p_dp_accounts = sub.add_parser(
        "direct-post-accounts",
        help="List stored OAuth Direct Post accounts (masked tokens, no network)",
    )
    p_dp_accounts.add_argument(
        "--accounts-file",
        default="",
        metavar="PATH",
        help="Owner-only (chmod 600) JSON OAuth account/token store",
    )

    p_dp_status = sub.add_parser(
        "direct-post-status",
        help="Fetch status for an OAuth Direct Post publish_id (status/fetch)",
    )
    p_dp_status.add_argument("publish_id", help="publish_id returned by direct-post-publish")
    _add_direct_post_flags(p_dp_status)

    p_dp_publish = sub.add_parser(
        "direct-post-publish",
        help="Publish one video via OAuth Direct Post (requires video.publish token and --consent)",
    )
    p_dp_publish.add_argument("video_path", help="Local MP4/MOV/WebM file to publish")
    p_dp_publish.add_argument("--title", required=True, help="Post caption/title")
    p_dp_publish.add_argument(
        "--privacy",
        required=True,
        choices=DIRECT_POST_PRIVACY_LEVELS,
        help="Creator-chosen privacy level",
    )
    p_dp_publish.add_argument(
        "--duration-sec",
        type=float,
        required=True,
        metavar="SECONDS",
        help="Measured video duration in seconds (0 < d <= 600)",
    )
    p_dp_publish.add_argument(
        "--consent",
        action="store_true",
        help="Confirm the creator consented to this post with these settings (required)",
    )
    p_dp_publish.add_argument(
        "--creator",
        default="",
        help="Creator username to post for (default: authorized creator from creator_info)",
    )
    p_dp_publish.add_argument("--allow-comment", action="store_true", help="Allow comments")
    p_dp_publish.add_argument("--allow-duet", action="store_true", help="Allow duets")
    p_dp_publish.add_argument("--allow-stitch", action="store_true", help="Allow stitches")
    p_dp_publish.add_argument(
        "--brand-content-toggle",
        action="store_true",
        help="Branded-content toggle (not allowed with SELF_ONLY privacy)",
    )
    p_dp_publish.add_argument(
        "--brand-organic-toggle",
        action="store_true",
        help="Organic branded-content toggle",
    )
    p_dp_publish.add_argument(
        "--is-aigc",
        action="store_true",
        help="Label the post as AI-generated content",
    )
    _add_direct_post_flags(p_dp_publish)

    # Session store/exchange: save/load iOS & Android sessions in any format.
    p_session = sub.add_parser(
        "session",
        help="Export/import saved iOS/Android sessions (bundle/device-json/env/account-export/store)",
    )
    session_sub = p_session.add_subparsers(dest="session_command", required=True)
    for _cmd_name, _cmd_help in (
        ("export", "Convert a saved session (file/cookies) into --format and write it to --out"),
        ("import", "Import a session in any format and write canonical output to --out"),
        ("convert", "Alias of export"),
    ):
        p_sess = session_sub.add_parser(_cmd_name, help=_cmd_help)
        p_sess.add_argument("--in", dest="session_in", required=True, help="Input session file (json/bundle/env/account-export/cookies)")
        p_sess.add_argument("--out", dest="session_out", required=True, help="Output file (written with 0600)")
        p_sess.add_argument(
            "--format",
            dest="session_format",
            default="bundle",
            choices=("json", "bundle", "env", "account-export", "store", "cookies"),
            help="Output format (default: bundle)",
        )
        p_sess.add_argument("--session-platform", choices=("auto", "ios", "android"), default="auto", help="Override platform")
        p_sess.add_argument("--account-id", default="default", help="Account id for --format store")
    p_sess_info = session_sub.add_parser("info", help="Show a redacted summary of a saved session file")
    p_sess_info.add_argument("--in", dest="session_in", required=True, help="Input session file")
    p_sess_info.add_argument("--session-platform", choices=("auto", "ios", "android"), default="auto", help="Override platform")
    return parser


def _error_payload(exc: Exception) -> dict[str, Any]:
    # Preserve the existing CLI/MCP wire label "ServerError" for managed-read 503s.
    error_name = "ServerError" if isinstance(exc, ManagedReadUnavailableError) else type(exc).__name__
    payload: dict[str, Any] = {
        "error": error_name,
        "message": str(exc),
    }
    if isinstance(exc, QuotaExceededError):
        payload.update({
            "plan": exc.plan,
            "limit": exc.limit,
            "remaining": exc.remaining,
            "reset_at": exc.reset_at,
            "upgrade_url": exc.upgrade_url,
        })
    elif isinstance(exc, TikTokError):
        if exc.http_status is not None:
            payload["http_status"] = exc.http_status
        if exc.code:
            payload["code"] = exc.code
        if isinstance(exc, ServerError) and exc.retry_after is not None:
            payload["retry_after"] = exc.retry_after
        if isinstance(exc, VideoTransferError):
            payload["publish_id"] = exc.publish_id
        if isinstance(exc, ManagedReadUnavailableError):
            payload["endpoint"] = exc.endpoint
            payload["charged"] = exc.charged
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "user":
            if not (args.username or args.sec_uid or args.user_id):
                raise InvalidRequest("Provide username, --sec-uid, or --user-id")
            result = fetch_user(
                args.username,
                sec_user_id=args.sec_uid,
                user_id=args.user_id,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "video":
            result = fetch_video(
                args.aweme_id,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "search":
            result = fetch_search(
                args.query,
                count=args.count,
                offset=args.offset,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "feed":
            result = fetch_feed(
                count=args.count,
                pull_type=args.pull_type,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "user-posts":
            result = fetch_user_posts(
                args.username,
                sec_user_id=args.sec_uid,
                count=args.count,
                max_cursor=args.cursor,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "creator-posts":
            if args.fetch_all:
                result = fetch_all_creator_posts(
                    args.sec_user_id,
                    max_cursor=args.cursor,
                    count=args.count,
                    max_pages=50 if args.max_pages is None else args.max_pages,
                    max_items=args.max_items,
                    api_key=args.api_key,
                    signing_server=args.signing_server,
                )
            else:
                if args.max_items is not None:
                    raise InvalidRequest("--max-items requires --all")
                result = fetch_creator_posts(
                    args.sec_user_id,
                    max_cursor=args.cursor,
                    count=args.count,
                    max_pages=1 if args.max_pages is None else args.max_pages,
                    api_key=args.api_key,
                    signing_server=args.signing_server,
                )
        elif args.command == "full-profile":
            result = fetch_full_profile(
                args.identifier,
                max_pages=args.max_pages,
                count=args.count,
                max_items=args.max_items,
                max_cursor=args.cursor,
                raw_profile=args.raw_profile,
                api_key=args.api_key,
                signing_server=args.signing_server,
            )
        elif args.command == "managed-profile":
            result = fetch_managed_profile(
                args.identifier,
                sec_user_id=args.sec_user_id,
                api_key=args.api_key,
                signing_server=args.signing_server,
            )
        elif args.command == "managed-comments":
            result = fetch_managed_comments(
                args.aweme_id,
                cursor=args.cursor,
                count=args.count,
                limit=args.limit,
                max_pages=args.max_pages,
                api_key=args.api_key,
                signing_server=args.signing_server,
            )
        elif args.command == "managed-video-detail":
            result = fetch_managed_video_detail(
                args.aweme_id,
                api_key=args.api_key,
                signing_server=args.signing_server,
            )
        elif args.command == "managed-transcript":
            result = fetch_managed_transcript(
                args.aweme_id,
                lang=args.lang,
                api_key=args.api_key,
                signing_server=args.signing_server,
            )
        elif args.command == "comments":
            result = fetch_comments(
                args.aweme_id,
                cursor=args.cursor,
                count=args.count,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "transcript":
            result = fetch_transcript(
                args.aweme_id,
                lang=args.lang,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "trending":
            result = fetch_trending(
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "music":
            result = fetch_music(
                args.music_id,
                count=args.count,
                cursor=args.cursor,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "hashtag":
            result = fetch_hashtag(
                args.hashtag,
                count=args.count,
                cursor=args.cursor,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "shop-search":
            result = fetch_shop_search(
                args.keyword,
                cursor=args.cursor,
                size=args.size,
                sort_type=args.sort_type,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "shop-product":
            result = fetch_shop_product(
                args.product_id,
                source_type=args.source_type,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "shop-reviews":
            result = fetch_shop_reviews(
                args.product_id,
                cursor=args.cursor,
                size=args.size,
                sort_type=args.sort_type,
                filter_type=args.filter_type,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "shop-seller":
            result = fetch_shop_seller(
                args.seller_id,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "shop-seller-products":
            result = fetch_shop_seller_products(
                args.seller_id,
                cursor=args.cursor,
                size=args.size,
                sort_field=args.sort_field,
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
            )
        elif args.command == "live-decode":
            result = decode_live_frame(
                args.source,
                is_hex=args.is_hex,
                room_id=args.room_id,
            )
        elif args.command == "direct-post-accounts":
            result = list_direct_post_accounts(accounts_file=args.accounts_file)
        elif args.command == "direct-post-creator-info":
            result = fetch_direct_post_creator_info(
                token_env=args.token_env,
                access_token_file=args.access_token_file,
                timeout=args.timeout,
                account=args.account,
                accounts_file=args.accounts_file,
            )
        elif args.command == "direct-post-status":
            result = fetch_direct_post_status(
                args.publish_id,
                token_env=args.token_env,
                access_token_file=args.access_token_file,
                timeout=args.timeout,
                account=args.account,
                accounts_file=args.accounts_file,
            )
        elif args.command == "direct-post-publish":
            result = publish_direct_post_video(
                args.video_path,
                title=args.title,
                privacy_level=args.privacy,
                duration_sec=args.duration_sec,
                consent=args.consent,
                creator_username=args.creator,
                allow_comment=args.allow_comment,
                allow_duet=args.allow_duet,
                allow_stitch=args.allow_stitch,
                brand_content_toggle=args.brand_content_toggle,
                brand_organic_toggle=args.brand_organic_toggle,
                is_aigc=args.is_aigc,
                token_env=args.token_env,
                access_token_file=args.access_token_file,
                timeout=args.timeout,
                account=args.account,
                accounts_file=args.accounts_file,
            )
        elif args.command == "quota":
            result = fetch_quota(
                api_key=args.api_key,
                signing_server=args.signing_server,
            )
        elif args.command == "session":
            from .core.session_exchange import (
                export_session,
                import_session,
                import_accounts,
                session_summary,
            )

            _plat = None if args.session_platform == "auto" else args.session_platform
            if args.session_command == "info":
                from .core.session_exchange import is_account_export, is_account_store
                from pathlib import Path as _Path

                _text = _Path(args.session_in).expanduser().read_text(encoding="utf-8")
                try:
                    _parsed = json.loads(_text)
                except ValueError:
                    _parsed = None
                if isinstance(_parsed, dict) and is_account_store(_parsed) and not is_account_export(_parsed):
                    bundles = import_accounts(_parsed, platform=_plat)
                    result = {"format": "store", "accounts": {aid: session_summary(b) for aid, b in bundles.items()}}
                else:
                    bundle = import_session(_text, platform=_plat)
                    result = session_summary(bundle)
            else:
                from .core.session_exchange import load_session

                bundle = load_session(args.session_in, platform=_plat)
                if args.session_format == "store":
                    from .core.session_exchange import export_accounts, _write_private

                    text = export_accounts({args.account_id: bundle}, platform=_plat)
                    _write_private(args.session_out, text)
                    result = {"ok": True, "format": "store", "out": args.session_out, "account_id": args.account_id, "summary": session_summary(bundle)}
                else:
                    from .core.session_exchange import save_session

                    save_session(bundle, args.session_out, format=args.session_format, platform=_plat)
                    result = {"ok": True, "format": args.session_format, "out": args.session_out, "summary": session_summary(bundle)}
            print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
            return 0
        elif args.command == "doctor":
            diag = run_doctor(
                api_key=args.api_key,
                signing_server=args.signing_server,
                platform=args.platform,
                proxy=args.proxy,
                region=args.region,
                skip_live=args.skip_live,
            )
            exit_code = int(diag.pop("_exit_code", 0 if diag.get("ok") else 1))
            print(json.dumps(diag, indent=2, ensure_ascii=False, default=str))
            return exit_code
        else:
            raise InvalidRequest(f"Unknown command: {args.command}")
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
        return 0
    except (QuotaExceededError, AuthError) as exc:
        print(json.dumps(_error_payload(exc), ensure_ascii=False), file=sys.stderr)
        return 2
    except TikTokError as exc:
        print(json.dumps(_error_payload(exc), ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
