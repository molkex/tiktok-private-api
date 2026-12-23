#!/usr/bin/env python3
"""Upload one or more videos through the mobile UploadAPI / AsyncUploadAPI behind a proxy pool.

Uses the SDK's mobile VOD upload flow (``authkey -> ApplyUploadInner -> POST bytes ->
CommitUploadInner -> create/aweme``) and shows the production wiring you need around it:

* **Batch uploads with bounded concurrency** -- pass one or more video paths positionally
  (``VIDEO [VIDEO ...]``). ``--title`` is required: give it once to use the same caption
  for every video, or repeat it once per video to pair titles by position (any other
  count is a usage error). ``--concurrency N`` (default 1, maximum 8) bounds uploads in
  flight; the effective concurrency is ``min(N, number of videos)``. Every upload gets
  an independent client instance (its own transport/connections and proxy rotation
  state) while the session, API key, and signer are shared, and each client is closed
  after its own upload. The signer is closed once after the batch. A failing upload does
  not stop the remaining uploads; exit status reports the first failure.
* **HTTP / SOCKS5 proxy support** -- pass ``--proxy URL`` (repeatable),
  ``--proxies-file PATH`` (one URL per line), or ``TIKTOKFLOW_PROXIES`` /
  ``TIKTOKFLOW_PROXY``. ``http://``, ``https://``, ``socks5://`` and ``socks5h://``
  are accepted and validated before any network call. A pool rotates per request
  (``--proxy-rotate round_robin|random``) in every account client's transport, and each
  upload index starts its pool at a rotated offset (``proxies[i % len:] + proxies[:i % len]``)
  so parallel uploads begin on different proxies when a pool is configured. Proxy URLs
  (which may contain credentials) are never logged; only their count and schemes are.
  SOCKS5 with ``--async`` needs ``pip install "httpx[socks]"`` (socksio); the sync path
  uses curl_cffi and supports SOCKS5 out of the box.
* **MP4 pre-flight with validate=True** -- every file is checked locally before any
  client is built or any network request is made (``validate_video_file``: non-empty
  ISO BMFF ``ftyp`` box, optional ffprobe metadata), and ``validate=True`` is also
  passed to ``upload_video`` so the SDK refuses an invalid file before fetching upload
  credentials. One invalid file fails the whole batch as a usage error before upload.
* **QuotaStatus logging** -- every request through the signing server can carry
  ``X-Plan`` / ``X-Quota-Limit`` / ``X-Quota-Remaining`` / ``X-Quota-Reset``; the
  signer stores them on ``signer.last_quota``. This example logs that snapshot after
  the batch (success or failure), handles ``QuotaExceededError`` (HTTP 402) with
  plan/limit/remaining/reset/upgrade info, and never logs the API key or session.
* **Authenticated creator session** -- uploading requires a logged-in creator
  account. Pass ``--session`` (path to a SessionBundle JSON/env file, a cookie
  header, or a raw sessionid) or set ``TIKTOKFLOW_SESSION``. Sync and async paths use
  ``UploadAPI`` / ``AsyncUploadAPI`` through the Android or iOS client; managed/upload
  semantics are unchanged.
* **Per-upload summary** -- after all uploads finish, a single ``Summary: {...}`` JSON
  line reports totals (``total`` / ``succeeded`` / ``failed`` / ``concurrency`` /
  ``platform`` / ``async``) and per-upload outcomes (``video`` basename, ``ok``,
  ``status_code``, ``aweme_id``, ``error_type``, ``error_message``, ``platform``).
  Summary fields never contain full paths, proxy URLs, or credentials.
* **Execution model** -- the sync path (no ``--async``) uploads sequentially when
  concurrency is 1 and uses a ``ThreadPoolExecutor`` (no asyncio driving the sync
  client) when concurrency > 1. The async path builds one ``AsyncRemoteSigner`` and
  runs all uploads as tasks guarded by an ``asyncio.Semaphore`` and awaited with
  ``asyncio.gather``.

Examples
  Dry run (validates every video and proxy list; no network, no credentials needed)::

      python examples/upload_video_proxy.py clip.mp4 --title "My clip" \
          --proxy "socks5://user:pass@host:1080" --dry-run

  Batch upload three clips, at most two in flight, one title per clip::

      python examples/upload_video_proxy.py a.mp4 b.mp4 c.mp4 \
          --title "Clip A" --title "Clip B" --title "Clip C" \
          --concurrency 2 --proxy-rotate round_robin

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

Exit codes: 0 all uploads succeeded, 1 upload/transport error, 2 usage/pre-flight/config,
3 auth, 4 signing quota exhausted, 5 rate limited, 130 interrupted. For a batch, the
exit code is the first failed upload's mapped code; exit 0 only when all succeed.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import logging
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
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

#: Upper bound accepted by ``--concurrency``; the effective batch parallelism is
#: ``min(concurrency, number of videos)``.
MAX_CONCURRENCY = 8
SUMMARY_PREFIX = "Summary: "
_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s'\"<>]+")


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


def preflight_photo(path_str: str) -> dict[str, Any]:
    """Validate a photo file locally (regular, readable, non-empty); returns metadata."""
    path = Path(path_str).expanduser()
    if not path.is_file():
        raise InvalidRequest(f"photo file not found: {path}")
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.read(1)
    except OSError as exc:
        raise InvalidRequest(f"cannot read photo file: {exc}") from exc
    if size <= 0:
        raise InvalidRequest("photo file is empty")
    return {"path": str(path), "size": size}


def log_preflight(meta: dict[str, Any]) -> None:
    details = [f"size={meta.get('size')}B"]
    if meta.get("major_brand"):
        details.append(f"brand={meta.get('major_brand')}")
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


def _video_paths(args: argparse.Namespace) -> list[str]:
    """Return the positional video paths as a list (tolerates a legacy single string)."""
    videos = getattr(args, "video", ())
    if isinstance(videos, (str, os.PathLike)):
        return [str(videos)]
    return [str(video) for video in videos]


def resolve_titles(videos: Sequence[str], titles: Sequence[str] | str) -> list[str]:
    """Resolve per-video titles from repeated ``--title`` values.

    One title applies to every video; otherwise there must be exactly one title per
    video, paired by position. Any other count is a usage error (``ValueError``).
    """
    video_list = [str(video) for video in videos]
    if isinstance(titles, str):
        title_list = [titles]
    else:
        title_list = [str(title) for title in titles]
    if len(title_list) == 1:
        return title_list * len(video_list)
    if len(title_list) == len(video_list):
        return title_list
    raise ValueError(
        "--title must be given once (applies to every video) or once per video: "
        f"got {len(title_list)} title value(s) for {len(video_list)} video(s)"
    )


def resolve_video_titles(args: argparse.Namespace) -> list[str]:
    """Return one title per positional video, validating the pairing."""
    return resolve_titles(_video_paths(args), getattr(args, "title", []))


def proxies_for_upload(proxies: Sequence[str], index: int) -> list[str]:
    """Rotate the proxy pool's starting offset for upload ``index``.

    Upload 0 sees the configured order; upload ``i`` starts at ``i % len(proxies)`` so
    concurrent uploads build their independent transports on different proxies. The
    client's per-request rotation still applies inside each transport.
    """
    pool = list(proxies)
    if not pool:
        return []
    offset = index % len(pool)
    return pool[offset:] + pool[:offset]


def _redaction_tokens(proxies: Sequence[str] = (), secrets: Sequence[str] = ()) -> list[str]:
    """Build longest-first literal tokens that must never appear in summaries/logs."""
    tokens: set[str] = set()
    for value in [*proxies, *secrets]:
        text = str(value).strip()
        if text:
            tokens.add(text)
    for proxy in proxies:
        try:
            parts = urlsplit(str(proxy))
        except ValueError:
            continue
        for part in (parts.netloc, parts.hostname):
            if part:
                tokens.add(part)
    return sorted(tokens, key=len, reverse=True)


def sanitize_error_message(exc: BaseException | str, redact: Sequence[str] = ()) -> str:
    """Return an error message safe for logs/summary: no credentials or URLs."""
    text = str(exc)
    for token in sorted((str(t) for t in redact if str(t)), key=len, reverse=True):
        text = text.replace(token, "<redacted>")
    text = _URL_RE.sub("<redacted-url>", text)
    if text:
        return text
    return type(exc).__name__ if isinstance(exc, BaseException) else text


def _extract_result_fields(result: Any) -> tuple[Any, Any]:
    """Extract ``(status_code, aweme_id)`` from an UploadAPI result."""
    if not isinstance(result, dict):
        return None, None
    aweme_id = result.get("aweme_id")
    if not aweme_id:
        aweme = result.get("aweme")
        if isinstance(aweme, dict):
            aweme_id = aweme.get("aweme_id")
    return result.get("status_code"), aweme_id


def make_upload_outcome(
    video_path: str,
    platform: str,
    *,
    result: Any = None,
    error: BaseException | None = None,
    redact: Sequence[str] = (),
) -> dict[str, Any]:
    """Build one stable per-upload summary record (basename only, safe error text)."""
    video_name = Path(str(video_path)).name
    if error is not None:
        return {
            "video": video_name,
            "ok": False,
            "status_code": None,
            "aweme_id": None,
            "error_type": type(error).__name__,
            "error_message": sanitize_error_message(error, redact),
            "platform": platform,
        }
    status_code, aweme_id = _extract_result_fields(result)
    return {
        "video": video_name,
        "ok": True,
        "status_code": status_code,
        "aweme_id": aweme_id,
        "error_type": None,
        "error_message": None,
        "platform": platform,
    }


def build_summary(
    platform: str,
    outcomes: Sequence[dict[str, Any]],
    *,
    concurrency: int,
    use_async: bool,
) -> dict[str, Any]:
    """Aggregate per-upload outcomes into the stable JSON summary payload."""
    uploads = [dict(outcome) for outcome in outcomes]
    succeeded = sum(1 for outcome in uploads if outcome.get("ok"))
    return {
        "async": bool(use_async),
        "concurrency": concurrency,
        "failed": len(uploads) - succeeded,
        "platform": platform,
        "succeeded": succeeded,
        "total": len(uploads),
        "uploads": uploads,
    }


def log_summary(summary: dict[str, Any]) -> None:
    """Emit one parseable JSON summary line (``Summary: {...}``)."""
    LOG.info("%s%s", SUMMARY_PREFIX, json.dumps(summary, sort_keys=True, ensure_ascii=False, default=str))


def log_upload_start(
    args: argparse.Namespace,
    client: Any,
    video_path: str,
    title: str,
    proxies: Sequence[str],
    mode: str,
) -> None:
    LOG.info(
        "Uploading %s via %s (%s, %s): title=%r privacy=%s proxies=%s rotate=%s mode=%s",
        Path(str(video_path)).name, type(client.upload).__name__, args.platform, mode,
        title, args.privacy, describe_proxies(proxies), args.proxy_rotate,
        getattr(args, "mode", "video"),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="upload_video_proxy.py",
        description=(
            "Upload one or more MP4s via UploadAPI/AsyncUploadAPI through HTTP/SOCKS5 "
            "proxies with validate=True pre-flight, bounded batch concurrency, "
            "per-upload summary, and QuotaStatus logging."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Proxy URLs may embed credentials but are never printed (only count and schemes).\n"
            f"Each upload gets an independent client; session, API key, and signer are shared. "
            f"--concurrency accepts 1..{MAX_CONCURRENCY} (default 1); effective concurrency is min(N, videos).\n"
            "One --title applies to all videos, or repeat --title once per video.\n"
            "Exit codes: 0 all uploads succeeded, 1 upload/transport error, 2 usage/pre-flight/config, "
            "3 auth, 4 quota, 5 rate limited, 130 interrupted (batch: first failure's code)."
        ),
    )
    parser.add_argument("video", nargs="+", metavar="VIDEO", help="path(s) to the MP4/MOV file(s) to upload (one or more)")
    parser.add_argument(
        "--title", action="append", required=True, metavar="TITLE",
        help="video caption/title; give once to apply to every video, or repeat once per video in order",
    )
    parser.add_argument(
        "--concurrency", type=int, default=1, metavar="N",
        help=f"maximum parallel uploads, 1..{MAX_CONCURRENCY} (default: 1); effective = min(N, number of videos)",
    )
    parser.add_argument("--session", default="", help="authenticated creator session: JSON/env file, cookie header, or raw sessionid (default: TIKTOKFLOW_SESSION)")
    parser.add_argument("--api-key", default="", help="signing API key (default: TIKTOKFLOW_API_KEY)")
    parser.add_argument("--signing-server", default="", help="signing server URL (default: TIKTOKFLOW_SIGNING_SERVER or the SDK default)")
    parser.add_argument("--platform", choices=("android", "ios"), default="android", help="mobile client platform (default: android)")
    parser.add_argument("--mode", choices=("video", "photo"), default="video", help="upload mode: video (default) or photo (upload_photo; each positional path is a one-photo post)")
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
    if args.concurrency < 1 or args.concurrency > MAX_CONCURRENCY:
        return f"--concurrency must be between 1 and {MAX_CONCURRENCY} (got {args.concurrency})"
    try:
        resolve_video_titles(args)
    except ValueError as exc:
        return str(exc)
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


def _upload_kwargs(args: argparse.Namespace, title: str | None = None) -> dict[str, Any]:
    if title is None:
        raw_titles = getattr(args, "title", [])
        videos = _video_paths(args)
        if videos:
            titles = resolve_titles(videos, raw_titles)
            title = titles[0] if titles else ""
        elif isinstance(raw_titles, str):
            title = raw_titles
        else:
            title = str(raw_titles[0]) if raw_titles else ""
    common = {
        "title": title,
        "hashtags": parse_hashtags(args.hashtags),
        "music_id": args.music_id,
        "privacy": args.privacy,
        "disable_comment": args.disable_comment,
    }
    if getattr(args, "mode", "video") == "photo":
        return common
    return {
        **common,
        "disable_duet": args.disable_duet,
        "disable_stitch": args.disable_stitch,
        "cover_ts_ms": args.cover_ts_ms,
        "validate": True,
    }


def _resolve_upload_call(
    args: argparse.Namespace,
    path: str | None,
    title: str | None,
) -> tuple[str, str]:
    if path is None:
        videos = _video_paths(args)
        target = videos[0] if videos else ""
    else:
        target = str(path)
    if title is None:
        resolved = resolve_titles([target], getattr(args, "title", []))
        title = resolved[0] if resolved else ""
    return target, title


def call_upload(
    api: UploadAPI,
    args: argparse.Namespace,
    path: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Invoke the sync UploadAPI for one video (or UploadAPI.upload_photo in photo mode)."""
    target, resolved_title = _resolve_upload_call(args, path, title)
    if getattr(args, "mode", "video") == "photo":
        return api.upload_photo([target], **_upload_kwargs(args, resolved_title))
    return api.upload_video(target, **_upload_kwargs(args, resolved_title))


