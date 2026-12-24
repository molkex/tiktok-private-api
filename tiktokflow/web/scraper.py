"""Web scraping fallback for endpoints blocked on the mobile API.

Fetches public TikTok pages and extracts embedded JSON data from
__UNIVERSAL_DATA_FOR_REHYDRATION__ script tags. No authentication required.
Used as a fallback when mobile API returns empty responses for
video.detail, multi_detail, and user posts.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

log = logging.getLogger(__name__)

_MAINTENANCE_MARKERS = (
    "<title>site maintenance</title>",
    "site maintenance",
    "under maintenance",
    "temporarily unavailable",
)


def is_maintenance_html(html: str) -> bool:
    """Return True when HTML looks like TikTok's Site Maintenance interstitial."""
    if not isinstance(html, str) or not html:
        return False
    if "__UNIVERSAL_DATA_FOR_REHYDRATION__" in html or "__FRONTITY_CONNECT_STATE__" in html:
        return False
    lower = html.lower()
    if "<title>site maintenance</title>" in lower:
        return True
    if len(html) <= 4096 and any(marker in lower for marker in _MAINTENANCE_MARKERS[1:]):
        return True
    return False

_CREATOR_STATE_RE = re.compile(
    r"""<script\b[^>]*\bid=["']__FRONTITY_CONNECT_STATE__["'][^>]*>(.*?)</script>""",
    re.DOTALL,
)

_UNIVERSAL_RE = re.compile(
    r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
    re.DOTALL,
)

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/148.0.0.0 Safari/537.36"
)

_HEADERS = {
    "User-Agent": _DEFAULT_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}


def _http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
    impersonate: str | None = "chrome146",
    allow_redirects: bool = False,
    proxy: str | None = None,
) -> Any:
    req_headers = headers if headers is not None else _HEADERS
    try:
        from curl_cffi import requests as cr

        kw: dict[str, Any] = {"headers": req_headers, "timeout": timeout}
        if impersonate:
            kw["impersonate"] = impersonate
        if allow_redirects:
            kw["allow_redirects"] = True
        if proxy:
            kw["proxies"] = {"http": proxy, "https": proxy}
        return cr.get(url, **kw)
    except ImportError:
        import httpx

        with httpx.Client(timeout=timeout, follow_redirects=True, proxy=proxy) as c:
            return c.get(url, headers=req_headers)


def _get_json(url: str, *, timeout: float = 10.0, proxy: str | None = None) -> dict[str, Any] | None:
    resp = _http_get(url, timeout=timeout, proxy=proxy)
    if resp.status_code != 200:
        return None
    if not resp.content:
        log.warning("TikTok web API %s returned empty HTTP 200 response", url)
        return None
    try:
        return resp.json()
    except (ValueError, KeyError):
        raw_text = getattr(resp, "text", "")
        if isinstance(raw_text, str) and is_maintenance_html(raw_text):
            log.warning("TikTok web API %s returned Site Maintenance HTML (%d bytes)", url, len(raw_text))
        return None


def _get_page(url: str, timeout: float = 15.0, *, proxy: str | None = None) -> str:
    resp = _http_get(url, timeout=timeout, allow_redirects=True, proxy=proxy)
    if resp.status_code != 200:
        return ""
    text = resp.text
    if isinstance(text, str) and is_maintenance_html(text):
        log.warning("TikTok web page %s returned Site Maintenance HTML (%d bytes)", url, len(text))
        return ""
    return text


def _extract_universal(html: str) -> dict[str, Any]:
    m = _UNIVERSAL_RE.search(html)
    if not m:
        return {}
    try:
        data = json.loads(m.group(1))
        return data.get("__DEFAULT_SCOPE__", {})
    except (json.JSONDecodeError, KeyError):
        return {}


def video_detail_web(aweme_id: str, *, proxy: str | None = None) -> dict[str, Any] | None:
    """Scrape video detail from tiktok.com.

    Returns a dict with aweme_detail-compatible structure, or None on failure.
    """
    html = _get_page(f"https://www.tiktok.com/@_/video/{aweme_id}", proxy=proxy)
    if not html:
        return None

    scope = _extract_universal(html)
    vd = scope.get("webapp.video-detail", {})
    item = vd.get("itemInfo", {}).get("itemStruct")
    if not item:
        return None

    return _web_item_to_aweme(item)


