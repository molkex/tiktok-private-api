"""Bulk creator/video collection across an ``AsyncAccountFleet`` (JSONL + CSV).

OS-agnostic helper layered on :class:`tiktokflow.core.fleet.AsyncAccountFleet` and
:class:`tiktokflow.core.fleet.JsonAccountStore`. It drives the mobile async clients'
``user.profile_other``, ``video.detail`` and ``video.transcript`` endpoints across a
pool of TikTok accounts with:

* **Per-account pacing** -- an explicit minimum interval per account (derived from
  ``rate_limit`` requests/second when ``min_interval_s`` is omitted). When the fleet
  is built with :func:`build_fleet`, the same ``rate_limit`` is also handed to each
  client transport so the SDK token bucket enforces it independently per client.
* **Proxy rotation** -- ``proxies=[...]`` plus ``proxy_rotate="round_robin"`` or
  ``"random"`` is forwarded to every fleet client through ``client_kwargs``; the
  transport picks the next proxy for each request.
* **Fleet-aware retries** -- ``RateLimitError`` lets the fleet cool the offending
  account down and the request is retried on another healthy account; transient
  ``ServerError``/network errors back off and rotate; target-level errors
  (``InvalidRequest``, empty profile/video) become error records without poisoning
  account health. ``QuotaExceededError``, ``AuthError`` and an exhausted fleet abort
  the run (after flushing already-collected records on :meth:`close`).
* **Streaming JSONL** -- one JSON object per collected profile/video/transcript (or
  error) is flushed as soon as it is available, optionally with the raw API payload.
* **CSV export** -- a flat, spreadsheet-friendly summary written atomically by
  :meth:`FleetStatsCollector.export_csv` / :meth:`FleetStatsCollector.close`.

No network I/O happens on import or construction; every request goes through the
fleet clients. Example CLI: ``examples/fleet_stats_collector.py``.
"""
from __future__ import annotations

import asyncio
import csv
import inspect
import json
import os
import tempfile
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Mapping, Sequence
from urllib.parse import urlsplit

from .core import AccountStore, AsyncAccountFleet, JsonAccountStore
from .errors import (
    AuthError,
    InvalidRequest,
    QuotaExceededError,
    RateLimitError,
    ServerError,
    TikTokError,
)

RECORD_PROFILE = "profile"
RECORD_VIDEO = "video"
RECORD_TRANSCRIPT = "transcript"

_PROXY_SCHEMES = ("http", "https", "socks5", "socks5h")

CSV_COLUMNS: tuple[str, ...] = (
    "record_type",
    "ok",
    "collected_at",
    "account_id",
    "attempts",
    "target_kind",
    "target_value",
    "uid",
    "unique_id",
    "nickname",
    "sec_user_id",
    "signature",
    "verified",
    "private_account",
    "follower_count",
    "following_count",
    "video_count",
    "heart_count",
    "aweme_id",
    "desc",
    "create_time",
    "author_uid",
    "author_unique_id",
    "duration_ms",
    "width",
    "height",
    "play_count",
    "digg_count",
    "comment_count",
    "share_count",
    "collect_count",
    "transcript_language",
    "transcript_format",
    "cue_count",
    "track_count",
    "transcript_text",
    "source",
    "error_type",
    "error_message",
)


class NoHealthyAccountsError(RuntimeError):
    """Raised when the fleet has no usable account left (all banned / cooling too long)."""


# ---------------------------------------------------------------------------
# Small pure helpers (exported for tests and library users)
# ---------------------------------------------------------------------------

def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping:
            value = mapping[key]
            if value is not None:
                return value
    return None


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _as_int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if text and (text.isdigit() or (text[0] == "-" and text[1:].isdigit())):
            try:
                return int(text)
            except ValueError:
                return None
    return None


