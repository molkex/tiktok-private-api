#!/usr/bin/env python3
"""Stream or offline-replay TikTok Live Webcast events as JSONL.

Built on :class:`tiktokflow.api.live_ws.AsyncLiveStreamClient` and the pure-Python
Webcast ``PushFrame`` decoder :func:`tiktokflow.api.live_ws.decode_frame_events`.

Modes
  * **Live stream** (``--ws-url`` + ``--room-id``): connects using
    ``AsyncLiveStreamClient`` (handles gzip decompression, automatic ACK,
    periodic heartbeats, and exponential-backoff reconnects) and writes one JSON
    object per matching event. Requires ``websockets`` (``pip install websockets``)
    only in live mode.
  * **Offline replay** (``--replay PATH``): reads a file containing either raw
    binary ``PushFrame`` protobuf bytes or line-delimited base64-encoded
    ``PushFrame`` payloads (blank lines and ``#`` comments ignored), decodes via
    ``decode_frame_events``, and emits matching JSONL events. Requires **zero**
    network access, **zero** API key, and **zero** ``websockets`` package.
  * **Dry run** (``--dry-run``): validates CLI options and prints a JSON plan to
    stdout without connecting, importing ``websockets``, or writing output files.

Event types (``--event-types``)
  Accepts comma-separated (or repeatable) names:
    ``chat``, ``gift``, ``like``, ``member``, ``viewer_count`` (aliases:
    ``room_stats``, ``stats``, ``viewers``), ``im_enter_room`` (aliases:
    ``enter``, ``enter_room``), or ``all`` (default: emit every decoded event).

Examples
  Dry run (completely offline)::

      python examples/live_stream_monitor.py \
          --room-id 7412345678901234567 \
          --ws-url wss://webcast-ws.example.test/webcast/im/push/v2/ \
          --event-types chat,gift,like,member,room_stats --duration 60 --dry-run

  Offline replay from a base64 or raw binary PushFrame capture::

      python examples/live_stream_monitor.py \
          --replay captured_frames.b64 --room-id 7412345678901234567 \
          --event-types chat,gift,room_stats --output events.jsonl

  Live streaming for 30 seconds into a JSONL file::

      python examples/live_stream_monitor.py \
          --room-id 7412345678901234567 \
          --ws-url "wss://webcast-ws.example.test/webcast/im/push/v2/?signature=..." \
          --event-types chat,gift,like,member,room_stats \
          --duration 30 --output live_events.jsonl

Exit codes: 0 success (including dry-run and replay), 1 runtime/stream/replay
error, 2 usage/config error, 130 interrupted.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import json
import logging
import re
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from tiktokflow.api.live_ws import (
    AsyncLiveStreamClient,
    LiveEvent,
    build_ws_url,
    decode_frame_events,
)

LOG = logging.getLogger("live_stream_monitor")

_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")

_EVENT_TYPE_ALIASES: dict[str, str] = {
    "chat": "chat",
    "gift": "gift",
    "like": "like",
    "member": "member",
    "viewer_count": "viewer_count",
    "viewer": "viewer_count",
    "viewers": "viewer_count",
    "room_stats": "viewer_count",
    "stats": "viewer_count",
    "im_enter_room": "im_enter_room",
    "enter_room": "im_enter_room",
    "enter": "im_enter_room",
}


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact_ws_url(url: str) -> str:
    """Strip query string values (tokens/signatures) from a WebSocket URL for logs."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "<ws-url>"
    if not parts.scheme or not parts.netloc:
        return "<ws-url>"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "<redacted>" if parts.query else "", ""))


def parse_headers(values: Sequence[str] | None) -> dict[str, str]:
    """Parse repeatable ``'Name: Value'`` headers without logging values."""
    headers: dict[str, str] = {}
    for raw in values or ():
        if ":" not in raw:
            raise ValueError("--header must look like 'Name: Value'")
        name, value = raw.split(":", 1)
        name = name.strip()
        value = value.strip()
        if not name or not _HEADER_NAME_RE.fullmatch(name):
            raise ValueError(f"Invalid header name: {name!r}")
        if "\r" in value or "\n" in value:
            raise ValueError("Invalid header value: line breaks are not allowed")
        headers[name] = value
    return headers