def _parse_user_info_scope(html: str) -> dict[str, Any] | None:
    if not html:
        return None
    scope = _extract_universal(html)
    ud = scope.get("webapp.user-detail", {})
    info = ud.get("userInfo")
    if not info:
        return None

    user = info.get("user", {})
    stats = info.get("stats", {})
    if not (user.get("id") or user.get("uniqueId")):
        return None
    return {
        "user": {
            "uid": user.get("id", ""),
            "unique_id": user.get("uniqueId", ""),
            "nickname": user.get("nickname", ""),
            "sec_uid": user.get("secUid", ""),
            "avatar_thumb": {"url_list": [user.get("avatarThumb", "")]},
            "signature": user.get("signature", ""),
            "verified": user.get("verified", False),
            "follower_count": stats.get("followerCount", 0),
            "following_count": stats.get("followingCount", 0),
            "aweme_count": stats.get("videoCount", 0),
            "total_favorited": stats.get("heartCount", 0),
        }
    }


def user_detail_web(username: str, *, proxy: str | None = None) -> dict[str, Any] | None:
    """Scrape user profile from tiktok.com/@username."""
    handle = username.lstrip("@").strip()
    if not handle:
        return None
    html = _get_page(f"https://www.tiktok.com/@{handle}", proxy=proxy)
    return _parse_user_info_scope(html)


def user_detail_by_sec_uid_web(sec_user_id: str, *, proxy: str | None = None) -> dict[str, Any] | None:
    """Scrape public user profile from tiktok.com/@{sec_user_id}."""
    sec_uid = sec_user_id.strip()
    if not sec_uid or not re.fullmatch(r"[A-Za-z0-9._-]+", sec_uid):
        return None
    html = _get_page(f"https://www.tiktok.com/@{sec_uid}", proxy=proxy)
    return _parse_user_info_scope(html)


def user_detail_by_uid_web(user_id: str | int, *, proxy: str | None = None) -> dict[str, Any] | None:
    """Scrape public user profile via tiktok.com/share/user/{user_id} redirect."""
    uid = str(user_id).strip()
    if not uid or not uid.isdigit():
        return None
    html = _get_page(f"https://www.tiktok.com/share/user/{uid}", proxy=proxy)
    return _parse_user_info_scope(html)


def oembed(aweme_id: str, *, proxy: str | None = None) -> dict[str, Any] | None:
    """Fetch basic video info via TikTok oEmbed API (public, no auth)."""
    url = f"https://www.tiktok.com/oembed?url=https://www.tiktok.com/@_/video/{aweme_id}"
    resp = _http_get(
        url,
        headers={"User-Agent": _DEFAULT_UA},
        timeout=10,
        impersonate=None,
        proxy=proxy,
    )
    if resp.status_code != 200 or not resp.content:
        return None
    try:
        return resp.json()
    except (ValueError, KeyError):
        raw_text = getattr(resp, "text", "")
        if isinstance(raw_text, str) and is_maintenance_html(raw_text):
            log.warning("TikTok oEmbed %s returned Site Maintenance HTML (%d bytes)", url, len(raw_text))
        return None


def comments_web(
    aweme_id: str, *, cursor: int = 0, count: int = 20, proxy: str | None = None,
) -> dict[str, Any] | None:
    """Fetch comments via TikTok public web API."""
    url = (f"https://www.tiktok.com/api/comment/list/"
           f"?aid=1988&aweme_id={aweme_id}&cursor={cursor}&count={count}")
    return _get_json(url, proxy=proxy)


def comment_replies_web(
    aweme_id: str,
    comment_id: str,
    *,
    cursor: int = 0,
    count: int = 20,
    proxy: str | None = None,
) -> dict[str, Any] | None:
    """Fetch comment replies via TikTok public web API."""
    url = (f"https://www.tiktok.com/api/comment/list/reply/"
           f"?aid=1988&item_id={aweme_id}&comment_id={comment_id}"
           f"&cursor={cursor}&count={count}")
    return _get_json(url, proxy=proxy)


