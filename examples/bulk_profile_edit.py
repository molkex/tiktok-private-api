#!/usr/bin/env python3
"""Bulk profile editor for a ``JsonAccountStore`` account pool (nickname / signature / avatar).

Built on :class:`tiktokflow.JsonAccountStore` (the ``--accounts`` JSON file) and
:class:`tiktokflow.AsyncAccountFleet` (one mobile client per stored session, each
with its own transport / proxy rotation). Edits use the real SDK profile writes:
``user.set_nickname`` -> ``/aweme/v1/commit/user/`` field=nickname,
``user.set_signature`` -> field=signature, and ``user.upload_avatar`` ->
``/aweme/v1/upload/image/`` + ``/aweme/v1/commit/user/`` (avatar_uri).

SAFE BY DEFAULT - dry run unless ``--apply``
  Running without ``--apply`` is a dry run: no clients are created, no network
  calls are made and no write API is called. Pass ``--apply`` to actually edit.
  ``--dry-run`` is accepted explicitly for scripts; combining it with ``--apply``
  is an error. Plans keyed by ``account_id`` resolve completely offline. Username/
  uid selectors that cannot be matched from the stored sessions are resolved with
  one read-only ``user.profile_self`` lookup per account (never a write API) when
  ``--apply`` is given or an API key is available; a dry run never calls writes.

Plan format (``--plan edits.json``; JSON object, ``-`` reads stdin)
  Keys are account selectors, values are edit objects with any of ``nickname``,
  ``signature``, ``avatar``::

      {
        "acc1":           {"nickname": "New Name", "signature": "New bio"},
        "username:alice": {"avatar": "avatars/alice.png"},
        "uid:1234567890": {"signature": ""},
        "@bob":           {"nickname": "Bob"}
      }

  Selectors: an exact ``account_id`` key from the JsonAccountStore; ``@handle`` or
  ``username:handle`` (matches account ids and profile ``unique_id``, case-insensitive);
  ``uid:<digits>`` (matches account ids or the ``uid_tt`` session cookie, else profile
  ``uid``). A selector may target an account at most once. Avatar paths are resolved
  relative to the plan file directory. ``signature: ""`` clears the bio.
  ``--nickname`` / ``--signature`` / ``--avatar`` apply to every account in the store;
  per-account plan fields override the global value for that account. Accounts with
  no effective fields are left untouched.

Rate limiting and retries (per account, never shared buckets)
  * ``--rate`` edits per minute per account (default 6 = one edit every 10s; 0
    disables per-account pacing - not recommended).
  * ``--global-rate`` optional fleet-wide edits per minute across all accounts
    (default 0 = disabled; e.g. 60 for a ~1 edit/s ceiling over the whole pool).
  * ``--jitter`` adds a random 0..jitter fraction to every gap, drawn per account
    from a seeded RNG (``--seed`` for reproducible pacing).
  * ``--concurrency`` caps how many profile-edit API calls may be in flight at once.
  * ``--retries`` + ``--backoff``/``--max-backoff`` retry HTTP 429 / RateLimitError
    (honoring Retry-After) and transient ServerError; TikTok's "Slow down, you are
    editing too fast" status_code=3002284 (raised as InvalidRequest) is treated as
    an edit-rate limit too. AuthError or QuotaExceededError aborts the whole run.
  * Nickname changes are throttled hard by TikTok (a few per month on real accounts)
    and signatures/avatars also edit-rate-limit; the conservative default is
    intentional. ``--max-edits-per-account`` (default 3) is a hard cap enforced
    before any write: exceeding it fails validation instead of silently truncating.

Exit codes: 0 all planned edits applied (or dry-run plan valid); 1 run completed
with per-account/edit failures; 2 usage/config/plan validation (or missing API key);
3 auth aborted the run; 4 signing quota exhausted; 130 interrupted.

Examples::

    # Dry run (default): resolve and print what would change, zero network.
    python examples/bulk_profile_edit.py --accounts accounts.json \
        --plan edits.json

    # Apply with conservative pacing to ~200 accounts.
    export TIKTOKFLOW_API_KEY=...
    python examples/bulk_profile_edit.py --accounts accounts.json \
        --plan edits.json --apply --concurrency 2 --rate 6 --global-rate 60

    # Global nickname/signature for every stored account.
    python examples/bulk_profile_edit.py --accounts accounts.json \
        --nickname "Team Account" --signature "Official" --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import json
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
    QuotaExceededError,
    RateLimitError,
    ServerError,
    TikTokError,
)
from tiktokflow.fleet_stats import build_fleet, describe_proxies, normalize_proxies

LOG = logging.getLogger("bulk_profile_edit")
EDIT_FIELDS = ("nickname", "signature", "avatar")
_ALLOWED_EDIT_KEYS = frozenset(EDIT_FIELDS)
_MAX_ERROR_LEN = 240

# Patterns used to scrub credentials out of anything that reaches logs/reports.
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
    """Return a single-line, length-capped, credential-free error description."""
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
# Plan parsing / selector resolution / edit assembly
# ---------------------------------------------------------------------------

def parse_plan(raw: Any, *, base_dir: Path | None = None) -> dict[str, dict[str, str]]:
    """Validate a decoded JSON plan and normalize avatar paths (no filesystem checks)."""
    if not isinstance(raw, dict):
        raise ValueError("plan must be a JSON object mapping selectors to edit objects")
    out: dict[str, dict[str, str]] = {}
    for raw_selector, raw_edit in raw.items():
        if not isinstance(raw_selector, str) or not raw_selector.strip():
            raise ValueError("plan selectors must be non-empty strings")
        selector = raw_selector.strip()
        if selector in out:
            raise ValueError(f"duplicate plan selector {selector!r}")
        if not isinstance(raw_edit, dict) or not raw_edit:
            raise ValueError(
                f"plan entry {selector!r} must be a non-empty object with nickname/signature/avatar"
            )
        unknown = sorted(set(raw_edit) - _ALLOWED_EDIT_KEYS)
        if unknown:
            raise ValueError(f"plan entry {selector!r} has unknown field(s): {', '.join(unknown)}")
        clean: dict[str, str] = {}
        for field_name in EDIT_FIELDS:
            if field_name not in raw_edit:
                continue
            value = raw_edit[field_name]
            if not isinstance(value, str):
                raise ValueError(f"plan entry {selector!r}: {field_name} must be a string")
            if field_name == "nickname" and not value.strip():
                raise ValueError(f"plan entry {selector!r}: nickname must not be empty")
            if field_name == "avatar":
                if not value.strip():
                    raise ValueError(f"plan entry {selector!r}: avatar path must not be empty")
                avatar_path = Path(value).expanduser()
                if not avatar_path.is_absolute() and base_dir is not None:
                    avatar_path = Path(base_dir).expanduser() / avatar_path
                value = str(avatar_path)
            clean[field_name] = value
        out[selector] = clean
    return out


def load_plan(path: str) -> dict[str, dict[str, str]]:
    """Read a JSON plan from ``path`` (``-`` reads stdin); avatars resolve next to the file."""
    if path == "-":
        text = sys.stdin.read()
        base_dir = Path.cwd()
    else:
        plan_path = Path(path).expanduser()
        text = plan_path.read_text(encoding="utf-8")
        base_dir = plan_path.resolve().parent
    return parse_plan(json.loads(text), base_dir=base_dir)


def _parse_selector(selector: str) -> tuple[str, str]:
    value = str(selector).strip()
    low = value.lower()
    if low.startswith("username:"):
        return "username", value[len("username:"):].strip()
    if low.startswith("uid:"):
        return "uid", value[len("uid:"):].strip()
    if value.startswith("@"):
        return "username", value[1:].strip()
    return "account_id", value


async def resolve_selectors(
    selector_edits: Mapping[str, Mapping[str, str]],
    account_ids: Sequence[str],
    bundles: Mapping[str, Any],
    *,
    profile_lookup: Callable[[str], Awaitable[Mapping[str, Any] | None]] | None = None,
) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Map plan selectors to account ids using offline metadata, then optional read-only lookup.

    Returns ``(resolved_by_account_id, unresolved_selectors)``. Raises ``ValueError`` on
    ambiguous selectors or when two selectors target the same account.
    """
    ids = [str(aid) for aid in account_ids]
    exact = set(ids)
    username_index: dict[str, set[str]] = {}
    uid_index: dict[str, set[str]] = {}

    def index_account(aid: str) -> None:
        username_index.setdefault(aid.lower(), set()).add(aid)
        uid_index.setdefault(aid, set()).add(aid)
        bundle = bundles.get(aid)
        cookies = getattr(bundle, "cookies", None) or {}
        for cookie_name in ("uid_tt", "uid_tt_ss"):
            cookie_val = str(cookies.get(cookie_name) or "").strip()
            if cookie_val:
                uid_index.setdefault(cookie_val, set()).add(aid)
        for cookie_name in ("unique_id", "username"):
            cookie_val = str(cookies.get(cookie_name) or "").strip().lstrip("@")
            if cookie_val:
                username_index.setdefault(cookie_val.lower(), set()).add(aid)

    for aid in ids:
        index_account(aid)

    def match(kind: str, value: str) -> set[str]:
        if kind == "username":
            handle = value.strip().lstrip("@").lower()
            return set(username_index.get(handle, set())) if handle else set()
        if kind == "uid":
            return set(uid_index.get(value.strip(), set())) if value.strip() else set()
        return set()

    resolved: dict[str, dict[str, str]] = {}
    owner: dict[str, str] = {}
    remaining: list[tuple[str, Mapping[str, str]]] = [
        (str(selector), edit) for selector, edit in selector_edits.items()
    ]
    looked_up: set[str] = set()

    while remaining:
        next_remaining: list[tuple[str, Mapping[str, str]]] = []
        for selector, edit in remaining:
            sel = str(selector)
            if sel in exact:
                matches: set[str] = {sel}
            else:
                kind, value = _parse_selector(sel)
                matches = match(kind, value)
            if len(matches) > 1:
                raise ValueError(
                    f"selector {sel!r} is ambiguous: matches {', '.join(sorted(matches))}"
                )
            if len(matches) == 1:
                aid = next(iter(matches))
                if aid in resolved:
                    raise ValueError(
                        f"selectors {owner[aid]!r} and {sel!r} both target account {aid!r}"
                    )
                resolved[aid] = dict(edit)
                owner[aid] = sel
            else:
                next_remaining.append((selector, edit))
        if not next_remaining:
            break
        lookup_eligible = any(
            _parse_selector(str(sel))[0] != "account_id" for sel, _ in next_remaining
        )
        if profile_lookup is None or not lookup_eligible or all(aid in looked_up for aid in ids):
            return resolved, [str(sel) for sel, _ in next_remaining]
        for aid in ids:
            if aid in looked_up or aid in resolved:
                continue
            looked_up.add(aid)
            try:
                profile = await profile_lookup(aid)
            except (AuthError, QuotaExceededError):
                raise
            except Exception:  # lookup is best-effort; leaves the selector unresolved
                profile = None
            if not profile:
                continue
            unique_id = str(profile.get("unique_id") or "").strip().lstrip("@")
            uid = str(profile.get("uid") or "").strip()
            if unique_id:
                username_index.setdefault(unique_id.lower(), set()).add(aid)
            if uid:
                uid_index.setdefault(uid, set()).add(aid)
        remaining = next_remaining
    return resolved, []