def _as_bool_or_none(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1"):
            return True
        if low in ("false", "0"):
            return False
    return None


def parse_creator_target(spec: str | Mapping[str, Any]) -> dict[str, str]:
    """Normalize one creator selector into ``profile_other`` keyword arguments.

    Accepted strings: ``@handle``, ``handle``, ``username:handle``, ``user_id:123``,
    ``uid:123``, ``123`` (numeric user id), ``sec:MS4w...``, ``sec_user_id:MS4w...``.
    A mapping may carry any of ``username`` / ``sec_user_id`` / ``user_id``.
    """
    if isinstance(spec, Mapping):
        out: dict[str, str] = {}
        for key in ("username", "sec_user_id", "user_id"):
            value = spec.get(key)
            if value is not None and str(value).strip():
                out[key] = str(value).strip()
        if not out:
            raise ValueError("empty creator target")
        if "username" in out:
            out["username"] = out["username"].lstrip("@")
        if not any(out.values()):
            raise ValueError("empty creator target")
        return out

    text = str(spec or "").strip()
    if not text or text.startswith("#"):
        raise ValueError("empty creator target")
    low = text.lower()
    if text.startswith("@"):
        payload = {"username": text[1:].strip()}
    elif low.startswith(("username:", "handle:")):
        payload = {"username": text.split(":", 1)[1].strip().lstrip("@")}
    elif low.startswith(("user_id:", "uid:")):
        payload = {"user_id": text.split(":", 1)[1].strip()}
    elif low.startswith(("sec_user_id:", "sec:")):
        payload = {"sec_user_id": text.split(":", 1)[1].strip()}
    elif text.isdigit():
        payload = {"user_id": text}
    else:
        payload = {"username": text}
    if any(not value or any(ch.isspace() for ch in value) for value in payload.values()):
        raise ValueError(f"invalid creator target: {spec!r}")
    return payload


def _profile_label(payload: Mapping[str, str]) -> str:
    if payload.get("user_id"):
        return "user_id:" + payload["user_id"]
    if payload.get("sec_user_id"):
        return "sec:" + payload["sec_user_id"]
    return "@" + payload.get("username", "")


def normalize_profile(response: Any) -> dict[str, Any]:
    """Extract flat creator stats from a mobile or web ``profile_other`` response."""
    resp = _as_dict(response)
    user_info = _as_dict(resp.get("userInfo"))
    user = _as_dict(resp.get("user")) or _as_dict(user_info.get("user"))
    stats = _as_dict(resp.get("stats")) or _as_dict(user_info.get("stats"))
    if not stats:
        stats = _as_dict(user.get("stats"))
    return {
        "uid": _as_str(_first(user, "uid", "id")),
        "unique_id": _as_str(_first(user, "unique_id", "uniqueId")),
        "nickname": _as_str(_first(user, "nickname", "nickName")),
        "sec_user_id": _as_str(_first(user, "sec_uid", "secUid", "sec_user_id")),
        "signature": _as_str(_first(user, "signature", "signatureText")),
        "verified": _as_bool_or_none(_first(user, "verified", "is_verified")),
        "private_account": _as_bool_or_none(
            _first(user, "private_account", "privateAccount", "is_private")
        ),
        "follower_count": _as_int_or_none(
            _first(stats, "follower_count", "followerCount", "followers")
        ),
        "following_count": _as_int_or_none(
            _first(stats, "following_count", "followingCount", "following")
        ),
        "video_count": _as_int_or_none(
            _first(stats, "aweme_count", "videoCount", "video_count")
        ),
        "heart_count": _as_int_or_none(
            _first(stats, "total_favorited", "heartCount", "heart_count")
        ),
        "source": _as_str(resp.get("_source")) or "mobile_api",
    }


def normalize_video(detail: Any) -> dict[str, Any]:
    """Extract flat video stats from a mobile or web ``video.detail`` response."""
    resp = _as_dict(detail)
    aweme = _as_dict(resp.get("aweme_detail"))
    if not aweme and any(k in resp for k in ("aweme_id", "video", "statistics", "stats")):
        aweme = resp
    author = _as_dict(aweme.get("author")) or _as_dict(aweme.get("author_info"))
    stats = _as_dict(aweme.get("statistics")) or _as_dict(aweme.get("stats"))
    video = _as_dict(aweme.get("video"))
    nested_video = _as_dict(video.get("video"))
    duration = _first(video, "duration", "duration_ms")
    if duration is None:
        duration = _first(nested_video, "duration")
    width = _first(video, "width")
    if width is None:
        width = _first(nested_video, "width")
    height = _first(video, "height")
    if height is None:
        height = _first(nested_video, "height")
    return {
        "aweme_id": _as_str(_first(aweme, "aweme_id", "awemeId", "id")),
        "desc": _as_str(aweme.get("desc")),
        "create_time": _as_int_or_none(_first(aweme, "create_time", "createTime")),
        "author_uid": _as_str(_first(author, "uid", "id")),
        "author_unique_id": _as_str(_first(author, "unique_id", "uniqueId")),
        "duration_ms": _as_int_or_none(duration),
        "width": _as_int_or_none(width),
        "height": _as_int_or_none(height),
        "play_count": _as_int_or_none(_first(stats, "play_count", "playCount")),
        "digg_count": _as_int_or_none(_first(stats, "digg_count", "diggCount")),
        "comment_count": _as_int_or_none(_first(stats, "comment_count", "commentCount")),
        "share_count": _as_int_or_none(_first(stats, "share_count", "shareCount")),
        "collect_count": _as_int_or_none(
            _first(stats, "collect_count", "collectCount")
        ),
        "source": _as_str(resp.get("_source")) or "mobile_api",
    }


def normalize_transcript(transcript: Any) -> dict[str, Any]:
    """Extract flat transcript fields from a ``video.transcript`` result."""
    tr = _as_dict(transcript)
    cues = tr.get("cues") if isinstance(tr.get("cues"), list) else []
    tracks = tr.get("tracks") if isinstance(tr.get("tracks"), list) else []
    return {
        "aweme_id": _as_str(tr.get("aweme_id")),
        "language": _as_str(tr.get("language")),
        "format": _as_str(tr.get("format")),
        "cue_count": len(cues),
        "track_count": len(tracks),
        "text": _as_str(tr.get("text")),
    }


def normalize_proxies(proxies: Iterable[str] | str | None) -> list[str]:
    """Validate and de-duplicate proxy URLs without ever echoing credentials in errors."""
    if proxies is None:
        return []
    if isinstance(proxies, str):
        items: list[str] = [proxies]
    else:
        items = list(proxies)
    out: list[str] = []
    for index, raw in enumerate(items, start=1):
        if not isinstance(raw, str):
            raise ValueError(f"proxy #{index} must be a string")
        value = raw.strip()
        if not value or value.startswith("#"):
            continue
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        if scheme not in _PROXY_SCHEMES or not parsed.hostname:
            raise ValueError(
                f"proxy #{index}: expected http://, https://, socks5:// or socks5h://host:port"
            )
        if value not in out:
            out.append(value)
    return out


def describe_proxies(proxies: Iterable[str] | str | None) -> str:
    """Return a credential-free description such as ``"2 proxy(ies) [http, socks5]"``."""
    items = normalize_proxies(proxies)
    if not items:
        return "none"
    schemes = sorted({urlsplit(item).scheme.lower() for item in items})
    joined = ", ".join(schemes)
    return f"{len(items)} proxy(ies) [{joined}]"


def _safe_error(exc: BaseException) -> dict[str, Any]:
    info: dict[str, Any] = {"type": type(exc).__name__, "message": str(exc)[:500]}
    for attr in (
        "code",
        "log_id",
        "http_status",
        "retry_after",
        "plan",
        "limit",
        "remaining",
        "reset_at",
    ):
        value = getattr(exc, attr, None)
        if value is not None and value != "":
            info[attr] = value
    return info


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def _csv_row(record: Mapping[str, Any]) -> dict[str, Any]:
    target = _as_dict(record.get("target"))
    data = _as_dict(record.get("data"))
    err = _as_dict(record.get("error"))
    row: dict[str, Any] = {column: "" for column in CSV_COLUMNS}
    row.update({
        "record_type": record.get("record_type") or "",
        "ok": "true" if record.get("ok") else "false",
        "collected_at": record.get("collected_at") or "",
        "account_id": record.get("account_id") or "",
        "attempts": _cell(record.get("attempts")),
        "target_kind": target.get("kind") or "",
        "target_value": target.get("value") or "",
        "error_type": err.get("type") or "",
        "error_message": err.get("message") or "",
    })
    record_type = record.get("record_type")
    if record_type == RECORD_PROFILE:
        for key in (
            "uid",
            "unique_id",
            "nickname",
            "sec_user_id",
            "signature",
            "verified",
            "private_account",
            "follower_count",
            "following_count",
            "video_count",
            "heart_count",
            "source",
        ):
            if key in data:
                row[key] = _cell(data.get(key))
    elif record_type == RECORD_VIDEO:
        for key in (
            "aweme_id",
            "desc",
            "create_time",
            "author_uid",
            "author_unique_id",
            "duration_ms",
            "width",
            "height",
            "play_count",
            "digg_count",
            "comment_count",
            "share_count",
            "collect_count",
            "source",
        ):
            if key in data:
                row[key] = _cell(data.get(key))
    elif record_type == RECORD_TRANSCRIPT:
        row["aweme_id"] = _cell(data.get("aweme_id") or target.get("value") or "")
        row["transcript_language"] = _cell(data.get("language"))
        row["transcript_format"] = _cell(data.get("format"))
        row["cue_count"] = _cell(data.get("cue_count"))
        row["track_count"] = _cell(data.get("track_count"))
        row["transcript_text"] = _cell(data.get("text"))
    return row


# ---------------------------------------------------------------------------
# Fleet construction
# ---------------------------------------------------------------------------

def build_fleet(
    store: str | Path | AccountStore,
    *,
    platform: str = "android",
    api_key: str | None = None,
    signing_server: str | None = None,
    proxies: Iterable[str] | str | None = None,
    proxy_rotate: str = "round_robin",
    rate_limit: float | None = None,
    cooldown: float = 60.0,
    ban_threshold: int = 5,
    timeout: float = 30.0,
    client_factory: Callable[[str, Any], Any] | None = None,
    client_kwargs: Mapping[str, Any] | None = None,
) -> AsyncAccountFleet:
    """Build an ``AsyncAccountFleet`` (default store: ``JsonAccountStore(path)``).

    ``proxies`` / ``proxy_rotate`` / ``rate_limit`` / ``timeout`` are forwarded as
    per-client kwargs, so every account gets its own proxy-rotating transport and its
    own rate-limiter bucket. ``client_factory`` is passed through for custom clients
    or offline tests.
    """
    store_obj: AccountStore
    if isinstance(store, (str, os.PathLike)):
        store_obj = JsonAccountStore(store)
    else:
        store_obj = store
    if proxy_rotate not in ("round_robin", "random"):
        raise ValueError("proxy_rotate must be 'round_robin' or 'random'")
    if rate_limit is not None:
        if isinstance(rate_limit, bool) or not isinstance(rate_limit, (int, float)) or rate_limit <= 0:
            raise ValueError("rate_limit must be a positive number of requests/second")
    proxy_list = normalize_proxies(proxies)
    kw = dict(client_kwargs or {})
    if proxy_list:
        kw["proxies"] = proxy_list
        kw["proxy_rotate"] = proxy_rotate
    if rate_limit is not None:
        kw["rate_limit"] = float(rate_limit)
    kw.setdefault("timeout", float(timeout))
    key = (api_key if api_key is not None else os.environ.get("TIKTOKFLOW_API_KEY", "")).strip()
    if client_factory is None and not key and kw.get("signer") is None:
        raise ValueError("api_key is required (pass api_key=... or set TIKTOKFLOW_API_KEY)")
    return AsyncAccountFleet(
        store_obj,
        platform=platform,
        api_key=key or None,
        signing_server=signing_server,
        cooldown=cooldown,
        ban_threshold=ban_threshold,
        client_factory=client_factory,
        **kw,
    )


# ---------------------------------------------------------------------------
# Collector
# ---------------------------------------------------------------------------

@dataclass
class _Attempt:
    ok: bool
    account_id: str | None
    attempts: int
    value: Any = None
    error: dict[str, Any] | None = None


class _PerAccountPacer:
    """Space requests per account by at least ``min_interval_s`` seconds."""

    def __init__(
        self,
        min_interval_s: float,
        *,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[Any]],
    ) -> None:
        self.min_interval_s = float(min_interval_s)
        self._clock = clock
        self._sleep = sleep
        self._next: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def wait(self, account_id: str) -> float:
        if self.min_interval_s <= 0:
            return 0.0
        async with self._lock:
            now = self._clock()
            slot = max(now, self._next.get(account_id, now))
            self._next[account_id] = slot + self.min_interval_s
        delay = slot - self._clock()
        if delay > 0:
            await self._sleep(delay)
            return delay
        return 0.0


