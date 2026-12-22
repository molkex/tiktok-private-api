#!/usr/bin/env python3
"""Monitor TikTok creators for new posts and deliver each new post as JSON.

What it does
  * Polls each creator (one or more pages per poll), compares aweme_ids against a
    local JSON state file and emits only posts that have not been seen before.
  * Each new post becomes one normalized event::

      {"event": "new_post", "creator": "@alice", "handle": "alice",
       "sec_user_id": "MS4w...", "aweme_id": "...", "url": "...",
       "desc": "...", "create_time": 1700000000, "detected_at": "...",
       "source": "signer" | "web", "author": {...}, "statistics": {...}}

  * ``--jsonl PATH`` appends one event per line (``-`` writes to stdout).
  * ``--webhook URL`` POSTs each event as one JSON request (``Content-Type:
    application/json``); ``--webhook-header 'Name: Value'`` adds headers (never
    logged). Each new post is a separate POST. Delivery is at-least-once: an
    aweme_id is only recorded as seen after every configured sink accepted it, so
    a webhook failure retries on the next poll (and may duplicate a JSONL line).
  * With no sink configured, new posts are logged and still recorded as seen.

Backends
  * RemoteSigner (preferred in ``--backend auto`` when an API key is available):
    calls ``RemoteSigner.creator_posts(sec_user_id, max_cursor=..., count=...)``,
    i.e. ``GET /v1/data/creator_posts`` on the signing server (2 quota units per
    successful page). The key comes from ``--api-key`` or ``TIKTOKFLOW_API_KEY``;
    the server from ``--signing-server`` or ``TIKTOKFLOW_SIGNING_SERVER``.
  * WebClient fallback (no API key, ``--backend web``, or a handle that cannot be
    resolved to a sec_user_id): calls ``WebClient.user_posts(handle)``. It is free
    and unauthenticated, but TikTok's public profile/embed only returns a partial
    selection of recent posts, not the full timeline.

Creators
  Accepted one per positional argument or per line in ``--creators-file``
  (blank lines and ``#`` comments are ignored; ``-`` reads stdin):

    @alice / alice              handle (WebClient; or resolved for RemoteSigner)
    MS4wLjABAAAA...             sec_user_id (RemoteSigner)
    alice=MS4wLjABAAAA...       handle mapped to sec_user_id (also @alice=...)
    sec:MS4wLjABAAAA...         sec_user_id without a handle

  In ``auto`` mode with an API key, a handle-only creator is resolved once via
  ``WebClient.user_profile`` and the sec_user_id is cached in the state file; if
  resolution fails the monitor falls back to ``WebClient.user_posts``. Use
  ``--backend signer`` to forbid that fallback or ``--backend web`` to always use
  the public web reader.

State, dry-run and looping
  * ``--state PATH`` (default ``creator_monitor_state.json``) stores
    ``{"version": 1, "creators": {"<key>": {"seen": [...], ...}}}`` and is
    rewritten atomically after each poll. A missing state file means an empty
    history: all posts returned by the first poll are reported as new.
  * ``--once`` runs exactly one poll; without it the monitor sleeps ``--interval``
    seconds between polls until interrupted.
  * ``--dry-run`` performs the fetches and detection but writes no state, no JSONL
    and sends no webhook; it logs which events would be emitted.

Examples
  One-shot check with JSONL output and a webhook::

      export TIKTOKFLOW_API_KEY=sk_live_...
      python examples/creator_monitor.py @alice bob=MS4wLjABAAAA... \
          --once --state state.json --jsonl new_posts.jsonl \
          --webhook https://hooks.example.test/tiktok \
          --webhook-header "Authorization: Bearer $HOOK_TOKEN"

  Dry run (no state/JSONL/webhook writes)::

      python examples/creator_monitor.py @alice --once --dry-run

  Continuous polling every 5 minutes, public web fallback only::

      python examples/creator_monitor.py @alice --backend web \
          --state state.json --jsonl new_posts.jsonl --interval 300

Exit codes: 0 all polls succeeded, 1 one or more creator/sink/state errors,
2 invalid arguments/config/state file, 130 interrupted.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import urlsplit

import httpx

from tiktokflow import DEFAULT_SIGNING_SERVER, SIGNING_SERVER_ENV, WebClient
from tiktokflow.transport import RemoteSigner

LOG = logging.getLogger("creator_monitor")

API_KEY_ENV = "TIKTOKFLOW_API_KEY"
STATE_VERSION = 1
DEFAULT_STATE_FILE = "creator_monitor_state.json"
DEFAULT_COUNT = 20
DEFAULT_MAX_PAGES = 1
DEFAULT_INTERVAL = 300.0
DEFAULT_WEBHOOK_TIMEOUT = 10.0

_HANDLE_RE = re.compile(r"^[A-Za-z0-9._]{1,64}$")
_AWEME_ID_RE = re.compile(r"^[0-9]{1,32}$")
_SEC_PREFIX_RE = re.compile(r"^(?:sec|sec_user_id|secuid|sec-uid)\s*[:=]\s*(.+)$", re.IGNORECASE)
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_URL_RE = re.compile(r"https?://[^\s'\"<>]+")
_STAT_KEYS = ("play_count", "digg_count", "comment_count", "share_count", "collect_count")


class MonitorError(RuntimeError):
    """Base error for monitor configuration and runtime failures."""


class ConfigError(MonitorError):
    """Invalid CLI/configuration or an unusable backend/creator combination."""


class StateError(MonitorError):
    """The state file is unreadable, corrupt or cannot be saved."""


class WebhookError(MonitorError):
    """A webhook request failed. Messages never contain the URL or headers."""


@dataclass(frozen=True)
class CreatorTarget:
    """A creator to monitor: handle (lowercase, no @), sec_user_id, or both."""

    handle: str = ""
    sec_user_id: str = ""

    def __post_init__(self) -> None:
        if not self.handle and not self.sec_user_id:
            raise ValueError("creator needs a handle or a sec_user_id")

    @property
    def key(self) -> str:
        """Stable state key: handle when known, else the sec_user_id."""
        return self.handle or self.sec_user_id

    @property
    def display(self) -> str:
        return f"@{self.handle}" if self.handle else self.sec_user_id


def _normalize_handle(value: str) -> str:
    handle = str(value).strip()
    if handle.startswith("@"):
        handle = handle[1:]
    handle = handle.lower()
    if not handle or not _HANDLE_RE.fullmatch(handle):
        raise ValueError(f"invalid TikTok handle: {value!r}")
    return handle


def _normalize_sec_user_id(value: str) -> str:
    sec = str(value).strip()
    if not sec or any(ch.isspace() for ch in sec):
        raise ValueError(f"invalid sec_user_id: {value!r}")
    return sec


def parse_creator_spec(spec: str) -> CreatorTarget:
    """Parse ``@handle``, ``handle``, ``sec_user_id``, ``handle=sec_user_id`` or ``sec:...``."""
    raw = str(spec).strip()
    if not raw:
        raise ValueError("empty creator spec")
    match = _SEC_PREFIX_RE.match(raw)
    if match:
        return CreatorTarget(sec_user_id=_normalize_sec_user_id(match.group(1)))
    # TikTok sec_user_ids start with MS4w and may contain '=' base64 padding, so
    # recognise a bare sec_user_id before treating '=' as a handle mapping.
    if raw.startswith("MS4w"):
        return CreatorTarget(sec_user_id=_normalize_sec_user_id(raw))
    # The mapping separator is whichever of ':' or '=' appears first, because a
    # sec_user_id may carry base64 '=' padding after a ':'-separated handle.
    seps = [index for index in (raw.find(":"), raw.find("=")) if index != -1]
    if seps:
        index = min(seps)
        left, right = raw[:index], raw[index + 1:]
        return CreatorTarget(_normalize_handle(left), _normalize_sec_user_id(right))
    return CreatorTarget(handle=_normalize_handle(raw))


def read_creator_file(path: str) -> list[str]:
    """Read creator specs from a file (``-`` for stdin), ignoring blanks and # comments."""
    try:
        if path == "-":
            text = sys.stdin.read()
        else:
            text = Path(path).expanduser().read_text(encoding="utf-8")
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise ConfigError(f"cannot read creators file {path!r}: {reason}") from None
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def collect_targets(specs: Sequence[str], files: Sequence[str] = ()) -> list[CreatorTarget]:
    """Combine inline specs and files, de-duplicating by state key.

    A later ``handle=sec_user_id`` entry upgrades an earlier handle-only entry in
    place; conflicting sec_user_ids for the same handle are rejected.
    """
    raw_specs: list[str] = [str(s) for s in specs if str(s).strip()]
    for path in files:
        raw_specs.extend(read_creator_file(path))
    targets: list[CreatorTarget] = []
    positions: dict[str, int] = {}
    for raw in raw_specs:
        target = parse_creator_spec(raw)
        key = target.key
        if key in positions:
            old = targets[positions[key]]
            if old.sec_user_id and target.sec_user_id and old.sec_user_id != target.sec_user_id:
                raise ValueError(
                    f"conflicting sec_user_id values for {target.display}: "
                    f"{old.sec_user_id} vs {target.sec_user_id}"
                )
            if not old.sec_user_id and target.sec_user_id:
                targets[positions[key]] = target
            continue
        positions[key] = len(targets)
        targets.append(target)
    return targets