def build_edits(
    account_ids: Sequence[str],
    resolved: Mapping[str, Mapping[str, str]],
    global_fields: Mapping[str, str],
    *,
    max_edits: int = 3,
) -> dict[str, dict[str, str]]:
    """Merge global defaults with per-account plan edits; validate fields and caps."""
    edits: dict[str, dict[str, str]] = {}
    for aid in account_ids:
        merged: dict[str, str] = dict(global_fields)
        merged.update(resolved.get(aid, {}))
        ordered: dict[str, str] = {}
        for field_name in EDIT_FIELDS:
            if field_name not in merged:
                continue
            value = merged[field_name]
            if not isinstance(value, str):
                raise ValueError(f"account {aid}: {field_name} must be a string")
            if field_name == "nickname" and not value.strip():
                raise ValueError(f"account {aid}: nickname must not be empty")
            if field_name == "avatar":
                if not value.strip():
                    raise ValueError(f"account {aid}: avatar path must not be empty")
                avatar_path = Path(value).expanduser()
                if not avatar_path.is_file():
                    raise ValueError(f"account {aid}: avatar file not found: {avatar_path}")
                value = str(avatar_path)
            ordered[field_name] = value
        if not ordered:
            continue
        if len(ordered) > max_edits:
            raise ValueError(
                f"account {aid}: {len(ordered)} edit(s) exceed --max-edits-per-account {max_edits}"
            )
        edits[aid] = ordered
    return edits


