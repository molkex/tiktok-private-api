"""Pure-Python TikTok Live WebSocket client and Webcast PushFrame decoder.

Decodes Webcast ``PushFrame`` / ``Response`` / ``Message`` protobuf payloads
(including optional gzip compression) into typed :class:`LiveEvent` instances
using only the Python standard library and ``tiktokflow.core.crypto.protobuf``.

No third-party WebSocket dependency is required to import this module or decode
frames offline. ``websockets`` is imported lazily inside
:meth:`AsyncLiveStreamClient.stream` when no custom ``ws_connect`` callable is
supplied.
"""
from __future__ import annotations

import asyncio
import contextlib
import gzip
import inspect
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..core.crypto.protobuf import ProtoBuf, ProtoError, ProtoFieldType

logger = logging.getLogger(__name__)

# Known Webcast message method names
METHOD_CHAT = "WebcastChatMessage"
METHOD_GIFT = "WebcastGiftMessage"
METHOD_LIKE = "WebcastLikeMessage"
METHOD_ROOM_USER_SEQ = "WebcastRoomUserSeqMessage"
METHOD_MEMBER = "WebcastMemberMessage"
METHOD_IM_ENTER_ROOM = "im_enter_room"
METHOD_IM_ENTER_ROOM_ALT = "WebcastImEnterRoomMessage"

# Public Webcast web discovery constants
WEBCAST_WEB_BASE = "https://webcast.tiktok.com"
WEBCAST_FEED_PATH = "/webcast/feed/"
_DEFAULT_WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/148.0.0.0 Safari/537.36"
)
_DEFAULT_WEB_HEADERS: dict[str, str] = {
    "User-Agent": _DEFAULT_WEB_UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-GB,en;q=0.9",
    "Referer": "https://www.tiktok.com/",
}

WsConnectFn = Callable[..., Any]

_GZIP_MAGIC = b"\x1f\x8b"


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class PushFrame:
    """Decoded Webcast ``PushFrame`` envelope."""

    seq_id: int = 0
    log_id: int = 0
    service: int = 0
    method: int = 0
    headers: dict[str, str] = field(default_factory=dict)
    payload_encoding: str = ""
    payload_type: str = ""
    payload: bytes = b""


@dataclass(slots=True)
class WebcastMessage:
    """Raw message entry inside a decoded Webcast :class:`WebcastResponse`."""

    method: str = ""
    payload: bytes = b""
    msg_id: int = 0
    msg_type: int = 0
    offset: int = 0


@dataclass(slots=True)
class WebcastResponse:
    """Decoded Webcast ``Response`` (``ProtoMessageFetchResult``) body."""

    messages: list[WebcastMessage] = field(default_factory=list)
    cursor: str = ""
    fetch_interval: int = 0
    now: int = 0
    internal_ext: str = ""
    fetch_type: int = 0
    heartbeat_duration: int = 0
    need_ack: bool = False
    push_server: str = ""
    live_cursor: str = ""
    history_no_more: bool = False


@dataclass(slots=True)
class LiveEvent:
    """Normalized TikTok Live event decoded from a Webcast message."""

    event_type: str
    room_id: str = ""
    user_id: str = ""
    unique_id: str = ""
    nickname: str = ""
    text: str = ""
    gift_id: int = 0
    gift_count: int = 0
    like_count: int = 0
    viewer_count: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class WebLiveRoom:
    """Normalized live room entry discovered from ``webcast.tiktok.com/webcast/feed/``."""

    room_id: str
    owner_id: str = ""
    unique_id: str = ""
    nickname: str = ""
    title: str = ""
    user_count: int = 0
    like_count: int = 0
    status: int = 0
    cover_url: str = ""
    flv_pull_urls: dict[str, str] = field(default_factory=dict)
    rtmp_pull_url: str = ""
    stream_width: int = 0
    stream_height: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Safe protobuf helpers (pure Python via tiktokflow.core.crypto.protobuf)
# ---------------------------------------------------------------------------


def _parse_proto(data: bytes) -> ProtoBuf:
    if not data:
        return ProtoBuf()
    try:
        return ProtoBuf(data)
    except (ProtoError, ValueError, AssertionError, IndexError) as exc:
        raise ValueError(f"Invalid protobuf payload: {exc}") from exc


def _try_parse_proto(data: bytes) -> ProtoBuf | None:
    if not data:
        return None
    try:
        return ProtoBuf(data)
    except (ProtoError, ValueError, AssertionError, IndexError):
        return None


def _safe_int(pb: ProtoBuf | None, idx: int, default: int = 0) -> int:
    if pb is None:
        return default
    pf = pb.get(idx)
    if pf is None:
        return default
    if pf.type in (ProtoFieldType.VARINT, ProtoFieldType.INT32, ProtoFieldType.INT64):
        return int(pf.val)
    return default


def _safe_bytes(pb: ProtoBuf | None, idx: int) -> bytes:
    if pb is None:
        return b""
    pf = pb.get(idx)
    if pf is None or pf.type != ProtoFieldType.STRING or pf.val is None:
        return b""
    return bytes(pf.val)


def _safe_str(pb: ProtoBuf | None, idx: int, default: str = "") -> str:
    raw = _safe_bytes(pb, idx)
    if not raw:
        return default
    return raw.decode("utf-8", errors="replace")