def music_detail_web(music_id: str, *, proxy: str | None = None) -> dict[str, Any] | None:
    """Fetch music detail via TikTok public web API."""
    html = _get_page(f"https://www.tiktok.com/music/-{music_id}", proxy=proxy)
    if not html:
        return None
    scope = _extract_universal(html)
    md = scope.get("webapp.music-detail", {})
    info = md.get("musicInfo")
    if not info:
        return None
    return info


def creator_posts_web(
    username: str, *, proxy: str | None = None, timeout: float = 15.0,
) -> dict[str, Any] | None:
    """Read the public Creator Profile Embed. This is a selection, never a full timeline."""
    handle = username.removeprefix("@").lower()
    if not re.fullmatch(r"[a-z0-9._]+", handle):
        raise ValueError("expected a TikTok handle")
    path = f"/embed/@{handle}"
    response = httpx.get(f"https://www.tiktok.com{path}", proxy=proxy, timeout=timeout)
    if response.status_code != 200:
        return None
    if isinstance(response.text, str) and is_maintenance_html(response.text):
        log.warning("TikTok creator embed %s returned Site Maintenance HTML (%d bytes)", path, len(response.text))
        return None
    match = _CREATOR_STATE_RE.search(response.text)
    if not match:
        return None
    try:
        card = json.loads(match[1])["source"]["data"][path]
        user = card["userInfo"]
        videos = card["videoList"]
    except (ValueError, KeyError, TypeError):
        return None
    if (
        card.get("isError") or not isinstance(user, dict) or not isinstance(videos, list)
        or user.get("privateAccount") is not False or user.get("code") != 200
        or str(user.get("uniqueId", "")).lower() != handle
        or not re.fullmatch(r"[1-9][0-9]*", str(user.get("id", "")))
    ):
        return None

    posts = []
    for item in videos:
        if (
            not isinstance(item, dict) or item.get("privateItem") is not False
            or str(item.get("authorUniqueId", "")).lower() != handle
            or not re.fullmatch(r"[1-9][0-9]*", str(item.get("id", "")))
        ):
            continue
        posts.append({
            "aweme_id": str(item["id"]),
            "desc": item.get("desc", ""),
            "author": {"uid": str(user["id"]), "unique_id": user["uniqueId"]},
            "video": {key: item[key] for key in ("height", "width", "ratio") if key in item},
            "statistics": {"play_count": item["playCount"]} if "playCount" in item else {},
        })
    if not posts:
        return None
    return {"aweme_list": posts, "_source": "creator_embed", "_partial": True}


def user_posts_web(
    sec_user_id: str, *, cursor: int = 0, count: int = 35, proxy: str | None = None,
) -> dict[str, Any] | None:
    """Fetch user posts via TikTok public web API."""
    url = (f"https://www.tiktok.com/api/post/item_list/"
           f"?aid=1988&count={count}&cursor={cursor}&secUid={sec_user_id}")
    return _get_json(url, proxy=proxy)


def user_followers_web(
    sec_user_id: str,
    *,
    min_cursor: int = 0,
    max_cursor: int = 0,
    count: int = 30,
    proxy: str | None = None,
) -> dict[str, Any] | None:
    """Fetch followers via TikTok public web API (scene=67)."""
    url = (f"https://www.tiktok.com/api/user/list/"
           f"?aid=1988&scene=67&secUid={sec_user_id}&minCursor={min_cursor}"
           f"&maxCursor={max_cursor}&count={count}")
    return _get_json(url, proxy=proxy)


def user_following_web(
    sec_user_id: str,
    *,
    min_cursor: int = 0,
    max_cursor: int = 0,
    count: int = 30,
    proxy: str | None = None,
) -> dict[str, Any] | None:
    """Fetch following via TikTok public web API (scene=21)."""
    url = (f"https://www.tiktok.com/api/user/list/"
           f"?aid=1988&scene=21&secUid={sec_user_id}&minCursor={min_cursor}"
           f"&maxCursor={max_cursor}&count={count}")
    return _get_json(url, proxy=proxy)


