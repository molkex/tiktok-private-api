#!/usr/bin/env python3
"""Publish a video through TikTok's official OAuth Direct Post API and poll PostStatus.

This example uses :class:`tiktokflow.api.DirectPostAPI` (the official Content Posting
API, ``https://open.tiktokapis.com/v2/post/publish/...``) -- it is independent of mobile
sessions, cookies and the signing server. Your TikTok developer app needs Direct Post
enabled and a user OAuth access token carrying the ``video.publish`` scope.

What it does
  1. pre-flights the local file (MP4/MOV/WebM, non-empty, <= 4 GB) and validates the
     explicit creator choices before touching the network;
  2. fetches ``creator_info()``, logs the authorized creator, available privacy levels
     and maximum video duration;
  3. builds :class:`VideoPost` with the creator's measured duration, chosen privacy
     level and explicit ``--consent`` (the SDK refuses to publish without it), calls
     ``api.publish_video(path, post=post)`` once;
  4. polls ``api.get_status(publish_id)`` (:class:`PostStatus`) until
     ``PUBLISH_COMPLETE``, ``FAILED``, ``--max-polls`` or ``--poll-timeout``,
     respecting ``Retry-After`` on polling 429s and retrying transient 5xx/timeouts;
  5. reports the publish_id and public post id(s) (a private ``SELF_ONLY`` post can
     complete with no public id). If the video transfer is not confirmed
     (``VideoTransferError``), the existing ``publish_id`` is polled and the video is
     never resubmitted.

The OAuth token is read from ``TIKTOK_ACCESS_TOKEN`` (override with ``--token-env``)
or ``--access-token-file``; its value is never logged or printed. The ``--check-status
PUBLISH_ID`` mode skips publishing and only polls an existing job, so you can save the
publish_id and check it in a later run.

Examples
  Dry run (validates args/file only; no token, no network)::

      python examples/direct_post_oauth.py clip.mp4 --title "My clip" \
          --privacy SELF_ONLY --duration-sec 14.2 --consent --dry-run

  Publish and poll::

      export TIKTOK_ACCESS_TOKEN=...   # OAuth user token with video.publish
      python examples/direct_post_oauth.py clip.mp4 --title "My clip" \
          --privacy SELF_ONLY --duration-sec 14.2 --consent \
          --allow-comment --poll-interval 5 --poll-timeout 600 --json

  Check an existing publish_id later::

      python examples/direct_post_oauth.py --check-status 7300... --poll-interval 5

Exit codes: 0 PUBLISH_COMPLETE, 1 FAILED / transfer failure, 2 usage/validation,
3 OAuth/auth/permission, 4 still processing when polling budget ran out,
5 rate limited before polling, 130 interrupted.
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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from tiktokflow import AuthError, InvalidRequest, RateLimitError, ServerError, TikTokError
from tiktokflow.api import DirectPostAPI, PostStatus, VideoPost, VideoTransferError

LOG = logging.getLogger("direct_post_oauth")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_TIMEOUT = 4
EXIT_RATE_LIMIT = 5

PRIVACY_CHOICES = (
    "PUBLIC_TO_EVERYONE",
    "MUTUAL_FOLLOW_FRIENDS",
    "FOLLOWER_OF_CREATOR",
    "SELF_ONLY",
)
_VIDEO_SUFFIXES = {".mp4", ".mov", ".webm"}
_MAX_VIDEO_BYTES = 4 * 1024**3
_TOKEN_RE = re.compile(r"[!-~]+")


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def preflight_video(path_str: str) -> dict[str, Any]:
    """Check the local file against Direct Post limits before any network call."""
    path = Path(path_str).expanduser()
    if not path.is_file():
        raise InvalidRequest(f"no such video file: {path}")
    size = path.stat().st_size
    if size <= 0:
        raise InvalidRequest("video file is empty")
    if size > _MAX_VIDEO_BYTES:
        raise InvalidRequest("video file exceeds the 4 GB Direct Post limit")
    suffix = path.suffix.lower()
    if suffix not in _VIDEO_SUFFIXES:
        raise InvalidRequest("unsupported video extension; Direct Post accepts .mp4, .mov or .webm")
    return {"path": str(path), "size": size, "suffix": suffix}


def resolve_token(args: argparse.Namespace) -> str:
    """Read the OAuth token from --access-token-file or the configured env var."""
    if args.access_token_file:
        path = Path(args.access_token_file).expanduser()
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError:
            raise ValueError("could not read --access-token-file") from None
        source = "--access-token-file"
    else:
        token = os.environ.get(args.token_env, "").strip()
        source = f"${args.token_env}"
    if not token:
        raise ValueError(f"Missing OAuth access token: set {args.token_env} or pass --access-token-file")
    if not _TOKEN_RE.fullmatch(token):
        raise ValueError("OAuth access token contains whitespace or non-printable characters")
    LOG.debug("Using OAuth token from %s", source)
    return token


@dataclass
class PollOutcome:
    """Result of polling PostStatus for one publish_id."""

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
    poll_interval: float = 5.0,
    poll_timeout: float = 600.0,
    max_polls: int = 120,
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> PollOutcome:
    """Poll ``api.get_status(publish_id)`` until complete, failed or out of budget.

    ``RateLimitError`` (429 with optional ``Retry-After``) and transient
    ``ServerError`` responses during polling are retried within the same budget;
    ``AuthError``/``InvalidRequest`` propagate to the caller.
    """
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
                    publish_id, polls, min(wait, remaining) if remaining > 0 else wait,
                )
            else:
                LOG.warning(
                    "Transient status poll error for publish_id=%s (poll %d): %s",
                    publish_id, polls, exc,
                )
            if remaining <= 0:
                return PollOutcome(last, polls, True, rate_limit_waits)
            if max_polls > 0 and polls >= max_polls:
                return PollOutcome(last, polls, True, rate_limit_waits)
            sleep(min(wait, remaining))
            continue
        last = status
        if status.status != previous_state:
            previous_state = status.status
            if status.published:
                LOG.info(
                    "publish_id=%s poll=%d status=%s public_post_ids=%s",
                    publish_id, polls, status.status, ",".join(status.public_post_ids) or "(none)",
                )
            elif status.status == "FAILED":
                LOG.error(
                    "publish_id=%s poll=%d status=FAILED fail_reason=%s",
                    publish_id, polls, status.fail_reason or "unknown",
                )
            else:
                LOG.info("publish_id=%s poll=%d status=%s", publish_id, polls, status.status)
        else:
            LOG.debug("publish_id=%s poll=%d still %s", publish_id, polls, status.status)
        if status.published or status.status == "FAILED":
            return PollOutcome(status, polls, False, rate_limit_waits)
        remaining = deadline - clock()
        if remaining <= 0:
            return PollOutcome(status, polls, True, rate_limit_waits)
        if max_polls > 0 and polls >= max_polls:
            return PollOutcome(status, polls, True, rate_limit_waits)
        sleep(min(max(0.0, float(poll_interval)), remaining))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="direct_post_oauth.py",
        description="Publish a video via TikTok official OAuth DirectPostAPI, then poll PostStatus until completion.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "The OAuth token (video.publish) is read from TIKTOK_ACCESS_TOKEN or --access-token-file and is never logged.\n"
            "Existing jobs can be checked with --check-status PUBLISH_ID without re-uploading.\n"
            "Exit codes: 0 PUBLISH_COMPLETE, 1 FAILED/transfer failure, 2 usage/validation, 3 auth, 4 timeout, 5 rate limited, 130 interrupted."
        ),
    )
    parser.add_argument("video", nargs="?", help="local MP4/MOV/WebM file to publish (omit when using --check-status)")
    parser.add_argument("--title", default=None, help="post caption/title (required when publishing)")
    parser.add_argument("--privacy", choices=PRIVACY_CHOICES, default=None, help="creator-chosen privacy level (required when publishing)")
    parser.add_argument("--duration-sec", type=float, default=None, metavar="SECONDS", help="measured video duration in seconds, 0 < d <= 600 (required when publishing)")
    parser.add_argument("--creator", default="", help="creator username to post for (default: authorized creator from creator_info)")
    parser.add_argument("--consent", action="store_true", help="confirm the creator consented to this post with these settings (required when publishing)")
    parser.add_argument("--allow-comment", action="store_true", help="allow comments (creator must allow them)")
    parser.add_argument("--allow-duet", action="store_true", help="allow duets (creator must allow them)")
    parser.add_argument("--allow-stitch", action="store_true", help="allow stitches (creator must allow them)")
    parser.add_argument("--brand-content-toggle", action="store_true", help="branded-content toggle (not allowed with SELF_ONLY privacy)")
    parser.add_argument("--brand-organic-toggle", action="store_true", help="organic branded-content toggle")
    parser.add_argument("--is-aigc", action="store_true", help="label the post as AI-generated content")
    parser.add_argument("--check-status", default="", metavar="PUBLISH_ID", help="do not publish; poll PostStatus for this existing publish_id")
    parser.add_argument("--token-env", default="TIKTOK_ACCESS_TOKEN", metavar="VAR", help="environment variable holding the OAuth token (default: TIKTOK_ACCESS_TOKEN)")
    parser.add_argument("--access-token-file", default="", metavar="PATH", help="read the OAuth token from a file (takes precedence over the env var)")
    parser.add_argument("--timeout", type=float, default=60.0, metavar="SECONDS", help="HTTP timeout per Direct Post call (default: 60)")
    parser.add_argument("--poll-interval", type=float, default=5.0, metavar="SECONDS", help="seconds between PostStatus polls (default: 5.0)")
    parser.add_argument("--poll-timeout", type=float, default=600.0, metavar="SECONDS", help="total polling budget in seconds (default: 600)")
    parser.add_argument("--max-polls", type=int, default=120, metavar="N", help="maximum status requests; 0 = bounded only by --poll-timeout (default: 120)")
    parser.add_argument("--json", action="store_true", help="print a JSON summary to stdout")
    parser.add_argument("--dry-run", action="store_true", help="validate the local file/args and exit without token or network")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO", help="stderr log level (default: INFO)")
    return parser


def validate_args(args: argparse.Namespace) -> str | None:
    if args.poll_interval < 0:
        return "--poll-interval must be >= 0"
    if args.poll_timeout <= 0:
        return "--poll-timeout must be > 0"
    if args.max_polls < 0:
        return "--max-polls must be >= 0"
    if args.max_polls == 0 and args.poll_interval <= 0:
        return "--poll-interval must be > 0 when --max-polls is 0"
    if args.timeout <= 0:
        return "--timeout must be > 0"
    if args.check_status:
        if args.video:
            return "pass either a video path or --check-status PUBLISH_ID, not both"
        if not args.check_status.strip():
            return "--check-status requires a publish_id"
        return None
    if not args.video:
        return "provide a video path or --check-status PUBLISH_ID"
    if args.title is None:
        return "--title is required when publishing"
    if args.privacy is None:
        return "--privacy is required when publishing (one of: " + ", ".join(PRIVACY_CHOICES) + ")"
    if args.duration_sec is None:
        return "--duration-sec is required when publishing (the measured video duration)"
    if not math.isfinite(args.duration_sec) or not 0 < args.duration_sec <= 600:
        return "--duration-sec must be a finite number in (0, 600]"
    if not args.consent:
        return "refusing to publish without explicit creator consent: pass --consent after confirming the creator approved this video and settings"
    return None


def build_post(args: argparse.Namespace, creator: dict[str, Any]) -> VideoPost:
    username = (args.creator or creator.get("creator_username") or "").strip()
    if not username:
        raise InvalidRequest("creator_info did not include creator_username; pass --creator")
    return VideoPost(
        creator_username=username,
        title=args.title,
        privacy_level=args.privacy,
        duration_sec=float(args.duration_sec),
        consent=bool(args.consent),
        allow_comment=args.allow_comment,
        allow_duet=args.allow_duet,
        allow_stitch=args.allow_stitch,
        brand_content_toggle=args.brand_content_toggle,
        brand_organic_toggle=args.brand_organic_toggle,
        is_aigc=args.is_aigc,
    )


def log_creator(creator: dict[str, Any]) -> None:
    username = creator.get("creator_username") or "unknown"
    nickname = creator.get("creator_nickname") or ""
    levels = creator.get("privacy_level_options")
    level_text = ", ".join(str(x) for x in levels) if isinstance(levels, list) and levels else "(none reported)"
    max_duration = creator.get("max_video_post_duration_sec")
    LOG.info(
        "Authorized creator: @%s%s; privacy options=%s; max duration=%s",
        username, f" ({nickname})" if nickname else "", level_text,
        f"{max_duration}s" if max_duration is not None else "unknown",
    )


def _summary(args: argparse.Namespace, publish_id: str, outcome: PollOutcome, creator_username: str) -> dict[str, Any]:
    status = outcome.status
    return {
        "publish_id": publish_id,
        "status": status.status if status else "",
        "published": outcome.published,
        "public_post_ids": list(status.public_post_ids) if status else [],
        "fail_reason": status.fail_reason if status else "",
        "timed_out": outcome.timed_out,
        "polls": outcome.polls,
        "rate_limit_waits": outcome.rate_limit_waits,
        "creator_username": creator_username,
        "privacy_level": args.privacy or "",
    }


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

    invalid = validate_args(args)
    if invalid:
        LOG.error("%s", invalid)
        return EXIT_USAGE

    publish_mode = not bool(args.check_status)
    video_path = ""
    if publish_mode:
        try:
            meta = preflight_video(args.video)
        except (InvalidRequest, OSError) as exc:
            LOG.error("Video pre-flight failed: %s", exc)
            return EXIT_USAGE
        video_path = meta["path"]
        LOG.info("Pre-flight OK: %s (%dB, suffix=%s)", Path(video_path).name, meta["size"], meta["suffix"])

    if args.dry_run:
        if publish_mode:
            LOG.info(
                "Dry run: no network requests made; privacy=%s duration=%ss creator=%s allow(comment=%s duet=%s stitch=%s) brand(content=%s organic=%s) aigc=%s",
                args.privacy, args.duration_sec, args.creator or "(authorized creator)",
                args.allow_comment, args.allow_duet, args.allow_stitch,
                args.brand_content_toggle, args.brand_organic_toggle, args.is_aigc,
            )
        else:
            LOG.info(
                "Dry run: would poll PostStatus for publish_id=%s interval=%ss timeout=%ss max_polls=%s",
                args.check_status.strip(), args.poll_interval, args.poll_timeout, args.max_polls,
            )
        return EXIT_OK

    try:
        token = resolve_token(args)
    except (ValueError, OSError) as exc:
        LOG.error("%s", exc)
        return EXIT_USAGE

    factory = api_factory or (lambda tok: DirectPostAPI(tok, timeout=args.timeout))
    sleep_fn = sleep or time.sleep
    clock_fn = clock or time.monotonic
    api: Any = None
    try:
        api = factory(token)
        publish_id = args.check_status.strip()
        creator_username = args.creator.strip()
        if publish_mode:
            creator = api.creator_info()
            if not isinstance(creator, dict):
                raise ServerError("creator_info returned no data")
            log_creator(creator)
            post = build_post(args, creator)
            creator_username = post.creator_username
            LOG.info(
                "Submitting %s for creator @%s (privacy=%s, duration=%ss); one publish call, no automatic resubmission",
                Path(video_path).name, post.creator_username, post.privacy_level, post.duration_sec,
            )
            try:
                publish_id = api.publish_video(video_path, post=post)
            except VideoTransferError as exc:
                publish_id = exc.publish_id
                LOG.warning(
                    "Video transfer not confirmed for publish_id=%s; NOT resubmitting. Polling the existing job status instead.",
                    publish_id,
                )
            LOG.info("publish_id=%s", publish_id)
        else:
            LOG.info("Checking existing publish_id=%s", publish_id)

        outcome = poll_status(
            api,
            publish_id,
            poll_interval=args.poll_interval,
            poll_timeout=args.poll_timeout,
            max_polls=args.max_polls,
            sleep=sleep_fn,
            clock=clock_fn,
        )
        summary = _summary(args, publish_id, outcome, creator_username)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        if outcome.status is None:
            LOG.error("No status retrieved for publish_id=%s within the polling budget", publish_id)
            return EXIT_TIMEOUT
        if outcome.published:
            ids = ",".join(outcome.status.public_post_ids) or "(none; a private SELF_ONLY post can complete without a public id)"
            LOG.info("Published publish_id=%s public_post_ids=%s", publish_id, ids)
            return EXIT_OK
        if outcome.failed:
            LOG.error("Publishing failed publish_id=%s fail_reason=%s", publish_id, outcome.status.fail_reason or "unknown")
            return EXIT_FAILED
        LOG.warning(
            "Publishing still %s after %d poll(s) (publish_id=%s); re-run with --check-status %s later",
            outcome.status.status, outcome.polls, publish_id, publish_id,
        )
        return EXIT_TIMEOUT
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130
    except AuthError as exc:
        LOG.error("OAuth/permission error: %s", exc)
        return EXIT_AUTH
    except RateLimitError as exc:
        retry = f" retry_after={exc.retry_after:g}s" if exc.retry_after is not None else ""
        LOG.error("Rate limited by TikTok Direct Post:%s", retry)
        return EXIT_RATE_LIMIT
    except InvalidRequest as exc:
        LOG.error("Request rejected or invalid: %s", exc)
        return EXIT_USAGE
    except (ServerError, TikTokError) as exc:
        LOG.error("Direct Post failed: %s", exc)
        return EXIT_FAILED
    except OSError as exc:
        LOG.error("Network error during Direct Post: %s", exc)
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