class FleetStatsCollector:
    """Collect profiles, video stats and transcripts across an ``AsyncAccountFleet``."""

    def __init__(
        self,
        fleet: AsyncAccountFleet,
        *,
        jsonl_path: str | Path | None = None,
        csv_path: str | Path | None = None,
        append: bool = False,
        include_raw: bool = True,
        transcript_lang: str = "",
        web_fallback: bool = True,
        max_attempts: int = 3,
        rate_limit: float | None = None,
        min_interval_s: float | None = None,
        retry_backoff_s: float = 1.0,
        max_backoff_s: float = 30.0,
        max_cooldown_wait_s: float = 300.0,
        concurrency: int = 1,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[Any]] | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        if rate_limit is not None and (
            isinstance(rate_limit, bool) or not isinstance(rate_limit, (int, float)) or rate_limit <= 0
        ):
            raise ValueError("rate_limit must be a positive number of requests/second")
        if min_interval_s is not None and min_interval_s < 0:
            raise ValueError("min_interval_s must be >= 0")
        if retry_backoff_s < 0 or max_backoff_s < 0 or max_cooldown_wait_s < 0:
            raise ValueError("backoff and cooldown wait values must be >= 0")
        self.fleet = fleet
        self.include_raw = bool(include_raw)
        self.transcript_lang = str(transcript_lang or "")
        self.web_fallback = bool(web_fallback)
        self.max_attempts = int(max_attempts)
        self.rate_limit = float(rate_limit) if rate_limit is not None else None
        if min_interval_s is None:
            interval = (1.0 / self.rate_limit) if self.rate_limit else 0.0
        else:
            interval = float(min_interval_s)
        self.min_interval_s = interval
        self.retry_backoff_s = float(retry_backoff_s)
        self.max_backoff_s = float(max_backoff_s)
        self.max_cooldown_wait_s = float(max_cooldown_wait_s)
        self.concurrency = int(concurrency)
        self.append = bool(append)
        self._clock = clock or time.monotonic
        self._sleep = sleep or asyncio.sleep
        self._pacer = _PerAccountPacer(interval, clock=self._clock, sleep=self._sleep)
        self._records: list[dict[str, Any]] = []
        self.jsonl_path = Path(jsonl_path).expanduser() if jsonl_path is not None else None
        self.csv_path = Path(csv_path).expanduser() if csv_path is not None else None
        self._jsonl: Any = None
        if self.jsonl_path is not None:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            self._jsonl = self.jsonl_path.open("a" if append else "w", encoding="utf-8")

    # -- lifecycle ---------------------------------------------------------

    @property
    def records(self) -> list[dict[str, Any]]:
        return list(self._records)

    async def __aenter__(self) -> "FleetStatsCollector":
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Flush/close the JSONL stream and write the CSV export when configured."""
        if self._jsonl is not None:
            try:
                self._jsonl.flush()
            finally:
                self._jsonl.close()
                self._jsonl = None
        if self.csv_path is not None:
            self.export_csv(self.csv_path)

    def export_csv(self, path: str | Path | None = None) -> Path:
        """Write collected records as CSV atomically; returns the written path."""
        dest = Path(path).expanduser() if path is not None else self.csv_path
        if dest is None:
            raise ValueError("csv path is not configured")
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(
                    fh,
                    fieldnames=list(CSV_COLUMNS),
                    extrasaction="ignore",
                    lineterminator="\n",
                )
                writer.writeheader()
                for record in self._records:
                    writer.writerow(_csv_row(record))
            os.replace(tmp_name, dest)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return dest

    def _emit(self, record: dict[str, Any]) -> dict[str, Any]:
        self._records.append(record)
        if self._jsonl is not None:
            self._jsonl.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            self._jsonl.flush()
        return record

    # -- fleet execution ---------------------------------------------------

    def _backoff(self, attempt: int) -> float:
        if self.retry_backoff_s <= 0:
            return 0.0
        return min(self.max_backoff_s, self.retry_backoff_s * (2 ** max(0, attempt - 1)))

    def _cooldown_hint(self) -> tuple[float | None, bool, str]:
        """Return (seconds until earliest healthy account, any non-banned, reason)."""
        status = self.fleet.status()
        if not status:
            return None, False, "fleet is empty (no accounts loaded)"
        live = {aid: health for aid, health in status.items() if not health.get("banned")}
        if not live:
            return None, False, "all accounts are banned"
        cooling = [
            float(health.get("cooldown_remaining_s") or 0.0)
            for health in live.values()
            if float(health.get("cooldown_remaining_s") or 0.0) > 0.0
        ]
        if not cooling:
            return None, True, "no healthy accounts available (accounts busy or cooling briefly)"
        return min(cooling), True, "accounts are cooling down"

    async def _checkout_healthy(self) -> tuple[str, Any]:
        waited = 0.0
        while True:
            try:
                return await self.fleet.checkout()
            except RuntimeError as exc:
                wait_s, any_live, reason = self._cooldown_hint()
                if wait_s is None:
                    if any_live and waited < self.max_cooldown_wait_s:
                        step = 0.1
                        await self._sleep(step)
                        waited += step
                        continue
                    raise NoHealthyAccountsError(reason or str(exc)) from None
                step = max(0.1, wait_s + 0.02)
                if waited + step > self.max_cooldown_wait_s:
                    raise NoHealthyAccountsError(
                        f"accounts still cooling down after {waited:.1f}s: {reason}"
                    ) from None
                await self._sleep(step)
                waited += step

    @asynccontextmanager
    async def _release_after(self, account_id: str, client: Any):
        try:
            yield account_id, client
        except BaseException as exc:
            err = exc if isinstance(exc, Exception) else None
            await self.fleet.release(account_id, success=False, exc=err)
            raise
        else:
            await self.fleet.release(account_id, success=True)

    async def _attempt(
        self,
        action: Callable[[Any], Awaitable[Any]],
    ) -> _Attempt:
        attempts = 0
        last_error: dict[str, Any] | None = None
        while attempts < self.max_attempts:
            account_id, client = await self._checkout_healthy()
            attempts += 1
            try:
                async with self._release_after(account_id, client):
                    await self._pacer.wait(account_id)
                    try:
                        value = await action(client)
                    except (
                        QuotaExceededError,
                        AuthError,
                        RateLimitError,
                        ServerError,
                        OSError,
                    ):
                        raise
                    except (InvalidRequest, TikTokError, ValueError, TypeError, KeyError) as exc:
                        # Target-level failure: the account answered, so keep it healthy.
                        return _Attempt(
                            ok=False,
                            account_id=account_id,
                            attempts=attempts,
                            error=_safe_error(exc),
                        )
                    return _Attempt(
                        ok=True, account_id=account_id, attempts=attempts, value=value
                    )
            except QuotaExceededError:
                raise
            except AuthError:
                raise
            except RateLimitError as exc:
                last_error = _safe_error(exc)
                if attempts >= self.max_attempts:
                    return _Attempt(
                        ok=False, account_id=account_id, attempts=attempts, error=last_error
                    )
                # The fleet cooled this account down; the next loop iteration picks
                # another healthy account or waits for the cooldown to expire.
                continue
            except Exception as exc:  # ServerError, OSError, unexpected transient errors
                last_error = _safe_error(exc)
                if attempts >= self.max_attempts:
                    return _Attempt(
                        ok=False, account_id=account_id, attempts=attempts, error=last_error
                    )
                delay = self._backoff(attempts)
                if delay > 0:
                    await self._sleep(delay)
                continue
        return _Attempt(
            ok=False,
            account_id=None,
            attempts=attempts,
            error=last_error or {"type": "Error", "message": "collection failed"},
        )

    # -- record builders ---------------------------------------------------

    def _finalize(
        self,
        record_type: str,
        target: dict[str, Any],
        attempt: _Attempt,
        *,
        data: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        raw: Any = None,
    ) -> dict[str, Any]:
        ok = bool(attempt.ok and error is None)
        record: dict[str, Any] = {
            "record_type": record_type,
            "ok": ok,
            "collected_at": _utc_now(),
            "account_id": attempt.account_id,
            "attempts": attempt.attempts,
            "target": target,
            "data": data if ok else None,
            "error": None if ok else (error or attempt.error or {"type": "Error", "message": "collection failed"}),
        }
        if ok and self.include_raw and raw is not None:
            record["raw"] = raw
        return self._emit(record)

    # -- public collection API --------------------------------------------

    async def collect_profile(
        self,
        *,
        username: str = "",
        sec_user_id: str = "",
        user_id: str = "",
    ) -> dict[str, Any]:
        """Fetch one creator profile via ``client.user.profile_other``."""
        payload: dict[str, str] = {}
        if user_id:
            payload["user_id"] = str(user_id).strip()
        if sec_user_id:
            payload["sec_user_id"] = str(sec_user_id).strip()
        if username:
            payload["username"] = str(username).strip().lstrip("@")
        payload = {k: v for k, v in payload.items() if v}
        if not payload:
            raise ValueError("collect_profile requires username, sec_user_id, or user_id")
        target = {"kind": RECORD_PROFILE, "value": _profile_label(payload), **payload}

        async def action(client: Any) -> Any:
            return await client.user.profile_other(web_fallback=self.web_fallback, **payload)

        attempt = await self._attempt(action)
        if not attempt.ok:
            return self._finalize(RECORD_PROFILE, target, attempt)
        data = normalize_profile(attempt.value)
        if not (data["uid"] or data["unique_id"]):
            error = {"type": "EmptyResponse", "message": "profile_other returned no user profile"}
            return self._finalize(RECORD_PROFILE, target, attempt, error=error)
        return self._finalize(RECORD_PROFILE, target, attempt, data=data, raw=attempt.value)

    async def collect_video_detail(self, aweme_id: str) -> dict[str, Any]:
        """Fetch one video's stats via ``client.video.detail``."""
        vid = str(aweme_id).strip()
        if not vid:
            raise ValueError("collect_video_detail requires aweme_id")
        target = {"kind": RECORD_VIDEO, "value": vid}

        async def action(client: Any) -> Any:
            return await client.video.detail(vid, web_fallback=self.web_fallback)

        attempt = await self._attempt(action)
        if not attempt.ok:
            return self._finalize(RECORD_VIDEO, target, attempt)
        data = normalize_video(attempt.value)
        if not data["aweme_id"]:
            error = {"type": "EmptyResponse", "message": "video.detail returned no aweme_detail"}
            return self._finalize(RECORD_VIDEO, target, attempt, error=error)
        return self._finalize(RECORD_VIDEO, target, attempt, data=data, raw=attempt.value)

    async def collect_video_transcript(
        self, aweme_id: str, *, lang: str | None = None
    ) -> dict[str, Any]:
        """Fetch one video's captions/transcript via ``client.video.transcript``."""
        vid = str(aweme_id).strip()
        if not vid:
            raise ValueError("collect_video_transcript requires aweme_id")
        target = {"kind": RECORD_VIDEO, "value": vid}
        use_lang = self.transcript_lang if lang is None else str(lang)

        async def action(client: Any) -> Any:
            return await client.video.transcript(vid, lang=use_lang)

        attempt = await self._attempt(action)
        if not attempt.ok:
            return self._finalize(RECORD_TRANSCRIPT, target, attempt)
        if not isinstance(attempt.value, dict):
            error = {"type": "EmptyResponse", "message": "video.transcript returned no result"}
            return self._finalize(RECORD_TRANSCRIPT, target, attempt, error=error)
        data = normalize_transcript(attempt.value)
        if not data["aweme_id"]:
            data["aweme_id"] = vid
        # Empty cues/text is a valid result: the video simply has no caption track.
        return self._finalize(RECORD_TRANSCRIPT, target, attempt, data=data, raw=attempt.value)

    async def collect_video(
        self,
        aweme_id: str,
        *,
        include_detail: bool = True,
        include_transcript: bool = True,
    ) -> list[dict[str, Any]]:
        """Collect detail and/or transcript records for one video id."""
        out: list[dict[str, Any]] = []
        if include_detail:
            out.append(await self.collect_video_detail(aweme_id))
        if include_transcript:
            out.append(await self.collect_video_transcript(aweme_id))
        return out

    async def collect(
        self,
        *,
        creators: Iterable[str | Mapping[str, Any]] = (),
        videos: Iterable[str] = (),
        include_profiles: bool = True,
        include_videos: bool = True,
        include_transcripts: bool = True,
    ) -> list[dict[str, Any]]:
        """Collect all requested targets, with bounded ``concurrency`` workers.

        Returns the records produced by this call. Records are also streamed to the
        JSONL file as soon as they complete. Fatal aborts (quota exhausted, auth
        failure, no healthy accounts) propagate as exceptions; earlier records remain
        in ``self.records`` and are exported by :meth:`close`.
        """
        work: deque[tuple[str, Any]] = deque()
        if include_profiles:
            for spec in creators:
                work.append((RECORD_PROFILE, parse_creator_target(spec)))
        for raw_id in videos:
            vid = str(raw_id).strip()
            if not vid:
                continue
            if include_videos:
                work.append((RECORD_VIDEO, vid))
            if include_transcripts:
                work.append((RECORD_TRANSCRIPT, vid))
        start = len(self._records)
        if not work:
            return []
        abort: BaseException | None = None
        lock = asyncio.Lock()

        async def worker() -> None:
            nonlocal abort
            while True:
                if abort is not None:
                    return
                async with lock:
                    if abort is not None or not work:
                        return
                    kind, payload = work.popleft()
                try:
                    if kind == RECORD_PROFILE:
                        await self.collect_profile(**payload)
                    elif kind == RECORD_VIDEO:
                        await self.collect_video_detail(payload)
                    else:
                        await self.collect_video_transcript(payload)
                except (QuotaExceededError, AuthError, NoHealthyAccountsError) as exc:
                    abort = exc
                    return

        worker_count = max(1, min(self.concurrency, len(work)))
        await asyncio.gather(*(worker() for _ in range(worker_count)))
        if abort is not None:
            raise abort
        return self._records[start:]


__all__ = [
    "CSV_COLUMNS",
    "FleetStatsCollector",
    "NoHealthyAccountsError",
    "RECORD_PROFILE",
    "RECORD_TRANSCRIPT",
    "RECORD_VIDEO",
    "build_fleet",
    "describe_proxies",
    "normalize_profile",
    "normalize_proxies",
    "normalize_transcript",
    "normalize_video",
    "parse_creator_target",
]