# ---------------------------------------------------------------------------
# Pacing + execution
# ---------------------------------------------------------------------------

def _is_rate_limit_like(exc: BaseException) -> bool:
    """RateLimitError/429 plus TikTok's per-field edit throttle (InvalidRequest 3002284)."""
    if isinstance(exc, RateLimitError):
        return True
    if isinstance(exc, InvalidRequest):
        code = str(getattr(exc, "code", "") or "")
        message = str(getattr(exc, "message", "") or exc).lower()
        if code == "3002284" or "editing too fast" in message or "slow down" in message:
            return True
    return False


def _retry_delay(exc: BaseException, attempt: int, backoff_s: float, max_backoff_s: float) -> float:
    base = backoff_s * (2 ** (attempt - 1)) if backoff_s > 0 else 0.0
    retry_after = getattr(exc, "retry_after", None)
    try:
        hinted = float(retry_after) if retry_after is not None else 0.0
    except (TypeError, ValueError):
        hinted = 0.0
    delay = max(base, hinted, 0.0)
    return min(max(0.0, float(max_backoff_s)), delay)


class _Pacer:
    """Reserve spaced slots per key; each gap is base interval plus jitter."""

    def __init__(
        self,
        interval_s: float,
        *,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[Any]],
        rng: random.Random | None = None,
        jitter: float = 0.0,
    ) -> None:
        self.interval_s = float(interval_s)
        self.jitter = float(jitter)
        self._clock = clock
        self._sleep = sleep
        self._rng = rng
        self._next: dict[str, float] = {}
        self._lock = asyncio.Lock()

    def _gap(self) -> float:
        gap = self.interval_s
        if gap > 0 and self.jitter > 0 and self._rng is not None:
            gap *= 1.0 + self._rng.uniform(0.0, self.jitter)
        return gap

    async def wait(self, key: str) -> float:
        if self.interval_s <= 0:
            return 0.0
        async with self._lock:
            now = self._clock()
            slot = max(now, self._next.get(key, now))
            self._next[key] = slot + self._gap()
            delay = slot - now
        if delay > 0:
            await self._sleep(delay)
            return delay
        return 0.0


