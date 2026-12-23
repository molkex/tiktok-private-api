#!/usr/bin/env python3
"""Upload a video through the mobile UploadAPI / AsyncUploadAPI behind a proxy pool.

Uses the SDK's mobile VOD upload flow (``authkey -> ApplyUploadInner -> POST bytes ->
CommitUploadInner -> create/aweme``) and shows the production wiring you need around it:

* **HTTP / SOCKS5 proxy support** -- pass ``--proxy URL`` (repeatable),
  ``--proxies-file PATH`` (one URL per line), or ``TIKTOKFLOW_PROXIES`` /
  ``TIKTOKFLOW_PROXY``. ``http://``, ``https://``, ``socks5://`` and ``socks5h://``
  are accepted and validated before any network call. A pool rotates per request
  (``--proxy-rotate round_robin|random``) in every account client's transport.
  Proxy URLs (which may contain credentials) are never logged; only their count and
  schemes are. SOCKS5 with ``--async`` needs ``pip install "httpx[socks]"`` (socksio);
  the sync path uses curl_cffi and supports SOCKS5 out of the box.
* **MP4 pre-flight with validate=True** -- the file is checked locally before the
  client is built (``validate_video_file``: non-empty ISO BMFF ``ftyp`` box, optional
  ffprobe metadata), and ``validate=True`` is also passed to ``upload_video`` so the
  SDK refuses an invalid file before fetching upload credentials. No network request
  is made for an invalid file.
* **QuotaStatus logging** -- every request through the signing server can carry
  ``X-Plan`` / ``X-Quota-Limit`` / ``X-Quota-Remaining`` / ``X-Quota-Reset``; the
  signer stores them on ``signer.last_quota``. This example logs that snapshot after
  the upload (success or failure), handles ``QuotaExceededError`` (HTTP 402) with
  plan/limit/remaining/reset/upgrade info, and never logs the API key or session.
* **Authenticated creator session** -- uploading requires a logged-in creator
  account. Pass ``--session`` (path to a SessionBundle JSON/env file, a cookie
  header, or a raw sessionid) or set ``TIKTOKFLOW_SESSION``. Sync and async paths use
  ``UploadAPI`` / ``AsyncUploadAPI`` through the Android or iOS client.

Examples
  Dry run (validates the video and proxy list; no network, no credentials needed)::

      python examples/upload_video_proxy.py clip.mp4 --title "My clip" \
          --proxy "socks5://user:pass@host:1080" --dry-run

  Sync upload through a rotating HTTP/SOCKS5 pool::

      export TIKTOKFLOW_API_KEY=...
      export TIKTOKFLOW_SESSION=path/to/session.json
      python examples/upload_video_proxy.py clip.mp4 --title "My clip" \
          --hashtags "fyp,demo" --privacy 0 \
          --proxy "http://user:pass@host:8080" \
          --proxy "socks5://user:pass@host:1080" \
          --proxy-rotate round_robin --rate-limit 2

  Async upload::

      python examples/upload_video_proxy.py clip.mp4 --title "My clip" --async \
          --proxies-file proxies.txt --privacy 1

Exit codes: 0 uploaded, 1 upload/transport error, 2 usage/pre-flight/config,
3 auth, 4 signing quota exhausted, 5 rate limited, 130 interrupted.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import logging
import os
import sys
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit

from tiktokflow import (
    DEFAULT_SIGNING_SERVER,
    SIGNING_SERVER_ENV,
    AuthError,
    InvalidRequest,
    QuotaExceededError,
    QuotaStatus,
    RateLimitError,
    ServerError,
    TikTokError,
)
from tiktokflow.android import AndroidClient, Device
from tiktokflow.android.async_client import AsyncAndroidClient
from tiktokflow.api import AsyncUploadAPI, UploadAPI
from tiktokflow.core.media import validate_video_file
from tiktokflow.fleet_stats import describe_proxies, normalize_proxies
from tiktokflow.ios import AsyncIOSClient, IOSClient, IOSDevice
from tiktokflow.transport import AsyncRemoteSigner, RemoteSigner

LOG = logging.getLogger("upload_video_proxy")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_QUOTA = 4
EXIT_RATE_LIMIT = 5


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def _read_list_file(path: str) -> list[str]:
    if path == "-":
        text = sys.stdin.read()
    else:
        text = Path(path).expanduser().read_text(encoding="utf-8")
    items: list[str] = []
    for line in text.splitlines():
        value = line.strip()
        if value and not value.startswith("#"):
            items.append(value)
    return items


def resolve_proxies(args: argparse.Namespace) -> list[str]:
    """Merge --proxy / --proxies-file, falling back to TIKTOKFLOW_PROXIES / TIKTOKFLOW_PROXY."""
    raw: list[str] = []
    explicit = [str(p).strip() for p in (args.proxy or []) if str(p).strip()]
    file_items: list[str] = []
    if getattr(args, "proxies_file", ""):
        file_items = _read_list_file(args.proxies_file)
    if explicit or file_items:
        raw.extend(explicit)
        raw.extend(file_items)
    else:
        env_many = os.environ.get("TIKTOKFLOW_PROXIES", "")
        for chunk in env_many.replace("\n", ",").split(","):
            if chunk.strip():
                raw.append(chunk.strip())
        env_one = os.environ.get("TIKTOKFLOW_PROXY", "").strip()
        if env_one:
            raw.append(env_one)
    return normalize_proxies(raw)


def ensure_async_proxy_support(proxies: Sequence[str]) -> None:
    """Fail early with an actionable message when --async + SOCKS5 lacks socksio."""
    socks = [p for p in proxies if urlsplit(p).scheme.lower() in ("socks5", "socks5h")]
    if not socks:
        return
    if importlib.util.find_spec("socksio") is None:
        raise ValueError(
            "SOCKS5 proxies with --async need the socksio package: "
            'pip install "httpx[socks]"'
        )


def parse_hashtags(values: Sequence[str] | None) -> list[str]:
    """Flatten comma/space separated --hashtags values, strip #, and de-duplicate."""
    tags: list[str] = []
    for raw in values or ():
        for chunk in str(raw).replace(",", " ").split():
            tag = chunk.strip().lstrip("#").strip()
            if tag and tag not in tags:
                tags.append(tag)
    return tags