def _empty_state() -> dict[str, Any]:
    return {"version": STATE_VERSION, "creators": {}}


def _new_entry() -> dict[str, Any]:
    return {
        "seen": [],
        "last_checked_at": None,
        "last_error": None,
        "last_source": None,
    }


def load_state(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Load the JSON state file; a missing file is an empty history."""
    state_path = Path(path)
    if not state_path.exists():
        return _empty_state()
    try:
        raw = state_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise StateError(f"cannot read state file {state_path}: {exc.strerror or type(exc).__name__}") from None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise StateError(f"state file {state_path} is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise StateError(f"state file {state_path} must contain a JSON object")
    version = data.get("version", STATE_VERSION)
    if version != STATE_VERSION:
        raise StateError(f"unsupported state version {version!r} in {state_path} (expected {STATE_VERSION})")
    raw_creators = data.get("creators", {})
    if not isinstance(raw_creators, dict):
        raise StateError(f"state file {state_path}: 'creators' must be an object")
    creators: dict[str, dict[str, Any]] = {}
    for key, raw_entry in raw_creators.items():
        if not isinstance(key, str) or not key or not isinstance(raw_entry, dict):
            raise StateError(f"state file {state_path}: invalid creator entry")
        raw_seen = raw_entry.get("seen", [])
        if not isinstance(raw_seen, list) or not all(isinstance(item, str) for item in raw_seen):
            raise StateError(f"state file {state_path}: creators[{key!r}].seen must be a list of strings")
        seen: list[str] = []
        seen_set: set[str] = set()
        for aweme_id in raw_seen:
            if aweme_id not in seen_set:
                seen.append(aweme_id)
                seen_set.add(aweme_id)
        entry: dict[str, Any] = {"seen": seen}
        for field in ("handle", "sec_user_id", "last_checked_at", "last_error", "last_source"):
            value = raw_entry.get(field)
            if value is not None and not isinstance(value, str):
                raise StateError(f"state file {state_path}: creators[{key!r}].{field} must be a string or null")
            entry[field] = value
        creators[key] = entry
    state: dict[str, Any] = {"version": STATE_VERSION, "creators": creators}
    if isinstance(data.get("updated_at"), str):
        state["updated_at"] = data["updated_at"]
    return state


def save_state(path: str | os.PathLike[str], state: dict[str, Any]) -> None:
    """Write the state file atomically (temp file in the same directory + replace)."""
    state_path = Path(path)
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        tmp_path = state_path.with_name(f".{state_path.name}.{os.getpid()}.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, state_path)
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise StateError(
            f"cannot write state file {state_path}: {exc.strerror or type(exc).__name__}"
        ) from None


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _redact_url(match: re.Match[str]) -> str:
    try:
        parsed = urlsplit(match.group(0))
    except ValueError:
        return "<url>"
    host = parsed.hostname or ""
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port:
        host = f"{host}:{port}"
    return f"{parsed.scheme}://{host}" if host else "<url>"


def _error_text(exc: BaseException) -> str:
    """Short, secret-safe error text for logs/state (URL userinfo/query stripped)."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.HTTPError):
        return type(exc).__name__
    text = str(exc).strip() or type(exc).__name__
    text = _URL_RE.sub(_redact_url, text)
    return text[:300]


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return default


def normalize_post(
    post: Any,
    *,
    target: CreatorTarget,
    source: str,
    detected_at: str,
    sec_user_id: str = "",
) -> dict[str, Any] | None:
    """Turn a raw aweme object into a compact event; invalid posts return None."""
    if not isinstance(post, dict):
        return None
    raw_id = post.get("aweme_id", post.get("awemeId", post.get("id")))
    if raw_id is None or isinstance(raw_id, bool):
        return None
    aweme_id = str(raw_id).strip()
    if not _AWEME_ID_RE.fullmatch(aweme_id):
        return None
    author = post.get("author") if isinstance(post.get("author"), dict) else {}
    author_handle = author.get("unique_id", author.get("uniqueId", ""))
    if not isinstance(author_handle, str):
        author_handle = ""
    handle = target.handle or author_handle.lstrip("@").lower()
    effective_sec = target.sec_user_id or sec_user_id
    if not effective_sec:
        author_sec = author.get("sec_uid", author.get("secUid", ""))
        effective_sec = author_sec if isinstance(author_sec, str) else ""
    desc = post.get("desc") if isinstance(post.get("desc"), str) else ""
    create_time_raw = post.get("create_time", post.get("createTime"))
    if isinstance(create_time_raw, bool):
        create_time: int | None = None
    elif isinstance(create_time_raw, (int, float)):
        create_time = int(create_time_raw)
    elif isinstance(create_time_raw, str) and create_time_raw.strip().isdigit():
        create_time = int(create_time_raw.strip())
    else:
        create_time = None
    url = (
        f"https://www.tiktok.com/@{handle}/video/{aweme_id}"
        if handle
        else f"https://www.tiktok.com/video/{aweme_id}"
    )
    event: dict[str, Any] = {
        "event": "new_post",
        "creator": target.display,
        "handle": handle,
        "sec_user_id": effective_sec,
        "aweme_id": aweme_id,
        "url": url,
        "desc": desc,
        "create_time": create_time,
        "detected_at": detected_at,
        "source": source,
    }
    author_out: dict[str, str] = {}
    author_uid = author.get("uid", author.get("id"))
    if author_uid not in (None, ""):
        author_out["uid"] = str(author_uid)
    if author_handle:
        author_out["unique_id"] = author_handle
    if author_out:
        event["author"] = author_out
    raw_stats = post.get("statistics") if isinstance(post.get("statistics"), dict) else {}
    statistics: dict[str, int] = {}
    for stat_key in _STAT_KEYS:
        value = raw_stats.get(stat_key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            statistics[stat_key] = int(value)
        elif isinstance(value, str) and value.strip().isdigit():
            statistics[stat_key] = int(value.strip())
    if statistics:
        event["statistics"] = statistics
    return event


def _event_sort_key(event: dict[str, Any]) -> tuple[bool, int]:
    create_time = event.get("create_time")
    return (create_time is None, create_time if isinstance(create_time, int) else 0)


def fetch_signer_posts(
    signer: Any,
    sec_user_id: str,
    *,
    count: int = DEFAULT_COUNT,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> list[dict[str, Any]]:
    """Fetch up to ``max_pages`` pages via ``RemoteSigner.creator_posts``."""
    posts: list[dict[str, Any]] = []
    cursor = 0
    for page_index in range(max_pages):
        data = signer.creator_posts(sec_user_id, max_cursor=cursor, count=count)
        if not isinstance(data, dict):
            raise MonitorError(
                f"creator_posts returned {type(data).__name__}, expected an object"
            )
        page = data.get("aweme_list")
        if page is None:
            page = data.get("itemList") or []
        if not isinstance(page, list):
            raise MonitorError("creator_posts returned a non-list aweme_list")
        posts.extend(item for item in page if isinstance(item, dict))
        has_more = data.get("has_more", data.get("hasMore", 0))
        if not has_more or page_index + 1 >= max_pages or not page:
            break
        next_cursor_raw = data.get("max_cursor", data.get("maxCursor", data.get("cursor")))
        next_cursor = _as_int(next_cursor_raw, default=-1)
        if next_cursor < 0 or next_cursor == cursor:
            LOG.warning(
                "creator_posts pagination stalled at cursor %s for %s; stopping",
                cursor,
                sec_user_id,
            )
            break
        cursor = next_cursor
    return posts


def fetch_web_posts(
    web_client: Any,
    target: CreatorTarget,
    *,
    count: int = DEFAULT_COUNT,
) -> list[dict[str, Any]]:
    """Fetch the public post selection via ``WebClient.user_posts(handle)``."""
    if not target.handle:
        raise MonitorError(f"{target.display}: WebClient fallback requires a @handle")
    data = web_client.user_posts(target.handle)
    if data is None:
        raise MonitorError(
            f"WebClient.user_posts returned no data for @{target.handle} "
            "(profile unavailable, private, or no public posts)"
        )
    if not isinstance(data, dict):
        raise MonitorError(f"WebClient.user_posts returned {type(data).__name__}, expected an object")
    page = data.get("aweme_list")
    if page is None:
        page = data.get("itemList") or []
    if not isinstance(page, list):
        raise MonitorError("WebClient.user_posts returned a non-list aweme_list")
    posts = [item for item in page if isinstance(item, dict)]
    if count and count > 0:
        posts = posts[:count]
    return posts


def validate_webhook_url(url: str) -> str:
    value = str(url).strip()
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError("--webhook must be an http(s) URL")
    return value


def parse_webhook_headers(values: Iterable[str] | None) -> dict[str, str]:
    """Parse repeatable ``'Name: Value'`` headers; values are never logged."""
    headers: dict[str, str] = {}
    for raw in values or ():
        if ":" not in raw:
            raise ConfigError("--webhook-header must look like 'Name: Value'")
        name, value = raw.split(":", 1)
        name = name.strip()
        value = value.strip()
        if not name or not _HEADER_NAME_RE.fullmatch(name):
            raise ConfigError(f"invalid webhook header name: {name!r}")
        if "\r" in value or "\n" in value:
            raise ConfigError("invalid webhook header value: line breaks are not allowed")
        headers[name] = value
    return headers


def _post_webhook(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_WEBHOOK_TIMEOUT,
    transport: httpx.BaseTransport | None = None,
) -> int:
    """POST one JSON event. Errors are sanitised: no URL, query token or headers leak."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request_headers = {
        "Content-Type": "application/json",
        "User-Agent": "tiktokflow-creator-monitor/1",
    }
    if headers:
        request_headers.update(headers)
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            response = client.post(url, content=body, headers=request_headers)
    except httpx.HTTPError as exc:
        raise WebhookError(f"webhook request failed ({type(exc).__name__})") from None
    if not 200 <= response.status_code < 300:
        raise WebhookError(f"webhook returned HTTP {response.status_code}")
    return response.status_code


class CreatorMonitor:
    """Polls creators, detects unseen aweme_ids and delivers them to sinks."""

    def __init__(
        self,
        targets: Sequence[CreatorTarget],
        *,
        state_path: str | os.PathLike[str] = DEFAULT_STATE_FILE,
        signer: Any | None = None,
        web_client: Any | None = None,
        backend: str = "auto",
        count: int = DEFAULT_COUNT,
        max_pages: int = DEFAULT_MAX_PAGES,
        jsonl: str | None = None,
        webhook: str | None = None,
        webhook_headers: dict[str, str] | None = None,
        webhook_timeout: float = DEFAULT_WEBHOOK_TIMEOUT,
        dry_run: bool = False,
        now: Callable[[], str] | None = None,
    ) -> None:
        self.targets = list(targets)
        if not self.targets:
            raise ConfigError("at least one creator is required")
        if backend not in ("auto", "signer", "web"):
            raise ConfigError(f"unknown backend {backend!r}; expected auto, signer or web")
        if count < 1 or count > 50:
            raise ConfigError("count must be between 1 and 50")
        if max_pages < 1:
            raise ConfigError("max_pages must be at least 1")
        if webhook and webhook_timeout <= 0:
            raise ConfigError("webhook_timeout must be greater than 0")
        self.state_path = Path(state_path)
        self.signer = signer
        self.web_client = web_client
        self.backend = backend
        self.count = count
        self.max_pages = max_pages
        self.jsonl = jsonl or None
        self.webhook = validate_webhook_url(webhook) if webhook else None
        self.webhook_headers = dict(webhook_headers or {})
        self.webhook_timeout = webhook_timeout
        self.dry_run = bool(dry_run)
        self._now = now or _utc_now
        self.state = load_state(self.state_path)
        self._validate_targets()

    # -- configuration ----------------------------------------------------

    def _signer_available(self) -> bool:
        return self.signer is not None and callable(getattr(self.signer, "creator_posts", None))

    def _validate_targets(self) -> None:
        signer_ok = self._signer_available()
        for target in self.targets:
            cached_sec = str(
                (self.state.get("creators", {}).get(target.key) or {}).get("sec_user_id") or ""
            )
            if self.backend == "web":
                if not target.handle or self.web_client is None:
                    raise ConfigError(f"{target.display}: --backend web requires a @handle and a WebClient")
                continue
            if self.backend == "signer":
                if self.signer is None:
                    raise ConfigError("--backend signer requires --api-key or TIKTOKFLOW_API_KEY")
                if not signer_ok:
                    raise ConfigError(
                        "RemoteSigner.creator_posts is unavailable in this SDK build; "
                        "upgrade the SDK or use --backend web"
                    )
                if not target.sec_user_id and not target.handle:
                    raise ConfigError(f"{target.display}: cannot resolve a sec_user_id")
                if not target.sec_user_id and not cached_sec and self.web_client is None:
                    raise ConfigError(
                        f"{target.display}: resolving @{target.handle} to sec_user_id needs a WebClient"
                    )
                continue
            # auto
            if not target.sec_user_id and not target.handle:
                raise ConfigError(f"{target.display}: creator has neither handle nor sec_user_id")
            if signer_ok:
                if target.handle and not target.sec_user_id and not cached_sec and self.web_client is None:
                    raise ConfigError(
                        f"{target.display}: resolving @{target.handle} to sec_user_id needs a WebClient"
                    )
                continue
            if target.sec_user_id and not target.handle:
                if self.signer is not None:
                    raise ConfigError(
                        f"{target.display}: RemoteSigner.creator_posts is unavailable in this SDK build; "
                        "upgrade the SDK or use a @handle with WebClient fallback"
                    )
                raise ConfigError(
                    f"{target.display}: no backend available for a bare sec_user_id; pass --api-key / "
                    "set TIKTOKFLOW_API_KEY for RemoteSigner, or use a @handle with WebClient fallback"
                )
            if self.web_client is None:
                raise ConfigError(f"{target.display}: WebClient fallback is not configured")

    # -- fetching ---------------------------------------------------------

    def _lookup_sec_user_id(self, target: CreatorTarget) -> str:
        if not target.handle or self.web_client is None:
            return ""
        try:
            profile = self.web_client.user_profile(target.handle)
        except Exception as exc:  # noqa: BLE001 - any lookup failure means 'not resolved'
            LOG.warning(
                "%s: sec_user_id lookup failed (%s)", target.display, _error_text(exc)
            )
            return ""
        user = profile.get("user") if isinstance(profile, dict) else None
        if not isinstance(user, dict):
            LOG.warning("%s: profile lookup returned no user info", target.display)
            return ""
        sec = user.get("sec_uid", user.get("secUid", ""))
        sec = sec.strip() if isinstance(sec, str) else ""
        if not sec:
            LOG.warning("%s: profile lookup returned no sec_uid", target.display)
            return ""
        return sec

    def _fetch_posts(self, target: CreatorTarget, entry: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        signer_ok = self._signer_available()
        known_sec = target.sec_user_id or str(entry.get("sec_user_id") or "")
        if self.backend == "web":
            return fetch_web_posts(self.web_client, target, count=self.count), "web"
        if self.backend == "signer":
            if not signer_ok:
                raise MonitorError("RemoteSigner.creator_posts is unavailable in this SDK build")
            sec = known_sec
            if not sec:
                sec = self._lookup_sec_user_id(target)
                if not sec:
                    raise MonitorError(
                        f"{target.display}: could not resolve sec_user_id for RemoteSigner.creator_posts; "
                        "pass handle=sec_user_id or use --backend web"
                    )
                entry["sec_user_id"] = sec
            return fetch_signer_posts(
                self.signer, sec, count=self.count, max_pages=self.max_pages
            ), "signer"
        # auto
        if signer_ok:
            sec = known_sec
            if not sec and target.handle:
                sec = self._lookup_sec_user_id(target)
                if sec:
                    entry["sec_user_id"] = sec
            if sec:
                return fetch_signer_posts(
                    self.signer, sec, count=self.count, max_pages=self.max_pages
                ), "signer"
            if target.handle and self.web_client is not None:
                LOG.info("%s: no sec_user_id for RemoteSigner; using WebClient fallback", target.display)
                return fetch_web_posts(self.web_client, target, count=self.count), "web"
            raise MonitorError(
                f"{target.display}: no usable backend (RemoteSigner needs a sec_user_id)"
            )
        if target.handle and self.web_client is not None:
            return fetch_web_posts(self.web_client, target, count=self.count), "web"
        raise MonitorError(
            f"{target.display}: no usable backend; set TIKTOKFLOW_API_KEY for RemoteSigner "
            "or monitor a @handle via WebClient fallback"
        )

    # -- delivery ---------------------------------------------------------

    def _append_jsonl(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        if self.jsonl == "-":
            sys.stdout.write(line)
            sys.stdout.flush()
            return
        path = Path(self.jsonl)  # type: ignore[arg-type]
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()

    def _deliver(self, target: CreatorTarget, event: dict[str, Any]) -> bool:
        ok = True
        if self.jsonl:
            try:
                self._append_jsonl(event)
            except OSError as exc:
                LOG.error(
                    "%s: JSONL write failed: %s",
                    target.display,
                    exc.strerror or type(exc).__name__,
                )
                ok = False
        if ok and self.webhook:
            try:
                _post_webhook(
                    self.webhook,
                    event,
                    headers=self.webhook_headers,
                    timeout=self.webhook_timeout,
                )
            except WebhookError as exc:
                LOG.error(
                    "%s: webhook delivery failed for %s: %s",
                    target.display,
                    event["aweme_id"],
                    exc,
                )
                ok = False
        return ok

    # -- polling ----------------------------------------------------------

    def run_once(self) -> int:
        """Run one poll over all creators; returns 0 on success, 1 on errors."""
        now = self._now()
        failed = False
        detected = 0
        creators_state = self.state.setdefault("creators", {})
        for target in self.targets:
            entry = creators_state.setdefault(target.key, _new_entry())
            if not isinstance(entry.get("seen"), list):
                entry["seen"] = []
            if target.handle:
                entry["handle"] = target.handle
            if target.sec_user_id:
                entry["sec_user_id"] = target.sec_user_id
            try:
                posts, source = self._fetch_posts(target, entry)
            except Exception as exc:  # noqa: BLE001 - one creator must not kill the poll
                entry["last_error"] = _error_text(exc)
                entry["last_checked_at"] = now
                failed = True
                LOG.error("%s: fetch failed: %s", target.display, entry["last_error"])
                continue
            effective_sec = target.sec_user_id or str(entry.get("sec_user_id") or "")
            seen_set = set(entry["seen"])
            batch_ids: set[str] = set()
            new_events: list[dict[str, Any]] = []
            for raw_post in posts:
                event = normalize_post(
                    raw_post,
                    target=target,
                    source=source,
                    detected_at=now,
                    sec_user_id=effective_sec,
                )
                if event is None:
                    continue
                aweme_id = event["aweme_id"]
                if aweme_id in seen_set or aweme_id in batch_ids:
                    continue
                batch_ids.add(aweme_id)
                new_events.append(event)
            new_events.sort(key=_event_sort_key)
            entry["last_checked_at"] = now
            entry["last_source"] = source
            entry["last_error"] = None
            detected += len(new_events)
            for event in new_events:
                LOG.info(
                    "%s: new post %s%s",
                    target.display,
                    event["aweme_id"],
                    " (dry-run)" if self.dry_run else "",
                )
            if self.dry_run:
                for event in new_events:
                    LOG.info(
                        "dry-run: would emit %s",
                        json.dumps(event, ensure_ascii=False, separators=(",", ":")),
                    )
                continue
            delivered: list[str] = []
            for event in new_events:
                if self._deliver(target, event):
                    delivered.append(event["aweme_id"])
                else:
                    failed = True
            seen_set = set(entry["seen"])
            for aweme_id in delivered:
                if aweme_id not in seen_set:
                    entry["seen"].append(aweme_id)
                    seen_set.add(aweme_id)
        self.state["updated_at"] = now
        if not self.dry_run:
            try:
                save_state(self.state_path, self.state)
            except StateError as exc:
                LOG.error("%s", exc)
                failed = True
        LOG.info(
            "poll complete: creators=%d new_posts=%d errors=%d%s",
            len(self.targets),
            detected,
            1 if failed else 0,
            " (dry-run)" if self.dry_run else "",
        )
        return 1 if failed else 0

    def run(
        self,
        *,
        once: bool = False,
        interval: float = DEFAULT_INTERVAL,
        sleep: Callable[[float], Any] | None = None,
    ) -> int:
        """Run one poll (``once=True``) or loop until interrupted."""
        if once:
            return self.run_once()
        if interval <= 0:
            raise ConfigError("interval must be greater than 0")
        sleeper = sleep or time.sleep
        while True:
            self.run_once()
            sleeper(interval)

    def close(self) -> None:
        for resource in (self.signer, self.web_client):
            closer = getattr(resource, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001 - closing must not mask the result
                    LOG.debug("error while closing %s", type(resource).__name__)


def build_backends(args: argparse.Namespace) -> tuple[Any | None, Any | None]:
    """Build RemoteSigner and/or WebClient according to args and environment."""
    mode = getattr(args, "backend", "auto") or "auto"
    api_key = (getattr(args, "api_key", "") or os.environ.get(API_KEY_ENV, "")).strip()
    signing_server = (
        getattr(args, "signing_server", "")
        or os.environ.get(SIGNING_SERVER_ENV, "")
        or DEFAULT_SIGNING_SERVER
    ).strip()
    if mode == "signer" and not api_key:
        raise ConfigError("--backend signer requires --api-key or TIKTOKFLOW_API_KEY")
    signer = None
    if mode in ("auto", "signer") and api_key:
        signer = RemoteSigner(signing_server or DEFAULT_SIGNING_SERVER, api_key)
    web_client = None
    if mode in ("auto", "signer", "web"):
        proxy = getattr(args, "proxy", "") or None
        web_client = WebClient(proxy=proxy, auto_geo=False)
    return signer, web_client


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Monitor TikTok creators for new posts; emit JSONL and/or webhook POST JSON.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python examples/creator_monitor.py @alice --once --dry-run\n"
            "  export TIKTOKFLOW_API_KEY=sk_live_...\n"
            "  python examples/creator_monitor.py @alice b=MS4wLjABAAAA... --once \\\n"
            "      --state state.json --jsonl new_posts.jsonl --webhook https://hooks.example.test/tiktok\n"
        ),
    )
    parser.add_argument(
        "creators",
        nargs="*",
        help="@handle, sec_user_id, handle=sec_user_id or sec:sec_user_id",
    )
    parser.add_argument(
        "--creators-file",
        action="append",
        default=[],
        metavar="PATH",
        help="file with one creator spec per line ('-' for stdin; repeatable)",
    )
    parser.add_argument(
        "--state",
        default=DEFAULT_STATE_FILE,
        metavar="PATH",
        help=f"JSON state file with seen aweme_ids (default: {DEFAULT_STATE_FILE})",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "signer", "web"),
        default="auto",
        help="auto (signer when possible, WebClient fallback), signer, or web",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help=f"signing API key (default: {API_KEY_ENV})",
    )
    parser.add_argument(
        "--signing-server",
        default="",
        help=f"signing server URL (default: {SIGNING_SERVER_ENV} or the SDK default)",
    )
    parser.add_argument("--proxy", default="", help="optional proxy for the WebClient fallback")
    parser.add_argument(
        "--count",
        type=int,
        default=DEFAULT_COUNT,
        help=f"posts per page, 1-50 (default: {DEFAULT_COUNT})",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=DEFAULT_MAX_PAGES,
        help=f"max pages fetched per creator per poll (default: {DEFAULT_MAX_PAGES})",
    )
    parser.add_argument(
        "--jsonl",
        default="",
        metavar="PATH",
        help="append new-post events as JSONL ('-' for stdout)",
    )
    parser.add_argument(
        "--webhook",
        default="",
        metavar="URL",
        help="POST each new-post event as JSON to this http(s) URL",
    )
    parser.add_argument(
        "--webhook-header",
        action="append",
        default=[],
        metavar="NAME: VALUE",
        help="extra webhook header (repeatable; never logged)",
    )
    parser.add_argument(
        "--webhook-timeout",
        type=float,
        default=DEFAULT_WEBHOOK_TIMEOUT,
        help=f"webhook request timeout in seconds (default: {DEFAULT_WEBHOOK_TIMEOUT})",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_INTERVAL,
        help=f"seconds between polls without --once (default: {DEFAULT_INTERVAL})",
    )
    parser.add_argument("--once", action="store_true", help="run one poll and exit")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch and detect only; do not write state/JSONL or call the webhook",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="log level (default: INFO)",
    )
    return parser


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def _validate_cli_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.count < 1 or args.count > 50:
        parser.error("--count must be between 1 and 50")
    if args.pages < 1:
        parser.error("--pages must be at least 1")
    if args.interval <= 0:
        parser.error("--interval must be greater than 0")
    if args.webhook_timeout <= 0:
        parser.error("--webhook-timeout must be greater than 0")
    if not str(args.state).strip():
        parser.error("--state must not be empty")
    if args.webhook:
        try:
            validate_webhook_url(args.webhook)
        except ConfigError as exc:
            parser.error(str(exc))


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _validate_cli_args(parser, args)
    _configure_logging(args.log_level)
    monitor: CreatorMonitor | None = None
    try:
        targets = collect_targets(args.creators, args.creators_file)
        if not targets:
            parser.error("provide at least one creator (positional or --creators-file)")
        webhook_headers = parse_webhook_headers(args.webhook_header)
        signer, web_client = build_backends(args)
        monitor = CreatorMonitor(
            targets,
            state_path=args.state,
            signer=signer,
            web_client=web_client,
            backend=args.backend,
            count=args.count,
            max_pages=args.pages,
            jsonl=args.jsonl or None,
            webhook=args.webhook or None,
            webhook_headers=webhook_headers,
            webhook_timeout=args.webhook_timeout,
            dry_run=args.dry_run,
        )
        return monitor.run(once=args.once, interval=args.interval)
    except KeyboardInterrupt:
        LOG.warning("interrupted")
        return 130
    except (ConfigError, StateError, ValueError) as exc:
        LOG.error("%s", exc)
        return 2
    finally:
        if monitor is not None:
            monitor.close()


if __name__ == "__main__":
    sys.exit(main())