@dataclass
class AccountResult:
    account_id: str
    applied: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    aborted: bool = False

    @property
    def ok(self) -> bool:
        return not self.failed and not self.skipped and not self.aborted


@dataclass
class RunReport:
    results: dict[str, AccountResult]
    abort: BaseException | None = None

    @property
    def accounts_total(self) -> int:
        return len(self.results)

    @property
    def accounts_changed(self) -> int:
        return sum(1 for r in self.results.values() if r.applied)

    @property
    def accounts_with_errors(self) -> int:
        return sum(1 for r in self.results.values() if r.failed or r.aborted)

    @property
    def applied(self) -> int:
        return sum(len(r.applied) for r in self.results.values())

    @property
    def failed(self) -> int:
        return sum(len(r.failed) for r in self.results.values())

    @property
    def skipped(self) -> int:
        return sum(len(r.skipped) for r in self.results.values())

    @property
    def ok(self) -> bool:
        return self.abort is None and self.failed == 0 and self.skipped == 0


async def _dispatch_field(client: Any, field_name: str, value: str) -> Any:
    user = getattr(client, "user", None)
    if user is None:
        raise AttributeError("client exposes no .user API")
    if field_name == "nickname":
        return await user.set_nickname(value)
    if field_name == "signature":
        return await user.set_signature(value)
    if field_name == "avatar":
        return await user.upload_avatar(value)
    raise ValueError(f"unknown edit field {field_name!r}")


def _check_result(result: Any) -> None:
    """Treat a non-zero envelope status_code as a failure even if a transport did not raise."""
    if isinstance(result, dict):
        status_code = result.get("status_code")
        if status_code not in (None, 0, "0"):
            message = result.get("status_msg") or result.get("message") or f"status_code={status_code}"
            raise InvalidRequest(str(message), code=str(status_code))


