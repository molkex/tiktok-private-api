#!/usr/bin/env python3
"""High-volume multi-key / rotating-proxy driver and synthetic benchmark (e.g. 50k req/day).

Built for sustained workloads on the hosted signing service (default plan: Scale =
2,500,000 units/month, 100 req/s, burst 1,000, 6,000 RPM): a pool of API keys, a
rotating HTTP/SOCKS5 proxy pool, async concurrency, a global + per-key RPM limiter,
per-key quota tracking from ``X-Quota-*`` headers, exponential/Retry-After backoff
on 429/5xx, and graceful key exhaustion on 402.  See docs/HIGH_VOLUME_GUIDE.md for
the sizing math and operating notes.

Modes
-----
* ``--mode managed`` (default, real runs) -- managed reads executed by the signing
  server through ``AsyncRemoteSigner``: ``profile`` -> ``user_profile`` (1 unit),
  ``comments`` -> ``comments`` (2 units/page), ``creator-posts`` -> ``creator_posts``
  (2 units/page), ``video`` -> ``video_detail`` (1 unit), ``transcript`` ->
  ``transcript`` (1 unit).  No TikTok session or device is needed on your side, and
  proxies are NOT used for these calls (the server fetches TikTok data server-side).
* ``--mode direct`` (real runs) -- public mobile reads through one async SDK client
  per key (``AsyncAndroidClient`` / ``AsyncIOSClient``) with the proxy pool wired
  into the transport (``proxies=[...]``, ``proxy_rotate=round_robin|random``; the
  transport picks the next proxy per request).  Workloads: ``profile``
  (``user.profile_other``), ``comments`` (``comment.list``), ``video``
  (``video.detail``), ``transcript`` (``video.transcript``).  Each signed request
  costs 1 signing unit; SDK fallbacks may issue extra signed requests, so read
  actual usage from ``X-Quota-*`` / ``/usage``.
* ``--dry-run`` -- synthetic benchmark with no network, no real keys and no real
  proxies.  It runs the same scheduler, RPM limiter, key/proxy rotation, quota
  tracking and 429/402 handling against an in-memory transport; keys default to
  ``synthetic-key-1..N`` and proxies to two ``.invalid`` placeholders.  Use it to
  validate config, concurrency and throughput before spending quota.

Required-ish flags: ``--keys-file PATH`` (one key per line, ``#`` comments; ``-`` for
stdin; falls back to ``TIKTOKFLOW_API_KEYS`` / ``TIKTOKFLOW_API_KEY``),
``--proxies-file PATH`` (one URL per line; falls back to ``TIKTOKFLOW_PROXIES`` /
``TIKTOKFLOW_PROXY``; ``http://``, ``https://``, ``socks5://``, ``socks5h://``),
``--rpm`` (global requests/minute cap; 0 = per-key plan RPM x keys), ``--key-rpm``
(per-key cap; 0 = plan RPM), ``--concurrency`` (async workers, 1..64),
``--duration`` (seconds; 0 = until all targets are processed; ``--dry-run``
requires > 0), ``--dry-run``.  Also ``--targets-file PATH`` / ``--targets VALUE``
(one target per line/value; required for real runs; dry-run cycles them or
generates synthetic targets), ``--mode``, ``--workload``, ``--platform android|ios``
(direct), ``--plan free|starter|pro|scale|payg`` (sizing + synthetic quota),
``--region`` (direct device region, default US), ``--proxy-rotate``,
``--max-retries``, ``--backoff-base``, ``--max-backoff``, ``--timeout``,
``--requests-per-day``/``--active-hours``/``--peak-factor`` (sizing math),
``--synthetic-keys``, ``--synthetic-quota``, ``--synthetic-429-every``,
``--synthetic-latency-ms`` (dry-run only), ``--log-level``.

Examples
--------
  # Network-free synthetic benchmark: 2 keys, 2 proxies, 6,000 RPM, 8 workers, 10s
  python examples/multi_key_high_volume.py --dry-run --duration 10 --rpm 6000 \
      --concurrency 8 --plan scale

  # Managed profile reads across a key pool (1 unit/call; no proxies used)
  export TIKTOKFLOW_API_KEYS=...   # or: --keys-file keys.txt
  python examples/multi_key_high_volume.py --mode managed --workload profile \
      --targets-file handles.txt --keys-file keys.txt --plan scale \
      --rpm 5600 --key-rpm 5600 --concurrency 12 --duration 0

  # Direct mobile reads with rotating HTTP/SOCKS5 proxies (direct mode)
  python examples/multi_key_high_volume.py --mode direct --workload profile \
      --platform ios --targets-file handles.txt --keys-file keys.txt \
      --proxies-file proxies.txt --proxy-rotate round_robin \
      --rpm 5600 --concurrency 8 --duration 3600 --region US

Safety: keys and proxy URLs (which may embed credentials) are never logged or
written to the JSON summary; only labels such as ``key#1`` and ``proxy#1(socks5)``
appear.  The script only performs public reads / signing requests.  Use it only on
data you are authorised to access, within TikTok's terms and applicable law; the
plan rate limits are ceilings, not targets.

Exit codes: 0 completed / duration reached with no task failures; 1 one or more
tasks failed (after retries); 2 usage/config/pre-flight; 3 all keys invalid/unauthorised;
4 quota exhausted with work left (graceful stop); 5 reserved; 130 interrupted.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import random
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence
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
)
from tiktokflow.android import Device
from tiktokflow.android.async_client import AsyncAndroidClient
from tiktokflow.fleet_stats import describe_proxies, normalize_proxies
from tiktokflow.ios import AsyncIOSClient, IOSDevice
from tiktokflow.transport import AsyncRemoteSigner

LOG = logging.getLogger("multi_key_high_volume")

EXIT_OK = 0
EXIT_TASK_FAILURES = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_QUOTA = 4
EXIT_RATE_LIMITED = 5
EXIT_INTERRUPTED = 130

MAX_CONCURRENCY = 64
MAX_RETRIES_LIMIT = 20

# Plan table mirrored from the signing server's GET /pricing and README/STATUS.
@dataclass(frozen=True)
class PlanSpec:
    name: str
    price_usd: float
    monthly_units: int | None
    rate_per_second: float
    burst: int
    rpm: int
    price_per_1k_usd: float = 0.0
    credits_per_pack: int = 0
    billing: str = "monthly"


PLANS: dict[str, PlanSpec] = {
    "free": PlanSpec("free", 0.0, 2500, 2.0, 20, 120),
    "starter": PlanSpec("starter", 19.0, 100000, 10.0, 100, 600, price_per_1k_usd=0.19),
    "pro": PlanSpec("pro", 49.0, 500000, 30.0, 300, 1800, price_per_1k_usd=0.10),
    "scale": PlanSpec("scale", 149.0, 2500000, 100.0, 1000, 6000, price_per_1k_usd=0.06),
    "payg": PlanSpec("payg", 10.0, None, 15.0, 150, 900, price_per_1k_usd=0.40, credits_per_pack=25000, billing="credits"),
}

# Quota units charged by the signing server (see /pricing, openapi.json, README).
ENDPOINT_UNITS: dict[str, int] = {
    "sign": 1,
    "user_profile": 1,
    "video_detail": 1,
    "transcript": 1,
    "creator_posts": 2,
    "comments": 2,
}

# Workload -> estimated quota units per successful request.
WORKLOAD_UNITS: dict[str, int] = {
    "profile": 1,
    "comments": 2,
    "creator-posts": 2,
    "video": 1,
    "transcript": 1,
}

MODE_WORKLOADS: dict[str, tuple[str, ...]] = {
    "managed": ("profile", "comments", "creator-posts", "video", "transcript"),
    "direct": ("profile", "comments", "video", "transcript"),
}

SYNTHETIC_KEYS = 2
SYNTHETIC_PROXIES = ("http://proxy-a.invalid:8080", "socks5://proxy-b.invalid:1080")
SYNTHETIC_RETRY_AFTER = 0.01


def _ceil_div(value: float, divisor: float) -> int:
    if value <= 0:
        return 0
    if divisor <= 0:
        raise ValueError("divisor must be > 0")
    return int(math.ceil((value / divisor) - 1e-12))


def plan_sizing(
    *,
    requests_per_day: float,
    plan: str = "scale",
    units_per_request: float = 1.0,
    keys: int = 1,
    active_hours: float = 24.0,
    peak_factor: float = 1.0,
    days_per_month: float = 30.0,
) -> dict[str, Any]:
    """Sizing math for a daily request target on one plan (pure, no I/O).

    Returns average/peak RPS+RPM, keys needed by rate/RPM/quota, monthly units and
    estimated cost.  ``keys`` is the number of keys you intend to use; the result
    includes ``keys_provided_sufficient``.  PAYG is priced as packs of 25,000
    non-expiring credits; its rate keys are reported separately from packs.
    """
    key = str(plan or "").strip().lower()
    if key not in PLANS:
        raise ValueError(f"unknown plan {plan!r}; expected one of {', '.join(PLANS)}")
    spec = PLANS[key]
    if not isinstance(requests_per_day, (int, float)) or isinstance(requests_per_day, bool) or not math.isfinite(requests_per_day) or requests_per_day < 0:
        raise ValueError("requests_per_day must be a finite number >= 0")
    if not isinstance(units_per_request, (int, float)) or isinstance(units_per_request, bool) or not math.isfinite(units_per_request) or units_per_request <= 0:
        raise ValueError("units_per_request must be a finite number > 0")
    if not isinstance(keys, int) or isinstance(keys, bool) or keys < 1:
        raise ValueError("keys must be an integer >= 1")
    if not isinstance(active_hours, (int, float)) or isinstance(active_hours, bool) or not math.isfinite(active_hours) or not 0 < active_hours <= 24:
        raise ValueError("active_hours must be in (0, 24]")
    if not isinstance(peak_factor, (int, float)) or isinstance(peak_factor, bool) or not math.isfinite(peak_factor) or peak_factor < 1:
        raise ValueError("peak_factor must be >= 1")
    if not isinstance(days_per_month, (int, float)) or isinstance(days_per_month, bool) or not math.isfinite(days_per_month) or days_per_month <= 0:
        raise ValueError("days_per_month must be > 0")

    requests_per_month = float(requests_per_day) * float(days_per_month)
    monthly_units = requests_per_month * float(units_per_request)
    avg_rps = float(requests_per_day) / 86400.0
    active_rps = float(requests_per_day) / (float(active_hours) * 3600.0)
    peak_rps = active_rps * float(peak_factor)
    peak_rpm = peak_rps * 60.0
    keys_by_rate = _ceil_div(peak_rps, spec.rate_per_second)
    keys_by_rpm = _ceil_div(peak_rpm, float(spec.rpm))
    keys_by_burst = _ceil_div(peak_rps, float(spec.burst))

    packs_required: int | None = None
    if spec.monthly_units is None:
        packs_required = _ceil_div(monthly_units, float(spec.credits_per_pack))
        keys_by_quota = 0
        keys_required = max(keys_by_rate, keys_by_rpm, 1)
        estimated_cost = packs_required * spec.price_usd
    else:
        keys_by_quota = _ceil_div(monthly_units, float(spec.monthly_units))
        keys_required = max(keys_by_rate, keys_by_rpm, keys_by_quota, 1)
        estimated_cost = keys_required * spec.price_usd

    return {
        "plan": spec.name,
        "billing": spec.billing,
        "price_usd": spec.price_usd,
        "monthly_cap_units": spec.monthly_units,
        "rate_per_second": spec.rate_per_second,
        "burst": spec.burst,
        "rpm_per_key": spec.rpm,
        "requests_per_day": float(requests_per_day),
        "days_per_month": float(days_per_month),
        "requests_per_month": requests_per_month,
        "units_per_request": float(units_per_request),
        "monthly_units": monthly_units,
        "avg_rps": avg_rps,
        "avg_rpm": avg_rps * 60.0,
        "active_hours": float(active_hours),
        "active_rps": active_rps,
        "peak_factor": float(peak_factor),
        "peak_rps": peak_rps,
        "peak_rpm": peak_rpm,
        "keys_provided": keys,
        "keys_by_rate": keys_by_rate,
        "keys_by_rpm": keys_by_rpm,
        "keys_by_burst": keys_by_burst,
        "keys_by_quota": keys_by_quota,
        "packs_required": packs_required,
        "keys_required": keys_required,
        "fits_single_key": keys_required <= 1 and (packs_required is None or packs_required <= 1),
        "keys_provided_sufficient": keys >= keys_required,
        "estimated_monthly_cost_usd": estimated_cost,
    }


# ---------------------------------------------------------------------------
# Clocks / rate limiting
# ---------------------------------------------------------------------------

class RealClock:
    """Monotonic clock relative to construction; async sleep delegates to asyncio."""

    def __init__(self) -> None:
        self._start = time.monotonic()

    def now(self) -> float:
        return time.monotonic() - self._start

    async def sleep(self, seconds: float) -> None:
        if seconds > 0:
            await asyncio.sleep(seconds)


class RpmLimiter:
    """Async token-bucket limiter with a global bucket and one bucket per key.

    ``global_rpm`` caps all requests; ``key_rpm`` caps each key independently (the
    signing service's rate limit is per key and global across your processes).
    A bucket holds ``burst_seconds`` worth of tokens (default 1s = one second of
    allowance; deliberately smoother than the plan burst, which is a ceiling,
    not a target).  Set ``burst_seconds`` higher to allow larger initial bursts.
    """

    def __init__(
        self,
        *,
        global_rpm: float,
        key_rpm: float,
        keys: int,
        clock: Any | None = None,
        burst_seconds: float = 1.0,
    ):
        if not isinstance(global_rpm, (int, float)) or isinstance(global_rpm, bool) or not math.isfinite(global_rpm) or global_rpm <= 0:
            raise ValueError("global_rpm must be > 0")
        if not isinstance(key_rpm, (int, float)) or isinstance(key_rpm, bool) or not math.isfinite(key_rpm) or key_rpm <= 0:
            raise ValueError("key_rpm must be > 0")
        if not isinstance(keys, int) or isinstance(keys, bool) or keys < 1:
            raise ValueError("keys must be >= 1")
        if not isinstance(burst_seconds, (int, float)) or burst_seconds <= 0:
            raise ValueError("burst_seconds must be > 0")
        self._clock = clock if clock is not None else RealClock()
        self.global_rate = float(global_rpm) / 60.0
        self.key_rate = float(key_rpm) / 60.0
        self.burst_seconds = float(burst_seconds)
        self.global_capacity = max(1.0, self.global_rate * self.burst_seconds)
        self.key_capacity = max(1.0, self.key_rate * self.burst_seconds)
        now = self._clock.now()
        self._global_tokens = self.global_capacity
        self._global_last = now
        self._key_tokens = {i: self.key_capacity for i in range(keys)}
        self._key_last = {i: now for i in range(keys)}

    def _refill(self, key_index: int, now: float) -> None:
        elapsed = max(0.0, now - self._global_last)
        if elapsed:
            self._global_tokens = min(self.global_capacity, self._global_tokens + elapsed * self.global_rate)
            self._global_last = now
        elapsed_k = max(0.0, now - self._key_last[key_index])
        if elapsed_k:
            self._key_tokens[key_index] = min(self.key_capacity, self._key_tokens[key_index] + elapsed_k * self.key_rate)
            self._key_last[key_index] = now

    def _wait_time(self, key_index: int, now: float) -> float:
        self._refill(key_index, now)
        wait_global = max(0.0, (1.0 - self._global_tokens) / self.global_rate)
        wait_key = max(0.0, (1.0 - self._key_tokens[key_index]) / self.key_rate)
        return max(wait_global, wait_key)

    async def acquire(self, key_index: int) -> float:
        """Wait until both the global and this key's bucket allow one request."""
        if key_index not in self._key_tokens:
            raise ValueError(f"unknown key index {key_index}")
        waited = 0.0
        while True:
            now = self._clock.now()
            self._refill(key_index, now)
            if self._global_tokens >= 1.0 and self._key_tokens[key_index] >= 1.0:
                self._global_tokens -= 1.0
                self._key_tokens[key_index] -= 1.0
                return waited
            wait = self._wait_time(key_index, now)
            if wait <= 0:
                wait = 1e-4
            await self._clock.sleep(wait)
            waited += wait


# ---------------------------------------------------------------------------
# Keys and proxies
# ---------------------------------------------------------------------------

@dataclass
class KeyState:
    index: int
    label: str
    secret: str = field(repr=False)
    quota: QuotaStatus | None = None
    exhausted_reason: str = ""
    cooldown_until: float = 0.0
    requests: int = 0
    successes: int = 0
    failures: int = 0
    rate_limited: int = 0
    quota_hits: int = 0
    auth_errors: int = 0
    server_errors: int = 0
    units_spent: int = 0
    last_error: str = ""
    low_quota_warned: bool = False


class KeyPool:
    """Round-robin pool of key states; skips exhausted, cooling-down or short keys."""

    def __init__(self, keys: Sequence[KeyState], *, rr_start: int = 0) -> None:
        self.keys = list(keys)
        n = len(self.keys)
        self._rr = (rr_start % n) if n else 0

    def pick(self, now: float, cost: int) -> KeyState | None:
        if not self.keys:
            return None
        # A key whose known remaining quota is below the next task's cost cannot
        # serve any task in this run: retire it proactively instead of paying a 402.
        for key in self.keys:
            if (
                not key.exhausted_reason
                and key.quota is not None
                and key.quota.remaining is not None
                and key.quota.remaining < cost
            ):
                key.exhausted_reason = "quota"
                if not key.last_error:
                    key.last_error = "quota_exhausted"
        n = len(self.keys)
        for offset in range(n):
            key = self.keys[(self._rr + offset) % n]
            if key.exhausted_reason:
                continue
            if key.cooldown_until > now:
                continue
            self._rr = (self._rr + offset + 1) % n
            return key
        return None

    def cooldown_wait(self, now: float) -> float | None:
        waits = [
            key.cooldown_until - now
            for key in self.keys
            if not key.exhausted_reason and key.cooldown_until > now
        ]
        if not waits:
            return None
        return max(0.0, min(waits))

    def all_exhausted(self) -> bool:
        return all(bool(key.exhausted_reason) for key in self.keys) if self.keys else True

    def exhaustion_reason(self) -> str:
        reasons = [key.exhausted_reason for key in self.keys if key.exhausted_reason]
        if not reasons:
            return ""
        return "quota_exhausted" if "quota" in reasons else "auth_exhausted"


class ProxyPool:
    """Round-robin / random proxy selector. Never logs URLs or credentials."""

    def __init__(self, proxies: Sequence[str] = (), *, mode: str = "round_robin", seed: int = 0) -> None:
        if mode not in ("round_robin", "random"):
            raise ValueError("proxy rotate mode must be 'round_robin' or 'random'")
        self.proxies = list(proxies)
        self.mode = mode
        self.hits: dict[int, int] = {}
        self._index = 0
        self._rng = random.Random(seed)

    def next(self) -> tuple[int | None, str | None]:
        if not self.proxies:
            return None, None
        if self.mode == "random":
            idx = self._rng.randrange(len(self.proxies))
        else:
            idx = self._index % len(self.proxies)
            self._index += 1
        self.hits[idx] = self.hits.get(idx, 0) + 1
        return idx, self.proxies[idx]

    def label(self, index: int) -> str:
        """Credential-free label such as ``proxy#1(socks5)``."""
        proxy = self.proxies[index]
        scheme = urlsplit(proxy).scheme.lower()
        return f"proxy#{index + 1}({scheme})"

    def summary(self, *, mode: str = "") -> dict[str, Any]:
        schemes = sorted({urlsplit(p).scheme.lower() for p in self.proxies})
        info: dict[str, Any] = {
            "count": len(self.proxies),
            "description": describe_proxies(self.proxies),
            "schemes": schemes,
            "rotate": self.mode,
            "mode": mode,
            "hits": [
                {"slot": f"proxy#{i + 1}", "scheme": urlsplit(p).scheme.lower(), "hits": self.hits.get(i, 0)}
                for i, p in enumerate(self.proxies)
            ],
        }
        return info


def rotate_proxy_list(proxies: Sequence[str], offset: int) -> list[str]:
    """Return proxies rotated so slot ``offset`` starts first (spreads clients)."""
    items = list(proxies)
    if not items:
        return []
    k = offset % len(items)
    return items[k:] + items[:k]


def _read_text(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    return Path(path).expanduser().read_text(encoding="utf-8")


def parse_key_lines(text: str) -> list[str]:
    """Parse one API key per line, ignoring blanks/``#`` comments; dedupe in order."""
    keys: list[str] = []
    for line in str(text or "").splitlines():
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if value not in keys:
            keys.append(value)
    return keys


def load_keys(
    path: str = "",
    *,
    env: Mapping[str, str] | None = None,
    allow_synthetic: bool = False,
    synthetic_count: int = SYNTHETIC_KEYS,
) -> list[str]:
    """Load keys from ``--keys-file`` (``-`` = stdin), env, or synthetic placeholders.

    Real keys come from the file or ``TIKTOKFLOW_API_KEYS`` (comma/newline separated)
    then ``TIKTOKFLOW_API_KEY``.  Synthetic placeholders are returned only when
    ``allow_synthetic`` is true (``--dry-run``).  Error messages never include key
    values.
    """
    env_map = os.environ if env is None else env
    if path:
        keys = parse_key_lines(_read_text(path))
        if not keys:
            raise ValueError("--keys-file contains no API keys")
        return keys
    raw_keys = str(env_map.get("TIKTOKFLOW_API_KEYS", "") or "")
    keys = parse_key_lines(raw_keys.replace(",", "\n"))
    if not keys:
        single = str(env_map.get("TIKTOKFLOW_API_KEY", "") or "").strip()
        if single:
            keys = [single]
    if keys:
        return keys
    if allow_synthetic:
        count = max(1, int(synthetic_count))
        return [f"synthetic-key-{i + 1}" for i in range(count)]
    raise ValueError(
        "no API keys: pass --keys-file PATH or set TIKTOKFLOW_API_KEYS / "
        "TIKTOKFLOW_API_KEY (or use --dry-run for a synthetic benchmark)"
    )


def load_proxies(
    path: str = "",
    *,
    env: Mapping[str, str] | None = None,
    allow_synthetic: bool = False,
) -> list[str]:
    """Load and validate proxy URLs from file/env; synthetic ``.invalid`` placeholders in dry-run."""
    env_map = os.environ if env is None else env
    raw: list[str] = []
    if path:
        text = _read_text(path)
        entries = [
            line.strip() for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if not entries:
            raise ValueError("--proxies-file contains no proxy URLs")
        raw = entries
    else:
        many = str(env_map.get("TIKTOKFLOW_PROXIES", "") or "")
        for chunk in many.replace("\n", ",").split(","):
            if chunk.strip():
                raw.append(chunk.strip())
        one = str(env_map.get("TIKTOKFLOW_PROXY", "") or "").strip()
        if one:
            raw.append(one)
    proxies = normalize_proxies(raw) if raw else []
    if not proxies and allow_synthetic:
        return list(SYNTHETIC_PROXIES)
    return proxies


def load_targets(targets: Sequence[str] = (), path: str = "") -> list[str]:
    """Load targets (username / aweme_id / sec_user_id depending on workload), order kept."""
    out: list[str] = []
    if path:
        for line in _read_text(path).splitlines():
            value = line.strip()
            if value and not value.startswith("#"):
                out.append(value)
    for value in targets or ():
        text = str(value).strip()
        if text:
            out.append(text)
    return out


# ---------------------------------------------------------------------------
# Work items / results
# ---------------------------------------------------------------------------

@dataclass
class Task:
    index: int
    target: str
    kind: str
    cost: int


class TaskSource:
    """Finite target list or an endless synthetic/cyclic stream for benchmarks."""

    def __init__(
        self,
        targets: Sequence[str],
        *,
        workload: str,
        units: int,
        cycle: bool = False,
        synthetic: bool = False,
    ) -> None:
        self._targets = list(targets)
        self._workload = workload
        self._units = int(units)
        self._cycle = bool(cycle)
        self._synthetic = bool(synthetic)
        self._index = 0

    @property
    def planned(self) -> int | None:
        if self._synthetic and not self._targets:
            return None
        if self._cycle:
            return None
        return len(self._targets)

    def next(self) -> Task | None:
        if self._targets:
            if self._index >= len(self._targets) and not self._cycle:
                return None
            target = self._targets[self._index % len(self._targets)]
        else:
            if not self._synthetic:
                return None
            target = f"synthetic-{self._workload}-{self._index + 1:06d}"
        index = self._index
        self._index += 1
        return Task(index=index, target=target, kind=self._workload, cost=self._units)


@dataclass
class AttemptResult:
    ok: bool
    kind: str = ""  # rate_limit | quota | auth | server | invalid | other
    cost: int = 0
    quota: QuotaStatus | None = None
    retry_after: float | None = None
    detail: str = ""


def result_from_exception(exc: BaseException) -> AttemptResult:
    """Map an SDK/transport exception to a scheduler outcome (never echoes secrets)."""
    if isinstance(exc, QuotaExceededError):
        quota = QuotaStatus(
            plan=exc.plan or "",
            limit=exc.limit,
            remaining=exc.remaining,
            reset_at=exc.reset_at or "",
        )
        return AttemptResult(ok=False, kind="quota", quota=quota, detail="quota_exceeded")
    if isinstance(exc, RateLimitError):
        return AttemptResult(ok=False, kind="rate_limit", retry_after=exc.retry_after, detail="rate_limited")
    if isinstance(exc, AuthError):
        return AttemptResult(ok=False, kind="auth", detail="auth_failed")
    if isinstance(exc, InvalidRequest):
        return AttemptResult(ok=False, kind="invalid", detail=type(exc).__name__)
    if isinstance(exc, (ServerError, OSError, TimeoutError, asyncio.TimeoutError)):
        return AttemptResult(ok=False, kind="server", detail=type(exc).__name__)
    return AttemptResult(ok=False, kind="other", detail=type(exc).__name__)


class SyntheticTransport:
    """In-memory transport for ``--dry-run`` (no network; simulates quota/429)."""

    def __init__(
        self,
        *,
        plan: str,
        initial_quota: int,
        rate_limit_every: int = 0,
        retry_after: float = SYNTHETIC_RETRY_AFTER,
        latency_s: float = 0.0,
    ) -> None:
        if initial_quota < 0:
            raise ValueError("synthetic quota must be >= 0")
        self._plan = plan
        self._initial = int(initial_quota)
        self._rate_limit_every = max(0, int(rate_limit_every))
        self._retry_after = max(0.0, float(retry_after))
        self._latency_s = max(0.0, float(latency_s))
        self._remaining: dict[int, int] = {}
        self._counts: dict[int, int] = {}

    def _quota(self, remaining: int) -> QuotaStatus:
        return QuotaStatus(plan=self._plan, limit=self._initial, remaining=max(0, int(remaining)), reset_at="")

    async def execute(self, task: Task, key: KeyState, proxy_index: int | None) -> AttemptResult:
        if self._latency_s > 0:
            await asyncio.sleep(self._latency_s)
        count = self._counts.get(key.index, 0) + 1
        self._counts[key.index] = count
        remaining = self._remaining.get(key.index, self._initial)
        if self._rate_limit_every > 0 and count % self._rate_limit_every == 0:
            return AttemptResult(
                ok=False, kind="rate_limit", retry_after=self._retry_after,
                quota=self._quota(remaining), detail="synthetic_429",
            )
        if remaining < task.cost:
            return AttemptResult(ok=False, kind="quota", quota=self._quota(remaining), detail="synthetic_quota")
        remaining -= task.cost
        self._remaining[key.index] = remaining
        return AttemptResult(ok=True, cost=task.cost, quota=self._quota(remaining))


# ---------------------------------------------------------------------------
# Real executors
# ---------------------------------------------------------------------------

def build_direct_client(
    *,
    platform: str,
    key: str,
    signing_server: str,
    proxies: Sequence[str],
    proxy_rotate: str,
    timeout: float,
    region: str,
) -> tuple[AsyncRemoteSigner, Any]:
    """Build one async mobile client + signer for a direct-mode key lane."""
    signer = AsyncRemoteSigner(signing_server, key, timeout=min(float(timeout), 10.0))
    proxy_list = list(proxies) or None
    reg = (region or "US").strip().upper()
    if platform == "ios":
        device = IOSDevice(region=reg)
        client = AsyncIOSClient(
            device, signer=signer, proxies=proxy_list, proxy_rotate=proxy_rotate, timeout=float(timeout),
        )
    else:
        device = Device(region=reg)
        client = AsyncAndroidClient(
            device, signer=signer, proxies=proxy_list, proxy_rotate=proxy_rotate, timeout=float(timeout),
        )
    return signer, client


def make_managed_executor(signers: Sequence[AsyncRemoteSigner], workload: str) -> Callable[[Task, KeyState, int | None], Awaitable[AttemptResult]]:
    async def execute(task: Task, key: KeyState, proxy_index: int | None) -> AttemptResult:
        signer = signers[key.index]
        if workload == "profile":
            result = await signer.user_profile(username=task.target)
        elif workload == "comments":
            result = await signer.comments(task.target)
        elif workload == "creator-posts":
            result = await signer.creator_posts(task.target)
        elif workload == "video":
            result = await signer.video_detail(task.target)
        elif workload == "transcript":
            result = await signer.transcript(task.target)
        else:
            raise InvalidRequest(f"unsupported managed workload {workload!r}")
        cost = task.cost
        if isinstance(result, dict) and isinstance(result.get("cost"), int) and not isinstance(result.get("cost"), bool):
            cost = int(result["cost"])
        return AttemptResult(ok=True, cost=cost, quota=getattr(signer, "last_quota", None))

    return execute


def make_direct_executor(clients: Sequence[Any], workload: str) -> Callable[[Task, KeyState, int | None], Awaitable[AttemptResult]]:
    async def execute(task: Task, key: KeyState, proxy_index: int | None) -> AttemptResult:
        client = clients[key.index]
        if workload == "profile":
            await client.user.profile_other(username=task.target.lstrip("@"))
        elif workload == "comments":
            await client.comment.list(task.target)
        elif workload == "video":
            await client.video.detail(task.target)
        elif workload == "transcript":
            await client.video.transcript(task.target)
        else:
            raise InvalidRequest(f"unsupported direct workload {workload!r}")
        return AttemptResult(ok=True, cost=task.cost)

    return execute


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

class HighVolumeRunner:
    """Async worker pool with key/proxy rotation, RPM limits and 429/402 handling."""

    def __init__(
        self,
        *,
        source: TaskSource,
        execute: Callable[[Task, KeyState, int | None], Awaitable[AttemptResult]],
        keys: Sequence[KeyState],
        limiter: RpmLimiter,
        clock: Any | None = None,
        proxies: ProxyPool | None = None,
        use_proxy_pool: bool = False,
        concurrency: int = 1,
        duration: float = 0.0,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        max_backoff: float = 30.0,
        quota_getter: Callable[[KeyState], QuotaStatus | None] | None = None,
        mode: str = "",
        workload: str = "",
        dry_run: bool = False,
        sizing: Mapping[str, Any] | None = None,
        proxy_mode: str = "",
        log: logging.Logger = LOG,
    ) -> None:
        if not isinstance(concurrency, int) or isinstance(concurrency, bool) or not 1 <= concurrency <= MAX_CONCURRENCY:
            raise ValueError(f"concurrency must be between 1 and {MAX_CONCURRENCY}")
        if not isinstance(max_retries, int) or isinstance(max_retries, bool) or not 0 <= max_retries <= MAX_RETRIES_LIMIT:
            raise ValueError(f"max_retries must be between 0 and {MAX_RETRIES_LIMIT}")
        if backoff_base <= 0 or max_backoff < backoff_base:
            raise ValueError("backoff_base must be > 0 and max_backoff >= backoff_base")
        if duration < 0:
            raise ValueError("duration must be >= 0")
        self._source = source
        self._execute = execute
        self._key_list = list(keys)
        self._keys = KeyPool(self._key_list)
        self._limiter = limiter
        self._clock = clock if clock is not None else RealClock()
        self._proxies = proxies if proxies is not None else ProxyPool([])
        self._use_proxy_pool = bool(use_proxy_pool)
        self._concurrency = concurrency
        self._duration = float(duration)
        self._max_retries = max_retries
        self._backoff_base = float(backoff_base)
        self._max_backoff = float(max_backoff)
        self._quota_getter = quota_getter
        self._mode = mode
        self._workload = workload
        self._dry_run = bool(dry_run)
        self._sizing = dict(sizing) if sizing is not None else None
        self._proxy_mode = proxy_mode
        self._log = log
        # stats
        self._stop_event = asyncio.Event()
        self._stop_reason = ""
        self._attempts = 0
        self._completed = 0
        self._failed = 0
        self._rate_limit_hits = 0
        self._quota_hits = 0
        self._auth_errors = 0
        self._server_errors = 0
        self._invalid_errors = 0
        self._other_errors = 0
        self._retries = 0
        self._units_spent = 0
        self._deadline = 0.0
        self._start = 0.0

    # -- control ---------------------------------------------------------
    def _set_stop(self, reason: str) -> None:
        if not self._stop_reason:
            self._stop_reason = reason
        self._stop_event.set()

    def _deadline_reached(self) -> bool:
        return self._duration > 0 and self._clock.now() >= self._deadline

    def _next_task(self) -> Task | None:
        if self._stop_event.is_set():
            return None
        if self._deadline_reached():
            self._set_stop("duration")
            return None
        task = self._source.next()
        if task is None:
            return None
        return task

    def _backoff(self, attempts: int, retry_after: float | None) -> float:
        if retry_after is not None and retry_after >= 0:
            # Respect the server's Retry-After even when it exceeds max_backoff.
            return float(retry_after)
        delay = self._backoff_base * (2 ** max(0, attempts - 1))
        return min(self._max_backoff, delay)

    async def _sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if self._duration > 0:
            remaining = self._deadline - self._clock.now()
            if remaining <= 0:
                self._set_stop("duration")
                return
            seconds = min(seconds, remaining)
        await self._clock.sleep(seconds)

    # -- quota / stats ---------------------------------------------------
    def _update_quota(self, key: KeyState, quota: QuotaStatus | None, cost: int) -> None:
        if quota is None:
            return
        key.quota = quota
        limit, remaining = quota.limit, quota.remaining
        if (
            remaining is not None
            and limit is not None
            and limit > 0
            and remaining <= limit * 0.2
            and not key.low_quota_warned
            and not key.exhausted_reason
        ):
            key.low_quota_warned = True
            self._log.warning(
                "Quota low on %s: remaining=%s/%s plan=%s reset_at=%s",
                key.label, remaining, limit, quota.plan or "unknown", quota.reset_at or "n/a",
            )
        if remaining is not None and remaining < max(cost, 1) and not key.exhausted_reason:
            key.exhausted_reason = "quota"
            if not key.last_error:
                key.last_error = "quota_exhausted"

    def _record_attempt(self, key: KeyState, task: Task, result: AttemptResult) -> None:
        self._attempts += 1
        key.requests += 1
        if result.quota is None and self._quota_getter is not None:
            try:
                result.quota = self._quota_getter(key)
            except Exception:
                result.quota = None
        self._update_quota(key, result.quota, task.cost)

    # -- one task --------------------------------------------------------
    async def _process_task(self, task: Task) -> None:
        attempts = 0
        while True:
            if self._stop_event.is_set():
                return
            if self._deadline_reached():
                self._set_stop("duration")
                return
            now = self._clock.now()
            key = self._keys.pick(now, task.cost)
            if key is None:
                if self._keys.all_exhausted():
                    self._set_stop(self._keys.exhaustion_reason() or "quota_exhausted")
                    return
                wait = self._keys.cooldown_wait(now)
                if wait is None:
                    # No usable key and none cooling: treat as quota exhaustion.
                    self._set_stop("quota_exhausted")
                    return
                await self._sleep(wait)
                continue
            await self._limiter.acquire(key.index)
            if self._stop_event.is_set():
                return
            if self._deadline_reached():
                self._set_stop("duration")
                return
            # The key may have been retired while we waited for a token.
            if key.exhausted_reason or key.cooldown_until > self._clock.now():
                continue
            attempts += 1
            proxy_index: int | None = None
            if self._use_proxy_pool:
                proxy_index, _ = self._proxies.next()
            try:
                result = await self._execute(task, key, proxy_index)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                result = result_from_exception(exc)
            self._record_attempt(key, task, result)

            if result.ok:
                key.successes += 1
                self._completed += 1
                cost = int(result.cost or 0)
                key.units_spent += cost
                self._units_spent += cost
                return

            if result.kind == "rate_limit":
                key.rate_limited += 1
                self._rate_limit_hits += 1
                if attempts > self._max_retries:
                    key.failures += 1
                    key.last_error = key.last_error or "rate_limited"
                    self._failed += 1
                    return
                self._retries += 1
                delay = self._backoff(attempts, result.retry_after)
                key.cooldown_until = max(key.cooldown_until, self._clock.now() + delay)
                if not key.last_error:
                    key.last_error = "rate_limited"
                continue

            if result.kind == "quota":
                key.quota_hits += 1
                self._quota_hits += 1
                key.exhausted_reason = key.exhausted_reason or "quota"
                if not key.last_error:
                    key.last_error = "quota_exhausted"
                if result.quota is not None:
                    key.quota = result.quota
                continue

            if result.kind == "auth":
                key.auth_errors += 1
                self._auth_errors += 1
                key.exhausted_reason = key.exhausted_reason or "auth"
                key.last_error = "auth_failed"
                continue

            if result.kind == "server":
                key.server_errors += 1
                self._server_errors += 1
                if attempts > self._max_retries:
                    key.failures += 1
                    key.last_error = key.last_error or "server_error"
                    self._failed += 1
                    return
                self._retries += 1
                delay = self._backoff(attempts, result.retry_after)
                key.cooldown_until = max(key.cooldown_until, self._clock.now() + delay)
                if not key.last_error:
                    key.last_error = "server_error"
                continue

            if result.kind == "invalid":
                self._invalid_errors += 1
                key.last_error = "invalid_request"
            else:
                self._other_errors += 1
                key.last_error = "request_failed"
            key.failures += 1
            self._failed += 1
            return

    async def _worker(self) -> None:
        while True:
            task = self._next_task()
            if task is None:
                return
            await self._process_task(task)

    # -- public ----------------------------------------------------------
    async def run(self) -> dict[str, Any]:
        self._start = self._clock.now()
        self._deadline = self._start + self._duration if self._duration > 0 else 0.0
        workers = [asyncio.create_task(self._worker()) for _ in range(self._concurrency)]
        try:
            await asyncio.gather(*workers)
        except asyncio.CancelledError:
            self._set_stop("interrupted")
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise
        if not self._stop_reason:
            if self._deadline_reached() and not self._keys.all_exhausted():
                self._stop_reason = "duration"
            else:
                self._stop_reason = "completed"
        elapsed = max(0.0, self._clock.now() - self._start)
        planned = self._source.planned
        unprocessed: int | None = None
        if planned is not None:
            unprocessed = max(0, planned - self._completed - self._failed)
        exit_code = self.exit_code()
        proxies = self._proxies.summary(mode=self._proxy_mode or ("synthetic" if self._dry_run else "sdk_transport"))
        if not self._use_proxy_pool:
            proxies["hits"] = None
        return {
            "exit_code": exit_code,
            "stop_reason": self._stop_reason,
            "mode": self._mode,
            "workload": self._workload,
            "dry_run": self._dry_run,
            "elapsed_seconds": round(elapsed, 4),
            "requests": {
                "planned": planned,
                "attempts": self._attempts,
                "succeeded": self._completed,
                "failed": self._failed,
                "unprocessed": unprocessed,
                "units_spent": self._units_spent,
            },
            "events": {
                "rate_limit_hits": self._rate_limit_hits,
                "quota_hits": self._quota_hits,
                "auth_errors": self._auth_errors,
                "server_errors": self._server_errors,
                "invalid_errors": self._invalid_errors,
                "other_errors": self._other_errors,
                "retries": self._retries,
            },
            "rate": {
                "achieved_rps": round(self._completed / elapsed, 3) if elapsed > 0 else 0.0,
                "achieved_rpm": round((self._completed / elapsed) * 60.0, 1) if elapsed > 0 else 0.0,
            },
            "keys": [self._key_summary(key) for key in self._key_list],
            "proxies": proxies,
            "plan_sizing": self._sizing,
        }

    def exit_code(self) -> int:
        if self._stop_reason == "quota_exhausted":
            return EXIT_QUOTA
        if self._stop_reason == "auth_exhausted":
            return EXIT_AUTH
        if self._failed > 0:
            return EXIT_TASK_FAILURES
        return EXIT_OK

    @staticmethod
    def _key_summary(key: KeyState) -> dict[str, Any]:
        quota = key.quota
        return {
            "label": key.label,
            "requests": key.requests,
            "successes": key.successes,
            "failures": key.failures,
            "units_spent": key.units_spent,
            "rate_limited": key.rate_limited,
            "quota_hits": key.quota_hits,
            "auth_errors": key.auth_errors,
            "server_errors": key.server_errors,
            "exhausted": bool(key.exhausted_reason),
            "exhausted_reason": key.exhausted_reason or None,
            "last_error": key.last_error or None,
            "plan": quota.plan if quota else "",
            "limit": quota.limit if quota else None,
            "remaining": quota.remaining if quota else None,
            "reset_at": quota.reset_at if quota else "",
        }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="multi_key_high_volume.py",
        description=("High-volume multi-key / rotating-proxy driver and synthetic benchmark "
                     "for managed reads or direct mobile reads (see docs/HIGH_VOLUME_GUIDE.md)."),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes: 0 ok, 1 task failures, 2 usage/config, 3 auth, 4 quota exhausted, 130 interrupted.\n"
            "Keys and proxy URLs are never logged; use --dry-run for a network-free synthetic run."
        ),
    )
    parser.add_argument("--keys-file", default="", metavar="PATH", help="file with one API key per line (# comments; '-' = stdin); default env TIKTOKFLOW_API_KEYS / TIKTOKFLOW_API_KEY")
    parser.add_argument("--proxies-file", default="", metavar="PATH", help="file with one proxy URL per line (http/https/socks5/socks5h; '-' = stdin); default env TIKTOKFLOW_PROXIES / TIKTOKFLOW_PROXY")
    parser.add_argument("--targets-file", default="", metavar="PATH", help="file with one target per line (username / aweme_id / sec_user_id depending on workload; '-' = stdin); required for real runs")
    parser.add_argument("--targets", action="append", default=[], metavar="TARGET", help="target value (repeatable); alternative/addition to --targets-file")
    parser.add_argument("--rpm", type=float, default=0.0, metavar="N", help="global requests/minute cap across all keys (default 0 = per-key plan RPM x keys)")
    parser.add_argument("--key-rpm", type=float, default=0.0, metavar="N", help="per-key requests/minute cap (default 0 = plan RPM; keep <= plan rate)")
    parser.add_argument("--concurrency", type=int, default=4, metavar="N", help=f"async workers (1..{MAX_CONCURRENCY}; default 4)")
    parser.add_argument("--duration", type=float, default=10.0, metavar="SECONDS", help="run length in seconds; 0 = until targets are done (real) ; --dry-run requires > 0 (default 10)")
    parser.add_argument("--dry-run", action="store_true", help="network-free synthetic benchmark using the same scheduler/limiter/rotation; no real keys or proxies needed")
    parser.add_argument("--mode", choices=("managed", "direct"), default="managed", help="managed = server-side managed reads via AsyncRemoteSigner (default); direct = mobile clients with rotating proxies")
    parser.add_argument("--workload", choices=tuple(WORKLOAD_UNITS), default="profile", help="what to fetch per target (default profile; managed supports profile/comments/creator-posts/video/transcript; direct supports profile/comments/video/transcript)")
    parser.add_argument("--platform", choices=("android", "ios"), default="android", help="mobile client platform for --mode direct (default android)")
    parser.add_argument("--region", default="", metavar="CC", help="device region for --mode direct (default US)")
    parser.add_argument("--plan", choices=tuple(PLANS), default="scale", help="plan used for sizing math and synthetic quota (default scale)")
    parser.add_argument("--proxy-rotate", choices=("round_robin", "random"), default="round_robin", help="proxy rotation mode (default round_robin)")
    parser.add_argument("--max-retries", type=int, default=3, metavar="N", help=f"retries per task for 429/5xx/network errors (0..{MAX_RETRIES_LIMIT}; default 3)")
    parser.add_argument("--backoff-base", type=float, default=1.0, metavar="SECONDS", help="initial exponential backoff for 429/5xx without Retry-After (default 1.0)")
    parser.add_argument("--max-backoff", type=float, default=30.0, metavar="SECONDS", help="maximum exponential backoff (default 30.0; server Retry-After is respected as-is)")
    parser.add_argument("--timeout", type=float, default=30.0, metavar="SECONDS", help="HTTP timeout for clients/signer (default 30.0)")
    parser.add_argument("--signing-server", default="", metavar="URL", help=f"signing server URL (default {SIGNING_SERVER_ENV} or {DEFAULT_SIGNING_SERVER})")
    parser.add_argument("--requests-per-day", type=float, default=50000.0, metavar="N", help="daily request target for the sizing block (default 50000)")
    parser.add_argument("--active-hours", type=float, default=24.0, metavar="H", help="hours per day over which requests are spread for sizing (default 24)")
    parser.add_argument("--peak-factor", type=float, default=1.0, metavar="X", help="peak RPS multiplier over the active-window average for sizing (default 1.0)")
    parser.add_argument("--synthetic-keys", type=int, default=SYNTHETIC_KEYS, metavar="N", help="number of placeholder keys used by --dry-run when no keys are given (default 2)")
    parser.add_argument("--synthetic-quota", type=int, default=0, metavar="UNITS", help="per-key synthetic quota in --dry-run (default 0 = plan monthly cap)")
    parser.add_argument("--synthetic-429-every", type=int, default=100, metavar="N", help="in --dry-run, return a synthetic 429 on every Nth attempt per key (0 = off; default 100)")
    parser.add_argument("--synthetic-latency-ms", type=float, default=5.0, metavar="MS", help="simulated per-request latency in --dry-run (default 5ms)")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO", help="stderr log level (default INFO)")
    return parser


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def _validate_args(args: argparse.Namespace) -> str | None:
    if args.rpm < 0 or not math.isfinite(args.rpm):
        return "--rpm must be >= 0 (0 = auto)"
    if args.key_rpm < 0 or not math.isfinite(args.key_rpm):
        return "--key-rpm must be >= 0 (0 = plan RPM)"
    if not 1 <= args.concurrency <= MAX_CONCURRENCY:
        return f"--concurrency must be between 1 and {MAX_CONCURRENCY}"
    if args.duration < 0 or not math.isfinite(args.duration):
        return "--duration must be >= 0"
    if args.dry_run and args.duration <= 0:
        return "--dry-run requires --duration > 0"
    if args.timeout <= 0 or not math.isfinite(args.timeout):
        return "--timeout must be > 0"
    if not 0 <= args.max_retries <= MAX_RETRIES_LIMIT:
        return f"--max-retries must be between 0 and {MAX_RETRIES_LIMIT}"
    if args.backoff_base <= 0 or not math.isfinite(args.backoff_base):
        return "--backoff-base must be > 0"
    if args.max_backoff < args.backoff_base or not math.isfinite(args.max_backoff):
        return "--max-backoff must be >= --backoff-base"
    if args.requests_per_day < 0 or not math.isfinite(args.requests_per_day):
        return "--requests-per-day must be >= 0"
    if not 0 < args.active_hours <= 24:
        return "--active-hours must be in (0, 24]"
    if args.peak_factor < 1:
        return "--peak-factor must be >= 1"
    if not 1 <= args.synthetic_keys <= MAX_CONCURRENCY:
        return f"--synthetic-keys must be between 1 and {MAX_CONCURRENCY}"
    if args.synthetic_quota < 0:
        return "--synthetic-quota must be >= 0"
    if args.synthetic_429_every < 0:
        return "--synthetic-429-every must be >= 0"
    if args.synthetic_latency_ms < 0:
        return "--synthetic-latency-ms must be >= 0"
    if args.workload not in MODE_WORKLOADS[args.mode]:
        allowed = ", ".join(MODE_WORKLOADS[args.mode])
        return f"--workload {args.workload!r} is not available in --mode {args.mode}; choose one of: {allowed}"
    return None


def _resolved_rpm(args: argparse.Namespace, key_count: int) -> tuple[float, float]:
    spec = PLANS[args.plan]
    key_rpm = float(args.key_rpm) if args.key_rpm > 0 else float(spec.rpm)
    global_rpm = float(args.rpm) if args.rpm > 0 else key_rpm * key_count
    return key_rpm, global_rpm


def _log_summary(summary: Mapping[str, Any]) -> None:
    req = summary.get("requests", {})
    ev = summary.get("events", {})
    rate = summary.get("rate", {})
    LOG.info(
        "Run finished: mode=%s workload=%s dry_run=%s stop=%s exit=%s elapsed=%.2fs ",
        summary.get("mode") or "?", summary.get("workload") or "?", summary.get("dry_run"),
        summary.get("stop_reason"), summary.get("exit_code"), float(summary.get("elapsed_seconds") or 0.0),
    )
    LOG.info(
        "Requests: succeeded=%s failed=%s attempts=%s unprocessed=%s units=%s rate=%.2f/s (%.0f RPM) ",
        req.get("succeeded"), req.get("failed"), req.get("attempts"), req.get("unprocessed"),
        req.get("units_spent"), float(rate.get("achieved_rps") or 0.0), float(rate.get("achieved_rpm") or 0.0),
    )
    LOG.info(
        "Events: rate_limit_hits=%s quota_hits=%s auth_errors=%s server_errors=%s retries=%s",
        ev.get("rate_limit_hits"), ev.get("quota_hits"), ev.get("auth_errors"), ev.get("server_errors"), ev.get("retries"),
    )
    for key in summary.get("keys", []) or []:
        LOG.info(
            "Key %s: requests=%s ok=%s units=%s remaining=%s/%s exhausted=%s",
            key.get("label"), key.get("requests"), key.get("successes"), key.get("units_spent"),
            key.get("remaining"), key.get("limit"), key.get("exhausted_reason") or "no",
        )
    proxies = summary.get("proxies") or {}
    hits = proxies.get("hits")
    if hits:
        LOG.info("Proxies: %s (rotate=%s, synthetic=%s) hits=%s", proxies.get("description"), proxies.get("rotate"), summary.get("dry_run"), ", ".join(f"{h['slot']}:{h['hits']}" for h in hits))
    else:
        LOG.info("Proxies: %s (mode=%s, rotate=%s)", proxies.get("description"), proxies.get("mode"), proxies.get("rotate"))


async def _run(
    args: argparse.Namespace,
    *,
    keys: Sequence[str],
    proxies: Sequence[str],
    targets: Sequence[str],
    key_rpm: float,
    global_rpm: float,
    sizing: Mapping[str, Any],
    workload_units: int,
) -> dict[str, Any]:
    clock = RealClock()
    dry_run = bool(args.dry_run)
    spec = PLANS[args.plan]
    key_states: list[KeyState] = []
    initial_quota: int | None = None
    if dry_run:
        initial_quota = int(args.synthetic_quota) if args.synthetic_quota > 0 else (
            spec.monthly_units if spec.monthly_units is not None else 1_000_000
        )
        for i, secret in enumerate(keys):
            quota = QuotaStatus(plan=args.plan, limit=initial_quota, remaining=initial_quota, reset_at="")
            key_states.append(KeyState(index=i, label=f"key#{i + 1}", secret=secret, quota=quota))
    else:
        key_states = [KeyState(index=i, label=f"key#{i + 1}", secret=secret) for i, secret in enumerate(keys)]

    proxy_pool = ProxyPool(proxies, mode=args.proxy_rotate)
    limiter = RpmLimiter(global_rpm=global_rpm, key_rpm=key_rpm, keys=len(key_states), clock=clock)
    if dry_run:
        source = TaskSource(
            targets, workload=args.workload, units=workload_units,
            cycle=bool(targets), synthetic=True,
        )
    else:
        source = TaskSource(targets, workload=args.workload, units=workload_units, cycle=False, synthetic=False)

    cleanup: list[Callable[[], Awaitable[None]]] = []
    quota_getter: Callable[[KeyState], QuotaStatus | None] | None = None
    use_proxy_pool = False
    proxy_mode = ""
    if dry_run:
        transport = SyntheticTransport(
            plan=args.plan,
            initial_quota=initial_quota or 0,
            rate_limit_every=args.synthetic_429_every,
            latency_s=args.synthetic_latency_ms / 1000.0,
        )
        execute = transport.execute
        use_proxy_pool = True
        proxy_mode = "synthetic"
    elif args.mode == "managed":
        signers = [
            AsyncRemoteSigner(args.signing_server, key.secret, timeout=min(float(args.timeout), 10.0))
            for key in key_states
        ]
        execute = make_managed_executor(signers, args.workload)
        quota_getter = lambda key: signers[key.index].last_quota  # noqa: E731
        proxy_mode = "unused_managed"
        if proxies:
            LOG.warning("Proxies are not used by managed reads (server-side session); use --mode direct to route reads through proxies")
        for signer in signers:
            cleanup.append(signer.aclose)
    else:
        signers = []
        clients = []
        for key in key_states:
            rotated = rotate_proxy_list(proxies, key.index)
            signer, client = build_direct_client(
                platform=args.platform,
                key=key.secret,
                signing_server=args.signing_server,
                proxies=rotated,
                proxy_rotate=args.proxy_rotate,
                timeout=float(args.timeout),
                region=args.region,
            )
            signers.append(signer)
            clients.append(client)
        execute = make_direct_executor(clients, args.workload)
        quota_getter = lambda key: signers[key.index].last_quota  # noqa: E731
        proxy_mode = "sdk_transport"
        for client in clients:
            cleanup.append(client.close)
        for signer in signers:
            cleanup.append(signer.aclose)

    runner = HighVolumeRunner(
        source=source,
        execute=execute,
        keys=key_states,
        limiter=limiter,
        clock=clock,
        proxies=proxy_pool,
        use_proxy_pool=use_proxy_pool,
        concurrency=args.concurrency,
        duration=float(args.duration),
        max_retries=args.max_retries,
        backoff_base=args.backoff_base,
        max_backoff=args.max_backoff,
        quota_getter=quota_getter,
        mode=args.mode,
        workload=args.workload,
        dry_run=dry_run,
        sizing=sizing,
        proxy_mode=proxy_mode,
    )
    try:
        summary = await runner.run()
    finally:
        for close in reversed(cleanup):
            try:
                await close()
            except Exception:
                pass
    summary["platform"] = args.platform if args.mode == "direct" and not dry_run else ("synthetic" if dry_run else args.platform)
    summary["plan"] = args.plan
    summary["rpm"] = {"global": global_rpm, "per_key": key_rpm, "burst_seconds": limiter.burst_seconds}
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)

    invalid = _validate_args(args)
    if invalid:
        LOG.error("%s", invalid)
        return EXIT_USAGE

    try:
        keys = load_keys(
            args.keys_file,
            allow_synthetic=args.dry_run,
            synthetic_count=args.synthetic_keys,
        )
        proxies = load_proxies(args.proxies_file, allow_synthetic=args.dry_run)
        targets = load_targets(args.targets, args.targets_file)
    except (ValueError, OSError) as exc:
        LOG.error("Configuration error: %s", exc)
        return EXIT_USAGE
    if not args.dry_run and not targets:
        LOG.error(
            "No targets: pass --targets-file PATH or --targets VALUE (one target per line: "
            "username for profile, aweme_id for comments/video/transcript, sec_user_id for creator-posts)"
        )
        return EXIT_USAGE

    workload_units = WORKLOAD_UNITS[args.workload]
    key_rpm, global_rpm = _resolved_rpm(args, len(keys))
    if global_rpm > key_rpm * len(keys) + 1e-9:
        LOG.warning(
            "--rpm %g exceeds aggregate per-key capacity %g (%g x %d keys); per-key limiter is the effective ceiling",
            global_rpm, key_rpm * len(keys), key_rpm, len(keys),
        )
    try:
        sizing = plan_sizing(
            requests_per_day=args.requests_per_day,
            plan=args.plan,
            units_per_request=workload_units,
            keys=len(keys),
            active_hours=args.active_hours,
            peak_factor=args.peak_factor,
        )
    except ValueError as exc:
        LOG.error("Sizing error: %s", exc)
        return EXIT_USAGE
    if not args.dry_run and not args.signing_server:
        args.signing_server = os.environ.get(SIGNING_SERVER_ENV, "") or DEFAULT_SIGNING_SERVER
    elif not args.signing_server:
        args.signing_server = os.environ.get(SIGNING_SERVER_ENV, "") or DEFAULT_SIGNING_SERVER
    if not args.dry_run and not sizing["keys_provided_sufficient"]:
        LOG.warning(
            "Sizing: %d key(s) provided but ~%d needed for %.0f req/day on %s (%s units/req); see plan_sizing in the summary",
            len(keys), sizing["keys_required"], args.requests_per_day, args.plan, workload_units,
        )
    try:
        summary = asyncio.run(_run(
            args, keys=keys, proxies=proxies, targets=targets,
            key_rpm=key_rpm, global_rpm=global_rpm, sizing=sizing, workload_units=workload_units,
        ))
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return EXIT_INTERRUPTED
    print(json.dumps(summary, sort_keys=True))
    _log_summary(summary)
    return int(summary.get("exit_code", EXIT_OK))


if __name__ == "__main__":
    raise SystemExit(main())
