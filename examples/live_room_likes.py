#!/usr/bin/env python3
"""Multi-session live-room likes via ``live.like`` (``POST /webcast/room/like/``).

Each selected session gets its own mobile client (one ``AsyncAccountFleet`` entry,
with per-account proxy rotation / transport). Sessions run concurrently, but each
session sends its likes sequentially with its own pacing + random jitter, so the
room sees a trickle from several accounts instead of a synchronized burst.

API notes
  * The SDK already exposes ``client.live.like(room_id, count=...)`` on both
    ``LiveAPI`` and ``AsyncLiveAPI``; it POSTs to the regional webcast host
    (``device.domain_selection.webcast``, default webcast16-normal-c-useast2a) at
    ``/webcast/room/like/`` with form fields ``room_id`` + ``count`` and full
    mobile signing. This example uses that method directly; it does not invent a
    private endpoint. Optional ``--anchor-id`` is forwarded as an extra form field
    only when supplied (an optional, unverified hint; omitted by default).
  * Live-like availability depends on the account/session (some accounts or rooms
    reject/degrade likes) and on the room actually being live; a non-zero
    ``status_code`` or HTTP error is treated as a failed request and stops that
    session. There is no captcha/bypass logic here.
  * 429 / ``RateLimitError`` and transient ``ServerError`` (5xx) are retried with
    exponential backoff (honoring ``Retry-After``, capped by ``--max-backoff``);
    after ``--retries`` the session stops with an error and the other sessions
    keep going. ``AuthError`` (401/403/login expired) stops only that session.
    ``QuotaExceededError`` is shared signing quota, so it aborts the whole run.
  * Pacing is a floor, not a target rate to exploit: defaults are intentionally
    gentle (one like request every 2s per session with jitter). Do not lower
    them to flood a room; TikTok may silently drop likes or throttle accounts.

Sessions
  * ``--accounts PATH``         JsonAccountStore file (account_id -> SessionBundle),
                                 same pool format as ``examples/fleet_stats_collector.py``.
  * ``--sessions-file PATH``    one session spec per line (session JSON/env file,
                                 cookie header, or raw sessionid); ``-`` reads stdin.
  * ``--session SPEC``          same spec, repeatable; defaults to env
                                 ``TIKTOKFLOW_SESSION`` when no source is given.
  * With no session source at all, falls back to ``accounts.json``.
  * ``--sessions N``            use only the first N selected sessions (0 = all).
  Session values are never logged; only generated labels/account ids are shown.

Safe by default - dry run unless ``--apply``
  Without ``--apply`` the script resolves sessions, validates options and prints
  the per-session like plan; no client is built and no network call is made.
  ``--dry-run`` is accepted explicitly; combining it with ``--apply`` is an error.

Plan / pacing options
  * ``--likes-per-session`` number of like requests per session (default 10).
  * ``--count``             ``count`` field per like request, i.e. likes per
                            request (default 1); acknowledged likes = count per
                            accepted request.
  * ``--pacing``            seconds between like requests of one session (default 2.0;
                            0 disables the gap, not recommended).
  * ``--jitter``            random extra gap in [0, jitter * pacing] per request
                            (default 0.3; 0 = deterministic).
  * ``--duration``          optional wall-clock cap in seconds per session (0 = no cap).
  * ``--retries``           retries after 429/5xx per request (default 2).
  * ``--backoff`` / ``--max-backoff`` exponential backoff start / cap in seconds.
  * ``--seed``              seed for reproducible jitter/timing.

Exit codes: 0 all planned requests accepted (or dry-run valid); 1 completed with
per-session errors or shortfall (rate limit, auth, duration); 2 usage/config;
4 signing quota exhausted; 130 interrupted.

Examples::

    # Dry run (default): show the plan, zero network.
    python examples/live_room_likes.py --accounts accounts.json \
        --room-id 7412345678901234567 --likes-per-session 10 --dry-run

    # Send gently from the first 3 sessions for at most 60 seconds.
    export TIKTOKFLOW_API_KEY=...
    python examples/live_room_likes.py --accounts accounts.json \
        --room-id 7412345678901234567 --sessions 3 --likes-per-session 10 \
        --count 1 --pacing 2.0 --jitter 0.3 --duration 60 --apply

    # Two ad-hoc sessions from files (never written to disk by this script).
    python examples/live_room_likes.py --session file1.json --session file2.json \
        --room-id 7412345678901234567 --apply
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import random
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence

from tiktokflow import (
    DEFAULT_SIGNING_SERVER,
    SIGNING_SERVER_ENV,
    AuthError,
    InvalidRequest,
    JsonAccountStore,
    MemoryAccountStore,
    QuotaExceededError,
    RateLimitError,
    ServerError,
    SessionBundle,
    TikTokError,
)
from tiktokflow.core import resolve_session_input
from tiktokflow.fleet_stats import build_fleet, describe_proxies, normalize_proxies

LOG = logging.getLogger("live_room_likes")
_MAX_ERROR_LEN = 240

_PROXY_CRED_RE = re.compile(r"(?i)((?:https?|socks5h?)://)([^/@\s]+)@")
_BEARER_RE = re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._~+/=-]+)")
_SECRET_KV_RE = re.compile(
    r"(?i)((?:sessionid|sessionid_ss|sid_tt|sid_guard|uid_tt|uid_tt_ss|msToken|ttwid|"
    r"odin_tt|passport_csrf_token|d_ticket|cmpl_token|ttreq|multi_sids|install_id|"
    r"device_id|api[_-]?key|authorization)\s*[=:]\s*)([^;\s&\"']+)"
)


# ---------------------------------------------------------------------------
# Redaction / safe error text
# ---------------------------------------------------------------------------

def redact(text: Any) -> str:
    """Mask proxy credentials, cookie/session values and bearer tokens in text."""
    value = str(text)
    value = _PROXY_CRED_RE.sub(r"\1***@", value)
    value = _BEARER_RE.sub(r"\1***", value)
    value = _SECRET_KV_RE.sub(lambda m: f"{m.group(1)}***", value)
    return value


def _safe_error(exc: BaseException) -> str:
    raw = getattr(exc, "message", None) or str(exc) or type(exc).__name__
    message = " ".join(redact(raw).split())
    if len(message) > _MAX_ERROR_LEN:
        message = message[: _MAX_ERROR_LEN - 3] + "..."
    code = getattr(exc, "code", None)
    name = type(exc).__name__
    if code not in (None, "") and "code=" not in message:
        return f"{name}: {message} (code={redact(code)})"
    return f"{name}: {message}"


# ---------------------------------------------------------------------------
# Session loading
# ---------------------------------------------------------------------------

def _read_specs_file(path: str) -> list[str]:
    text = sys.stdin.read() if path == "-" else Path(path).expanduser().read_text(encoding="utf-8")
    specs: list[str] = []
    for line in text.splitlines():
        value = line.strip()
        if value and not value.startswith("#"):
            specs.append(value)
    return specs


def _unique_label(base: str, used: set[str]) -> str:
    label = base
    suffix = 2
    while label in used:
        label = f"{base}-{suffix}"
        suffix += 1
    used.add(label)
    return label


def describe_sources(args: argparse.Namespace) -> str:
    """Credential-free description of where sessions came from."""
    parts: list[str] = []
    accounts = str(getattr(args, "accounts", "") or "").strip()
    sessions_file = str(getattr(args, "sessions_file", "") or "").strip()
    inline = [s for s in (getattr(args, "session", None) or []) if str(s).strip()]
    if accounts:
        parts.append(f"accounts={Path(accounts).expanduser()}")
    elif not sessions_file and not inline and not os.environ.get("TIKTOKFLOW_SESSION", "").strip():
        parts.append("accounts=accounts.json (default)")
    if sessions_file:
        parts.append(f"sessions-file={Path(sessions_file).expanduser()}")
    if inline:
        parts.append(f"inline-sessions={len(inline)}")
    if not accounts and not sessions_file and not inline and os.environ.get("TIKTOKFLOW_SESSION", "").strip():
        parts.append("inline-sessions=1 (TIKTOKFLOW_SESSION)")
    return ", ".join(parts) or "none"


def load_sessions(args: argparse.Namespace) -> list[tuple[str, SessionBundle]]:
    """Resolve ordered ``(label, SessionBundle)`` pairs; values are never logged."""
    accounts_arg = str(getattr(args, "accounts", "") or "").strip()
    sessions_file = str(getattr(args, "sessions_file", "") or "").strip()
    inline = [str(s).strip() for s in (getattr(args, "session", None) or []) if str(s).strip()]
    if not accounts_arg and not sessions_file and not inline:
        env_session = os.environ.get("TIKTOKFLOW_SESSION", "").strip()
        if env_session:
            inline.append(env_session)
        else:
            accounts_arg = "accounts.json"
    entries: list[tuple[str, SessionBundle]] = []
    used: set[str] = set()
    if accounts_arg:
        store = JsonAccountStore(Path(accounts_arg).expanduser())
        for aid in store.list_ids():
            bundle = store.load(str(aid))
            if bundle is None:
                continue
            label = _unique_label(str(aid), used)
            entries.append((label, bundle))
    specs: list[str] = []
    if sessions_file:
        specs.extend(_read_specs_file(sessions_file))
    specs.extend(inline)
    for index, spec in enumerate(specs, start=1):
        bundle, _raw_sid = resolve_session_input(spec)
        label = _unique_label(f"session-{index}", used)
        entries.append((label, bundle))
    return entries


def select_sessions(
    entries: Sequence[tuple[str, SessionBundle]], limit: int = 0
) -> list[tuple[str, SessionBundle]]:
    if limit and limit > 0:
        return list(entries[:limit])
    return list(entries)


# ---------------------------------------------------------------------------
# Like planning / execution
# ---------------------------------------------------------------------------

def _retry_delay(exc: BaseException, attempt: int, backoff_s: float, max_backoff_s: float) -> float:
    base = backoff_s * (2 ** (attempt - 1)) if backoff_s > 0 else 0.0
    retry_after = getattr(exc, "retry_after", None)
    try:
        hinted = float(retry_after) if retry_after is not None else 0.0
    except (TypeError, ValueError):
        hinted = 0.0
    delay = max(base, hinted, 0.0)
    return min(max(0.0, float(max_backoff_s)), delay)


async def _invoke_like(client: Any, room_id: str, *, count: int, anchor_id: str = "") -> Any:
    live = getattr(client, "live", None)
    if live is None:
        live = client
    if anchor_id:
        return await live.like(room_id, count=count, anchor_id=anchor_id)
    return await live.like(room_id, count=count)


def _check_like_result(result: Any) -> None:
    if isinstance(result, dict):
        status_code = result.get("status_code")
        if status_code not in (None, 0, "0"):
            message = result.get("status_msg") or result.get("message") or f"status_code={status_code}"
            raise InvalidRequest(str(message), code=str(status_code))


@dataclass
class SessionResult:
    account_id: str
    planned: int
    requests_ok: int = 0
    requests_failed: int = 0
    skipped: int = 0
    likes_acknowledged: int = 0
    stop_reason: str = "completed"
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.stop_reason == "completed" and self.requests_failed == 0 and self.skipped == 0


@dataclass
class LikeReport:
    results: dict[str, SessionResult]
    abort: BaseException | None = None

    @property
    def sessions_total(self) -> int:
        return len(self.results)

    @property
    def sessions_ok(self) -> int:
        return sum(1 for r in self.results.values() if r.ok)

    @property
    def planned(self) -> int:
        return sum(r.planned for r in self.results.values())

    @property
    def requests_ok(self) -> int:
        return sum(r.requests_ok for r in self.results.values())

    @property
    def requests_failed(self) -> int:
        return sum(r.requests_failed for r in self.results.values())

    @property
    def skipped(self) -> int:
        return sum(r.skipped for r in self.results.values())

    @property
    def likes_acknowledged(self) -> int:
        return sum(r.likes_acknowledged for r in self.results.values())

    @property
    def ok(self) -> bool:
        return self.abort is None and all(r.ok for r in self.results.values())


async def run_likes(
    clients: Mapping[str, Any],
    *,
    room_id: str,
    anchor_id: str = "",
    likes_per_session: int = 10,
    count: int = 1,
    pacing: float = 2.0,
    jitter: float = 0.3,
    duration: float = 0.0,
    retries: int = 2,
    backoff_s: float = 2.0,
    max_backoff_s: float = 60.0,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], Awaitable[Any]] | None = None,
    rng: random.Random | None = None,
) -> LikeReport:
    """Send ``likes_per_session`` like requests per client sequentially, sessions in parallel."""
    if likes_per_session < 1:
        raise ValueError("likes_per_session must be >= 1")
    if count < 1:
        raise ValueError("count must be >= 1")
    if pacing < 0:
        raise ValueError("pacing must be >= 0")
    if duration < 0:
        raise ValueError("duration must be >= 0")
    clock = clock or time.monotonic
    sleep = sleep or asyncio.sleep
    master_rng = rng if rng is not None else random.Random()
    session_rngs = {aid: random.Random(master_rng.getrandbits(64)) for aid in clients}
    abort_box: list[BaseException | None] = [None]
    start = clock()
    deadline = start + duration if duration > 0 else None
    results: dict[str, SessionResult] = {
        aid: SessionResult(account_id=aid, planned=likes_per_session) for aid in clients
    }


    async def worker(aid: str, client: Any, result: SessionResult) -> None:
        session_rng = session_rngs[aid]
        stop_reason = "completed"
        fail_stop = False
        for index in range(likes_per_session):
            if abort_box[0] is not None:
                stop_reason = "quota"
                break
            if index > 0 and pacing > 0:
                gap = pacing
                if jitter > 0:
                    gap += session_rng.uniform(0.0, pacing * jitter)
                if deadline is not None and clock() + gap >= deadline:
                    stop_reason = "duration"
                    break
                await sleep(gap)
                if abort_box[0] is not None:
                    stop_reason = "quota"
                    break
            if deadline is not None and clock() >= deadline:
                stop_reason = "duration"
                break
            attempt = 0
            fail_stop = False
            while True:
                if abort_box[0] is not None:
                    stop_reason = "quota"
                    fail_stop = True
                    break
                try:
                    response = await _invoke_like(client, room_id, count=count, anchor_id=anchor_id)
                    _check_like_result(response)
                    result.requests_ok += 1
                    result.likes_acknowledged += count
                    break
                except QuotaExceededError as exc:
                    abort_box[0] = exc
                    result.requests_failed += 1
                    result.error = _safe_error(exc)
                    stop_reason = "quota"
                    fail_stop = True
                    break
                except AuthError as exc:
                    result.requests_failed += 1
                    result.error = _safe_error(exc)
                    stop_reason = "auth"
                    fail_stop = True
                    break
                except (RateLimitError, ServerError) as exc:
                    if attempt >= retries:
                        result.requests_failed += 1
                        result.error = _safe_error(exc)
                        stop_reason = "rate_limited" if isinstance(exc, RateLimitError) else "server_error"
                        fail_stop = True
                        break
                    attempt += 1
                    delay = _retry_delay(exc, attempt, backoff_s, max_backoff_s)
                    if deadline is not None and clock() + delay >= deadline:
                        result.requests_failed += 1
                        result.error = _safe_error(exc)
                        stop_reason = "duration"
                        fail_stop = True
                        break
                    if delay > 0:
                        await sleep(delay)
                    continue
                except Exception as exc:  # noqa: BLE001 - isolate per-session errors
                    result.requests_failed += 1
                    result.error = _safe_error(exc)
                    stop_reason = "error"
                    fail_stop = True
                    break
            if fail_stop:
                break
        result.stop_reason = stop_reason
        result.skipped = max(0, result.planned - result.requests_ok - result.requests_failed)

    tasks: dict[asyncio.Task[None], str] = {
        asyncio.create_task(worker(aid, client, results[aid])): aid
        for aid, client in clients.items()
    }
    pending: set[asyncio.Task[None]] = set(tasks)
    abort_exc: BaseException | None = None
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            exc = task.exception()
            if exc is not None and abort_exc is None:
                abort_exc = exc
        if abort_box[0] is not None or abort_exc is not None:
            for task in list(pending):
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for task in pending:
                res = results[tasks[task]]
                res.stop_reason = "quota" if abort_box[0] is not None else "error"
                res.skipped = max(0, res.planned - res.requests_ok - res.requests_failed)
            pending = set()
    return LikeReport(results=results, abort=abort_box[0] or abort_exc)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="live_room_likes.py",
        description="Send paced, jittered live-room likes from multiple sessions (live.like -> /webcast/room/like/).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Dry run is the default; pass --apply to send likes.\n"
            "Exit codes: 0 ok/dry-run, 1 completed with errors/shortfall, 2 usage/config, 4 quota, 130 interrupted."
        ),
    )
    parser.add_argument("--room-id", default="", metavar="ID", help="live room id to like (required)")
    parser.add_argument("--anchor-id", default="", metavar="ID", help="optional anchor id forwarded to like only when given (unverified hint)")
    parser.add_argument("--accounts", default="", metavar="PATH", help="JsonAccountStore session pool file (default: accounts.json when no other source)")
    parser.add_argument("--sessions-file", default="", metavar="PATH", help="file with one session spec per line (session file / cookie header / raw sessionid); '-' reads stdin")
    parser.add_argument("--session", action="append", default=[], metavar="SPEC", help="session file / cookie header / raw sessionid (repeatable; env TIKTOKFLOW_SESSION used if no source given)")
    parser.add_argument("--sessions", type=int, default=0, metavar="N", help="use only the first N sessions from the selected sources (0 = all)")
    parser.add_argument("--likes-per-session", type=int, default=10, metavar="N", help="number of like requests per session (default: 10)")
    parser.add_argument("--count", type=int, default=1, metavar="N", help="likes sent per like request (default: 1)")
    parser.add_argument("--pacing", type=float, default=2.0, metavar="SECONDS", help="base seconds between requests of one session (default: 2.0)")
    parser.add_argument("--jitter", type=float, default=0.3, metavar="FRACTION", help="random extra gap in [0, jitter*pacing] (default: 0.3)")
    parser.add_argument("--duration", type=float, default=0.0, metavar="SECONDS", help="optional wall-clock cap per session (default: 0 = unlimited)")
    parser.add_argument("--retries", type=int, default=2, metavar="N", help="retries after 429/5xx per request (default: 2)")
    parser.add_argument("--backoff", type=float, default=2.0, metavar="SECONDS", help="initial retry backoff, doubled per attempt (default: 2.0)")
    parser.add_argument("--max-backoff", type=float, default=60.0, metavar="SECONDS", help="cap for retry backoff / Retry-After hints (default: 60.0)")
    parser.add_argument("--seed", type=int, default=None, metavar="INT", help="seed for reproducible pacing jitter")
    parser.add_argument("--apply", action="store_true", help="actually send like requests (default is a dry run)")
    parser.add_argument("--dry-run", action="store_true", help="explicitly request the default no-network dry run")
    parser.add_argument("--platform", choices=("android", "ios"), default="android", help="mobile client platform for the fleet (default: android)")
    parser.add_argument("--api-key", default="", help="signing API key (default: TIKTOKFLOW_API_KEY)")
    parser.add_argument("--signing-server", default="", help="signing server URL (default: TIKTOKFLOW_SIGNING_SERVER or the SDK default)")
    parser.add_argument("--proxy", action="append", default=[], metavar="URL", help="proxy URL (http/https/socks5/socks5h); repeatable")
    parser.add_argument("--proxies-file", default="", metavar="PATH", help="file with one proxy URL per line")
    parser.add_argument("--proxy-rotate", choices=("round_robin", "random"), default="round_robin", help="per-client proxy rotation mode (default: round_robin)")
    parser.add_argument("--timeout", type=float, default=30.0, metavar="SECONDS", help="HTTP timeout per client (default: 30.0)")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO", help="stderr log level (default: INFO)")
    return parser


def _validate_options(args: argparse.Namespace) -> str | None:
    if args.apply and args.dry_run:
        return "--apply and --dry-run are mutually exclusive"
    if not str(args.room_id or "").strip():
        return "--room-id is required"
    if args.sessions < 0:
        return "--sessions must be >= 0"
    if args.likes_per_session < 1:
        return "--likes-per-session must be >= 1"
    if args.count < 1:
        return "--count must be >= 1"
    if not math.isfinite(args.pacing) or args.pacing < 0:
        return "--pacing must be a finite number >= 0"
    if not math.isfinite(args.jitter) or args.jitter < 0 or args.jitter > 1:
        return "--jitter must be between 0 and 1"
    if not math.isfinite(args.duration) or args.duration < 0:
        return "--duration must be a finite number >= 0"
    if args.retries < 0:
        return "--retries must be >= 0"
    if not math.isfinite(args.backoff) or args.backoff < 0:
        return "--backoff must be a finite number >= 0"
    if not math.isfinite(args.max_backoff) or args.max_backoff < 0:
        return "--max-backoff must be a finite number >= 0"
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        return "--timeout must be > 0"
    return None


def resolve_proxies(args: argparse.Namespace) -> list[str]:
    raw: list[str] = [str(p).strip() for p in (args.proxy or []) if str(p).strip()]
    if getattr(args, "proxies_file", ""):
        text = Path(args.proxies_file).expanduser().read_text(encoding="utf-8")
        for line in text.splitlines():
            value = line.strip()
            if value and not value.startswith("#"):
                raw.append(value)
    if not raw:
        for chunk in os.environ.get("TIKTOKFLOW_PROXIES", "").replace("\n", ",").split(","):
            if chunk.strip():
                raw.append(chunk.strip())
        env_one = os.environ.get("TIKTOKFLOW_PROXY", "").strip()
        if env_one:
            raw.append(env_one)
    return normalize_proxies(raw)


def _build_fleet(entries: Sequence[tuple[str, SessionBundle]], args: argparse.Namespace,
                 proxies: Sequence[str], api_key: str) -> Any:
    store = MemoryAccountStore()
    for aid, bundle in entries:
        store.save(aid, bundle)
    signing_server = (args.signing_server or os.environ.get(SIGNING_SERVER_ENV, "") or DEFAULT_SIGNING_SERVER).strip()
    return build_fleet(
        store,
        platform=args.platform,
        api_key=api_key,
        signing_server=signing_server,
        proxies=proxies,
        proxy_rotate=args.proxy_rotate,
        timeout=args.timeout,
    )


def _log_dry_run(args: argparse.Namespace, entries: Sequence[tuple[str, SessionBundle]]) -> None:
    sessions = len(entries)
    planned = sessions * args.likes_per_session
    per_session_wall = 0.0
    if args.likes_per_session > 1 and args.pacing > 0:
        per_session_wall = (args.likes_per_session - 1) * args.pacing * (1.0 + args.jitter / 2.0)
    if args.duration > 0 and per_session_wall > 0:
        per_session_wall = min(per_session_wall, args.duration)
    LOG.info("Dry run: no clients built and no like requests sent (pass --apply to send)")
    LOG.info("Room: room_id=%s anchor_id=%s", str(args.room_id).strip(), str(args.anchor_id).strip() or "(not sent)")
    LOG.info("Sessions: %d selected from %s", sessions, describe_sources(args))
    for aid, _bundle in entries:
        LOG.info(
            "DRY-RUN %s: requests=%d count=%d likes_max=%d pacing=%ss jitter=%s",
            aid, args.likes_per_session, args.count, args.likes_per_session * args.count,
            f"{args.pacing:g}", f"{args.jitter:g}",
        )
    LOG.info(
        "Plan: total requests=%d likes_max=%d pacing=%ss/session jitter=%s duration=%s retries=%d est_wall_per_session=%.1fs",
        planned, planned * args.count, f"{args.pacing:g}", f"{args.jitter:g}",
        f"{args.duration:g}s" if args.duration > 0 else "unlimited", args.retries, per_session_wall,
    )


def _log_report(report: LikeReport) -> None:
    LOG.info(
        "Summary: sessions=%d ok=%d with_errors=%d; requests planned=%d ok=%d failed=%d skipped=%d; likes_acknowledged=%d",
        report.sessions_total, report.sessions_ok, report.sessions_total - report.sessions_ok,
        report.planned, report.requests_ok, report.requests_failed, report.skipped, report.likes_acknowledged,
    )
    for aid, res in report.results.items():
        if res.ok:
            LOG.info("Session %s: ok requests=%d/%d likes=%d", aid, res.requests_ok, res.planned, res.likes_acknowledged)
        else:
            LOG.error(
                "Session %s: stop_reason=%s requests_ok=%d failed=%d skipped=%d%s",
                aid, res.stop_reason, res.requests_ok, res.requests_failed, res.skipped,
                f" error={res.error}" if res.error else "",
            )
    if report.abort is not None:
        exc = report.abort
        if isinstance(exc, QuotaExceededError):
            LOG.error(
                "Signing quota exhausted; run aborted: plan=%s limit=%s remaining=%s reset_at=%s upgrade=%s",
                exc.plan or "unknown", exc.limit, exc.remaining, exc.reset_at or "unknown", exc.upgrade_url or "n/a",
            )
        else:
            LOG.error("Run aborted: %s", _safe_error(exc) if isinstance(exc, BaseException) else redact(exc))


async def _run(args: argparse.Namespace, entries: Sequence[tuple[str, SessionBundle]],
               proxies: Sequence[str], api_key: str) -> int:
    fleet: Any = None
    try:
        try:
            fleet = _build_fleet(entries, args, proxies, api_key)
        except (ValueError, OSError) as exc:
            LOG.error("Could not build fleet: %s", redact(exc))
            return 2
        try:
            loaded = await fleet.load_all()
        except (ValueError, OSError, TikTokError) as exc:
            LOG.error("Could not load sessions: %s", redact(exc))
            return 2
        loaded_set = {str(a) for a in loaded}
        clients: dict[str, Any] = {}
        for aid, _bundle in entries:
            if aid not in loaded_set:
                LOG.error("Session %s was not loaded into the fleet", aid)
                return 2
            clients[aid] = fleet.get(aid)
        LOG.info(
            "Sending live likes: room_id=%s sessions=%d requests/session=%d count=%d pacing=%ss jitter=%s duration=%s retries=%d; platform=%s proxies=%s",
            str(args.room_id).strip(), len(clients), args.likes_per_session, args.count,
            f"{args.pacing:g}", f"{args.jitter:g}", f"{args.duration:g}s" if args.duration > 0 else "unlimited",
            args.retries, args.platform, describe_proxies(proxies),
        )
        rng = random.Random(args.seed) if args.seed is not None else None
        report = await run_likes(
            clients,
            room_id=str(args.room_id).strip(),
            anchor_id=str(args.anchor_id or "").strip(),
            likes_per_session=args.likes_per_session,
            count=args.count,
            pacing=args.pacing,
            jitter=args.jitter,
            duration=args.duration,
            retries=args.retries,
            backoff_s=args.backoff,
            max_backoff_s=args.max_backoff,
            rng=rng,
        )
        _log_report(report)
        if report.abort is not None:
            return 4 if isinstance(report.abort, QuotaExceededError) else 1
        return 0 if report.ok else 1
    finally:
        if fleet is not None:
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
        entries = load_sessions(args)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        LOG.error("Could not load sessions: %s", redact(exc))
        return 2
    selected = select_sessions(entries, args.sessions)
    if not selected:
        LOG.error(
            "No sessions selected: seed --accounts with a JsonAccountStore, pass --session/--sessions-file, or set TIKTOKFLOW_SESSION"
        )
        return 2
    try:
        proxies = resolve_proxies(args)
    except (ValueError, OSError) as exc:
        LOG.error("Proxy configuration error: %s", redact(exc))
        return 2
    if not args.apply:
        _log_dry_run(args, selected)
        return 0
    api_key = (args.api_key or os.environ.get("TIKTOKFLOW_API_KEY", "")).strip()
    if not api_key:
        LOG.error("Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY")
        return 2
    try:
        return asyncio.run(_run(args, selected, proxies, api_key))
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