def preflight_video(path_str: str) -> dict[str, Any]:
    """Validate the MP4 locally (ISO BMFF ftyp + optional ffprobe); returns metadata."""
    path = Path(path_str).expanduser()
    meta = validate_video_file(path, use_ffprobe=True, strict_ffprobe=False)
    out = dict(meta)
    out["path"] = str(path)
    return out


def log_preflight(meta: dict[str, Any]) -> None:
    details = [f"size={meta.get('size')}B", f"brand={meta.get('major_brand', '?')}"]
    if meta.get("duration") is not None:
        details.append(f"duration={meta['duration']}s")
    if meta.get("width") and meta.get("height"):
        details.append(f"video={meta['width']}x{meta['height']}")
    if meta.get("codec"):
        details.append(f"codec={meta['codec']}")
    LOG.info("Pre-flight OK: %s (%s)", Path(str(meta.get("path", ""))).name, ", ".join(details))
    if meta.get("ffprobe") is False:
        LOG.warning("ffprobe could not read the file; continuing on ftyp pre-flight only")


def log_quota(signer: Any, *, label: str = "signing") -> None:
    """Log the latest QuotaStatus captured from X-Quota-* response headers (safe fields only)."""
    quota = getattr(signer, "last_quota", None)
    if isinstance(quota, QuotaStatus):
        LOG.info(
            "%s quota: plan=%s limit=%s remaining=%s reset_at=%s",
            label, quota.plan or "unknown", quota.limit if quota.limit is not None else "n/a",
            quota.remaining if quota.remaining is not None else "n/a", quota.reset_at or "n/a",
        )
        return
    if hasattr(quota, "to_dict"):
        data = quota.to_dict()
        if isinstance(data, dict):
            LOG.info("%s quota: %s", label, ", ".join(f"{k}={v}" for k, v in data.items()))
            return
    LOG.info("%s quota: unavailable (no X-Quota-* headers observed)", label)


