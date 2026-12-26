"""Offline unit tests for pure-Python TikTok Live WebSocket client & protobuf decoders."""
from __future__ import annotations

import asyncio
import builtins
import gzip
from types import TracebackType
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tiktokflow.api.live import (
    AsyncLiveStreamClient as ReexportedClient,
)
from tiktokflow.api.live import (
    LiveEvent as ReexportedEvent,
)
from tiktokflow.api.live import (
    WebLiveRoom as ReexportedWebLiveRoom,
)
from tiktokflow.api.live import (
    async_discover_web_rooms as reexported_async_discover_web_rooms,
)
from tiktokflow.api.live import (
    discover_web_rooms as reexported_discover_web_rooms,
)
from tiktokflow.api.live_ws import (
    METHOD_CHAT,
    METHOD_GIFT,
    METHOD_IM_ENTER_ROOM,
    METHOD_LIKE,
    METHOD_MEMBER,
    METHOD_ROOM_USER_SEQ,
    WEBCAST_FEED_PATH,
    WEBCAST_WEB_BASE,
    AsyncLiveStreamClient,
    LiveEvent,
    WebLiveRoom,
    async_discover_web_rooms,
    build_ack_frame,
    build_heartbeat_frame,
    build_ws_url,
    decode_frame_events,
    decode_push_frame,
    decode_push_frame_response,
    discover_web_rooms,
    encode_enter_room_frame,
    parse_web_feed,
    parse_web_room,
)
from tiktokflow.core.crypto.protobuf import ProtoBuf

# ---------------------------------------------------------------------------
# Protobuf test fixture builders
# ---------------------------------------------------------------------------


def _pb_common(room_id: int = 740000123456, msg_id: int = 999, create_time: int = 1730000000) -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_varint(2, msg_id)
    pb.put_varint(3, room_id)
    pb.put_varint(4, create_time)
    return pb


def _pb_user(uid: int = 12345, unique_id: str = "alice_tt", nickname: str = "Alice") -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_varint(1, uid)
    pb.put_utf8(3, nickname)
    pb.put_utf8(38, unique_id)
    return pb


def _pb_message(method: str, payload: bytes, *, msg_id: int = 1, msg_type: int = 0) -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_utf8(1, method)
    pb.put_bytes(2, payload)
    pb.put_varint(3, msg_id)
    if msg_type:
        pb.put_varint(4, msg_type)
    return pb


def _pb_response(
    messages: list[ProtoBuf],
    *,
    cursor: str = "cur_1",
    internal_ext: str = "ext_1",
    need_ack: bool = False,
    heartbeat_duration: int = 10000,
) -> bytes:
    resp = ProtoBuf()
    for m in messages:
        resp.put_protobuf(1, m)
    if cursor:
        resp.put_utf8(2, cursor)
    if internal_ext:
        resp.put_utf8(5, internal_ext)
    if heartbeat_duration:
        resp.put_varint(8, heartbeat_duration)
    if need_ack:
        resp.put_varint(9, 1)
    return resp.to_buf()


def _pb_push_frame(
    payload: bytes,
    *,
    seq_id: int = 7,
    log_id: int = 4242,
    payload_type: str = "msg",
    headers: dict[str, str] | None = None,
    compress_gzip: bool = False,
) -> bytes:
    frame = ProtoBuf()
    frame.put_varint(1, seq_id)
    frame.put_varint(2, log_id)
    hdrs = dict(headers or {})
    if compress_gzip:
        payload = gzip.compress(payload)
        hdrs["compress_type"] = "gzip"
    for k, v in hdrs.items():
        kv = ProtoBuf()
        kv.put_utf8(1, k)
        kv.put_utf8(2, v)
        frame.put_protobuf(5, kv)
    frame.put_utf8(7, payload_type)
    frame.put_bytes(8, payload)
    return frame.to_buf()


def _build_chat_msg(text: str = "Hello live!", room_id: int = 1001) -> ProtoBuf:
    chat = ProtoBuf()
    chat.put_protobuf(1, _pb_common(room_id=room_id, msg_id=10))
    chat.put_protobuf(2, _pb_user(uid=101, unique_id="chatter", nickname="Chatter"))
    chat.put_utf8(3, text)
    return _pb_message(METHOD_CHAT, chat.to_buf(), msg_id=10)