def parse_event_types(values: Sequence[str] | None) -> set[str] | None:
    """Parse comma-separated/repeatable event types into normalized names.

    Returns ``None`` when no filter is active (empty input or contains ``all``).
    """
    if not values:
        return None
    result: set[str] = set()
    for raw in values:
        for chunk in str(raw).split(","):
            token = chunk.strip()
            if not token:
                continue
            low = token.lower()
            if low == "all":
                return None
            result.add(_EVENT_TYPE_ALIASES.get(low, token))
    return result or None


def serialize_event(
    event: LiveEvent,
    *,
    source: str,
    received_at: str,
    include_raw: bool = True,
) -> dict[str, Any]:
    """Convert a :class:`LiveEvent` into a JSON-serializable dict."""
    record: dict[str, Any] = {
        "event_type": event.event_type,
        "room_id": event.room_id,
        "user_id": event.user_id,
        "unique_id": event.unique_id,
        "nickname": event.nickname,
        "text": event.text,
        "gift_id": event.gift_id,
        "gift_count": event.gift_count,
        "like_count": event.like_count,
        "viewer_count": event.viewer_count,
        "received_at": received_at,
        "source": source,
    }
    if include_raw:
        record["raw"] = event.raw
    return record


def _try_decode_base64_lines(raw_bytes: bytes) -> list[bytes] | None:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not lines:
        return []
    frames: list[bytes] = []
    for line in lines:
        compact = "".join(line.split())
        try:
            decoded = base64.b64decode(compact, validate=True)
        except (binascii.Error, ValueError):
            return None
        if not decoded:
            return None
        frames.append(decoded)
    return frames


def _is_plausible_frame(frame_bytes: bytes) -> bool:
    try:
        frame, _, _ = decode_frame_events(frame_bytes)
    except ValueError:
        return False
    return bool(
        frame.seq_id
        or frame.log_id
        or frame.service
        or frame.method
        or frame.headers
        or frame.payload_encoding
        or frame.payload_type
        or frame.payload
    )


def load_replay_frames(path: str | Path, *, replay_format: str = "auto") -> list[bytes]:
    """Load one or more raw ``PushFrame`` byte payloads from ``path``.

    Supports:
      - ``binary``: entire file is one raw binary ``PushFrame``.
      - ``base64``: one base64-encoded ``PushFrame`` per line (``#`` comments ignored).
      - ``auto``: tries strict base64 lines first (verifying decodability), then
        falls back to treating the file as raw binary ``PushFrame`` bytes.
    """
    file_path = Path(path).expanduser()
    raw_bytes = file_path.read_bytes()
    if not raw_bytes:
        return []

    if replay_format == "binary":
        return [raw_bytes]

    if replay_format == "base64":
        frames = _try_decode_base64_lines(raw_bytes)
        if frames is None:
            raise ValueError(f"Replay file {file_path} does not contain valid base64 PushFrame lines")
        return frames

    if replay_format == "auto":
        frames = _try_decode_base64_lines(raw_bytes)
        if frames is not None and (not frames or _is_plausible_frame(frames[0])):
            return frames
        return [raw_bytes]

    raise ValueError(f"Unsupported replay_format: {replay_format!r}")


def _open_output(output_path: str) -> tuple[TextIO, bool]:
    target = str(output_path or "").strip()
    if not target or target == "-":
        return sys.stdout, False
    path = Path(target).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path, "a", encoding="utf-8"), True


def _write_jsonl_line(handle: TextIO, record: dict[str, Any]) -> None:
    handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    handle.flush()


