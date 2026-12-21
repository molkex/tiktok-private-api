"""Command-line interface for tiktok-private-api (JSON stdout)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Sequence

from . import DEFAULT_SIGNING_SERVER, SIGNING_SERVER_ENV, TikTokAPI
from .errors import AuthError, InvalidRequest, QuotaExceededError, TikTokError
from .transport.signer import RemoteSigner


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

    p_comments = sub.add_parser("comments", parents=[common_sub], help="Fetch comments for a video")
    p_comments.add_argument("aweme_id", help="Video aweme_id")
    p_comments.add_argument("--cursor", type=int, default=0, help="Pagination cursor")
    p_comments.add_argument("--count", type=int, default=20, help="Number of comments")

    sub.add_parser("quota", parents=[common_sub], help="Check API key plan and remaining quota")
    return parser


def _error_payload(exc: Exception) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error": type(exc).__name__,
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
    elif isinstance(exc, TikTokError) and exc.http_status is not None:
        payload["http_status"] = exc.http_status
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
        elif args.command == "quota":
            result = fetch_quota(
                api_key=args.api_key,
                signing_server=args.signing_server,
            )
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