def _build_gift_msg(
    gift_id: int = 5655,
    repeat_count: int = 3,
    gift_name: str = "Rose",
    room_id: int = 1001,
) -> ProtoBuf:
    gift_struct = ProtoBuf()
    gift_struct.put_varint(1, gift_id)
    gift_struct.put_utf8(16, gift_name)

    msg = ProtoBuf()
    msg.put_protobuf(1, _pb_common(room_id=room_id, msg_id=20))
    msg.put_varint(2, gift_id)
    msg.put_varint(5, repeat_count)
    msg.put_varint(6, repeat_count)
    msg.put_protobuf(7, _pb_user(uid=202, unique_id="gifter", nickname="Gifter"))
    msg.put_protobuf(8, _pb_user(uid=909, unique_id="host", nickname="Host"))
    msg.put_varint(9, 1)
    msg.put_protobuf(15, gift_struct)
    return _pb_message(METHOD_GIFT, msg.to_buf(), msg_id=20)


def _build_like_msg(count: int = 15, total: int = 9999, room_id: int = 1001) -> ProtoBuf:
    msg = ProtoBuf()
    msg.put_protobuf(1, _pb_common(room_id=room_id, msg_id=30))
    msg.put_varint(2, count)
    msg.put_varint(3, total)
    msg.put_protobuf(5, _pb_user(uid=303, unique_id="liker", nickname="Liker"))
    return _pb_message(METHOD_LIKE, msg.to_buf(), msg_id=30)


def _build_viewer_seq_msg(total: int = 4321, total_user: int = 5000, room_id: int = 1001) -> ProtoBuf:
    msg = ProtoBuf()
    msg.put_protobuf(1, _pb_common(room_id=room_id, msg_id=40))
    msg.put_varint(3, total)
    msg.put_utf8(4, "4.3K")
    msg.put_varint(6, 777)
    msg.put_varint(7, total_user)
    return _pb_message(METHOD_ROOM_USER_SEQ, msg.to_buf(), msg_id=40)


def _build_member_msg(member_count: int = 88, room_id: int = 1001) -> ProtoBuf:
    msg = ProtoBuf()
    msg.put_protobuf(1, _pb_common(room_id=room_id, msg_id=50))
    msg.put_protobuf(2, _pb_user(uid=505, unique_id="joiner", nickname="Joiner"))
    msg.put_varint(3, member_count)
    msg.put_varint(10, 1)
    msg.put_utf8(11, "joined")
    return _pb_message(METHOD_MEMBER, msg.to_buf(), msg_id=50)


# ---------------------------------------------------------------------------
# Re-exports & URL builder
# ---------------------------------------------------------------------------


def test_reexports_from_live_module() -> None:
    assert ReexportedClient is AsyncLiveStreamClient
    assert ReexportedEvent is LiveEvent


def test_build_ws_url_merges_and_validates() -> None:
    url = build_ws_url(
        "wss://webcast-ws.tiktok.com/webcast/im/push/v2/?aid=1988",
        "7400001",
        cursor="c1",
        internal_ext="ext1",
        extra_params={"region": "US", "skip": None},
    )
    parts = urlsplit(url)
    assert parts.scheme == "wss"
    assert parts.netloc == "webcast-ws.tiktok.com"
    qs = parse_qs(parts.query)
    assert qs["aid"] == ["1988"]
    assert qs["room_id"] == ["7400001"]
    assert qs["cursor"] == ["c1"]
    assert qs["internal_ext"] == ["ext1"]
    assert qs["region"] == ["US"]
    assert qs["compress"] == ["gzip"]
    assert "skip" not in qs

    with pytest.raises(ValueError):
        build_ws_url("https://example.com/ws", "123")
    with pytest.raises(ValueError):
        build_ws_url("wss://example.com/ws", "")


# ---------------------------------------------------------------------------
# ACK / heartbeat / PushFrame decoding
# ---------------------------------------------------------------------------


def test_build_ack_and_heartbeat_frames_roundtrip() -> None:
    ack_bytes = build_ack_frame(987654321, "internal_token_abc", seq_id=3)
    ack = decode_push_frame(ack_bytes)
    assert ack.seq_id == 3
    assert ack.log_id == 987654321
    assert ack.payload_type == "ack"
    assert ack.payload == b"internal_token_abc"
    assert decode_push_frame_response(ack) is None

    hb_bytes = build_heartbeat_frame(seq_id=12)
    hb = decode_push_frame(hb_bytes)
    assert hb.seq_id == 12
    assert hb.payload_type == "hb"
    assert hb.payload == b""
    assert decode_push_frame_response(hb) is None