def replay_frames_to_output(
    replay_path: str | Path,
    *,
    room_id: str = "",
    replay_format: str = "auto",
    event_types: set[str] | None = None,
    max_events: int | None = None,
    output_path: str = "",
    include_raw: bool = True,
) -> tuple[int, int, Counter[str]]:
    """Decode offline ``PushFrame`` payloads from ``replay_path`` and write JSONL.

    Returns ``(frames_decoded, events_emitted, counts_by_event_type)``.
    """
    frames = load_replay_frames(replay_path, replay_format=replay_format)
    counts: Counter[str] = Counter()
    emitted = 0
    frames_decoded = 0
    handle, should_close = _open_output(output_path)
    try:
        for frame_bytes in frames:
            _frame, _resp, events = decode_frame_events(
                frame_bytes,
                default_room_id=str(room_id or ""),
            )
            frames_decoded += 1
            now = _utc_now()
            for event in events:
                if event_types is not None and event.event_type not in event_types:
                    continue
                record = serialize_event(
                    event,
                    source="replay",
                    received_at=now,
                    include_raw=include_raw,
                )
                _write_jsonl_line(handle, record)
                counts[event.event_type] += 1
                emitted += 1
                if max_events is not None and emitted >= max_events:
                    return frames_decoded, emitted, counts
    finally:
        if should_close:
            handle.close()
    return frames_decoded, emitted, counts


async def stream_live_to_output(
    client: AsyncLiveStreamClient,
    *,
    ws_url: str,
    room_id: str,
    cursor: str = "",
    internal_ext: str = "",
    headers: dict[str, str] | None = None,
    event_types: set[str] | None = None,
    duration: float | None = None,
    max_events: int | None = None,
    output_path: str = "",
    include_raw: bool = True,
) -> tuple[int, Counter[str]]:
    """Stream events from ``client`` to JSONL output until end, limit, or timeout.

    Returns ``(events_emitted, counts_by_event_type)``.
    """
    counts: Counter[str] = Counter()
    emitted = 0
    handle, should_close = _open_output(output_path)
    timed_out = False
    try:
        async def _consume() -> None:
            nonlocal emitted
            async for event in client.stream(
                ws_url,
                room_id,
                cursor=cursor,
                internal_ext=internal_ext,
                headers=headers or None,
            ):
                if event_types is not None and event.event_type not in event_types:
                    continue
                record = serialize_event(
                    event,
                    source="live",
                    received_at=_utc_now(),
                    include_raw=include_raw,
                )
                _write_jsonl_line(handle, record)
                counts[event.event_type] += 1
                emitted += 1
                if max_events is not None and emitted >= max_events:
                    break

        if duration is not None and duration > 0:
            try:
                async with asyncio.timeout(duration):
                    await _consume()
            except TimeoutError:
                timed_out = True
                LOG.info("Reached duration limit (%.2fs); stopping stream", duration)
        else:
            await _consume()
    finally:
        try:
            await client.close()
        except Exception:  # pragma: no cover - best-effort cleanup
            LOG.debug("client.close() failed", exc_info=True)
        if should_close:
            handle.close()
    if timed_out:
        LOG.debug("Stream ended via duration timeout after %d event(s)", emitted)
    return emitted, counts


