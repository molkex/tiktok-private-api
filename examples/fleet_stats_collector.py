#!/usr/bin/env python3
"""Bulk creator-profile / video-stats / transcript collector for an account pool.

Built on :class:`tiktokflow.JsonAccountStore` (the ``--accounts`` JSON file) and
:class:`tiktokflow.AsyncAccountFleet` (one mobile client per stored session). The
reusable machinery lives in :mod:`tiktokflow.fleet_stats`; this file is the ready CLI.

What it collects
  * creator profiles  -> ``user.profile_other``   (record_type "profile")
  * video stats       -> ``video.detail``         (record_type "video")
  * captions/script   -> ``video.transcript``     (record_type "transcript")

Outputs
  * ``--jsonl PATH``  streamed JSONL: one object per record (or per target error),
    flushed immediately; includes the raw API payload unless ``--no-raw``.
  * ``--csv PATH``    flat summary (profile/video/transcript columns + error columns),
    written atomically at the end of the run (also on a fatal abort). Disable with
    ``--no-csv``.

Account pool
  ``--accounts accounts.json`` points at a ``JsonAccountStore`` file (account_id ->
  SessionBundle). Seed it either from Python::

      from tiktokflow import JsonAccountStore, SessionBundle
      store = JsonAccountStore("accounts.json")
      store.save("acc1", SessionBundle.from_any("path/to/session.json"))
      store.save("acc2", "raw_or_cookie_session_string")

  or directly from this CLI (``--add-account`` accepts a JSON/env session file, a
  cookie header, or a raw sessionid; values are never logged)::

      python examples/fleet_stats_collector.py --accounts accounts.json \
          --add-account acc1=path/to/session.json --add-account acc2=raw_sessionid

Rate limiting, proxies, retries
  * ``--rate-limit`` is per account, requests/second (default 2.0; 0 disables). It is
    enforced twice: spaced by the collector's per-account pacer and handed to each
    client transport's own token bucket (so accounts never share a bucket).
  * ``--proxy`` (repeatable) / ``--proxies-file`` / env ``TIKTOKFLOW_PROXIES``
    (comma/newline separated) or ``TIKTOKFLOW_PROXY``. Supports http://, https://,
    socks5:// and socks5h:// (the async client needs ``pip install "httpx[socks]"``
    for SOCKS5). ``--proxy-rotate round_robin|random`` is forwarded to each client
    transport. Proxy URLs (which may contain credentials) are never logged.
  * A 429 cools the account down in the fleet and the request rotates to another
    healthy account; transient 5xx/network errors back off and rotate; target-level
    errors become error records without poisoning account health.
  * ``QuotaExceededError`` (monthly signing quota) and ``AuthError`` abort the run
    with a clear exit code and message; JSONL/CSV keep what was already collected.

Examples
  Dry run (no network, no files written)::

      python examples/fleet_stats_collector.py --accounts accounts.json \
          --creator @tiktok --video 7234567890123456789 --dry-run

  Collect with a proxy pool and two workers::

      export TIKTOKFLOW_API_KEY=...
      export TIKTOKFLOW_PROXIES="http://user:pass@host:8080,socks5://user:pass@host:1080"
      python examples/fleet_stats_collector.py --accounts accounts.json \
          --creators-file creators.txt --videos-file videos.txt \
          --jsonl out/stats.jsonl --csv out/stats.csv \
          --rate-limit 2 --concurrency 2

  ``creators.txt``: one target per line (``@handle``, ``handle``, ``username:handle``,
  ``user_id:123``, ``uid:123``, ``sec:MS4w...`` or ``sec_user_id:...``).
  ``videos.txt``: one numeric aweme_id per line. Blank lines and ``#`` comments are
  ignored in both files; ``-`` reads the list from stdin.

Exit codes: 0 completed (some target records may still be ``ok=false``; see summary),
2 usage/config/validation, 3 auth, 4 signing quota exhausted, 5 no healthy accounts,
130 interrupted.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from tiktokflow import (
    DEFAULT_SIGNING_SERVER,
    SIGNING_SERVER_ENV,
    AuthError,
    JsonAccountStore,
    QuotaExceededError,
    TikTokError,
)
from tiktokflow.core import resolve_session_input
from tiktokflow.fleet_stats import (
    RECORD_PROFILE,
    RECORD_TRANSCRIPT,
    RECORD_VIDEO,
    FleetStatsCollector,
    NoHealthyAccountsError,
    build_fleet,
    describe_proxies,
    normalize_proxies,
    parse_creator_target,
)

LOG = logging.getLogger("fleet_stats_collector")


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


def _dedupe(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def load_creators(inline: Sequence[str], files: Sequence[str]) -> list[str]:
    values = [str(v).strip() for v in inline if str(v).strip()]
    for path in files:
        values.extend(_read_list_file(path))
    return _dedupe(values)


def load_videos(inline: Sequence[str], files: Sequence[str]) -> list[str]:
    values = [str(v).strip() for v in inline if str(v).strip()]
    for path in files:
        values.extend(_read_list_file(path))
    return _dedupe(values)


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


def add_accounts(store: JsonAccountStore, specs: Sequence[str]) -> list[str]:
    """Persist ``ACCOUNT_ID=SESSION`` specs into the JsonAccountStore; never logs values."""
    added: list[str] = []
    for index, spec in enumerate(specs, start=1):
        account_id, sep, session = str(spec).partition("=")
        account_id = account_id.strip()
        session = session.strip()
        if not sep or not account_id or not session:
            raise ValueError(f"--add-account #{index}: expected ACCOUNT_ID=SESSION")
        try:
            bundle, _raw_sid = resolve_session_input(session)
        except (ValueError, OSError, TypeError) as exc:
            raise ValueError(f"--add-account #{index} ({account_id}): invalid session ({exc})") from None
        store.save(account_id, bundle)
        added.append(account_id)
    return added


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fleet_stats_collector.py",
        description="Collect creator profiles, video stats and transcripts across a JsonAccountStore account pool.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Creators: @handle, handle, username:handle, user_id:123, uid:123, sec:MS4w... or sec_user_id:...\n"
            "Videos:   one numeric aweme_id per line; use - to read the list from stdin.\n"
            "Exit codes: 0 ok (check per-record ok flag), 2 usage, 3 auth, 4 quota, 5 no healthy accounts, 130 interrupt."
        ),
    )
    parser.add_argument("--accounts", default="accounts.json", metavar="PATH", help="JsonAccountStore account-pool file (default: accounts.json)")
    parser.add_argument("--add-account", action="append", default=[], metavar="ACCOUNT_ID=SESSION", help="save a session (file/cookie header/raw sessionid) into the store before collecting; may be repeated")
    parser.add_argument("--creator", action="append", default=[], metavar="TARGET", help="creator target to fetch (repeatable)")
    parser.add_argument("--creators-file", action="append", default=[], metavar="PATH", help="file with one creator target per line; - reads stdin (repeatable)")
    parser.add_argument("--video", action="append", default=[], metavar="AWEME_ID", help="video aweme_id to fetch (repeatable)")
    parser.add_argument("--videos-file", action="append", default=[], metavar="PATH", help="file with one aweme_id per line; - reads stdin (repeatable)")
    parser.add_argument("--jsonl", default="fleet_stats.jsonl", metavar="PATH", help="stream JSONL output path (default: fleet_stats.jsonl)")
    parser.add_argument("--csv", default="fleet_stats.csv", metavar="PATH", help="flat CSV output path (default: fleet_stats.csv)")
    parser.add_argument("--no-csv", action="store_true", help="do not write the CSV export")
    parser.add_argument("--no-raw", action="store_true", help="omit raw API payloads from JSONL records")
    parser.add_argument("--no-profiles", action="store_true", help="skip creator profile collection")
    parser.add_argument("--no-videos", action="store_true", help="skip video.detail collection")
    parser.add_argument("--no-transcripts", action="store_true", help="skip video.transcript collection")
    parser.add_argument("--lang", default="", metavar="LANG", help="preferred transcript language (default: first available track)")
    parser.add_argument("--no-web-fallback", action="store_true", help="disable profile/video web fallbacks in the SDK")
    parser.add_argument("--platform", choices=("android", "ios"), default="android", help="mobile client platform for the fleet (default: android)")
    parser.add_argument("--api-key", default="", help="signing API key (default: TIKTOKFLOW_API_KEY)")
    parser.add_argument("--signing-server", default="", help="signing server URL (default: TIKTOKFLOW_SIGNING_SERVER or the SDK default)")
    parser.add_argument("--proxy", action="append", default=[], metavar="URL", help="proxy URL (http/https/socks5/socks5h); repeatable")
    parser.add_argument("--proxies-file", default="", metavar="PATH", help="file with one proxy URL per line")
    parser.add_argument("--proxy-rotate", choices=("round_robin", "random"), default="round_robin", help="per-client proxy rotation mode (default: round_robin)")
    parser.add_argument("--rate-limit", type=float, default=2.0, metavar="RPS", help="per-account request rate in req/s; 0 disables (default: 2.0)")
    parser.add_argument("--min-interval", type=float, default=None, metavar="SECONDS", help="explicit minimum spacing per account (default: 1/rate-limit)")
    parser.add_argument("--concurrency", type=int, default=1, metavar="N", help="parallel worker tasks; capped at the number of loaded accounts (default: 1)")
    parser.add_argument("--max-attempts", type=int, default=3, metavar="N", help="max attempts per target across the fleet (default: 3)")
    parser.add_argument("--retry-backoff", type=float, default=1.0, metavar="SECONDS", help="initial backoff for transient errors (default: 1.0)")
    parser.add_argument("--max-backoff", type=float, default=30.0, metavar="SECONDS", help="maximum transient retry backoff (default: 30.0)")
    parser.add_argument("--cooldown", type=float, default=60.0, metavar="SECONDS", help="fleet cooldown after a 429 without Retry-After (default: 60.0)")
    parser.add_argument("--ban-threshold", type=int, default=5, metavar="N", help="consecutive account errors before it is marked banned (default: 5)")
    parser.add_argument("--max-cooldown-wait", type=float, default=300.0, metavar="SECONDS", help="max time to wait for cooling accounts before aborting (default: 300.0)")
    parser.add_argument("--timeout", type=float, default=30.0, metavar="SECONDS", help="HTTP timeout per client (default: 30.0)")
    parser.add_argument("--dry-run", action="store_true", help="validate config and print the plan without network or output files")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO", help="stderr log level (default: INFO)")
    return parser


def _validate_options(args: argparse.Namespace) -> str | None:
    if args.concurrency < 1:
        return "--concurrency must be >= 1"
    if args.max_attempts < 1:
        return "--max-attempts must be >= 1"
    if args.rate_limit < 0:
        return "--rate-limit must be >= 0"
    if args.min_interval is not None and args.min_interval < 0:
        return "--min-interval must be >= 0"
    if args.retry_backoff < 0 or args.max_backoff < 0:
        return "backoff values must be >= 0"
    if args.max_cooldown_wait < 0:
        return "--max-cooldown-wait must be >= 0"
    if args.cooldown < 0:
        return "--cooldown must be >= 0"
    if args.ban_threshold < 1:
        return "--ban-threshold must be >= 1"
    if args.timeout <= 0:
        return "--timeout must be > 0"
    return None


def _log_summary(records: Sequence[dict[str, Any]], fleet: Any, args: argparse.Namespace) -> None:
    total = len(records)
    ok_count = sum(1 for r in records if r.get("ok"))
    failed = total - ok_count
    parts: list[str] = []
    for record_type in (RECORD_PROFILE, RECORD_VIDEO, RECORD_TRANSCRIPT):
        subset = [r for r in records if r.get("record_type") == record_type]
        if subset:
            good = sum(1 for r in subset if r.get("ok"))
            parts.append(f"{record_type}={good}/{len(subset)}")
    LOG.info("Collected %d record(s): %d ok, %d failed%s", total, ok_count, failed, (", " + ", ".join(parts)) if parts else "")
    used = {r.get("account_id") for r in records if r.get("account_id")}
    status = fleet.status() if hasattr(fleet, "status") else {}
    healthy = sum(1 for h in status.values() if not h.get("banned") and not h.get("cooling_down"))
    cooling = sum(1 for h in status.values() if not h.get("banned") and h.get("cooling_down"))
    banned = sum(1 for h in status.values() if h.get("banned"))
    LOG.info("Accounts: %d used of %d (%d healthy, %d cooling, %d banned)", len(used), len(status), healthy, cooling, banned)
    LOG.info("Outputs: jsonl=%s csv=%s", Path(args.jsonl).expanduser(), "(disabled)" if args.no_csv else Path(args.csv).expanduser())


async def _run_collection(
    fleet: Any,
    args: argparse.Namespace,
    creators: Sequence[str],
    videos: Sequence[str],
    csv_path: str | None,
    proxies: Sequence[str],
) -> int:
    collector: FleetStatsCollector | None = None
    try:
        try:
            account_ids = await fleet.load_all()
        except (ValueError, OSError, TikTokError) as exc:
            LOG.error("Could not load accounts: %s", exc)
            return 2
        if not account_ids:
            LOG.error("No accounts in %s; add sessions with --add-account ACCOUNT_ID=SESSION or JsonAccountStore.save()", args.accounts)
            return 2
        effective_concurrency = max(1, min(args.concurrency, len(account_ids)))
        rate_label = f"{args.rate_limit:g} req/s/account" if args.rate_limit > 0 else "unlimited"
        LOG.info(
            "Fleet ready: %d account(s), platform=%s, proxies=%s, rate_limit=%s, concurrency=%d",
            len(account_ids), args.platform, describe_proxies(proxies), rate_label, effective_concurrency,
        )
        LOG.info(
            "Targets: %d creator(s), %d video(s); detail=%s transcript=%s; jsonl=%s csv=%s",
            len(creators), len(videos), not args.no_videos, not args.no_transcripts,
            Path(args.jsonl).expanduser(), "(disabled)" if csv_path is None else Path(csv_path).expanduser(),
        )
        collector = FleetStatsCollector(
            fleet,
            jsonl_path=args.jsonl,
            csv_path=csv_path,
            include_raw=not args.no_raw,
            transcript_lang=args.lang,
            web_fallback=not args.no_web_fallback,
            max_attempts=args.max_attempts,
            rate_limit=(args.rate_limit if args.rate_limit > 0 else None),
            min_interval_s=args.min_interval,
            retry_backoff_s=args.retry_backoff,
            max_backoff_s=args.max_backoff,
            max_cooldown_wait_s=args.max_cooldown_wait,
            concurrency=effective_concurrency,
        )
        try:
            await collector.collect(
                creators=creators,
                videos=videos,
                include_profiles=not args.no_profiles,
                include_videos=not args.no_videos,
                include_transcripts=not args.no_transcripts,
            )
        finally:
            collector.close()
        _log_summary(collector.records, fleet, args)
        return 0
    except QuotaExceededError as exc:
        LOG.error(
            "Signing quota exhausted: plan=%s limit=%s remaining=%s reset_at=%s; upgrade: %s",
            exc.plan or "unknown", exc.limit, exc.remaining, exc.reset_at or "unknown", exc.upgrade_url or "n/a",
        )
        if collector is not None:
            _log_summary(collector.records, fleet, args)
        return 4
    except AuthError as exc:
        LOG.error("Authentication failed (check API key / session): %s", exc)
        if collector is not None:
            _log_summary(collector.records, fleet, args)
        return 3
    except NoHealthyAccountsError as exc:
        LOG.error("No healthy accounts left: %s", exc)
        if collector is not None:
            _log_summary(collector.records, fleet, args)
        return 5
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130
    except (ValueError, OSError) as exc:
        LOG.error("Collection aborted: %s", exc)
        return 2
    finally:
        try:
            await fleet.close()
        except Exception:  # pragma: no cover - best-effort cleanup
            LOG.debug("fleet.close() failed", exc_info=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)

    invalid = _validate_options(args)
    if invalid:
        LOG.error("%s", invalid)
        return 2

    try:
        proxies = resolve_proxies(args)
    except (ValueError, OSError) as exc:
        LOG.error("Proxy configuration error: %s", exc)
        return 2

    accounts_path = Path(args.accounts).expanduser()
    store = JsonAccountStore(accounts_path)
    if args.add_account:
        try:
            added = add_accounts(store, args.add_account)
        except (ValueError, OSError, TypeError) as exc:
            LOG.error("Could not add account: %s", exc)
            return 2
        LOG.info("Saved %d account session(s) to %s", len(added), accounts_path)

    try:
        creators = load_creators(args.creator, args.creators_file)
        videos = load_videos(args.video, args.videos_file)
    except (OSError, ValueError) as exc:
        LOG.error("Target configuration error: %s", exc)
        return 2
    for spec in creators:
        try:
            parse_creator_target(spec)
        except ValueError as exc:
            LOG.error("Invalid creator target: %s", exc)
            return 2

    if not creators and not videos:
        if args.add_account:
            LOG.info("No targets requested; %d account(s) in %s", len(store.list_ids()), accounts_path)
            return 0
        LOG.error("No targets: pass --creator/--creators-file and/or --video/--videos-file")
        return 2

    if args.dry_run:
        account_ids = store.list_ids()
        concurrency = max(1, min(args.concurrency, len(account_ids) or 1))
        rate_label = f"{args.rate_limit:g} req/s/account" if args.rate_limit > 0 else "unlimited"
        LOG.info("Dry run: no network requests and no output files written")
        LOG.info("Accounts: %d in %s", len(account_ids), accounts_path)
        LOG.info(
            "Targets: %d creator(s), %d video(s); profiles=%s videos=%s transcripts=%s",
            len(creators), len(videos), not args.no_profiles, not args.no_videos, not args.no_transcripts,
        )
        LOG.info(
            "Proxies: %s (rotate=%s); rate_limit=%s; concurrency=%d; platform=%s",
            describe_proxies(proxies), args.proxy_rotate, rate_label, concurrency, args.platform,
        )
        LOG.info(
            "Outputs: jsonl=%s csv=%s raw=%s",
            Path(args.jsonl).expanduser(), "(disabled)" if args.no_csv else Path(args.csv).expanduser(), not args.no_raw,
        )
        return 0

    api_key = (args.api_key or os.environ.get("TIKTOKFLOW_API_KEY", "")).strip()
    if not api_key:
        LOG.error("Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY")
        return 2
    signing_server = (args.signing_server or os.environ.get(SIGNING_SERVER_ENV, "") or DEFAULT_SIGNING_SERVER).strip()
    csv_path = None if args.no_csv else args.csv
    try:
        fleet = build_fleet(
            accounts_path,
            platform=args.platform,
            api_key=api_key,
            signing_server=signing_server,
            proxies=proxies,
            proxy_rotate=args.proxy_rotate,
            rate_limit=(args.rate_limit if args.rate_limit > 0 else None),
            cooldown=args.cooldown,
            ban_threshold=args.ban_threshold,
            timeout=args.timeout,
        )
    except (ValueError, OSError) as exc:
        LOG.error("Could not build fleet: %s", exc)
        return 2
    try:
        return asyncio.run(_run_collection(fleet, args, creators, videos, csv_path, proxies))
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