def test_decode_push_frame_raw_and_gzip() -> None:
    resp_bytes = _pb_response(
        [_build_chat_msg("Привет мир! 🔥")],
        cursor="cur_raw",
        internal_ext="ext_raw",
        need_ack=True,
    )
    for compressed in (False, True):
        raw_frame = _pb_push_frame(resp_bytes, log_id=555, compress_gzip=compressed)
        frame, resp, events = decode_frame_events(raw_frame)
        assert frame.log_id == 555
        if compressed:
            assert frame.headers["compress_type"] == "gzip"
        assert resp is not None
        assert resp.cursor == "cur_raw"
        assert resp.internal_ext == "ext_raw"
        assert resp.need_ack is True
        assert len(events) == 1
        ev = events[0]
        assert ev.event_type == "chat"
        assert ev.room_id == "1001"
        assert ev.user_id == "101"
        assert ev.unique_id == "chatter"
        assert ev.nickname == "Chatter"
        assert ev.text == "Привет мир! 🔥"


def test_decode_push_frame_gzip_magic_without_header() -> None:
    resp_bytes = _pb_response([_build_like_msg(count=5, total=100)])
    raw_frame = _pb_push_frame(gzip.compress(resp_bytes), log_id=77)
    _, resp, events = decode_frame_events(raw_frame)
    assert resp is not None
    assert len(events) == 1
    assert events[0].event_type == "like"
    assert events[0].like_count == 5


def test_decode_invalid_gzip_and_protobuf_errors() -> None:
    bad_gzip_frame = _pb_push_frame(b"\x1f\x8bnot-valid-gzip", headers={"compress_type": "gzip"})
    with pytest.raises(ValueError, match="gzip"):
        decode_frame_events(bad_gzip_frame)

    with pytest.raises(ValueError, match="protobuf"):
        decode_push_frame(b"\xff\xff\xff")


# ---------------------------------------------------------------------------
# All event types + unknown pass-through + im_enter_room
# ---------------------------------------------------------------------------


def test_decode_all_supported_events_and_unknown() -> None:
    unknown_payload = ProtoBuf()
    unknown_payload.put_utf8(2, "custom_value")
    unknown_msg = _pb_message("WebcastCustomWidgetMessage", unknown_payload.to_buf(), msg_id=88, msg_type=9)

    resp_bytes = _pb_response(
        [
            _build_chat_msg("hi"),
            _build_gift_msg(gift_id=5655, repeat_count=4, gift_name="Rose"),
            _build_like_msg(count=15, total=9999),
            _build_viewer_seq_msg(total=4321, total_user=5000),
            _build_member_msg(member_count=88),
            unknown_msg,
        ]
    )
    frame_bytes = _pb_push_frame(resp_bytes, compress_gzip=True)
    _, _, events = decode_frame_events(frame_bytes)
    assert [e.event_type for e in events] == [
        "chat",
        "gift",
        "like",
        "viewer_count",
        "member",
        "WebcastCustomWidgetMessage",
    ]

    gift = events[1]
    assert gift.gift_id == 5655
    assert gift.gift_count == 4
    assert gift.user_id == "202"
    assert gift.unique_id == "gifter"
    assert gift.nickname == "Gifter"
    assert gift.text == "Rose"
    assert gift.raw["gift_name"] == "Rose"
    assert gift.raw["repeat_end"] is True
    assert gift.raw["to_user_id"] == "909"

    like = events[2]
    assert like.like_count == 15
    assert like.user_id == "303"
    assert like.raw["total"] == 9999

    viewer = events[3]
    assert viewer.viewer_count == 4321
    assert viewer.raw["total_user"] == 5000
    assert viewer.raw["pop_str"] == "4.3K"

    member = events[4]
    assert member.user_id == "505"
    assert member.unique_id == "joiner"
    assert member.viewer_count == 88
    assert member.text == "joined"

    unknown = events[5]
    assert unknown.event_type == "WebcastCustomWidgetMessage"
    assert unknown.raw["msg_id"] == 88
    assert unknown.raw["msg_type"] == 9
    assert unknown.raw["fields"]["2"] == "custom_value"
    assert unknown.raw["payload_hex"] == unknown_payload.to_buf().hex()