def user_favorites_web(
    sec_user_id: str, *, cursor: int = 0, count: int = 35, proxy: str | None = None,
) -> dict[str, Any] | None:
    """Fetch liked videos via TikTok public web API."""
    url = (f"https://www.tiktok.com/api/favorite/item_list/"
           f"?aid=1988&count={count}&cursor={cursor}&secUid={sec_user_id}")
    return _get_json(url, proxy=proxy)


def multi_detail_web(aweme_ids: list[str], *, proxy: str | None = None) -> dict[str, Any] | None:
    """Fetch multiple video details via individual web scraping."""
    items = []
    for aid in aweme_ids[:20]:
        detail = video_detail_web(aid, proxy=proxy)
        if detail and detail.get("aweme_detail"):
            items.append(detail["aweme_detail"])
    if not items:
        return None
    return {"aweme_details": items, "_source": "web_scraping"}


def _web_item_to_aweme(item: dict) -> dict[str, Any]:
    """Convert web itemStruct to mobile aweme_detail-like format."""
    video = item.get("video", {})
    author = item.get("author", {})
    stats = item.get("stats", {})
    music = item.get("music", {})

    play_addr = video.get("playAddr", "")
    if isinstance(play_addr, dict):
        play_url = play_addr.get("src", "") or ""
    else:
        play_url = play_addr or ""

    download_addr = video.get("downloadAddr", "")
    if isinstance(download_addr, dict):
        dl_url = download_addr.get("src", "") or ""
    else:
        dl_url = download_addr or ""

    cover = video.get("cover", "")
    if isinstance(cover, dict):
        cover_url = cover.get("src", "") or ""
    else:
        cover_url = cover or ""

    raw_subs = video.get("subtitleInfos") or []
    caption_infos: list[dict[str, Any]] = []
    if isinstance(raw_subs, list):
        for sub in raw_subs:
            if not isinstance(sub, dict):
                continue
            sub_url = sub.get("Url") or sub.get("url") or ""
            url_list = sub.get("UrlList") or sub.get("url_list") or ([sub_url] if sub_url else [])
            if isinstance(url_list, str):
                url_list = [url_list]
            lang = sub.get("LanguageCodeName") or sub.get("language_code_name") or sub.get("lang") or ""
            fmt = sub.get("Format") or sub.get("format") or "webvtt"
            entry: dict[str, Any] = {
                "lang": lang,
                "language_id": sub.get("LanguageID") or sub.get("language_id") or "",
                "url": sub_url or (url_list[0] if url_list else ""),
                "url_list": [u for u in url_list if u],
                "caption_format": str(fmt).lower() if fmt else "webvtt",
                "is_auto_generated": bool(sub.get("IsAutoGenerated") or sub.get("is_auto_generated", False)),
            }
            if entry["url"] or entry["url_list"]:
                caption_infos.append(entry)

    aweme_detail: dict[str, Any] = {
        "aweme_id": item.get("id", ""),
        "desc": item.get("desc", ""),
        "create_time": item.get("createTime", 0),
        "author": {
            "uid": author.get("id", ""),
            "unique_id": author.get("uniqueId", ""),
            "nickname": author.get("nickname", ""),
            "sec_uid": author.get("secUid", ""),
            "avatar_thumb": {"url_list": [author.get("avatarThumb", "")]},
            "verified": author.get("verified", False),
        },
        "video": {
            "play_addr": {"url_list": [play_url] if play_url else []},
            "download_addr": {"url_list": [dl_url] if dl_url else []},
            "cover": {"url_list": [cover_url] if cover_url else []},
            "duration": video.get("duration", 0) * 1000,
            "width": video.get("width", 0),
            "height": video.get("height", 0),
            "ratio": video.get("ratio", ""),
            "cla_info": {"caption_infos": caption_infos},
        },
        "statistics": {
            "digg_count": stats.get("diggCount", 0),
            "play_count": stats.get("playCount", 0),
            "comment_count": stats.get("commentCount", 0),
            "share_count": stats.get("shareCount", 0),
            "collect_count": int(stats.get("collectCount", 0)),
        },
        "music": {
            "title": music.get("title", ""),
            "author": music.get("authorName", ""),
            "album": music.get("album", ""),
        },
        "_source": "web_scraping",
    }
    if caption_infos:
        aweme_detail["cla_info"] = {"caption_infos": caption_infos}

    return {"aweme_detail": aweme_detail}