async def run_edits(
    fleet: Any,
    edits_by_account: Mapping[str, Mapping[str, str]],
    *,
    rate_per_minute: float = 6.0,
    global_rate_per_minute: float = 0.0,
    jitter: float = 0.25,
    retries: int = 2,
    backoff_s: float = 5.0,
    max_backoff_s: float = 60.0,
    concurrency: int = 2,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], Awaitable[Any]] | None = None,
    rng: random.Random | None = None,
) -> RunReport:
    """Apply resolved edits with per-account pacing, jitter, retries and bounded concurrency."""
    clock = clock or time.monotonic
    sleep = sleep or asyncio.sleep
    master_rng = rng if rng is not None else random.Random()
    interval = (60.0 / rate_per_minute) if rate_per_minute > 0 else 0.0
    semaphore = asyncio.Semaphore(max(1, int(concurrency)))
    abort_box: list[BaseException | None] = [None]
    per_account_pacers = {
        aid: _Pacer(
            interval,
            clock=clock,
            sleep=sleep,
            rng=random.Random(master_rng.getrandbits(64)),
            jitter=jitter,
        )
        for aid in edits_by_account
    }
    global_pacer = (
        _Pacer(
            60.0 / global_rate_per_minute,
            clock=clock,
            sleep=sleep,
            rng=random.Random(master_rng.getrandbits(64)),
            jitter=jitter,
        )
        if global_rate_per_minute > 0
        else None
    )
    results: dict[str, AccountResult] = {
        aid: AccountResult(account_id=aid) for aid in edits_by_account
    }

    async def worker(aid: str, fields: Sequence[str], values: Mapping[str, str], result: AccountResult) -> None:
        client = fleet.get(aid)
        pacer = per_account_pacers[aid]
        stop_account = False
        for index, field_name in enumerate(fields):
            if abort_box[0] is not None:
                result.skipped.extend(fields[index:])
                return
            await pacer.wait(aid)
            if global_pacer is not None:
                await global_pacer.wait("global")
            attempt = 0
            while True:
                if abort_box[0] is not None:
                    result.skipped.extend(fields[index:])
                    return
                caught: BaseException | None = None
                async with semaphore:
                    try:
                        _check_result(await _dispatch_field(client, field_name, values[field_name]))
                    except (QuotaExceededError, AuthError) as abort_exc:
                        abort_box[0] = abort_exc
                        result.failed.append((field_name, _safe_error(abort_exc)))
                        raise
                    except Exception as exc:  # noqa: BLE001 - classified below
                        caught = exc
                if caught is None:
                    result.applied.append(field_name)
                    break
                if _is_rate_limit_like(caught) or isinstance(caught, ServerError):
                    if attempt >= retries:
                        result.failed.append((field_name, _safe_error(caught)))
                        stop_account = True
                        break
                    attempt += 1
                    delay = _retry_delay(caught, attempt, backoff_s, max_backoff_s)
                    if delay > 0:
                        await sleep(delay)
                    continue
                result.failed.append((field_name, _safe_error(caught)))
                if isinstance(caught, InvalidRequest):
                    break  # field-specific rejection; move on to the next field
                stop_account = True
                break
            if stop_account:
                result.skipped.extend(fields[index + 1:])
                return

    tasks: dict[asyncio.Task[None], str] = {}
    for aid, fields in edits_by_account.items():
        ordered = [f for f in EDIT_FIELDS if f in fields]
        if not ordered:
            continue
        values = dict(fields)
        tasks[asyncio.create_task(worker(aid, ordered, values, results[aid]))] = aid
    pending: set[asyncio.Task[None]] = set(tasks)
    abort_exc: BaseException | None = None
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_EXCEPTION)
        for task in done:
            exc = task.exception()
            if exc is not None:
                if abort_exc is None:
                    abort_exc = exc
                results[tasks[task]].aborted = True
        if abort_exc is not None:
            if abort_box[0] is None:
                abort_box[0] = abort_exc
            for task in list(pending):
                results[tasks[task]].aborted = True
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for aid, res in results.items():
                if not res.aborted:
                    continue
                fields = [f for f in EDIT_FIELDS if f in edits_by_account[aid]]
                recorded = set(res.applied) | {f for f, _ in res.failed} | set(res.skipped)
                res.skipped.extend(f for f in fields if f not in recorded)
            pending = set()
    return RunReport(results=results, abort=abort_exc or abort_box[0])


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
        prog="bulk_profile_edit.py",
        description="Bulk-edit nickname / signature / avatar for a JsonAccountStore pool with safe pacing.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Dry run is the default; pass --apply to call profile write APIs.\n"
            "Plan selectors: account_id, @handle, username:handle, uid:<digits>.\n"
            "Exit codes: 0 ok/dry-run, 1 partial failures, 2 usage/config, 3 auth, 4 quota, 130 interrupted."
        ),
    )
    parser.add_argument("--accounts", default="accounts.json", metavar="PATH", help="JsonAccountStore account-pool file (default: accounts.json)")
    parser.add_argument("--plan", default="", metavar="PATH", help="JSON plan mapping selector -> {nickname, signature, avatar}; '-' reads stdin")
    parser.add_argument("--nickname", default=None, metavar="TEXT", help="global nickname for every stored account (overridden per account by the plan)")
    parser.add_argument("--signature", default=None, metavar="TEXT", help="global signature/bio for every stored account (overridden by the plan); '' clears the bio")
    parser.add_argument("--avatar", default=None, metavar="PATH", help="global avatar image path for every stored account (overridden by the plan)")
    parser.add_argument("--apply", action="store_true", help="actually call profile write APIs (default is a no-network dry run)")
    parser.add_argument("--dry-run", action="store_true", help="explicitly request the default no-write plan resolution")
    parser.add_argument("--rate", type=float, default=6.0, metavar="EDITS_PER_MIN", help="per-account edit rate in edits/minute (default: 6; 0 disables pacing)")
    parser.add_argument("--global-rate", type=float, default=0.0, metavar="EDITS_PER_MIN", help="fleet-wide edit rate in edits/minute (default: 0 = disabled)")
    parser.add_argument("--jitter", type=float, default=0.25, metavar="FRACTION", help="extra random jitter as a fraction of each gap, 0..1 (default: 0.25)")
    parser.add_argument("--concurrency", type=int, default=2, metavar="N", help="max in-flight profile-edit calls (default: 2)")
    parser.add_argument("--max-edits-per-account", type=int, default=3, metavar="N", help="hard cap on fields changed per account in one run (default: 3)")
    parser.add_argument("--retries", type=int, default=2, metavar="N", help="retries per edit after 429/rate-limit/5xx (default: 2)")
    parser.add_argument("--backoff", type=float, default=5.0, metavar="SECONDS", help="initial retry backoff, doubled per attempt (default: 5.0)")
    parser.add_argument("--max-backoff", type=float, default=60.0, metavar="SECONDS", help="cap for retry backoff / Retry-After hints (default: 60.0)")
    parser.add_argument("--seed", type=int, default=None, metavar="INT", help="seed for reproducible pacing jitter")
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
    if not math.isfinite(args.rate) or args.rate < 0:
        return "--rate must be a finite number >= 0"
    if not math.isfinite(args.global_rate) or args.global_rate < 0:
        return "--global-rate must be a finite number >= 0"
    if not math.isfinite(args.jitter) or args.jitter < 0 or args.jitter > 1:
        return "--jitter must be between 0 and 1"
    if args.concurrency < 1:
        return "--concurrency must be >= 1"
    if args.max_edits_per_account < 1:
        return "--max-edits-per-account must be >= 1"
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
    """Merge --proxy / --proxies-file, falling back to TIKTOKFLOW_PROXIES / TIKTOKFLOW_PROXY."""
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