def _safe_sub(pb: ProtoBuf | None, idx: int) -> ProtoBuf | None:
    raw = _safe_bytes(pb, idx)
    if not raw:
        return None
    return _try_parse_proto(raw)


def _proto_to_dict(data: bytes, *, max_depth: int = 3, _depth: int = 0) -> dict[str, Any]:
    pb = _try_parse_proto(data)
    if pb is None:
        return {}
    out: dict[str, Any] = {}
    for f in pb.fields:
        key = str(f.idx)
        val: Any
        if f.type == ProtoFieldType.STRING and isinstance(f.val, (bytes, bytearray)):
            raw = bytes(f.val)
            try:
                text = raw.decode("utf-8")
                if text and all(c.isprintable() or c in "\n\r\t" for c in text):
                    val = text
                else:
                    raise UnicodeDecodeError("utf-8", raw, 0, 1, "non-printable")
            except UnicodeDecodeError:
                nested = (
                    _proto_to_dict(raw, max_depth=max_depth, _depth=_depth + 1)
                    if (_depth < max_depth and len(raw) > 1)
                    else {}
                )
                val = nested if nested else raw.hex()
        else:
            val = f.val
        if key in out:
            if isinstance(out[key], list):
                out[key].append(val)
            else:
                out[key] = [out[key], val]
        else:
            out[key] = val
    return out


# ---------------------------------------------------------------------------
# PushFrame / Response encoders & decoders
# ---------------------------------------------------------------------------


def build_ack_frame(
    log_id: int,
    internal_ext: str = "",
    *,
    seq_id: int = 0,
    service: int = 0,
    method: int = 0,
) -> bytes:
    """Serialize a Webcast ``PushFrame`` ACK packet for ``log_id``."""
    frame = ProtoBuf()
    if seq_id:
        frame.put_varint(1, int(seq_id))
    frame.put_varint(2, max(0, int(log_id)))
    if service:
        frame.put_varint(3, int(service))
    if method:
        frame.put_varint(4, int(method))
    frame.put_utf8(7, "ack")
    frame.put_bytes(8, internal_ext.encode("utf-8") if isinstance(internal_ext, str) else bytes(internal_ext))
    return frame.to_buf()


def build_heartbeat_frame(*, seq_id: int = 0, log_id: int = 0) -> bytes:
    """Serialize a Webcast ``PushFrame`` heartbeat (``hb``) packet."""
    frame = ProtoBuf()
    if seq_id:
        frame.put_varint(1, int(seq_id))
    if log_id:
        frame.put_varint(2, int(log_id))
    frame.put_utf8(7, "hb")
    frame.put_bytes(8, b"")
    return frame.to_buf()


def encode_enter_room_frame(
    room_id: str | int,
    *,
    room_tag: str = "",
    live_region: str = "",
    live_id: int = 12,
    identity: str = "audience",
    cursor: str = "",
    account_type: int = 0,
    enter_unique_id: int = 0,
    filter_welcome_msg: str = "0",
    is_anchor_continue_keep_msg: bool | int = 0,
    seq_id: int = 0,
    log_id: int = 0,
    service: int = 0,
    method: int = 0,
    headers: Mapping[str, str] | None = None,
    payload_encoding: str = "pb",
) -> bytes:
    """Serialize a Webcast ``PushFrame`` ``im_enter_room`` packet.

    Matches the ``ImEnterRoomMessage`` payload shape observed on live
    ``webcast-ws.tiktok.com`` sessions (field 1 ``room_id``, field 4
    ``live_id``, field 5 ``identity``, field 6 ``cursor``, field 7
    ``account_type``, field 9 ``filter_welcome_msg``, field 10
    ``is_anchor_continue_keep_msg``) wrapped in a ``PushFrame`` with
    ``payload_encoding="pb"`` and ``payload_type="im_enter_room"``.
    """
    if isinstance(room_id, bool):
        raise ValueError("room_id must be a positive integer or numeric string")
    raw_room = str(room_id).strip()
    if not raw_room:
        raise ValueError("room_id is required")
    try:
        room_id_int = int(raw_room)
    except ValueError as exc:
        raise ValueError(f"room_id must be numeric for im_enter_room, got {room_id!r}") from exc
    if room_id_int <= 0:
        raise ValueError(f"room_id must be positive for im_enter_room, got {room_id!r}")

    payload = ProtoBuf()
    payload.put_varint(1, room_id_int)
    if room_tag:
        payload.put_utf8(2, room_tag)
    if live_region:
        payload.put_utf8(3, live_region)
    payload.put_varint(4, int(live_id))
    payload.put_utf8(5, identity)
    payload.put_utf8(6, cursor)
    payload.put_varint(7, int(account_type))
    if enter_unique_id:
        payload.put_varint(8, int(enter_unique_id))
    payload.put_utf8(9, filter_welcome_msg)
    continue_val = int(bool(is_anchor_continue_keep_msg)) if isinstance(is_anchor_continue_keep_msg, bool) else int(is_anchor_continue_keep_msg)
    payload.put_varint(10, continue_val)

    frame = ProtoBuf()
    if seq_id:
        frame.put_varint(1, int(seq_id))
    if log_id:
        frame.put_varint(2, int(log_id))
    if service:
        frame.put_varint(3, int(service))
    if method:
        frame.put_varint(4, int(method))
    if headers:
        for k, v in headers.items():
            kv = ProtoBuf()
            kv.put_utf8(1, str(k))
            kv.put_utf8(2, str(v))
            frame.put_protobuf(5, kv)
    if payload_encoding:
        frame.put_utf8(6, payload_encoding)
    frame.put_utf8(7, METHOD_IM_ENTER_ROOM)
    frame.put_bytes(8, payload.to_buf())
    return frame.to_buf()