async def call_upload_async(
    api: AsyncUploadAPI,
    args: argparse.Namespace,
    path: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Invoke the AsyncUploadAPI for one video (or upload_photo in photo mode)."""
    target, resolved_title = _resolve_upload_call(args, path, title)
    if getattr(args, "mode", "video") == "photo":
        return await api.upload_photo([target], **_upload_kwargs(args, resolved_title))
    return await api.upload_video(target, **_upload_kwargs(args, resolved_title))


def _handle_exception(exc: BaseException, redact: Sequence[str] = ()) -> int:
    if isinstance(exc, KeyboardInterrupt):
        LOG.error("Interrupted")
        return 130
    if isinstance(exc, QuotaExceededError):
        LOG.error(
            "Signing quota exhausted: plan=%s limit=%s remaining=%s reset_at=%s; upgrade: %s",
            exc.plan or "unknown", exc.limit, exc.remaining, exc.reset_at or "unknown", exc.upgrade_url or "n/a",
        )
        return EXIT_QUOTA
    if isinstance(exc, AuthError):
        LOG.error("Authentication failed (check API key / creator session): %s", sanitize_error_message(exc, redact))
        return EXIT_AUTH
    if isinstance(exc, RateLimitError):
        retry = f" retry_after={exc.retry_after:g}s" if exc.retry_after is not None else ""
        LOG.error("Rate limited by the signing server/API:%s", retry)
        return EXIT_RATE_LIMIT
    if isinstance(exc, InvalidRequest):
        LOG.error("Upload rejected or invalid: %s", sanitize_error_message(exc, redact))
        return EXIT_ERROR
    if isinstance(exc, (ServerError, TikTokError)):
        LOG.error("Upload failed: %s", sanitize_error_message(exc, redact))
        return EXIT_ERROR
    if isinstance(exc, OSError):
        LOG.error("Network/filesystem error during upload: %s", sanitize_error_message(exc, redact))
        return EXIT_ERROR
    raise exc


def _run_one_sync(
    args: argparse.Namespace,
    proxies: Sequence[str],
    signer: RemoteSigner,
    index: int,
    video: str,
    title: str,
    redact: Sequence[str],
) -> tuple[dict[str, Any], BaseException | None]:
    """Upload one video with its own client; returns (summary record, error)."""
    client: Any = None
    client_proxies = proxies_for_upload(proxies, index)
    try:
        client = build_sync_client(args, signer, client_proxies)
        log_upload_start(args, client, video, title, client_proxies, "sync")
        result = call_upload(client.upload, args, path=video, title=title)
        log_upload_result(result)
        return make_upload_outcome(video, args.platform, result=result), None
    except KeyboardInterrupt as exc:
        return make_upload_outcome(video, args.platform, error=exc, redact=redact), exc
    except Exception as exc:  # noqa: BLE001 - record any failure and keep the batch running
        return make_upload_outcome(video, args.platform, error=exc, redact=redact), exc
    finally:
        if client is not None:
            client.close()


def _run_sync(
    args: argparse.Namespace,
    proxies: Sequence[str],
    signer: RemoteSigner,
    redact: Sequence[str] = (),
) -> int:
    videos = _video_paths(args)
    try:
        titles = resolve_video_titles(args)
    except ValueError as exc:
        LOG.error("%s", exc)
        return EXIT_USAGE
    effective = min(args.concurrency, len(videos))
    outcomes: list[dict[str, Any]] = []
    failures: list[tuple[int, BaseException]] = []
    try:
        if effective <= 1:
            # Sequential flow for one upload or --concurrency 1: one client per upload,
            # closed before the next starts; the shared signer is closed once below.
            for index, (video, title) in enumerate(zip(videos, titles)):
                outcome, error = _run_one_sync(args, proxies, signer, index, video, title, redact)
                outcomes.append(outcome)
                if error is not None:
                    failures.append((index, error))
        else:
            # Sync concurrency uses threads, never asyncio around the sync client.
            with ThreadPoolExecutor(max_workers=effective) as pool:
                futures = [
                    pool.submit(_run_one_sync, args, proxies, signer, index, video, title, redact)
                    for index, (video, title) in enumerate(zip(videos, titles))
                ]
                results = [future.result() for future in futures]
            for index, (outcome, error) in enumerate(results):
                outcomes.append(outcome)
                if error is not None:
                    failures.append((index, error))
        log_summary(build_summary(args.platform, outcomes, concurrency=effective, use_async=False))
        if failures:
            return _handle_exception(failures[0][1], redact)
        return EXIT_OK
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130
    finally:
        try:
            log_quota(signer, label="signing")
        finally:
            signer.close()


async def _run_one_async(
    args: argparse.Namespace,
    proxies: Sequence[str],
    signer: AsyncRemoteSigner,
    index: int,
    video: str,
    title: str,
    semaphore: asyncio.Semaphore,
    redact: Sequence[str],
) -> tuple[dict[str, Any], BaseException | None]:
    """Upload one video with its own async client, bounded by the semaphore."""
    client: Any = None
    client_proxies = proxies_for_upload(proxies, index)
    async with semaphore:
        try:
            client = build_async_client(args, signer, client_proxies)
            log_upload_start(args, client, video, title, client_proxies, "async")
            result = await call_upload_async(client.upload, args, path=video, title=title)
            log_upload_result(result)
            return make_upload_outcome(video, args.platform, result=result), None
        except KeyboardInterrupt as exc:
            return make_upload_outcome(video, args.platform, error=exc, redact=redact), exc
        except Exception as exc:  # noqa: BLE001 - record any failure and keep the batch running
            return make_upload_outcome(video, args.platform, error=exc, redact=redact), exc
        finally:
            if client is not None:
                await client.close()


async def _run_async(
    args: argparse.Namespace,
    proxies: Sequence[str],
    signer: AsyncRemoteSigner,
    redact: Sequence[str] = (),
) -> int:
    videos = _video_paths(args)
    try:
        titles = resolve_video_titles(args)
    except ValueError as exc:
        LOG.error("%s", exc)
        return EXIT_USAGE
    effective = min(args.concurrency, len(videos))
    semaphore = asyncio.Semaphore(effective)
    outcomes: list[dict[str, Any]] = []
    failures: list[tuple[int, BaseException]] = []
    try:
        tasks = [
            asyncio.create_task(
                _run_one_async(args, proxies, signer, index, video, title, semaphore, redact)
            )
            for index, (video, title) in enumerate(zip(videos, titles))
        ]
        results = await asyncio.gather(*tasks)
        for index, (outcome, error) in enumerate(results):
            outcomes.append(outcome)
            if error is not None:
                failures.append((index, error))
        log_summary(build_summary(args.platform, outcomes, concurrency=effective, use_async=True))
        if failures:
            return _handle_exception(failures[0][1], redact)
        return EXIT_OK
    except asyncio.CancelledError:
        raise
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130
    finally:
        try:
            log_quota(signer, label="signing")
        finally:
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

    videos = _video_paths(args)
    metas: list[dict[str, Any]] = []
    for video in videos:
        try:
            if getattr(args, "mode", "video") == "photo":
                metas.append(preflight_photo(video))
            else:
                metas.append(preflight_video(video))
        except InvalidRequest as exc:
            label = "Photo" if getattr(args, "mode", "video") == "photo" else "Video"
            LOG.error("%s pre-flight failed: %s", label, exc)
            return EXIT_USAGE
        except OSError as exc:
            label = "Photo" if getattr(args, "mode", "video") == "photo" else "Video"
            LOG.error("%s pre-flight failed: %s", label, exc)
            return EXIT_USAGE
    for meta in metas:
        log_preflight(meta)

    hashtags = parse_hashtags(args.hashtags)
    effective_concurrency = min(args.concurrency, len(videos))
    if args.dry_run:
        provided_titles = 1 if isinstance(args.title, str) else len(args.title)
        LOG.info(
            "Dry run: no network requests made; mode=%s; batch_size=%d; concurrency=%d (effective=%d); platform=%s async=%s; titles=%d (resolved_titles=%d); privacy=%s; hashtags=%s; proxies=%s rotate=%s; rate_limit=%s",
            getattr(args, "mode", "video"),
            len(videos), args.concurrency, effective_concurrency, args.platform, args.use_async,
            provided_titles, len(videos), args.privacy, hashtags, describe_proxies(proxies),
            args.proxy_rotate, f"{args.rate_limit:g} req/s" if args.rate_limit > 0 else "unlimited",
        )
        return EXIT_OK

    session = (args.session or os.environ.get("TIKTOKFLOW_SESSION", "")).strip()
    api_key = (args.api_key or os.environ.get("TIKTOKFLOW_API_KEY", "")).strip()
    args.session = session
    signing_server = (args.signing_server or os.environ.get(SIGNING_SERVER_ENV, "") or DEFAULT_SIGNING_SERVER).strip()
    signer_timeout = min(args.timeout, 10.0)
    redact = _redaction_tokens(proxies, (api_key, session))

    if args.use_async:
        try:
            ensure_async_proxy_support(proxies)
        except ValueError as exc:
            LOG.error("%s", exc)
            return EXIT_USAGE
        signer = AsyncRemoteSigner(signing_server, api_key, timeout=signer_timeout)
        try:
            return asyncio.run(_run_async(args, proxies, signer, redact))
        except KeyboardInterrupt:
            LOG.error("Interrupted")
            return 130
    signer = RemoteSigner(signing_server, api_key, timeout=signer_timeout)
    return _run_sync(args, proxies, signer, redact)


if __name__ == "__main__":
    raise SystemExit(main())