def log_upload_result(result: Any) -> None:
    if not isinstance(result, dict):
        LOG.info("Upload finished")
        return
    aweme_id = result.get("aweme_id")
    if not aweme_id:
        aweme = result.get("aweme")
        if isinstance(aweme, dict):
            aweme_id = aweme.get("aweme_id")
    status_code = result.get("status_code")
    LOG.info("Upload finished: status_code=%s aweme_id=%s", status_code if status_code is not None else "n/a", aweme_id or "n/a")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="upload_video_proxy.py",
        description="Upload an MP4 via UploadAPI/AsyncUploadAPI through HTTP/SOCKS5 proxies with validate=True pre-flight and QuotaStatus logging.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Proxy URLs may embed credentials but are never printed (only count and schemes).\n"
            "Exit codes: 0 uploaded, 1 upload/transport error, 2 usage/pre-flight/config, 3 auth, 4 quota, 5 rate limited, 130 interrupted."
        ),
    )
    parser.add_argument("video", help="path to the MP4/MOV file to upload")
    parser.add_argument("--title", required=True, help="video caption/title")
    parser.add_argument("--session", default="", help="authenticated creator session: JSON/env file, cookie header, or raw sessionid (default: TIKTOKFLOW_SESSION)")
    parser.add_argument("--api-key", default="", help="signing API key (default: TIKTOKFLOW_API_KEY)")
    parser.add_argument("--signing-server", default="", help="signing server URL (default: TIKTOKFLOW_SIGNING_SERVER or the SDK default)")
    parser.add_argument("--platform", choices=("android", "ios"), default="android", help="mobile client platform (default: android)")
    parser.add_argument("--region", default="", help="optional region override for devices created from a raw sessionid (e.g. US)")
    parser.add_argument("--async", dest="use_async", action="store_true", help="use AsyncUploadAPI instead of sync UploadAPI")
    parser.add_argument("--hashtags", action="append", default=[], metavar="TAGS", help="comma/space separated hashtags; repeatable (e.g. --hashtags fyp,demo)")
    parser.add_argument("--privacy", type=int, choices=(0, 1, 2, 4), default=0, help="0=public (default), 1=private/self-only, 2=friends, 4=only subscribers; sent identically on iOS and Android")
    parser.add_argument("--music-id", default="", help="optional music_id to attach")
    parser.add_argument("--disable-comment", action="store_true", help="disable comments on the post")
    parser.add_argument("--disable-duet", action="store_true", help="disable duets on the post")
    parser.add_argument("--disable-stitch", action="store_true", help="disable stitches on the post")
    parser.add_argument("--cover-ts-ms", type=int, default=0, help="optional cover timestamp in milliseconds")
    parser.add_argument("--proxy", action="append", default=[], metavar="URL", help="proxy URL (http/https/socks5/socks5h); repeatable")
    parser.add_argument("--proxies-file", default="", metavar="PATH", help="file with one proxy URL per line")
    parser.add_argument("--proxy-rotate", choices=("round_robin", "random"), default="round_robin", help="proxy rotation mode (default: round_robin)")
    parser.add_argument("--rate-limit", type=float, default=0.0, metavar="RPS", help="optional client-side request rate cap in req/s (default: 0 = disabled)")
    parser.add_argument("--timeout", type=float, default=60.0, metavar="SECONDS", help="HTTP timeout (default: 60.0)")
    parser.add_argument("--dry-run", action="store_true", help="validate video/proxy/config and exit without network or credentials")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO", help="stderr log level (default: INFO)")
    return parser


def _validate_args(args: argparse.Namespace) -> str | None:
    if args.cover_ts_ms < 0:
        return "--cover-ts-ms must be >= 0"
    if args.rate_limit < 0:
        return "--rate-limit must be >= 0"
    if args.timeout <= 0:
        return "--timeout must be > 0"
    if not (args.session or os.environ.get("TIKTOKFLOW_SESSION", "")).strip() and not args.dry_run:
        return "Uploading needs an authenticated creator session: pass --session <file/json/cookie/SessionBundle> or set TIKTOKFLOW_SESSION"
    if not (args.api_key or os.environ.get("TIKTOKFLOW_API_KEY", "")).strip() and not args.dry_run:
        return "Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY"
    return None


def _client_options(args: argparse.Namespace, proxies: Sequence[str]) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "proxies": list(proxies) if proxies else None,
        "proxy_rotate": args.proxy_rotate,
        "timeout": args.timeout,
    }
    if args.rate_limit > 0:
        opts["rate_limit"] = args.rate_limit
    if args.region:
        opts["region"] = args.region
    return opts


def build_sync_client(args: argparse.Namespace, signer: RemoteSigner, proxies: Sequence[str]) -> Any:
    opts = _client_options(args, proxies)
    if args.platform == "ios":
        return IOSClient.from_session(args.session, signer=signer, **opts)
    return AndroidClient.from_session(args.session, signer=signer, **opts)


def build_async_client(args: argparse.Namespace, signer: AsyncRemoteSigner, proxies: Sequence[str]) -> Any:
    opts = _client_options(args, proxies)
    if args.platform == "ios":
        return AsyncIOSClient.from_session(args.session, signer=signer, **opts)
    return AsyncAndroidClient.from_session(args.session, signer=signer, **opts)


def _upload_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "title": args.title,
        "hashtags": parse_hashtags(args.hashtags),
        "music_id": args.music_id,
        "privacy": args.privacy,
        "disable_comment": args.disable_comment,
        "disable_duet": args.disable_duet,
        "disable_stitch": args.disable_stitch,
        "cover_ts_ms": args.cover_ts_ms,
        "validate": True,
    }


def call_upload(api: UploadAPI, args: argparse.Namespace) -> dict[str, Any]:
    """Invoke the sync UploadAPI with validate=True."""
    return api.upload_video(args.video, **_upload_kwargs(args))


async def call_upload_async(api: AsyncUploadAPI, args: argparse.Namespace) -> dict[str, Any]:
    """Invoke the AsyncUploadAPI with validate=True."""
    return await api.upload_video(args.video, **_upload_kwargs(args))