def decode_push_frame(data: bytes) -> PushFrame:
    """Decode raw bytes into a :class:`PushFrame`."""
    pb = _parse_proto(bytes(data))
    headers: dict[str, str] = {}
    for entry in pb.get_list(5):
        if entry.type != ProtoFieldType.STRING or not entry.val:
            continue
        kv = _try_parse_proto(bytes(entry.val))
        if kv is None:
            continue
        key = _safe_str(kv, 1)
        if key:
            headers[key] = _safe_str(kv, 2)
    return PushFrame(
        seq_id=_safe_int(pb, 1),
        log_id=_safe_int(pb, 2),
        service=_safe_int(pb, 3),
        method=_safe_int(pb, 4),
        headers=headers,
        payload_encoding=_safe_str(pb, 6),
        payload_type=_safe_str(pb, 7),
        payload=_safe_bytes(pb, 8),
    )


def _decompress_payload(payload: bytes, headers: Mapping[str, str]) -> bytes:
    if not payload:
        return b""
    compress_type = headers.get("compress_type", "").lower()
    if compress_type == "gzip" or payload.startswith(_GZIP_MAGIC):
        try:
            return gzip.decompress(payload)
        except (OSError, EOFError) as exc:
            raise ValueError(f"Failed to decompress gzip PushFrame payload: {exc}") from exc
    return payload


def decode_webcast_response(data: bytes) -> WebcastResponse:
    """Decode raw bytes into a :class:`WebcastResponse`."""
    pb = _parse_proto(data)
    messages: list[WebcastMessage] = []
    for entry in pb.get_list(1):
        if entry.type != ProtoFieldType.STRING or not entry.val:
            continue
        mpb = _try_parse_proto(bytes(entry.val))
        if mpb is None:
            continue
        messages.append(
            WebcastMessage(
                method=_safe_str(mpb, 1),
                payload=_safe_bytes(mpb, 2),
                msg_id=_safe_int(mpb, 3),
                msg_type=_safe_int(mpb, 4),
                offset=_safe_int(mpb, 5),
            )
        )
    return WebcastResponse(
        messages=messages,
        cursor=_safe_str(pb, 2),
        fetch_interval=_safe_int(pb, 3),
        now=_safe_int(pb, 4),
        internal_ext=_safe_str(pb, 5),
        fetch_type=_safe_int(pb, 6),
        heartbeat_duration=_safe_int(pb, 8),
        need_ack=bool(_safe_int(pb, 9)),
        push_server=_safe_str(pb, 10),
        live_cursor=_safe_str(pb, 11),
        history_no_more=bool(_safe_int(pb, 12)),
    )


def decode_push_frame_response(frame: PushFrame) -> WebcastResponse | None:
    """Decompress and decode a :class:`PushFrame` payload as a :class:`WebcastResponse`.

    Returns ``None`` if the frame carries an empty payload or is a non-message
    control frame (such as ``hb`` or ``ack``).
    """
    if not frame.payload or frame.payload_type in ("hb", "ack"):
        return None
    raw = _decompress_payload(frame.payload, frame.headers)
    if not raw:
        return None
    return decode_webcast_response(raw)


# ---------------------------------------------------------------------------
# Event decoders
# ---------------------------------------------------------------------------


def _parse_common(pb: ProtoBuf | None) -> tuple[str, int, int]:
    """Return ``(room_id, msg_id, create_time)`` from message field 1 (Common)."""
    common = _safe_sub(pb, 1)
    if common is None:
        return "", 0, 0
    room_id_val = _safe_int(common, 3)
    return (
        str(room_id_val) if room_id_val else "",
        _safe_int(common, 2),
        _safe_int(common, 4),
    )


def _parse_user(pb: ProtoBuf | None, field_idx: int) -> tuple[str, str, str]:
    """Return ``(user_id, unique_id, nickname)`` from a nested ``User`` message."""
    user = _safe_sub(pb, field_idx)
    if user is None:
        return "", "", ""
    uid = _safe_int(user, 1)
    nickname = _safe_str(user, 3)
    # TikTok Webcast User.display_id is field 38; fall back to 26 if present as UTF-8.
    unique_id = _safe_str(user, 38) or _safe_str(user, 26)
    return (str(uid) if uid else "", unique_id, nickname)