def test_decode_im_enter_room_frame_and_message() -> None:
    enter_pb = ProtoBuf()
    enter_pb.put_varint(1, 7400999)
    frame_bytes = _pb_push_frame(enter_pb.to_buf(), log_id=12, payload_type=METHOD_IM_ENTER_ROOM)
    _, resp, events = decode_frame_events(frame_bytes)
    assert resp is None
    assert len(events) == 1
    assert events[0].event_type == METHOD_IM_ENTER_ROOM
    assert events[0].room_id == "7400999"

    enter_msg = ProtoBuf()
    enter_msg.put_protobuf(1, _pb_common(room_id=7400888))
    msg_resp = _pb_response([_pb_message(METHOD_IM_ENTER_ROOM, enter_msg.to_buf())])
    _, _, events2 = decode_frame_events(_pb_push_frame(msg_resp))
    assert len(events2) == 1
    assert events2[0].event_type == METHOD_IM_ENTER_ROOM
    assert events2[0].room_id == "7400888"

    flat_enter = ProtoBuf()
    flat_enter.put_varint(1, 7400777)
    msg_resp_flat = _pb_response([_pb_message(METHOD_IM_ENTER_ROOM, flat_enter.to_buf())])
    _, _, events3 = decode_frame_events(_pb_push_frame(msg_resp_flat))
    assert len(events3) == 1
    assert events3[0].event_type == METHOD_IM_ENTER_ROOM
    assert events3[0].room_id == "7400777"


def test_decode_gift_fallback_counts_and_viewer_fallback() -> None:
    gift_pb = ProtoBuf()
    gift_pb.put_varint(2, 111)
    gift_pb.put_varint(6, 7)  # combo_count only
    _, _, events = decode_frame_events(
        _pb_push_frame(_pb_response([_pb_message(METHOD_GIFT, gift_pb.to_buf())])),
        default_room_id="9999",
    )
    assert events[0].room_id == "9999"
    assert events[0].gift_count == 7

    seq_pb = ProtoBuf()
    seq_pb.put_varint(7, 321)  # total_user only
    _, _, events2 = decode_frame_events(
        _pb_push_frame(_pb_response([_pb_message(METHOD_ROOM_USER_SEQ, seq_pb.to_buf())]))
    )
    assert events2[0].viewer_count == 321


# ---------------------------------------------------------------------------
# AsyncLiveStreamClient with mocked WebSocket transport
# ---------------------------------------------------------------------------


class _FakeWebSocket:
    def __init__(self, frames: list[bytes | str], *, fail_after: Exception | None = None) -> None:
        self._frames = list(frames)
        self._fail_after = fail_after
        self.sent: list[bytes] = []
        self.closed = False

    def __aiter__(self) -> _FakeWebSocket:
        return self

    async def __anext__(self) -> bytes | str:
        if self._frames:
            return self._frames.pop(0)
        if self._fail_after is not None:
            exc = self._fail_after
            self._fail_after = None
            raise exc
        raise StopAsyncIteration

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def close(self) -> None:
        self.closed = True


class _FakeCM:
    def __init__(self, ws: _FakeWebSocket) -> None:
        self._ws = ws

    async def __aenter__(self) -> _FakeWebSocket:
        return self._ws

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        await self._ws.close()
        return False


def test_async_stream_ack_reconnect_and_cursor_resume() -> None:
    urls: list[str] = []
    sockets: list[_FakeWebSocket] = []
    sleeps: list[float] = []

    frame1 = _pb_push_frame(
        _pb_response([_build_chat_msg("first")], cursor="c1", internal_ext="e1", need_ack=True),
        log_id=101,
        compress_gzip=True,
    )
    frame2 = _pb_push_frame(
        _pb_response([_build_like_msg(count=9, total=50)], cursor="c2", internal_ext="e2", need_ack=False),
        log_id=102,
    )

    ws1 = _FakeWebSocket([frame1, "ignored-text-frame"], fail_after=ConnectionResetError("drop"))
    ws2 = _FakeWebSocket([frame2])

    def fake_connect(url: str, **kwargs: Any) -> _FakeCM:
        urls.append(url)
        ws = ws1 if len(sockets) == 0 else ws2
        sockets.append(ws)
        return _FakeCM(ws)

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def run() -> list[LiveEvent]:
        client = AsyncLiveStreamClient(
            ws_connect=fake_connect,
            heartbeat_interval=0.0,
            reconnect_delay=0.5,
            max_reconnects=1,
            sleep=fake_sleep,
        )
        events: list[LiveEvent] = []
        async for ev in client.stream("wss://webcast-ws.tiktok.com/webcast/im/push/v2/", "1001"):
            events.append(ev)
        await client.close()
        return events

    events = asyncio.run(run())
    assert [e.event_type for e in events] == ["chat", "like"]
    assert events[0].text == "first"
    assert events[1].like_count == 9

    # First socket received an ACK frame with matching log_id and internal_ext
    assert len(ws1.sent) == 1
    ack = decode_push_frame(ws1.sent[0])
    assert ack.payload_type == "ack"
    assert ack.log_id == 101
    assert ack.payload == b"e1"

    # Second connection resumed with cursor=c1 and internal_ext=e1
    assert len(urls) == 2
    qs2 = parse_qs(urlsplit(urls[1]).query)
    assert qs2["cursor"] == ["c1"]
    assert qs2["internal_ext"] == ["e1"]
    assert sleeps == [0.5]
    assert ws1.closed and ws2.closed