def _extract_room_id_from_url(ws_url: str) -> str:
    if not ws_url:
        return ""
    try:
        parts = urlsplit(ws_url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
    except ValueError:
        return ""
    return str(query.get("room_id", "") or "").strip()


def build_dry_run_plan(
    *,
    mode: str,
    room_id: str,
    ws_url: str,
    replay: str,
    replay_format: str,
    event_types: set[str] | None,
    duration: float | None,
    max_events: int | None,
    output: str,
    include_raw: bool,
    auto_ack: bool,
    send_heartbeat: bool,
    heartbeat_interval: float,
    max_reconnects: int,
    header_names: list[str],
) -> dict[str, Any]:
    """Build an offline execution plan preview for ``--dry-run``."""
    plan: dict[str, Any] = {
        "dry_run": True,
        "mode": mode,
        "room_id": room_id,
        "event_types": sorted(event_types) if event_types is not None else ["all"],
        "duration": duration,
        "max_events": max_events,
        "output": output or "stdout",
        "include_raw": include_raw,
    }
    if mode == "replay":
        plan["replay"] = str(Path(replay).expanduser())
        plan["replay_format"] = replay_format
    else:
        plan["ws_url"] = redact_ws_url(ws_url)
        plan["auto_ack"] = auto_ack
        plan["send_heartbeat"] = send_heartbeat
        plan["heartbeat_interval"] = heartbeat_interval
        plan["max_reconnects"] = max_reconnects
        plan["header_names"] = header_names
    return plan


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="live_stream_monitor.py",
        description="Stream TikTok Live Webcast events or replay captured PushFrame payloads to JSONL.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Event types: chat, gift, like, member, viewer_count (room_stats/stats/viewers), "
            "im_enter_room (enter), or all.\n"
            "Exit codes: 0 ok/dry-run/replay, 1 runtime error, 2 usage/config, 130 interrupt."
        ),
    )
    parser.add_argument("--room-id", default="", metavar="ID", help="TikTok Live room_id (optional if embedded in --ws-url or in --replay)")
    parser.add_argument("--ws-url", default="", metavar="URL", help="Webcast WebSocket URL (ws:// or wss://) for live streaming")
    parser.add_argument("--replay", default="", metavar="PATH", help="offline replay file (base64 lines or raw binary PushFrame); no network or websockets required")
    parser.add_argument("--replay-format", choices=("auto", "base64", "binary"), default="auto", help="input format for --replay (default: auto)")
    parser.add_argument("--event-types", action="append", default=[], metavar="TYPES", help="comma-separated or repeatable event filter (e.g. chat,gift,like,member,room_stats)")
    parser.add_argument("--duration", type=float, default=None, metavar="SECONDS", help="optional live stream time limit in seconds")
    parser.add_argument("--max-events", type=int, default=None, metavar="N", help="stop after emitting N matching events")
    parser.add_argument("--output", default="", metavar="PATH", help="JSONL output path, or '-' / omit for stdout")
    parser.add_argument("--no-raw", action="store_true", help="omit raw decoded metadata from JSONL records")
    parser.add_argument("--cursor", default="", help="initial Webcast cursor for live mode")
    parser.add_argument("--internal-ext", default="", help="initial Webcast internal_ext for live mode")
    parser.add_argument("--header", action="append", default=[], metavar="NAME:VALUE", help="extra WebSocket handshake header (repeatable; values are never logged)")
    parser.add_argument("--heartbeat-interval", type=float, default=10.0, metavar="SECONDS", help="heartbeat PushFrame interval in seconds (default: 10.0)")
    parser.add_argument("--no-heartbeat", action="store_true", help="disable periodic heartbeat frames")
    parser.add_argument("--no-ack", action="store_true", help="disable automatic ACK frames")
    parser.add_argument("--max-reconnects", type=int, default=5, metavar="N", help="max reconnect attempts on stream errors (default: 5)")
    parser.add_argument("--reconnect-delay", type=float, default=1.0, metavar="SECONDS", help="initial reconnect backoff in seconds (default: 1.0)")
    parser.add_argument("--max-reconnect-delay", type=float, default=30.0, metavar="SECONDS", help="maximum reconnect backoff in seconds (default: 30.0)")
    parser.add_argument("--open-timeout", type=float, default=15.0, metavar="SECONDS", help="WebSocket open timeout in seconds (default: 15.0)")
    parser.add_argument("--close-timeout", type=float, default=5.0, metavar="SECONDS", help="WebSocket close timeout in seconds (default: 5.0)")
    parser.add_argument("--dry-run", action="store_true", help="validate options and print the plan without connecting, importing websockets, or writing files")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO", help="stderr log level (default: INFO)")
    return parser