def decode_message(message: WebcastMessage, *, default_room_id: str = "") -> LiveEvent:
    """Decode a single :class:`WebcastMessage` into a typed :class:`LiveEvent`."""
    method = message.method or "unknown"
    pb = _try_parse_proto(message.payload)
    room_id, common_msg_id, create_time = _parse_common(pb)
    room_id = room_id or str(default_room_id or "")

    base_raw: dict[str, Any] = {
        "method": method,
        "msg_id": message.msg_id or common_msg_id,
        "msg_type": message.msg_type,
    }
    if create_time:
        base_raw["create_time"] = create_time

    if method == METHOD_CHAT:
        user_id, unique_id, nickname = _parse_user(pb, 2)
        text = _safe_str(pb, 3)
        return LiveEvent(
            event_type="chat",
            room_id=room_id,
            user_id=user_id,
            unique_id=unique_id,
            nickname=nickname,
            text=text,
            raw=base_raw,
        )

    if method == METHOD_GIFT:
        gift_id = _safe_int(pb, 2)
        group_count = _safe_int(pb, 4)
        repeat_count = _safe_int(pb, 5)
        combo_count = _safe_int(pb, 6)
        repeat_end = bool(_safe_int(pb, 9))
        user_id, unique_id, nickname = _parse_user(pb, 7)
        to_user_id, _, _ = _parse_user(pb, 8)
        gift_pb = _safe_sub(pb, 15)
        gift_name = _safe_str(gift_pb, 16) or _safe_str(gift_pb, 2)
        gift_count = repeat_count or combo_count or group_count
        raw = {
            **base_raw,
            "gift_name": gift_name,
            "repeat_count": repeat_count,
            "combo_count": combo_count,
            "group_count": group_count,
            "repeat_end": repeat_end,
        }
        if to_user_id:
            raw["to_user_id"] = to_user_id
        return LiveEvent(
            event_type="gift",
            room_id=room_id,
            user_id=user_id,
            unique_id=unique_id,
            nickname=nickname,
            text=gift_name,
            gift_id=gift_id,
            gift_count=gift_count,
            raw=raw,
        )

    if method == METHOD_LIKE:
        count = _safe_int(pb, 2)
        total = _safe_int(pb, 3)
        user_id, unique_id, nickname = _parse_user(pb, 5)
        raw = {**base_raw, "count": count, "total": total}
        return LiveEvent(
            event_type="like",
            room_id=room_id,
            user_id=user_id,
            unique_id=unique_id,
            nickname=nickname,
            like_count=count,
            raw=raw,
        )

    if method == METHOD_ROOM_USER_SEQ:
        total = _safe_int(pb, 3)
        pop_str = _safe_str(pb, 4)
        popularity = _safe_int(pb, 6)
        total_user = _safe_int(pb, 7)
        viewer_count = total or total_user
        raw = {
            **base_raw,
            "total": total,
            "total_user": total_user,
            "popularity": popularity,
            "pop_str": pop_str,
        }
        return LiveEvent(
            event_type="viewer_count",
            room_id=room_id,
            viewer_count=viewer_count,
            raw=raw,
        )

    if method == METHOD_MEMBER:
        user_id, unique_id, nickname = _parse_user(pb, 2)
        member_count = _safe_int(pb, 3)
        action = _safe_int(pb, 10)
        action_desc = _safe_str(pb, 11)
        raw = {**base_raw, "action": action, "member_count": member_count}
        return LiveEvent(
            event_type="member",
            room_id=room_id,
            user_id=user_id,
            unique_id=unique_id,
            nickname=nickname,
            text=action_desc,
            viewer_count=member_count,
            raw=raw,
        )

    if method in (METHOD_IM_ENTER_ROOM, METHOD_IM_ENTER_ROOM_ALT):
        if not room_id:
            flat_room_id = _safe_int(pb, 1)
            if flat_room_id:
                room_id = str(flat_room_id)
        raw = {
            **base_raw,
            "fields": _proto_to_dict(message.payload),
            "payload_hex": message.payload.hex(),
        }
        return LiveEvent(
            event_type=METHOD_IM_ENTER_ROOM,
            room_id=room_id,
            raw=raw,
        )

    # Unknown message pass-through
    return LiveEvent(
        event_type=method,
        room_id=room_id,
        raw={
            **base_raw,
            "fields": _proto_to_dict(message.payload),
            "payload_hex": message.payload.hex(),
        },
    )


def decode_frame_events(
    data: bytes,
    *,
    default_room_id: str = "",
) -> tuple[PushFrame, WebcastResponse | None, list[LiveEvent]]:
    """Decode raw WebSocket binary frame bytes into ``(frame, response, events)``."""
    frame = decode_push_frame(data)
    if frame.payload_type in (METHOD_IM_ENTER_ROOM, "enter_room"):
        raw_payload = _decompress_payload(frame.payload, frame.headers)
        pb = _try_parse_proto(raw_payload)
        room_id_val = _safe_int(pb, 1)
        if not room_id_val:
            room_id_str, _, _ = _parse_common(pb)
        else:
            room_id_str = str(room_id_val)
        event = LiveEvent(
            event_type=METHOD_IM_ENTER_ROOM,
            room_id=room_id_str or str(default_room_id or ""),
            raw={
                "seq_id": frame.seq_id,
                "log_id": frame.log_id,
                "payload_type": frame.payload_type,
                "headers": dict(frame.headers),
                "fields": _proto_to_dict(raw_payload),
                "payload_hex": raw_payload.hex(),
            },
        )
        return frame, None, [event]

    response = decode_push_frame_response(frame)
    if response is None:
        return frame, None, []

    events = [decode_message(msg, default_room_id=default_room_id) for msg in response.messages]
    return frame, response, events


# ---------------------------------------------------------------------------
# URL builder
# ---------------------------------------------------------------------------


