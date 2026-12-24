#!/usr/bin/env python3
"""Zero-device OAuth Direct Post CLI example (creator info, publish, status poll).

Built on :class:`tiktokflow.api.direct_post.DirectPostAPI` (TikTok's official
Content Posting API, ``https://open.tiktokapis.com/v2/post/publish/...``).
Runs over pure HTTP with **zero** mobile session, **zero** cookies, **zero**
signing key, and **zero** device emulator.

.. note::
   ``DirectPostAPI`` supports local ``FILE_UPLOAD`` (``.mp4``, ``.mov``, or
   ``.webm`` up to 4 GB) via ``publish_video(path, post=...)``. Remote URL pull
   (``PULL_FROM_URL``) is not implemented in ``DirectPostAPI``.

Modes (safe by default)
  * **Creator info** (``--creator-info``, or default when no mode flag is set):
    calls read-only ``api.creator_info()`` to inspect the authorized creator's
    username, available privacy levels, interaction flags, and max duration.
  * **Status check** (``--publish-id ID``): calls ``api.get_status(ID)`` once
    (or polls until terminal state when ``--poll-status`` is set). Never
    uploads or resubmits video bytes.
  * **Publish** (``--video-file PATH``): pre-flights the local video file,
    queries ``api.creator_info()``, builds a :class:`VideoPost` with explicit
    ``--consent``, calls ``api.publish_video(path, post=post)`` once, and
    optionally polls ``api.get_status(publish_id)`` with ``--poll-status``.
    If ``VideoTransferError`` occurs, the video is **never** resubmitted; the
    existing ``publish_id`` is returned (or polled if ``--poll-status`` is set).
  * **Dry run** (``--dry-run``): validates CLI arguments and local video file
    (when provided) without requiring an OAuth token, making network calls, or
    writing output files. Prints a JSON execution plan to stdout.

Token resolution order (value is never logged or printed)
  1. ``--token`` (prefer env vars in production to avoid shell history leaks)
  2. ``--token-file``
  3. ``TIKTOK_OAUTH_ACCESS_TOKEN``
  4. ``TIKTOK_ACCESS_TOKEN`` (shared default with ``tiktokflow`` CLI/MCP)

Examples
  Dry run (completely offline, no token required)::

      python examples/direct_post_publish.py --creator-info --dry-run

      python examples/direct_post_publish.py \
          --video-file clip.mp4 --title "Demo clip" \
          --privacy SELF_ONLY --duration-sec 14.2 --consent \
          --poll-status --dry-run

  Read-only creator info check::

      export TIKTOK_OAUTH_ACCESS_TOKEN=...   # OAuth user token with video.publish
      python examples/direct_post_publish.py --creator-info

  Publish a local clip and poll until PUBLISH_COMPLETE or FAILED::

      export TIKTOK_OAUTH_ACCESS_TOKEN=...
      python examples/direct_post_publish.py \
          --video-file clip.mp4 --title "Demo clip" \
          --privacy SELF_ONLY --duration-sec 14.2 --consent \
          --allow-comment --poll-status --output result.json

  Check or poll an existing publish_id::

      python examples/direct_post_publish.py --publish-id 7300... --poll-status

Exit codes: 0 success (including dry-run, creator-info, and PUBLISH_COMPLETE),
1 runtime/API/FAILED/transfer error, 2 usage/validation/missing token error,
3 OAuth auth error, 4 polling timeout, 5 rate limited, 130 interrupted.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tiktokflow.api.direct_post import (
    DirectPostAPI,
    PostStatus,
    VideoPost,
    VideoTransferError,
)
from tiktokflow.errors import (
    AuthError,
    InvalidRequest,
    RateLimitError,
    ServerError,
    TikTokError,
)

LOG = logging.getLogger("direct_post_publish")

TOKEN_ENV = "TIKTOK_OAUTH_ACCESS_TOKEN"
FALLBACK_TOKEN_ENV = "TIKTOK_ACCESS_TOKEN"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_TIMEOUT = 4
EXIT_RATE_LIMIT = 5

PRIVACY_CHOICES: tuple[str, ...] = (
    "PUBLIC_TO_EVERYONE",
    "MUTUAL_FOLLOW_FRIENDS",
    "FOLLOWER_OF_CREATOR",
    "SELF_ONLY",
)
_VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".webm"})
_MAX_VIDEO_BYTES = 4 * 1024**3
_TOKEN_RE = re.compile(r"[!-~]+")

DEFAULT_TIMEOUT = 60.0
DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_POLL_TIMEOUT = 300.0
DEFAULT_MAX_POLLS = 60


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def _safe_error_text(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:240]


def preflight_video(path_str: str) -> dict[str, Any]:
    """Validate a local video file against Direct Post limits before network I/O."""
    path = Path(path_str).expanduser()
    if not path.is_file():
        raise InvalidRequest(f"Video file not found: {path}")
    size = path.stat().st_size
    if size <= 0:
        raise InvalidRequest("Video file is empty")
    if size > _MAX_VIDEO_BYTES:
        raise InvalidRequest("Video file exceeds the 4 GB Direct Post limit")
    suffix = path.suffix.lower()
    if suffix not in _VIDEO_SUFFIXES:
        raise InvalidRequest(
            "Unsupported video extension; Direct Post accepts .mp4, .mov, or .webm"
        )
    return {"path": str(path), "name": path.name, "size": size, "suffix": suffix}


def resolve_token(args: argparse.Namespace) -> str:
    """Read the OAuth user token without logging or returning its source content."""
    token = ""
    source = ""
    if args.token:
        token = str(args.token).strip()
        source = "--token"
    elif args.token_file:
        path = Path(args.token_file).expanduser()
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError:
            raise ValueError("Could not read --token-file") from None
        source = "--token-file"
    else:
        for env_name in (TOKEN_ENV, FALLBACK_TOKEN_ENV):
            candidate = os.environ.get(env_name, "").strip()
            if candidate:
                token = candidate
                source = f"${env_name}"
                break
    if not token:
        raise ValueError(
            f"Missing OAuth access token: pass --token, --token-file, or set "
            f"{TOKEN_ENV} (or {FALLBACK_TOKEN_ENV})"
        )
    if not _TOKEN_RE.fullmatch(token):
        raise ValueError("OAuth access token contains whitespace or non-printable characters")
    LOG.debug("Loaded OAuth token from %s", source)
    return token


def write_output(text: str, output_path: str) -> None:
    """Write JSON output to stdout (``""`` / ``"-"``) or atomically to a file."""
    target = str(output_path or "").strip()
    if not target or target == "-":
        sys.stdout.write(text)
        sys.stdout.flush()
        return

    path = Path(target).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _status_payload(publish_id: str, status: PostStatus) -> dict[str, Any]:
    return {
        "publish_id": publish_id,
        "status": status.status,
        "published": status.published,
        "public_post_ids": list(status.public_post_ids),
        "fail_reason": status.fail_reason,
    }


@dataclass
class PollOutcome:
    """Result of polling ``DirectPostAPI.get_status`` for one ``publish_id``."""

    status: PostStatus | None
    polls: int
    timed_out: bool
    rate_limit_waits: int = 0

    @property
    def published(self) -> bool:
        return bool(self.status and self.status.published)

    @property
    def failed(self) -> bool:
        return bool(self.status and self.status.status == "FAILED")


def poll_status(
    api: Any,
    publish_id: str,
    *,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    poll_timeout: float = DEFAULT_POLL_TIMEOUT,
    max_polls: int = DEFAULT_MAX_POLLS,
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> PollOutcome:
    """Poll ``api.get_status(publish_id)`` until complete, failed, or out of budget."""
    deadline = clock() + poll_timeout
    last: PostStatus | None = None
    previous_state: str | None = None
    polls = 0
    rate_limit_waits = 0

    while True:
        if max_polls > 0 and polls >= max_polls:
            return PollOutcome(last, polls, True, rate_limit_waits)
        if polls > 0 and clock() >= deadline:
            return PollOutcome(last, polls, True, rate_limit_waits)
        polls += 1
        try:
            status = api.get_status(publish_id)
        except (RateLimitError, ServerError) as exc:
            remaining = deadline - clock()
            wait = max(0.0, float(poll_interval))
            if isinstance(exc, RateLimitError):
                rate_limit_waits += 1
                retry = exc.retry_after
                if retry is not None and math.isfinite(retry) and retry >= 0:
                    wait = max(wait, float(retry))
                LOG.warning(
                    "Status poll rate limited for publish_id=%s (poll %d); waiting %.1fs",
                    publish_id,
                    polls,
                    min(wait, remaining) if remaining > 0 else wait,
                )
            else:
                LOG.warning(
                    "Transient status poll error for publish_id=%s (poll %d): %s",
                    publish_id,
                    polls,
                    _safe_error_text(exc),
                )
            if remaining <= 0 or (max_polls > 0 and polls >= max_polls):
                return PollOutcome(last, polls, True, rate_limit_waits)
            sleep(min(wait, remaining))
            continue

        last = status
        if status.status != previous_state:
            previous_state = status.status
            LOG.info("publish_id=%s poll=%d status=%s", publish_id, polls, status.status)
        if status.published or status.status == "FAILED":
            return PollOutcome(status, polls, False, rate_limit_waits)

        remaining = deadline - clock()
        if remaining <= 0 or (max_polls > 0 and polls >= max_polls):
            return PollOutcome(status, polls, True, rate_limit_waits)
        sleep(min(max(0.0, float(poll_interval)), remaining))


def _resolve_mode(args: argparse.Namespace) -> str:
    video_file = str(args.video_file or "").strip()
    publish_id = str(args.publish_id or "").strip()
    selected = [
        name
        for name, active in (
            ("creator-info", bool(args.creator_info)),
            ("publish", bool(video_file)),
            ("status", bool(publish_id)),
        )
        if active
    ]
    if len(selected) > 1:
        raise ValueError(
            "Choose only one mode: --creator-info, --video-file, or --publish-id"
        )
    if not selected:
        # Safe read-only default: inspect authorized creator without mutating anything.
        return "creator-info"
    return selected[0]


def _validate_args(args: argparse.Namespace) -> str:
    if args.timeout <= 0:
        raise ValueError("--timeout must be > 0")
    if args.poll_interval < 0:
        raise ValueError("--poll-interval must be >= 0")
    if args.poll_timeout <= 0:
        raise ValueError("--poll-timeout must be > 0")
    if args.max_polls < 0:
        raise ValueError("--max-polls must be >= 0")
    if args.max_polls == 0 and args.poll_interval <= 0:
        raise ValueError("--poll-interval must be > 0 when --max-polls is 0")

    mode = _resolve_mode(args)
    if mode == "publish":
        if args.title is None:
            raise ValueError("--title is required when using --video-file")
        if args.privacy is None:
            raise ValueError(
                "--privacy is required when using --video-file "
                f"(one of: {', '.join(PRIVACY_CHOICES)})"
            )
        if args.duration_sec is None:
            raise ValueError(
                "--duration-sec is required when using --video-file "
                "(measured duration in seconds, 0 < d <= 600)"
            )
        if not math.isfinite(args.duration_sec) or not 0 < args.duration_sec <= 600:
            raise ValueError("--duration-sec must be a finite number in (0, 600]")
        if not args.consent:
            raise ValueError(
                "Refusing to publish without explicit creator consent: pass --consent"
            )
        if args.brand_content_toggle and args.privacy == "SELF_ONLY":
            raise ValueError("Branded content cannot use SELF_ONLY privacy")
    elif mode == "status":
        if not str(args.publish_id).strip():
            raise ValueError("--publish-id must not be empty")
    return mode


def build_dry_run_plan(
    *,
    mode: str,
    args: argparse.Namespace,
    video_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an offline preview of the Direct Post execution plan."""
    endpoints: list[str]
    if mode == "creator-info":
        endpoints = ["POST /v2/post/publish/creator_info/query/"]
    elif mode == "status":
        endpoints = ["POST /v2/post/publish/status/fetch/"]
        if args.poll_status:
            endpoints[0] += " (polled)"
    else:
        endpoints = [
            "POST /v2/post/publish/creator_info/query/",
            "POST /v2/post/publish/video/init/",
            "PUT https://open-upload.tiktokapis.com/... (chunked FILE_UPLOAD)",
        ]
        if args.poll_status:
            endpoints.append("POST /v2/post/publish/status/fetch/ (polled)")

    plan: dict[str, Any] = {
        "dry_run": True,
        "mode": mode,
        "output": str(args.output or "").strip() or "stdout",
        "timeout": args.timeout,
        "planned_endpoints": endpoints,
    }
    if mode == "status":
        plan["publish_id"] = str(args.publish_id).strip()
        plan["poll_status"] = bool(args.poll_status)
        if args.poll_status:
            plan["poll_interval"] = args.poll_interval
            plan["poll_timeout"] = args.poll_timeout
            plan["max_polls"] = args.max_polls
    elif mode == "publish":
        plan["video"] = video_meta or {}
        plan["creator_username"] = str(args.creator or "").strip() or "(from creator_info)"
        plan["title"] = args.title
        plan["privacy_level"] = args.privacy
        plan["duration_sec"] = args.duration_sec
        plan["consent"] = bool(args.consent)
        plan["allow_comment"] = bool(args.allow_comment)
        plan["allow_duet"] = bool(args.allow_duet)
        plan["allow_stitch"] = bool(args.allow_stitch)
        plan["brand_content_toggle"] = bool(args.brand_content_toggle)
        plan["brand_organic_toggle"] = bool(args.brand_organic_toggle)
        plan["is_aigc"] = bool(args.is_aigc)
        plan["poll_status"] = bool(args.poll_status)
        if args.poll_status:
            plan["poll_interval"] = args.poll_interval
            plan["poll_timeout"] = args.poll_timeout
            plan["max_polls"] = args.max_polls
    return plan