def _validate_options(args: argparse.Namespace) -> tuple[str, str, set[str] | None, dict[str, str]]:
    if args.duration is not None and args.duration <= 0:
        raise ValueError("--duration must be > 0")
    if args.max_events is not None and args.max_events < 1:
        raise ValueError("--max-events must be >= 1")
    if args.heartbeat_interval < 0:
        raise ValueError("--heartbeat-interval must be >= 0")
    if args.max_reconnects < 0:
        raise ValueError("--max-reconnects must be >= 0")
    if args.reconnect_delay < 0 or args.max_reconnect_delay < 0:
        raise ValueError("Reconnect delay values must be >= 0")
    if args.open_timeout <= 0 or args.close_timeout <= 0:
        raise ValueError("Timeout values must be > 0")

    event_types = parse_event_types(args.event_types)
    headers = parse_headers(args.header)

    replay = str(args.replay or "").strip()
    ws_url = str(args.ws_url or "").strip()
    room_id = str(args.room_id or "").strip()

    if replay and ws_url:
        raise ValueError("Pass either --replay or --ws-url, not both")

    if replay:
        mode = "replay"
        replay_path = Path(replay).expanduser()
        if not replay_path.is_file():
            raise ValueError(f"--replay file not found: {replay_path}")
        return mode, room_id, event_types, headers

    mode = "live"
    if not room_id and ws_url:
        room_id = _extract_room_id_from_url(ws_url)
    if not ws_url:
        raise ValueError("Live mode requires --ws-url (or pass --replay <path> for offline decoding)")
    if not room_id:
        raise ValueError("Live mode requires --room-id (or room_id query parameter in --ws-url)")
    # Validate scheme/room_id using the SDK URL builder.
    build_ws_url(ws_url, room_id)
    return mode, room_id, event_types, headers


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)

    try:
        mode, room_id, event_types, headers = _validate_options(args)
    except ValueError as exc:
        LOG.error("%s", exc)
        return 2

    include_raw = not args.no_raw
    auto_ack = not args.no_ack
    send_heartbeat = not args.no_heartbeat

    if args.dry_run:
        plan = build_dry_run_plan(
            mode=mode,
            room_id=room_id,
            ws_url=args.ws_url,
            replay=args.replay,
            replay_format=args.replay_format,
            event_types=event_types,
            duration=args.duration,
            max_events=args.max_events,
            output=args.output,
            include_raw=include_raw,
            auto_ack=auto_ack,
            send_heartbeat=send_heartbeat,
            heartbeat_interval=args.heartbeat_interval,
            max_reconnects=args.max_reconnects,
            header_names=sorted(headers),
        )
        LOG.info(
            "Dry run: mode=%s room_id=%s event_types=%s duration=%s output=%s",
            mode,
            room_id or "(from frame)",
            ",".join(plan["event_types"]),
            args.duration if args.duration is not None else "unlimited",
            plan["output"],
        )
        sys.stdout.write(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
        sys.stdout.flush()
        return 0

    if mode == "replay":
        try:
            frames_decoded, emitted, counts = replay_frames_to_output(
                args.replay,
                room_id=room_id,
                replay_format=args.replay_format,
                event_types=event_types,
                max_events=args.max_events,
                output_path=args.output,
                include_raw=include_raw,
            )
            LOG.info(
                "Replayed %d frame(s): emitted %d event(s) (%s)",
                frames_decoded,
                emitted,
                ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none",
            )
            return 0
        except KeyboardInterrupt:
            LOG.error("Interrupted")
            return 130
        except (OSError, ValueError, RuntimeError) as exc:
            LOG.error("Replay failed: %s", exc)
            return 1

    client = AsyncLiveStreamClient(
        headers=headers or None,
        heartbeat_interval=args.heartbeat_interval,
        reconnect_delay=args.reconnect_delay,
        max_reconnect_delay=args.max_reconnect_delay,
        max_reconnects=args.max_reconnects,
        auto_ack=auto_ack,
        send_heartbeat=send_heartbeat,
        open_timeout=args.open_timeout,
        close_timeout=args.close_timeout,
    )
    try:
        emitted, counts = asyncio.run(
            stream_live_to_output(
                client,
                ws_url=args.ws_url,
                room_id=room_id,
                cursor=args.cursor,
                internal_ext=args.internal_ext,
                event_types=event_types,
                duration=args.duration,
                max_events=args.max_events,
                output_path=args.output,
                include_raw=include_raw,
            )
        )
        LOG.info(
            "Stream finished: emitted %d event(s) (%s)",
            emitted,
            ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none",
        )
        return 0
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        LOG.error("Live stream failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