def _build_fleet(args: argparse.Namespace, proxies: Sequence[str]) -> Any:
    store = JsonAccountStore(Path(args.accounts).expanduser())
    api_key = (args.api_key or os.environ.get("TIKTOKFLOW_API_KEY", "")).strip()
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


def _rate_label(per_minute: float) -> str:
    return f"{per_minute:g}" if per_minute > 0 else "disabled"


def _log_dry_run(
    args: argparse.Namespace,
    account_ids: Sequence[str],
    edits: Mapping[str, Mapping[str, str]],
) -> None:
    planned = sum(len(v) for v in edits.values())
    LOG.info("Dry run: no write APIs will be called (pass --apply to edit profiles)")
    LOG.info(
        "Accounts: %d in %s; planned edits=%d across %d account(s); rate=%s/min/account; global_rate=%s/min; jitter=%s; concurrency=%d",
        len(account_ids), Path(args.accounts).expanduser(), planned, len(edits),
        _rate_label(args.rate), _rate_label(args.global_rate), f"{args.jitter:g}", args.concurrency,
    )
    for aid in account_ids:
        fields = edits.get(aid)
        if not fields:
            LOG.info("DRY-RUN %s: no changes (skipped)", aid)
            continue
        parts: list[str] = []
        for field_name in EDIT_FIELDS:
            if field_name not in fields:
                continue
            if field_name == "avatar":
                parts.append(f"avatar={fields[field_name]}")
            else:
                parts.append(f"{field_name}={fields[field_name]!r}")
        LOG.info("DRY-RUN %s: %s", aid, ", ".join(parts))