def test_async_stream_heartbeat_and_clean_close() -> None:
    hb_sent = asyncio.Event()

    class _BlockingWS(_FakeWebSocket):
        async def __anext__(self) -> bytes | str:
            if self._frames:
                return self._frames.pop(0)
            await asyncio.sleep(5.0)
            raise StopAsyncIteration

    blocking_ws = _BlockingWS([_pb_push_frame(_pb_response([_build_chat_msg("hello")]))])

    async def tracked_blocking_send(data: bytes) -> None:
        blocking_ws.sent.append(data)
        hb_sent.set()

    blocking_ws.send = tracked_blocking_send  # type: ignore[method-assign]

    def fake_connect(url: str, **kwargs: Any) -> _FakeCM:
        return _FakeCM(blocking_ws)

    async def run() -> list[LiveEvent]:
        events: list[LiveEvent] = []
        async with AsyncLiveStreamClient(
            ws_connect=fake_connect,
            heartbeat_interval=0.01,
            max_reconnects=0,
        ) as client:
            async for ev in client.stream("wss://example.com/ws", "1001"):
                events.append(ev)
                await asyncio.wait_for(hb_sent.wait(), timeout=1.0)
                await client.close()
        return events

    events = asyncio.run(run())
    assert len(events) == 1
    assert blocking_ws.closed
    assert len(blocking_ws.sent) >= 1
    hb = decode_push_frame(blocking_ws.sent[0])
    assert hb.payload_type == "hb"