def build_ws_url(
    wss_url: str,
    room_id: str,
    cursor: str = "",
    internal_ext: str = "",
    *,
    app_name: str = "tiktok_web",
    version_code: str = "180800",
    device_platform: str = "web",
    compress: str = "gzip",
    extra_params: Mapping[str, Any] | None = None,
) -> str:
    """Build a TikTok Webcast WebSocket URL with merged query parameters."""
    if not wss_url:
        raise ValueError("wss_url is required")
    parts = urlsplit(wss_url)
    if parts.scheme not in ("ws", "wss"):
        raise ValueError(f"wss_url must use ws:// or wss:// scheme, got {parts.scheme!r}")
    if not room_id:
        raise ValueError("room_id is required")

    params: dict[str, str] = dict(parse_qsl(parts.query, keep_blank_values=True))
    params["room_id"] = str(room_id)
    if cursor:
        params["cursor"] = str(cursor)
    if internal_ext:
        params["internal_ext"] = str(internal_ext)
    params.setdefault("app_name", app_name)
    params.setdefault("version_code", version_code)
    params.setdefault("device_platform", device_platform)
    if compress:
        params.setdefault("compress", compress)
    if extra_params:
        for k, v in extra_params.items():
            if v is not None:
                params[str(k)] = str(v)

    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


# ---------------------------------------------------------------------------
# Public web live room discovery (pure HTTP, no cookies/browser required)
# ---------------------------------------------------------------------------


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _first_url(media_obj: Any) -> str:
    if not isinstance(media_obj, Mapping):
        return ""
    urls = media_obj.get("url_list")
    if isinstance(urls, list):
        for item in urls:
            if isinstance(item, str) and item:
                return item
    return ""


def parse_web_room(entry: Mapping[str, Any]) -> WebLiveRoom | None:
    """Normalize a single entry from ``/webcast/feed/`` into a :class:`WebLiveRoom`.

    Accepts either a wrapped feed entry (``{"type": 1, "data": {...}}``) or a
    direct room dictionary. Returns ``None`` when no ``room_id`` is present.
    """
    if not isinstance(entry, Mapping):
        return None
    inner = entry.get("data")
    room = inner if isinstance(inner, Mapping) and ("id_str" in inner or "id" in inner) else entry

    room_id_raw = room.get("id_str") or room.get("id")
    room_id = str(room_id_raw).strip() if room_id_raw not in (None, "") else ""
    if not room_id:
        return None

    owner = room.get("owner") if isinstance(room.get("owner"), Mapping) else {}
    owner_id_raw = owner.get("id_str") or owner.get("id") or room.get("owner_user_id")
    owner_id = str(owner_id_raw).strip() if owner_id_raw not in (None, "") else ""
    unique_id = str(owner.get("display_id") or owner.get("unique_id") or "")
    nickname = str(owner.get("nickname") or "")

    stream_url = room.get("stream_url") if isinstance(room.get("stream_url"), Mapping) else {}
    flv_raw = stream_url.get("flv_pull_url") if isinstance(stream_url.get("flv_pull_url"), Mapping) else {}
    flv_pull_urls = {str(k): str(v) for k, v in flv_raw.items() if isinstance(v, str) and v}

    return WebLiveRoom(
        room_id=room_id,
        owner_id=owner_id,
        unique_id=unique_id,
        nickname=nickname,
        title=str(room.get("title") or ""),
        user_count=_as_int(room.get("user_count")),
        like_count=_as_int(room.get("like_count")),
        status=_as_int(room.get("status")),
        cover_url=_first_url(room.get("cover")),
        flv_pull_urls=flv_pull_urls,
        rtmp_pull_url=str(stream_url.get("rtmp_pull_url") or ""),
        stream_width=_as_int(stream_url.get("stream_size_width")),
        stream_height=_as_int(stream_url.get("stream_size_height")),
        raw=dict(room),
    )


def parse_web_feed(payload: Mapping[str, Any]) -> tuple[list[WebLiveRoom], dict[str, Any]]:
    """Parse a ``/webcast/feed/`` JSON payload into ``(rooms, meta)``."""
    if not isinstance(payload, Mapping):
        raise ValueError(f"Expected dict payload from webcast feed, got {type(payload).__name__}")
    extra = payload.get("extra") if isinstance(payload.get("extra"), Mapping) else {}
    meta: dict[str, Any] = {
        "status_code": _as_int(payload.get("status_code"), default=-1),
        "has_more": bool(extra.get("has_more", False)),
        "max_time": _as_int(extra.get("max_time")),
        "total": _as_int(extra.get("total")),
        "now": _as_int(extra.get("now")),
    }
    data = payload.get("data")
    rooms: list[WebLiveRoom] = []
    if isinstance(data, list):
        for entry in data:
            room = parse_web_room(entry)
            if room is not None:
                rooms.append(room)
    return rooms, meta