def _log_report(report: RunReport, edits: Mapping[str, Mapping[str, str]]) -> None:
    planned = sum(len(v) for v in edits.values())
    LOG.info(
        "Summary: accounts=%d changed=%d with_errors=%d; edits planned=%d applied=%d failed=%d skipped=%d",
        report.accounts_total, report.accounts_changed, report.accounts_with_errors,
        planned, report.applied, report.failed, report.skipped,
    )
    for aid, res in report.results.items():
        if res.failed or res.aborted or res.skipped:
            LOG.error(
                "Account %s: applied=%s failed=%s skipped=%s%s",
                aid, ",".join(res.applied) or "-",
                ",".join(f for f, _ in res.failed) or "-",
                ",".join(res.skipped) or "-",
                " (aborted)" if res.aborted else "",
            )
            for field_name, error_text in res.failed:
                LOG.error("Account %s edit %s failed: %s", aid, field_name, error_text)
        else:
            LOG.info("Account %s: applied=%s", aid, ",".join(res.applied) or "-")
    if report.abort is not None:
        if isinstance(report.abort, QuotaExceededError):
            exc = report.abort
            LOG.error(
                "Signing quota exhausted: plan=%s limit=%s remaining=%s reset_at=%s; upgrade: %s",
                exc.plan or "unknown", exc.limit, exc.remaining, exc.reset_at or "unknown", exc.upgrade_url or "n/a",
            )
        elif isinstance(report.abort, AuthError):
            LOG.error("Authentication failed; run aborted: %s", _safe_error(report.abort))
        else:
            LOG.error("Run aborted: %s", _safe_error(report.abort))