def build_post(args: argparse.Namespace, creator: dict[str, Any]) -> VideoPost:
    username = (str(args.creator or "").strip() or str(creator.get("creator_username") or "").strip())
    if not username:
        raise InvalidRequest("creator_info did not include creator_username; pass --creator")
    return VideoPost(
        creator_username=username,
        title=args.title,
        privacy_level=args.privacy,
        duration_sec=float(args.duration_sec),
        consent=bool(args.consent),
        allow_comment=bool(args.allow_comment),
        allow_duet=bool(args.allow_duet),
        allow_stitch=bool(args.allow_stitch),
        brand_content_toggle=bool(args.brand_content_toggle),
        brand_organic_toggle=bool(args.brand_organic_toggle),
        is_aigc=bool(args.is_aigc),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="direct_post_publish.py",
        description=(
            "Zero-device OAuth Direct Post CLI built on tiktokflow.api.direct_post.DirectPostAPI. "
            "Defaults to read-only creator_info when no mode flag is given."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            f"OAuth token (video.publish): --token, --token-file, {TOKEN_ENV}, or {FALLBACK_TOKEN_ENV}.\n"
            "Token values are never logged or printed.\n"
            "Exit codes: 0 ok/dry-run/PUBLISH_COMPLETE, 1 runtime/FAILED/transfer, "
            "2 usage/config/missing token, 3 auth, 4 poll timeout, 5 rate limited, 130 interrupt."
        ),
    )
    parser.add_argument(
        "--token",
        default="",
        metavar="TOKEN",
        help=f"OAuth user access token with video.publish (prefer {TOKEN_ENV} env var)",
    )
    parser.add_argument(
        "--token-file",
        default="",
        metavar="PATH",
        help="read the OAuth user access token from a file",
    )
    parser.add_argument(
        "--creator-info",
        action="store_true",
        help="query authorized creator info (read-only; default when no mode flag is set)",
    )
    parser.add_argument(
        "--video-file",
        default="",
        metavar="PATH",
        help="local MP4/MOV/WebM file (<= 4 GB) to publish via DirectPostAPI.publish_video",
    )
    parser.add_argument(
        "--publish-id",
        default="",
        metavar="ID",
        help="existing publish_id to check via DirectPostAPI.get_status (never resubmits)",
    )
    parser.add_argument("--title", default=None, help="post caption/title (required with --video-file)")
    parser.add_argument(
        "--privacy",
        choices=PRIVACY_CHOICES,
        default=None,
        help="creator-chosen privacy level (required with --video-file)",
    )
    parser.add_argument(
        "--duration-sec",
        type=float,
        default=None,
        metavar="SECONDS",
        help="measured video duration in seconds, 0 < d <= 600 (required with --video-file)",
    )
    parser.add_argument(
        "--creator",
        default="",
        help="creator username override (default: authorized creator from creator_info)",
    )
    parser.add_argument(
        "--consent",
        action="store_true",
        help="confirm explicit creator consent for this video and settings (required with --video-file)",
    )
    parser.add_argument("--allow-comment", action="store_true", help="allow comments")
    parser.add_argument("--allow-duet", action="store_true", help="allow duets")
    parser.add_argument("--allow-stitch", action="store_true", help="allow stitches")
    parser.add_argument(
        "--brand-content-toggle",
        action="store_true",
        help="branded-content toggle (cannot use SELF_ONLY privacy)",
    )
    parser.add_argument(
        "--brand-organic-toggle",
        action="store_true",
        help="organic branded-content toggle",
    )
    parser.add_argument(
        "--is-aigc",
        action="store_true",
        help="label the post as AI-generated content",
    )
    parser.add_argument(
        "--poll-status",
        action="store_true",
        help="poll get_status until PUBLISH_COMPLETE, FAILED, or timeout",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL,
        metavar="SECONDS",
        help=f"seconds between status polls (default: {DEFAULT_POLL_INTERVAL:g})",
    )
    parser.add_argument(
        "--poll-timeout",
        type=float,
        default=DEFAULT_POLL_TIMEOUT,
        metavar="SECONDS",
        help=f"total polling budget in seconds (default: {DEFAULT_POLL_TIMEOUT:g})",
    )
    parser.add_argument(
        "--max-polls",
        type=int,
        default=DEFAULT_MAX_POLLS,
        metavar="N",
        help=f"maximum status polls; 0 = bounded only by --poll-timeout (default: {DEFAULT_MAX_POLLS})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        metavar="SECONDS",
        help=f"HTTP timeout per Direct Post request (default: {DEFAULT_TIMEOUT:g})",
    )
    parser.add_argument(
        "--output",
        default="",
        metavar="PATH",
        help="write JSON result to PATH, or '-' / omit for stdout",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate options (and video file) and print JSON plan without token, network, or writes",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="stderr log level (default: INFO)",
    )
    return parser