def _build_web_feed_params(
    *,
    count: int,
    channel_id: int,
    max_time: int,
    req_from: str,
    aid: str,
    app_name: str,
    device_platform: str,
    extra_params: Mapping[str, Any] | None,
) -> dict[str, str]:
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError(f"count must be a positive integer, got {count!r}")
    if isinstance(max_time, bool) or not isinstance(max_time, int) or max_time < 0:
        raise ValueError(f"max_time must be a non-negative integer, got {max_time!r}")
    if not req_from or not str(req_from).strip():
        raise ValueError("req_from is required for webcast web feed discovery")
    params: dict[str, str] = {
        "aid": str(aid),
        "app_name": str(app_name),
        "device_platform": str(device_platform),
        "channel_id": str(channel_id),
        "req_from": str(req_from),
        "count": str(count),
    }
    if max_time:
        params["max_time"] = str(max_time)
    if extra_params:
        for k, v in extra_params.items():
            if v is not None:
                params[str(k)] = str(v)
    return params


def _extract_web_feed_rooms(response: Any) -> list[WebLiveRoom]:
    if hasattr(response, "raise_for_status"):
        response.raise_for_status()
    content = getattr(response, "content", None)
    if content is not None and len(content) == 0:
        raise ValueError("webcast feed returned an empty HTTP response")
    payload = response.json()
    rooms, meta = parse_web_feed(payload)
    if meta["status_code"] != 0:
        raise RuntimeError(f"webcast feed returned status_code={meta['status_code']}")
    return rooms


def discover_web_rooms(
    *,
    count: int = 20,
    channel_id: int = 21,
    max_time: int = 0,
    req_from: str = "feed_loadmore",
    aid: str = "1988",
    app_name: str = "tiktok_web",
    device_platform: str = "web_pc",
    base_url: str = WEBCAST_WEB_BASE,
    proxy: str | None = None,
    cookies: Mapping[str, str] | str | None = None,
    headers: Mapping[str, str] | None = None,
    extra_params: Mapping[str, Any] | None = None,
    timeout: float = 15.0,
    http_get: Callable[..., Any] | None = None,
) -> list[WebLiveRoom]:
    """Discover currently live rooms from ``https://webcast.tiktok.com/webcast/feed/``.

    Works over plain HTTP (no browser, cookies, or signing required).
    Pass ``proxy`` to route through a regional proxy (for example GB/PL).
    """
    url = f"{base_url.rstrip('/')}{WEBCAST_FEED_PATH}"
    params = _build_web_feed_params(
        count=count,
        channel_id=channel_id,
        max_time=max_time,
        req_from=req_from,
        aid=aid,
        app_name=app_name,
        device_platform=device_platform,
        extra_params=extra_params,
    )
    req_headers = _build_ws_headers(_DEFAULT_WEB_HEADERS, None, headers, cookies)
    if http_get is not None:
        resp = http_get(url, params=params, headers=req_headers, timeout=timeout, proxy=proxy)
    else:
        import httpx

        with httpx.Client(proxy=proxy, timeout=timeout, follow_redirects=True) as client:
            resp = client.get(url, params=params, headers=req_headers)
    return _extract_web_feed_rooms(resp)