def test_async_stream_raises_helpful_importerror_without_websockets(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "websockets":
            raise ImportError("No module named 'websockets'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    async def run() -> None:
        client = AsyncLiveStreamClient()
        async for _ in client.stream("wss://example.com/ws", "1001"):
            pass

    with pytest.raises(ImportError, match="pip install websockets"):
        asyncio.run(run())


def test_async_stream_passes_additional_headers_and_stops_after_max_reconnects() -> None:
    captured_kwargs: list[dict[str, Any]] = []
    sleeps: list[float] = []

    def failing_connect(url: str, additional_headers: dict[str, str] | None = None) -> _FakeCM:
        captured_kwargs.append({"url": url, "additional_headers": additional_headers})
        raise OSError("network down")

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def run() -> None:
        client = AsyncLiveStreamClient(
            ws_connect=failing_connect,
            headers={"Cookie": "sessionid=abc"},
            reconnect_delay=0.25,
            max_reconnect_delay=0.4,
            max_reconnects=2,
            sleep=fake_sleep,
        )
        async for _ in client.stream("wss://example.com/ws", "1001", headers={"User-Agent": "test"}):
            pass

    with pytest.raises(OSError, match="network down"):
        asyncio.run(run())

    assert len(captured_kwargs) == 3
    assert captured_kwargs[0]["additional_headers"] == {"Cookie": "sessionid=abc", "User-Agent": "test"}
    assert sleeps == [0.25, 0.4]


def test_encode_enter_room_frame_matches_webcast_shape_and_validates() -> None:
    raw = encode_enter_room_frame("7723625086640491286")
    assert len(raw) == 52
    frame, resp, events = decode_frame_events(raw)
    assert resp is None
    assert frame.payload_encoding == "pb"
    assert frame.payload_type == METHOD_IM_ENTER_ROOM
    assert len(events) == 1
    assert events[0].event_type == METHOD_IM_ENTER_ROOM
    assert events[0].room_id == "7723625086640491286"

    payload_pb = ProtoBuf(frame.payload)
    assert payload_pb.get(1).val == 7723625086640491286
    assert payload_pb.get(4).val == 12
    assert payload_pb.get(5).val == b"audience"
    assert payload_pb.get(6).val == b""
    assert payload_pb.get(7).val == 0
    assert payload_pb.get(9).val == b"0"
    assert payload_pb.get(10).val == 0

    custom = encode_enter_room_frame(
        1001,
        room_tag="tag",
        live_region="GB",
        live_id=99,
        identity="host",
        cursor="cur_1",
        account_type=2,
        enter_unique_id=777,
        filter_welcome_msg="1",
        is_anchor_continue_keep_msg=True,
        seq_id=3,
        log_id=4,
        headers={"compress_type": "none"},
    )
    cframe = decode_push_frame(custom)
    assert cframe.seq_id == 3
    assert cframe.log_id == 4
    assert cframe.headers == {"compress_type": "none"}
    cpb = ProtoBuf(cframe.payload)
    assert cpb.get(2).val == b"tag"
    assert cpb.get(3).val == b"GB"
    assert cpb.get(4).val == 99
    assert cpb.get(5).val == b"host"
    assert cpb.get(6).val == b"cur_1"
    assert cpb.get(7).val == 2
    assert cpb.get(8).val == 777
    assert cpb.get(9).val == b"1"
    assert cpb.get(10).val == 1

    for bad_id in ("", "abc", 0, -5, True):
        with pytest.raises(ValueError):
            encode_enter_room_frame(bad_id)


def test_async_stream_forwards_proxy_cookies_and_header_kwarg_variants() -> None:
    calls_v14: list[dict[str, Any]] = []

    def connect_v14(
        url: str,
        *,
        additional_headers: dict[str, str] | None = None,
        proxy: str | None = None,
    ) -> _FakeCM:
        calls_v14.append({"url": url, "additional_headers": additional_headers, "proxy": proxy})
        return _FakeCM(_FakeWebSocket([_pb_push_frame(_pb_response([_build_chat_msg("ok")]))]))

    calls_v13: list[dict[str, Any]] = []

    def connect_v13(
        url: str,
        *,
        extra_headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> _FakeCM:
        calls_v13.append({"url": url, "extra_headers": extra_headers, "kwargs": kwargs})
        return _FakeCM(_FakeWebSocket([_pb_push_frame(_pb_response([_build_chat_msg("ok13")]))]))

    async def run() -> None:
        client14 = AsyncLiveStreamClient(
            ws_connect=connect_v14,
            proxy="http://proxy.init:8080",
            cookies={"ttwid": "abc", "msToken": "xyz"},
            headers={"cookie": "old=1", "Origin": "https://www.tiktok.com"},
            send_heartbeat=False,
        )
        events14 = [
            ev async for ev in client14.stream("wss://example.com/ws", "1001", cookies="ttwid=override; s=2", headers={"User-Agent": "ua"})
        ]
        assert len(events14) == 1

        client13 = AsyncLiveStreamClient(
            ws_connect=connect_v13,
            send_heartbeat=False,
        )
        events13 = [
            ev async for ev in client13.stream(
                "wss://example.com/ws",
                "1001",
                proxy="http://proxy.call:9090",
                cookies={"sid": "123", "empty": None},  # type: ignore[dict-item]
            )
        ]
        assert len(events13) == 1

    asyncio.run(run())
    assert calls_v14[0]["proxy"] == "http://proxy.init:8080"
    assert calls_v14[0]["additional_headers"] == {
        "Origin": "https://www.tiktok.com",
        "Cookie": "ttwid=override; s=2",
        "User-Agent": "ua",
    }
    assert calls_v13[0]["extra_headers"] == {"Cookie": "sid=123"}
    assert calls_v13[0]["kwargs"] == {"proxy": "http://proxy.call:9090"}


def test_async_stream_default_connect_rejects_unsupported_proxy_param(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_ws_connect_no_proxy(
        uri: str,
        *,
        extra_headers: dict[str, str] | None = None,
        open_timeout: float | None = None,
        close_timeout: float | None = None,
        **kwargs: Any,
    ) -> _FakeCM:
        raise AssertionError("should not be called when proxy is unsupported")

    monkeypatch.setattr("tiktokflow.api.live_ws._import_websockets_connect", lambda: fake_ws_connect_no_proxy)

    async def run() -> None:
        client = AsyncLiveStreamClient(proxy="http://proxy.test:8080", max_reconnects=0)
        async for _ in client.stream("wss://example.com/ws", "1001"):
            pass

    with pytest.raises(TypeError, match="does not support proxy="):
        asyncio.run(run())


def test_async_stream_auto_sends_enter_room_on_connect_and_reconnect() -> None:
    sockets: list[_FakeWebSocket] = []
    frame1 = _pb_push_frame(_pb_response([_build_chat_msg("m1")], cursor="c1"), log_id=1)
    frame2 = _pb_push_frame(_pb_response([_build_chat_msg("m2")], cursor="c2"), log_id=2)

    def fake_connect(url: str, **kwargs: Any) -> _FakeCM:
        ws = (
            _FakeWebSocket([frame1], fail_after=ConnectionResetError("drop"))
            if not sockets
            else _FakeWebSocket([frame2])
        )
        sockets.append(ws)
        return _FakeCM(ws)

    async def fake_sleep(delay: float) -> None:
        return None

    async def run() -> list[LiveEvent]:
        client = AsyncLiveStreamClient(
            ws_connect=fake_connect,
            send_enter_room=True,
            send_heartbeat=False,
            auto_ack=False,
            max_reconnects=1,
            sleep=fake_sleep,
        )
        return [ev async for ev in client.stream("wss://example.com/ws", "7723625086640491286")]

    events = asyncio.run(run())
    assert [e.text for e in events] == ["m1", "m2"]
    assert len(sockets) == 2

    enter1 = decode_push_frame(sockets[0].sent[0])
    assert enter1.payload_type == METHOD_IM_ENTER_ROOM
    assert ProtoBuf(enter1.payload).get(1).val == 7723625086640491286
    assert ProtoBuf(enter1.payload).get(6).val == b""

    enter2 = decode_push_frame(sockets[1].sent[0])
    assert enter2.payload_type == METHOD_IM_ENTER_ROOM
    assert ProtoBuf(enter2.payload).get(6).val == b"c1"


def test_async_stream_sends_custom_enter_room_frame() -> None:
    custom_frame = encode_enter_room_frame("123456", cursor="custom_cur")
    ws = _FakeWebSocket([_pb_push_frame(_pb_response([_build_chat_msg("hi")]))])

    def fake_connect(url: str, **kwargs: Any) -> _FakeCM:
        return _FakeCM(ws)

    async def run() -> list[LiveEvent]:
        client = AsyncLiveStreamClient(
            ws_connect=fake_connect,
            enter_room_frame=custom_frame,
            send_heartbeat=False,
            auto_ack=False,
        )
        return [ev async for ev in client.stream("wss://example.com/ws", "123456")]

    events = asyncio.run(run())
    assert len(events) == 1
    assert ws.sent == [custom_frame]


# ---------------------------------------------------------------------------
# Webcast web discovery helpers
# ---------------------------------------------------------------------------


def _sample_web_feed_payload(*, status_code: int = 0) -> dict[str, Any]:
    return {
        "status_code": status_code,
        "extra": {
            "has_more": True,
            "max_time": 1798311092882,
            "total": 2,
            "now": 1798311092900,
        },
        "data": [
            {
                "type": 1,
                "data": {
                    "id_str": "7723678755742944022",
                    "status": 2,
                    "title": "Battling and vibing",
                    "user_count": 42,
                    "like_count": 10883,
                    "owner": {
                        "id_str": "7590602921298871318",
                        "display_id": "rhome575",
                        "nickname": "Rhome",
                    },
                    "cover": {"url_list": ["", "https://cdn.example/cover.jpg"]},
                    "stream_url": {
                        "flv_pull_url": {"HD1": "https://pull.example/hd1.flv", "BAD": ""},
                        "rtmp_pull_url": "rtmp://pull.example/live/1",
                        "stream_size_width": 720,
                        "stream_size_height": 1280,
                    },
                },
            },
            {
                "type": 1,
                "data": {
                    "id": 7723687421116091158,
                    "title": None,
                    "user_count": None,
                    "like_count": None,
                    "owner": {"id": 7108735414, "unique_id": "gamer_x"},
                },
            },
            {"type": 2, "data": {}},  # missing room id -> skipped
        ],
    }


class _FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any], *, content: bytes | None = None, http_error: Exception | None = None) -> None:
        self._payload = payload
        self.content = b"{}" if content is None else content
        self._http_error = http_error

    def raise_for_status(self) -> None:
        if self._http_error is not None:
            raise self._http_error

    def json(self) -> dict[str, Any]:
        return self._payload


def test_web_discovery_reexports() -> None:
    assert ReexportedWebLiveRoom is WebLiveRoom
    assert reexported_discover_web_rooms is discover_web_rooms
    assert reexported_async_discover_web_rooms is async_discover_web_rooms


def test_parse_web_room_and_feed() -> None:
    rooms, meta = parse_web_feed(_sample_web_feed_payload())
    assert meta == {
        "status_code": 0,
        "has_more": True,
        "max_time": 1798311092882,
        "total": 2,
        "now": 1798311092900,
    }
    assert len(rooms) == 2

    first = rooms[0]
    assert first.room_id == "7723678755742944022"
    assert first.owner_id == "7590602921298871318"
    assert first.unique_id == "rhome575"
    assert first.nickname == "Rhome"
    assert first.title == "Battling and vibing"
    assert first.user_count == 42
    assert first.like_count == 10883
    assert first.status == 2
    assert first.cover_url == "https://cdn.example/cover.jpg"
    assert first.flv_pull_urls == {"HD1": "https://pull.example/hd1.flv"}
    assert first.rtmp_pull_url == "rtmp://pull.example/live/1"
    assert first.stream_width == 720
    assert first.stream_height == 1280

    second = rooms[1]
    assert second.room_id == "7723687421116091158"
    assert second.owner_id == "7108735414"
    assert second.unique_id == "gamer_x"
    assert second.title == ""
    assert second.user_count == 0
    assert second.like_count == 0

    assert parse_web_room({"title": "no id"}) is None
    with pytest.raises(ValueError, match="Expected dict"):
        parse_web_feed([])  # type: ignore[arg-type]


def test_discover_web_rooms_sync_and_async_forward_proxy_and_params() -> None:
    calls: list[dict[str, Any]] = []

    def fake_get(url: str, **kwargs: Any) -> _FakeHTTPResponse:
        calls.append({"url": url, **kwargs})
        return _FakeHTTPResponse(_sample_web_feed_payload())

    rooms = discover_web_rooms(
        count=10,
        channel_id=21,
        max_time=12345,
        proxy="http://proxy.test:8080",
        cookies={"ttwid": "abc"},
        headers={"Accept-Language": "en-US"},
        extra_params={"region": "GB", "skip": None},
        timeout=7.5,
        http_get=fake_get,
    )
    assert [r.room_id for r in rooms] == ["7723678755742944022", "7723687421116091158"]
    assert len(calls) == 1
    assert calls[0]["url"] == f"{WEBCAST_WEB_BASE}{WEBCAST_FEED_PATH}"
    assert calls[0]["proxy"] == "http://proxy.test:8080"
    assert calls[0]["timeout"] == 7.5
    assert calls[0]["params"] == {
        "aid": "1988",
        "app_name": "tiktok_web",
        "device_platform": "web_pc",
        "channel_id": "21",
        "req_from": "feed_loadmore",
        "count": "10",
        "max_time": "12345",
        "region": "GB",
    }
    assert calls[0]["headers"]["Cookie"] == "ttwid=abc"
    assert calls[0]["headers"]["Accept-Language"] == "en-US"

    async_calls: list[dict[str, Any]] = []

    async def fake_async_get(url: str, **kwargs: Any) -> _FakeHTTPResponse:
        async_calls.append({"url": url, **kwargs})
        return _FakeHTTPResponse(_sample_web_feed_payload())

    async_rooms = asyncio.run(
        async_discover_web_rooms(
            count=5,
            proxy="http://async-proxy.test:9090",
            http_get=fake_async_get,
        )
    )
    assert len(async_rooms) == 2
    assert async_calls[0]["proxy"] == "http://async-proxy.test:9090"
    assert async_calls[0]["params"]["count"] == "5"


def test_discover_web_rooms_error_handling_and_validation() -> None:
    with pytest.raises(RuntimeError, match="status_code=10011"):
        discover_web_rooms(http_get=lambda url, **kw: _FakeHTTPResponse(_sample_web_feed_payload(status_code=10011)))

    with pytest.raises(ValueError, match="empty HTTP response"):
        discover_web_rooms(http_get=lambda url, **kw: _FakeHTTPResponse({}, content=b""))

    with pytest.raises(ValueError, match="count"):
        discover_web_rooms(count=0, http_get=lambda url, **kw: _FakeHTTPResponse(_sample_web_feed_payload()))

    with pytest.raises(ValueError, match="req_from"):
        discover_web_rooms(req_from="", http_get=lambda url, **kw: _FakeHTTPResponse(_sample_web_feed_payload()))