async def _run(args: argparse.Namespace, account_ids: Sequence[str], bundles: Mapping[str, Any],
               plan: Mapping[str, Mapping[str, str]], global_fields: Mapping[str, str],
               proxies: Sequence[str]) -> int:
    do_apply = bool(args.apply)
    fleet: Any = None
    try:
        try:
            resolved, unresolved = await resolve_selectors(plan, account_ids, bundles)
        except ValueError as exc:
            LOG.error("Plan selector error: %s", redact(exc))
            return 2
        if unresolved:
            api_key = (args.api_key or os.environ.get("TIKTOKFLOW_API_KEY", "")).strip()
            if not do_apply and not api_key:
                LOG.error(
                    "Cannot resolve selector(s) offline: %s; key the plan by account_id or provide --api-key/TIKTOKFLOW_API_KEY for a read-only profile lookup",
                    ", ".join(unresolved),
                )
                return 2
            try:
                fleet = _build_fleet(args, proxies)
            except (ValueError, OSError) as exc:
                LOG.error("Could not build fleet: %s", redact(exc))
                return 2
            try:
                loaded = await fleet.load_all()
            except (ValueError, OSError, TikTokError) as exc:
                LOG.error("Could not load accounts: %s", redact(exc))
                return 2
            if not loaded:
                LOG.error("No accounts loaded from store")
                return 2

            async def lookup(aid: str) -> dict[str, Any] | None:
                try:
                    client = fleet.get(aid)
                    user = getattr(client, "user", None) or client
                    response = await user.profile_self()
                except (AuthError, QuotaExceededError):
                    raise
                except (TikTokError, KeyError) as exc:
                    LOG.warning("Read-only identity lookup failed for account %s: %s", aid, _safe_error(exc))
                    return None
                profile = response.get("user") if isinstance(response, dict) and isinstance(response.get("user"), dict) else response
                if not isinstance(profile, dict):
                    return None
                return {"unique_id": str(profile.get("unique_id") or ""), "uid": str(profile.get("uid") or "")}

            try:
                resolved, unresolved = await resolve_selectors(
                    plan, account_ids, bundles, profile_lookup=lookup
                )
            except ValueError as exc:
                LOG.error("Plan selector error: %s", redact(exc))
                return 2
            except AuthError as exc:
                LOG.error("Authentication failed during selector lookup: %s", _safe_error(exc))
                return 3
            except QuotaExceededError as exc:
                LOG.error("Signing quota exhausted during selector lookup: %s", _safe_error(exc))
                return 4
        if unresolved:
            LOG.error("Unresolved plan selector(s): %s", ", ".join(unresolved))
            return 2
        try:
            edits = build_edits(
                account_ids, resolved, global_fields, max_edits=args.max_edits_per_account
            )
        except (ValueError, OSError) as exc:
            LOG.error("Plan validation failed: %s", redact(exc))
            return 2
        if not edits:
            LOG.error("Plan resolves to no changes")
            return 2
        if not do_apply:
            _log_dry_run(args, account_ids, edits)
            return 0
        api_key = (args.api_key or os.environ.get("TIKTOKFLOW_API_KEY", "")).strip()
        if not api_key:
            LOG.error("Missing API key: pass --api-key or set TIKTOKFLOW_API_KEY")
            return 2
        if fleet is None:
            try:
                fleet = _build_fleet(args, proxies)
            except (ValueError, OSError) as exc:
                LOG.error("Could not build fleet: %s", redact(exc))
                return 2
            try:
                loaded = await fleet.load_all()
            except (ValueError, OSError, TikTokError) as exc:
                LOG.error("Could not load accounts: %s", redact(exc))
                return 2
            if not loaded:
                LOG.error("No accounts loaded from store")
                return 2
        missing_accounts = [aid for aid in edits if aid not in set(loaded)]
        if missing_accounts:
            LOG.error("Account(s) not loaded into the fleet: %s", ", ".join(missing_accounts))
            return 2
        LOG.info(
            "Applying %d edit(s) across %d account(s): platform=%s proxies=%s rate=%s/min/account global_rate=%s/min jitter=%s concurrency=%d retries=%d",
            sum(len(v) for v in edits.values()), len(edits), args.platform, describe_proxies(proxies),
            _rate_label(args.rate), _rate_label(args.global_rate), f"{args.jitter:g}", args.concurrency, args.retries,
        )
        rng = random.Random(args.seed) if args.seed is not None else None
        report = await run_edits(
            fleet,
            edits,
            rate_per_minute=args.rate,
            global_rate_per_minute=args.global_rate,
            jitter=args.jitter,
            retries=args.retries,
            backoff_s=args.backoff,
            max_backoff_s=args.max_backoff,
            concurrency=args.concurrency,
            rng=rng,
        )
        _log_report(report, edits)
        if report.abort is not None:
            if isinstance(report.abort, QuotaExceededError):
                return 4
            if isinstance(report.abort, AuthError):
                return 3
            return 1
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
    if args.nickname is not None and not args.nickname.strip():
        LOG.error("--nickname must not be empty")
        return 2
    if args.avatar is not None and not args.avatar.strip():
        LOG.error("--avatar must not be empty")
        return 2
    accounts_path = Path(args.accounts).expanduser()
    try:
        store = JsonAccountStore(accounts_path)
        account_ids = [str(aid) for aid in store.list_ids()]
    except (OSError, ValueError, TypeError) as exc:
        LOG.error("Could not read account store %s: %s", accounts_path, redact(exc))
        return 2
    if not account_ids:
        LOG.error(
            "No accounts in %s; seed it with JsonAccountStore.save() (see examples/fleet_stats_collector.py --add-account)",
            accounts_path,
        )
        return 2
    bundles: dict[str, Any] = {}
    try:
        for aid in account_ids:
            bundle = store.load(aid)
            if bundle is not None:
                bundles[aid] = bundle
    except (OSError, ValueError, TypeError) as exc:
        LOG.error("Could not load account sessions: %s", redact(exc))
        return 2
    try:
        plan = load_plan(args.plan) if args.plan else {}
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        LOG.error("Could not load plan: %s", redact(exc))
        return 2
    global_fields: dict[str, str] = {}
    if args.nickname is not None:
        global_fields["nickname"] = args.nickname
    if args.signature is not None:
        global_fields["signature"] = args.signature
    if args.avatar is not None:
        global_fields["avatar"] = str(Path(args.avatar).expanduser())
    if not plan and not global_fields:
        LOG.error("Nothing to do: pass --plan PATH and/or --nickname/--signature/--avatar")
        return 2
    try:
        proxies = resolve_proxies(args)
    except (ValueError, OSError) as exc:
        LOG.error("Proxy configuration error: %s", redact(exc))
        return 2
    try:
        return asyncio.run(_run(args, account_ids, bundles, plan, global_fields, proxies))
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