async def async_discover_web_rooms(
    *,
    count: int = 20,
    channel_id: int = 21,
    max_time: int = 0,
    req_from: str = "feed_loadmore",
    aid: str = "1988",
    app_name: str = "tiktok_web",
    device_platform: str = "web_pc",
    base_url: str = WEBCAST_WEB_BASE,
    proxy: str | None = None,
    cookies: Mapping[str, str] | str | None = None,
    headers: Mapping[str, str] | None = None,
    extra_params: Mapping[str, Any] | None = None,
    timeout: float = 15.0,
    http_get: Callable[..., Awaitable[Any]] | None = None,
) -> list[WebLiveRoom]:
    """Async counterpart to :func:`discover_web_rooms`."""
    url = f"{base_url.rstrip('/')}{WEBCAST_FEED_PATH}"
    params = _build_web_feed_params(
        count=count,
        channel_id=channel_id,
        max_time=max_time,
        req_from=req_from,
        aid=aid,
        app_name=app_name,
        device_platform=device_platform,
        extra_params=extra_params,
    )
    req_headers = _build_ws_headers(_DEFAULT_WEB_HEADERS, None, headers, cookies)
    if http_get is not None:
        resp = await http_get(url, params=params, headers=req_headers, timeout=timeout, proxy=proxy)
    else:
        import httpx

        async with httpx.AsyncClient(proxy=proxy, timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(url, params=params, headers=req_headers)
    return _extract_web_feed_rooms(resp)


# ---------------------------------------------------------------------------
# Async WebSocket streaming client
# ---------------------------------------------------------------------------


def _import_websockets_connect() -> WsConnectFn:
    try:
        import websockets
    except ImportError as exc:
        raise ImportError(
            "websockets is required for live streaming. Install it with: pip install websockets"
        ) from exc
    return websockets.connect


def _header_kwarg_name(connect_fn: WsConnectFn) -> str:
    try:
        params = inspect.signature(connect_fn).parameters
    except (TypeError, ValueError):
        return "additional_headers"
    if "additional_headers" in params:
        return "additional_headers"
    if "extra_headers" in params:
        return "extra_headers"
    return "additional_headers"


def _kwarg_support(connect_fn: WsConnectFn, name: str) -> tuple[bool, bool]:
    """Return ``(explicitly_supported, accepts_var_kwargs)`` for ``name``."""
    try:
        params = inspect.signature(connect_fn).parameters
    except (TypeError, ValueError):
        return False, False
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    return (name in params), has_var_kw


def _format_cookie_header(cookies: Mapping[str, str] | str | None) -> str:
    """Format cookies dict/mapping or raw cookie string into a Cookie header value."""
    if not cookies:
        return ""
    if isinstance(cookies, str):
        return cookies.strip()
    parts: list[str] = []
    for k, v in cookies.items():
        if not k or v is None:
            continue
        parts.append(f"{k}={v}")
    return "; ".join(parts)


def _set_header_ci(headers: dict[str, str], name: str, value: str) -> None:
    """Set header ``name`` replacing any existing case-insensitive match."""
    target = name.lower()
    for key in list(headers):
        if key.lower() == target and key != name:
            headers.pop(key, None)
    headers[name] = value


def _build_ws_headers(
    base_headers: Mapping[str, str] | None,
    base_cookies: Mapping[str, str] | str | None,
    override_headers: Mapping[str, str] | None,
    override_cookies: Mapping[str, str] | str | None,
) -> dict[str, str]:
    merged: dict[str, str] = dict(base_headers) if base_headers else {}
    base_cookie_str = _format_cookie_header(base_cookies)
    if base_cookie_str:
        _set_header_ci(merged, "Cookie", base_cookie_str)
    if override_headers:
        for k, v in override_headers.items():
            _set_header_ci(merged, k, v)
    override_cookie_str = _format_cookie_header(override_cookies)
    if override_cookie_str:
        _set_header_ci(merged, "Cookie", override_cookie_str)
    return merged


class _ManagedConnection:
    """Adapts either an async-context-manager or awaitable WebSocket connector."""

    def __init__(self, target: Any) -> None:
        self._target = target
        self._is_cm = hasattr(target, "__aenter__") and hasattr(target, "__aexit__")
        self.ws: Any = None

    async def __aenter__(self) -> Any:
        if self._is_cm:
            self.ws = await self._target.__aenter__()
        else:
            self.ws = await self._target
        return self.ws

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> Any:
        if self._is_cm:
            return await self._target.__aexit__(exc_type, exc, tb)
        if self.ws is not None and hasattr(self.ws, "close"):
            await self.ws.close()
        return False


class AsyncLiveStreamClient:
    """Async iterator client for TikTok Live Webcast WebSocket streams.

    Handles Webcast ``PushFrame`` decoding (raw and gzip), automatic ACK replies
    when ``response.need_ack`` is set, periodic heartbeat frames, reconnect with
    exponential backoff, and graceful :meth:`close`.
    """

    def __init__(
        self,
        *,
        ws_connect: WsConnectFn | None = None,
        proxy: str | None = None,
        cookies: Mapping[str, str] | str | None = None,
        headers: Mapping[str, str] | None = None,
        send_enter_room: bool = False,
        enter_room_frame: bytes | None = None,
        heartbeat_interval: float = 10.0,
        reconnect_delay: float = 1.0,
        max_reconnect_delay: float = 30.0,
        max_reconnects: int = 5,
        auto_ack: bool = True,
        send_heartbeat: bool = True,
        open_timeout: float = 15.0,
        close_timeout: float = 5.0,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._ws_connect = ws_connect
        self._proxy = proxy
        self._cookies: dict[str, str] | str | None = dict(cookies) if isinstance(cookies, Mapping) else cookies
        self._headers = dict(headers) if headers else {}
        self.send_enter_room = bool(send_enter_room)
        self._enter_room_frame = bytes(enter_room_frame) if enter_room_frame is not None else None
        self.heartbeat_interval = float(heartbeat_interval)
        self.reconnect_delay = float(reconnect_delay)
        self.max_reconnect_delay = float(max_reconnect_delay)
        self.max_reconnects = int(max_reconnects)
        self.auto_ack = bool(auto_ack)
        self.send_heartbeat = bool(send_heartbeat)
        self.open_timeout = float(open_timeout)
        self.close_timeout = float(close_timeout)
        self._sleep = sleep

        self._closed = False
        self._active_ws: Any = None
        self._heartbeat_task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Stop streaming, cancel heartbeat task, and close the active socket."""
        self._closed = True
        task = self._heartbeat_task
        self._heartbeat_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                try:
                    await task
                except Exception:
                    logger.debug("Ignoring error while cancelling heartbeat task", exc_info=True)
        ws = self._active_ws
        self._active_ws = None
        if ws is not None and hasattr(ws, "close"):
            try:
                await ws.close()
            except Exception:
                logger.debug("Ignoring error while closing live WebSocket", exc_info=True)

    async def _heartbeat_loop(
        self,
        ws: Any,
        send_lock: asyncio.Lock,
        interval: float,
    ) -> None:
        seq_id = 0
        try:
            while not self._closed:
                await self._sleep(interval)
                if self._closed:
                    break
                seq_id += 1
                hb_frame = build_heartbeat_frame(seq_id=seq_id)
                async with send_lock:
                    await ws.send(hb_frame)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Heartbeat loop stopped", exc_info=True)

    async def stream(
        self,
        wss_url: str,
        room_id: str,
        *,
        cursor: str = "",
        internal_ext: str = "",
        extra_params: Mapping[str, Any] | None = None,
        proxy: str | None = None,
        cookies: Mapping[str, str] | str | None = None,
        headers: Mapping[str, str] | None = None,
        send_enter_room: bool | None = None,
        enter_room_frame: bytes | None = None,
        max_reconnects: int | None = None,
        auto_ack: bool | None = None,
        send_heartbeat: bool | None = None,
        heartbeat_interval: float | None = None,
    ) -> AsyncIterator[LiveEvent]:
        """Connect to ``wss_url`` and yield decoded :class:`LiveEvent` objects."""
        if self._closed:
            return

        allowed_reconnects = self.max_reconnects if max_reconnects is None else int(max_reconnects)
        do_ack = self.auto_ack if auto_ack is None else bool(auto_ack)
        do_hb = self.send_heartbeat if send_heartbeat is None else bool(send_heartbeat)
        hb_interval = self.heartbeat_interval if heartbeat_interval is None else float(heartbeat_interval)
        effective_proxy = self._proxy if proxy is None else proxy
        do_enter_room = self.send_enter_room if send_enter_room is None else bool(send_enter_room)
        effective_enter_frame = (
            self._enter_room_frame if enter_room_frame is None else bytes(enter_room_frame)
        )

        merged_headers = _build_ws_headers(self._headers, self._cookies, headers, cookies)
        using_default_connect = self._ws_connect is None
        connect_fn = _import_websockets_connect() if using_default_connect else self._ws_connect
        assert connect_fn is not None

        current_cursor = cursor
        current_internal_ext = internal_ext
        attempts = 0

        while not self._closed:
            url = build_ws_url(
                wss_url,
                room_id,
                cursor=current_cursor,
                internal_ext=current_internal_ext,
                extra_params=extra_params,
            )
            connect_kwargs: dict[str, Any] = {}
            if merged_headers:
                connect_kwargs[_header_kwarg_name(connect_fn)] = merged_headers
            if effective_proxy is not None:
                explicit_proxy, has_var_kw = _kwarg_support(connect_fn, "proxy")
                if explicit_proxy or (not using_default_connect and has_var_kw):
                    connect_kwargs["proxy"] = effective_proxy
                elif using_default_connect:
                    raise TypeError(
                        "Installed websockets.connect does not support proxy=; "
                        "upgrade to websockets>=14 or pass a custom ws_connect."
                    )
            if using_default_connect:
                connect_kwargs["open_timeout"] = self.open_timeout
                connect_kwargs["close_timeout"] = self.close_timeout

            initial_frame: bytes | None = None
            if effective_enter_frame is not None:
                initial_frame = effective_enter_frame
            elif do_enter_room:
                initial_frame = encode_enter_room_frame(room_id, cursor=current_cursor)

            send_lock = asyncio.Lock()
            hb_task: asyncio.Task[None] | None = None
            try:
                async with _ManagedConnection(connect_fn(url, **connect_kwargs)) as ws:
                    self._active_ws = ws
                    if initial_frame is not None:
                        async with send_lock:
                            await ws.send(initial_frame)
                    if do_hb and hb_interval > 0:
                        hb_task = asyncio.create_task(
                            self._heartbeat_loop(ws, send_lock, hb_interval)
                        )
                        self._heartbeat_task = hb_task

                    async for raw_frame in ws:
                        if self._closed:
                            break
                        if not isinstance(raw_frame, (bytes, bytearray, memoryview)):
                            continue
                        attempts = 0

                        frame, response, events = decode_frame_events(
                            bytes(raw_frame),
                            default_room_id=str(room_id),
                        )
                        if response is not None:
                            if response.cursor:
                                current_cursor = response.cursor
                            if response.internal_ext:
                                current_internal_ext = response.internal_ext
                            if do_ack and response.need_ack:
                                ack = build_ack_frame(frame.log_id, response.internal_ext)
                                async with send_lock:
                                    await ws.send(ack)

                        for event in events:
                            yield event
            except (asyncio.CancelledError, ImportError, ValueError):
                raise
            except Exception:
                if self._closed:
                    break
                if attempts >= allowed_reconnects:
                    raise
                attempts += 1
                delay = min(self.reconnect_delay * (2 ** (attempts - 1)), self.max_reconnect_delay)
                logger.debug(
                    "Live WebSocket error; reconnecting in %.2fs (attempt %d/%d)",
                    delay,
                    attempts,
                    allowed_reconnects,
                    exc_info=True,
                )
                await self._sleep(delay)
                continue
            else:
                break
            finally:
                if hb_task is not None:
                    if not hb_task.done():
                        hb_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            try:
                                await hb_task
                            except Exception:
                                logger.debug("Ignoring error while stopping heartbeat task", exc_info=True)
                    if self._heartbeat_task is hb_task:
                        self._heartbeat_task = None
                self._active_ws = None


__all__ = [
    "WEBCAST_FEED_PATH",
    "WEBCAST_WEB_BASE",
    "AsyncLiveStreamClient",
    "LiveEvent",
    "PushFrame",
    "WebLiveRoom",
    "WebcastMessage",
    "WebcastResponse",
    "async_discover_web_rooms",
    "build_ack_frame",
    "build_heartbeat_frame",
    "build_ws_url",
    "decode_frame_events",
    "decode_message",
    "decode_push_frame",
    "decode_push_frame_response",
    "decode_webcast_response",
    "discover_web_rooms",
    "encode_enter_room_frame",
    "parse_web_feed",
    "parse_web_room",
]
