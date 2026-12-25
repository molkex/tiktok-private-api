"""Optional stdio MCP server for tiktok-private-api (`pip install "tiktok-private-api[mcp]"`)."""
from __future__ import annotations

from dataclasses import asdict
import sys
from typing import Any

from .api.live_ws import decode_frame_events
from .api.shop import ShopAPI
from .cli import (
    _error_payload,
    _open_client,
    fetch_all_creator_posts,
    fetch_comments,
    fetch_creator_posts,
    fetch_direct_post_creator_info,
    fetch_direct_post_status,
    fetch_feed,
    fetch_full_profile,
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
    publish_direct_post_video,
)
from .errors import InvalidRequest, TikTokError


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


def full_profile_with_posts(
    identifier: str,
    max_pages: int | None = 50,
    count: int = 20,
    max_items: int | None = None,
    max_cursor: int = 0,
    raw_profile: bool = False,
) -> dict[str, Any]:
    """Fetch a TikTok creator profile and paginated posts via managed read (all plans incl. Free and paid; 1 unit + 2 units/page).

    Accepts a ``@handle``, username, or ``sec_user_id`` (``MS4wLjAB...``).
    Calls ``RemoteSigner.user_profile`` once (1 quota unit) and paginates
    ``creator_posts`` (2 quota units per fetched page) up to ``max_pages``
    (default ``50``; ``0`` = profile only) or ``max_items``. Returns
    ``{user, sec_user_id, posts, post_count, pages_fetched, has_more,
    next_cursor, cost}`` or an error payload on failure.
    """
    try:
        return fetch_full_profile(
            identifier,
            max_pages=max_pages,
            count=count,
            max_items=max_items,
            max_cursor=max_cursor,
            raw_profile=raw_profile,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def all_creator_posts(
    sec_user_id: str,
    max_cursor: int = 0,
    count: int = 20,
    max_pages: int | None = 50,
    max_items: int | None = None,
) -> dict[str, Any]:
    """Fetch a TikTok creator's posts across pages via managed read (all plans incl. Free and paid; 2 quota units/page).

    Accepts a ``sec_user_id`` (``MS4wLjAB...``) or ``@handle``/username
    (handle resolution calls managed ``user_profile``: +1 quota unit).
    Paginates until exhaustion, an empty page, a repeated cursor, ``max_pages``
    (default ``50``; ``0`` allowed), or ``max_items``. Returns
    ``{identifier, aweme_list, post_count}`` or an error payload on failure.
    """
    try:
        return fetch_all_creator_posts(
            sec_user_id,
            max_cursor=max_cursor,
            count=count,
            max_pages=max_pages,
            max_items=max_items,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def _call_shop(
    action: str,
    *,
    platform: str,
    region: str,
    proxy: str,
    call_kwargs: dict[str, Any],
) -> dict[str, Any]:
    if platform == "web":
        raise InvalidRequest("TikTok Shop endpoints require platform='android' or 'ios'")
    with _open_client(platform=platform, region=region, proxy=proxy) as client:
        shop = getattr(client, "shop", None)
        if shop is None:
            shop = ShopAPI(client.transport)
        return getattr(shop, action)(**call_kwargs)


def shop_search_products(
    keyword: str,
    cursor: int = 0,
    size: int = 20,
    sort_type: int = 0,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Search TikTok Shop products via ``ShopAPI.search_products``.

    **Region-dependent** (primarily US, GB/UK, ID, MY, PH, SG, TH, VN); route
    with a matching ``region``/``proxy``. Uses offline-verified contract framing
    derived from static APK analysis until live-captured against a Shop-enabled
    region. Requires ``platform='android'`` or ``'ios'`` and
    ``TIKTOKFLOW_API_KEY``.
    """
    try:
        return _call_shop(
            "search_products",
            platform=platform,
            region=region,
            proxy=proxy,
            call_kwargs={
                "keyword": keyword,
                "cursor": cursor,
                "size": size,
                "sort_type": sort_type,
                "region": region or None,
            },
        )
    except ValueError as exc:
        return _error_payload(InvalidRequest(str(exc)))
    except TikTokError as exc:
        return _error_payload(exc)


def shop_product_detail(
    product_id: str,
    source_type: int = 0,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch TikTok Shop product detail (PDP) via ``ShopAPI.product_detail``.

    **Region-dependent** (primarily US, GB/UK, ID, MY, PH, SG, TH, VN); route
    with a matching ``region``/``proxy``. Uses offline-verified contract framing
    derived from static APK analysis until live-captured against a Shop-enabled
    region. Requires ``platform='android'`` or ``'ios'`` and
    ``TIKTOKFLOW_API_KEY``.
    """
    try:
        return _call_shop(
            "product_detail",
            platform=platform,
            region=region,
            proxy=proxy,
            call_kwargs={
                "product_id": product_id,
                "source_type": source_type,
                "region": region or None,
            },
        )
    except ValueError as exc:
        return _error_payload(InvalidRequest(str(exc)))
    except TikTokError as exc:
        return _error_payload(exc)


def shop_product_reviews(
    product_id: str,
    cursor: int = 0,
    size: int = 20,
    sort_type: int = 1,
    filter_type: int = 0,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch paginated TikTok Shop product reviews via ``ShopAPI.product_reviews``.

    **Region-dependent** (primarily US, GB/UK, ID, MY, PH, SG, TH, VN); route
    with a matching ``region``/``proxy``. Uses offline-verified contract framing
    derived from static APK analysis until live-captured against a Shop-enabled
    region. Requires ``platform='android'`` or ``'ios'`` and
    ``TIKTOKFLOW_API_KEY``.
    """
    try:
        return _call_shop(
            "product_reviews",
            platform=platform,
            region=region,
            proxy=proxy,
            call_kwargs={
                "product_id": product_id,
                "cursor": cursor,
                "size": size,
                "sort_type": sort_type,
                "filter_type": filter_type,
                "region": region or None,
            },
        )
    except ValueError as exc:
        return _error_payload(InvalidRequest(str(exc)))
    except TikTokError as exc:
        return _error_payload(exc)


def shop_seller_info(
    seller_id: str,
    platform: str = "android",
    region: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Fetch TikTok Shop seller/storefront info via ``ShopAPI.seller_info``.

    **Region-dependent** (primarily US, GB/UK, ID, MY, PH, SG, TH, VN); route
    with a matching ``region``/``proxy``. Uses offline-verified contract framing
    derived from static APK analysis until live-captured against a Shop-enabled
    region. Requires ``platform='android'`` or ``'ios'`` and
    ``TIKTOKFLOW_API_KEY``.
    """
    try:
        return _call_shop(
            "seller_info",
            platform=platform,
            region=region,
            proxy=proxy,
            call_kwargs={
                "seller_id": seller_id,
                "region": region or None,
            },
        )
    except ValueError as exc:
        return _error_payload(InvalidRequest(str(exc)))
    except TikTokError as exc:
        return _error_payload(exc)


def live_decode_frame(
    frame_hex: str,
    room_id: str = "",
) -> dict[str, Any]:
    """Decode a hex-encoded TikTok Live Webcast ``PushFrame`` offline (pure Python).

    Requires **no API key**, **no network access**, and **no ``websockets``
    dependency**. Accepts raw or gzip-compressed protobuf ``PushFrame`` bytes
    encoded as hex (optional ``0x`` prefix and whitespace allowed). Optional
    ``room_id`` provides a fallback when omitted from message headers. Returns
    ``{frame, response, events}`` or an error payload on invalid input.
    """
    if not isinstance(frame_hex, str):
        return _error_payload(InvalidRequest("frame_hex must be a hex string"))
    cleaned = frame_hex.strip()
    if cleaned.startswith(("0x", "0X")):
        cleaned = cleaned[2:]
    cleaned = "".join(cleaned.split())
    if not cleaned:
        return _error_payload(InvalidRequest("Empty PushFrame hex input"))
    try:
        raw_bytes = bytes.fromhex(cleaned)
    except ValueError as exc:
        return _error_payload(InvalidRequest(f"Invalid hex PushFrame input: {exc}"))
    try:
        frame, response, events = decode_frame_events(raw_bytes, default_room_id=room_id)
    except ValueError as exc:
        return _error_payload(InvalidRequest(str(exc)))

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


def direct_post_creator_info(
    token_env: str = "TIKTOK_ACCESS_TOKEN",
    access_token_file: str = "",
    timeout: float = 60.0,
    account: str = "",
    accounts_file: str = "",
) -> dict[str, Any]:
    """Query the authorized creator's OAuth Direct Post info (privacy options, limits).

    Uses the official Content Posting API (``creator_info/query``) independently
    of mobile sessions, cookies, proxy or signing keys. The OAuth user token
    (``video.publish`` scope) is read from ``token_env`` (default
    ``TIKTOK_ACCESS_TOKEN``), ``access_token_file``, or an account selected with
    ``account`` from the owner-only (chmod 600) JSON ``accounts_file`` (expired
    tokens are refreshed via the stored refresh_token using
    ``TIKTOK_CLIENT_KEY``/``TIKTOK_CLIENT_SECRET`` env vars). Token values are
    never returned or logged. Returns the creator_info payload or an error payload.
    """
    try:
        return fetch_direct_post_creator_info(
            token_env=token_env,
            access_token_file=access_token_file,
            timeout=timeout,
            account=account,
            accounts_file=accounts_file,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def direct_post_status(
    publish_id: str,
    token_env: str = "TIKTOK_ACCESS_TOKEN",
    access_token_file: str = "",
    timeout: float = 60.0,
    account: str = "",
    accounts_file: str = "",
) -> dict[str, Any]:
    """Fetch status for an existing OAuth Direct Post publish_id (``status/fetch``).

    Never resubmits the video. The OAuth user token is read from ``token_env``
    (default ``TIKTOK_ACCESS_TOKEN``), ``access_token_file``, or an account
    selected with ``account`` from the owner-only (chmod 600) JSON
    ``accounts_file`` (expired tokens auto-refresh from the stored refresh_token).
    Token values are never returned or logged. Returns
    ``{publish_id, status, published, public_post_ids, fail_reason}`` or an
    error payload.
    """
    try:
        return fetch_direct_post_status(
            publish_id,
            token_env=token_env,
            access_token_file=access_token_file,
            timeout=timeout,
            account=account,
            accounts_file=accounts_file,
        )
    except TikTokError as exc:
        return _error_payload(exc)


def direct_post_publish(
    video_path: str,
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
    """Submit one creator-approved video via OAuth Direct Post (``video/init`` + upload).

    Requires explicit ``consent=True``; the SDK refuses to publish without it.
    The OAuth user token (``video.publish`` scope) is read from ``token_env``
    (default ``TIKTOK_ACCESS_TOKEN``), ``access_token_file``, or an account
    selected with ``account`` from the owner-only (chmod 600) JSON
    ``accounts_file`` (expired tokens auto-refresh from the stored refresh_token
    using ``TIKTOK_CLIENT_KEY``/``TIKTOK_CLIENT_SECRET``). Token values are never
    logged or returned. Submits once and does not replay on transfer failure: if
    the transfer is unconfirmed, the error payload carries the existing
    ``publish_id`` to poll with ``direct_post_status``. Returns
    ``{publish_id, creator_username, privacy_level, duration_sec, title}`` or an
    error payload.
    """
    try:
        return publish_direct_post_video(
            video_path,
            title=title,
            privacy_level=privacy_level,
            duration_sec=duration_sec,
            consent=consent,
            creator_username=creator_username,
            allow_comment=allow_comment,
            allow_duet=allow_duet,
            allow_stitch=allow_stitch,
            brand_content_toggle=brand_content_toggle,
            brand_organic_toggle=brand_organic_toggle,
            is_aigc=is_aigc,
            token_env=token_env,
            access_token_file=access_token_file,
            timeout=timeout,
            account=account,
            accounts_file=accounts_file,
        )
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
        full_profile_with_posts,
        all_creator_posts,
        shop_search_products,
        shop_product_detail,
        shop_product_reviews,
        shop_seller_info,
        live_decode_frame,
        direct_post_creator_info,
        direct_post_status,
        direct_post_publish,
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