def _emit_json(payload: dict[str, Any], output_path: str) -> None:
    write_output(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", output_path)


def _exit_for_poll(outcome: PollOutcome) -> int:
    if outcome.status is None or outcome.timed_out:
        return EXIT_TIMEOUT
    if outcome.published:
        return EXIT_OK
    if outcome.failed:
        return EXIT_FAILED
    return EXIT_TIMEOUT


def main(
    argv: Sequence[str] | None = None,
    *,
    api_factory: Callable[[str], Any] | None = None,
    sleep: Callable[[float], Any] | None = None,
    clock: Callable[[], float] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)

    try:
        mode = _validate_args(args)
    except ValueError as exc:
        LOG.error("%s", exc)
        return EXIT_USAGE

    video_meta: dict[str, Any] | None = None
    if mode == "publish":
        try:
            video_meta = preflight_video(args.video_file)
        except (InvalidRequest, OSError) as exc:
            LOG.error("Video pre-flight failed: %s", exc)
            return EXIT_USAGE

    if args.dry_run:
        plan = build_dry_run_plan(mode=mode, args=args, video_meta=video_meta)
        LOG.info(
            "Dry run: mode=%s no network requests made, no files written",
            mode,
        )
        _emit_json(plan, "")
        return EXIT_OK

    try:
        token = resolve_token(args)
    except ValueError as exc:
        LOG.error("%s", exc)
        return EXIT_USAGE

    factory = api_factory or (lambda tok: DirectPostAPI(tok, timeout=args.timeout))
    sleep_fn = sleep or time.sleep
    clock_fn = clock or time.monotonic
    api: Any = None
    try:
        api = factory(token)
        if mode == "creator-info":
            info = api.creator_info()
            if not isinstance(info, dict):
                raise ServerError("creator_info returned no data")
            _emit_json({"mode": "creator-info", "creator_info": info}, args.output)
            LOG.info("Fetched creator info for @%s", info.get("creator_username") or "unknown")
            return EXIT_OK

        if mode == "status":
            publish_id = str(args.publish_id).strip()
            if not args.poll_status:
                status = api.get_status(publish_id)
                payload = {"mode": "status", **_status_payload(publish_id, status)}
                _emit_json(payload, args.output)
                LOG.info("publish_id=%s status=%s", publish_id, status.status)
                return EXIT_FAILED if status.status == "FAILED" else EXIT_OK
            outcome = poll_status(
                api,
                publish_id,
                poll_interval=args.poll_interval,
                poll_timeout=args.poll_timeout,
                max_polls=args.max_polls,
                sleep=sleep_fn,
                clock=clock_fn,
            )
            payload = {
                "mode": "status",
                "publish_id": publish_id,
                "status": outcome.status.status if outcome.status else "",
                "published": outcome.published,
                "public_post_ids": list(outcome.status.public_post_ids) if outcome.status else [],
                "fail_reason": outcome.status.fail_reason if outcome.status else "",
                "timed_out": outcome.timed_out,
                "polls": outcome.polls,
                "rate_limit_waits": outcome.rate_limit_waits,
            }
            _emit_json(payload, args.output)
            return _exit_for_poll(outcome)

        # mode == "publish"
        assert video_meta is not None
        creator = api.creator_info()
        if not isinstance(creator, dict):
            raise ServerError("creator_info returned no data")
        post = build_post(args, creator)
        transfer_unconfirmed = False
        LOG.info(
            "Submitting %s for @%s (privacy=%s, duration=%ss); single publish call",
            video_meta["name"],
            post.creator_username,
            post.privacy_level,
            post.duration_sec,
        )
        try:
            publish_id = api.publish_video(video_meta["path"], post=post)
        except VideoTransferError as exc:
            transfer_unconfirmed = True
            publish_id = exc.publish_id
            LOG.warning(
                "Video transfer unconfirmed for publish_id=%s; NOT resubmitting",
                publish_id,
            )

        payload = {
            "mode": "publish",
            "publish_id": publish_id,
            "creator_username": post.creator_username,
            "title": post.title,
            "privacy_level": post.privacy_level,
            "duration_sec": post.duration_sec,
            "transfer_unconfirmed": transfer_unconfirmed,
        }
        if not args.poll_status:
            _emit_json(payload, args.output)
            return EXIT_FAILED if transfer_unconfirmed else EXIT_OK

        outcome = poll_status(
            api,
            publish_id,
            poll_interval=args.poll_interval,
            poll_timeout=args.poll_timeout,
            max_polls=args.max_polls,
            sleep=sleep_fn,
            clock=clock_fn,
        )
        payload.update(
            {
                "status": outcome.status.status if outcome.status else "",
                "published": outcome.published,
                "public_post_ids": list(outcome.status.public_post_ids) if outcome.status else [],
                "fail_reason": outcome.status.fail_reason if outcome.status else "",
                "timed_out": outcome.timed_out,
                "polls": outcome.polls,
                "rate_limit_waits": outcome.rate_limit_waits,
            }
        )
        _emit_json(payload, args.output)
        if transfer_unconfirmed and not outcome.published:
            return EXIT_FAILED
        return _exit_for_poll(outcome)
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130
    except AuthError as exc:
        LOG.error("OAuth/permission error: %s", _safe_error_text(exc))
        return EXIT_AUTH
    except RateLimitError as exc:
        retry = f" retry_after={exc.retry_after:g}s" if exc.retry_after is not None else ""
        LOG.error("Rate limited by TikTok Direct Post:%s", retry)
        return EXIT_RATE_LIMIT
    except InvalidRequest as exc:
        LOG.error("Request rejected or invalid: %s", _safe_error_text(exc))
        return EXIT_USAGE
    except (ServerError, TikTokError, OSError) as exc:
        LOG.error("Direct Post failed: %s", _safe_error_text(exc))
        return EXIT_FAILED
    finally:
        close = getattr(api, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # pragma: no cover - best-effort cleanup
                LOG.debug("api.close() failed", exc_info=True)


if __name__ == "__main__":
    raise SystemExit(main())