def _handle_exception(exc: BaseException) -> int:
    if isinstance(exc, QuotaExceededError):
        LOG.error(
            "Signing quota exhausted: plan=%s limit=%s remaining=%s reset_at=%s; upgrade: %s",
            exc.plan or "unknown", exc.limit, exc.remaining, exc.reset_at or "unknown", exc.upgrade_url or "n/a",
        )
        return EXIT_QUOTA
    if isinstance(exc, AuthError):
        LOG.error("Authentication failed (check API key / creator session): %s", exc)
        return EXIT_AUTH
    if isinstance(exc, RateLimitError):
        retry = f" retry_after={exc.retry_after:g}s" if exc.retry_after is not None else ""
        LOG.error("Rate limited by the signing server/API:%s", retry)
        return EXIT_RATE_LIMIT
    if isinstance(exc, InvalidRequest):
        LOG.error("Upload rejected or invalid: %s", exc)
        return EXIT_ERROR
    if isinstance(exc, (ServerError, TikTokError)):
        LOG.error("Upload failed: %s", exc)
        return EXIT_ERROR
    if isinstance(exc, OSError):
        LOG.error("Network/filesystem error during upload: %s", exc)
        return EXIT_ERROR
    raise exc


def _run_sync(args: argparse.Namespace, proxies: Sequence[str], signer: RemoteSigner) -> int:
    client: Any = None
    try:
        client = build_sync_client(args, signer, proxies)
        LOG.info(
            "Uploading %s via %s (%s, sync): title=%r privacy=%s proxies=%s rotate=%s",
            Path(args.video).name, type(client.upload).__name__, args.platform, args.title,
            args.privacy, describe_proxies(proxies), args.proxy_rotate,
        )
        result = call_upload(client.upload, args)
        log_upload_result(result)
        return EXIT_OK
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130
    except Exception as exc:
        return _handle_exception(exc)
    finally:
        try:
            if client is not None:
                client.close()
        finally:
            log_quota(signer, label="signing")
            signer.close()


async def _run_async(args: argparse.Namespace, proxies: Sequence[str], signer: AsyncRemoteSigner) -> int:
    client: Any = None
    try:
        client = build_async_client(args, signer, proxies)
        LOG.info(
            "Uploading %s via %s (%s, async): title=%r privacy=%s proxies=%s rotate=%s",
            Path(args.video).name, type(client.upload).__name__, args.platform, args.title,
            args.privacy, describe_proxies(proxies), args.proxy_rotate,
        )
        result = await call_upload_async(client.upload, args)
        log_upload_result(result)
        return EXIT_OK
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130
    except Exception as exc:
        return _handle_exception(exc)
    finally:
        try:
            if client is not None:
                await client.close()
        finally:
            log_quota(signer, label="signing")
            await signer.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)

    try:
        proxies = resolve_proxies(args)
    except (ValueError, OSError) as exc:
        LOG.error("Proxy configuration error: %s", exc)
        return EXIT_USAGE

    invalid = _validate_args(args)
    if invalid:
        LOG.error("%s", invalid)
        return EXIT_USAGE

    try:
        meta = preflight_video(args.video)
    except InvalidRequest as exc:
        LOG.error("Video pre-flight failed: %s", exc)
        return EXIT_USAGE
    except OSError as exc:
        LOG.error("Video pre-flight failed: %s", exc)
        return EXIT_USAGE
    log_preflight(meta)

    hashtags = parse_hashtags(args.hashtags)
    if args.dry_run:
        LOG.info(
            "Dry run: no network requests made; platform=%s async=%s; privacy=%s; hashtags=%s; proxies=%s rotate=%s; rate_limit=%s",
            args.platform, args.use_async, args.privacy, hashtags, describe_proxies(proxies),
            args.proxy_rotate, f"{args.rate_limit:g} req/s" if args.rate_limit > 0 else "unlimited",
        )
        return EXIT_OK

    session = (args.session or os.environ.get("TIKTOKFLOW_SESSION", "")).strip()
    api_key = (args.api_key or os.environ.get("TIKTOKFLOW_API_KEY", "")).strip()
    args.session = session
    signing_server = (args.signing_server or os.environ.get(SIGNING_SERVER_ENV, "") or DEFAULT_SIGNING_SERVER).strip()
    signer_timeout = min(args.timeout, 10.0)

    if args.use_async:
        try:
            ensure_async_proxy_support(proxies)
        except ValueError as exc:
            LOG.error("%s", exc)
            return EXIT_USAGE
        signer = AsyncRemoteSigner(signing_server, api_key, timeout=signer_timeout)
        try:
            return asyncio.run(_run_async(args, proxies, signer))
        except KeyboardInterrupt:
            LOG.error("Interrupted")
            return 130
    signer = RemoteSigner(signing_server, api_key, timeout=signer_timeout)
    return _run_sync(args, proxies, signer)


if __name__ == "__main__":
    raise SystemExit(main())
