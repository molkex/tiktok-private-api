"""Offline unit tests for ``examples/shop_catalog_export.py`` and ``examples/live_stream_monitor.py``."""
from __future__ import annotations

import asyncio
import base64
import builtins
import csv
import gzip
import importlib.util
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from tiktokflow.api.live_ws import AsyncLiveStreamClient
from tiktokflow.core.crypto.protobuf import ProtoBuf
from tiktokflow.errors import AuthError, QuotaExceededError, ServerError

ROOT = Path(__file__).resolve().parents[1]

CLEAN_ENV = {
    "TIKTOKFLOW_API_KEY": "",
    "TIKTOKFLOW_SIGNING_SERVER": "",
    "TIKTOKFLOW_PROXY": "",
    "TIKTOKFLOW_SESSION": "",
}


def _load_example(name: str):
    path = ROOT / "examples" / f"{name}.py"
    mod_name = f"example_{name}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


shop_mod = _load_example("shop_catalog_export")
live_mod = _load_example("live_stream_monitor")


# ---------------------------------------------------------------------------
# Protobuf PushFrame fixture helpers (pure Python, zero network)
# ---------------------------------------------------------------------------


def _pb_common(room_id: int = 740000123456, msg_id: int = 100, create_time: int = 1730000000) -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_varint(2, msg_id)
    pb.put_varint(3, room_id)
    pb.put_varint(4, create_time)
    return pb


def _pb_user(uid: int = 101, unique_id: str = "alice_tt", nickname: str = "Alice") -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_varint(1, uid)
    pb.put_utf8(3, nickname)
    pb.put_utf8(38, unique_id)
    return pb


def _pb_message(method: str, payload: bytes, *, msg_id: int = 1) -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_utf8(1, method)
    pb.put_bytes(2, payload)
    pb.put_varint(3, msg_id)
    return pb


def _pb_push_frame(
    messages: list[ProtoBuf],
    *,
    seq_id: int = 1,
    log_id: int = 1001,
    compress_gzip: bool = False,
) -> bytes:
    resp = ProtoBuf()
    for m in messages:
        resp.put_protobuf(1, m)
    resp.put_utf8(2, f"cur_{seq_id}")
    payload = resp.to_buf()

    frame = ProtoBuf()
    frame.put_varint(1, seq_id)
    frame.put_varint(2, log_id)
    if compress_gzip:
        payload = gzip.compress(payload)
        kv = ProtoBuf()
        kv.put_utf8(1, "compress_type")
        kv.put_utf8(2, "gzip")
        frame.put_protobuf(5, kv)
    frame.put_utf8(7, "msg")
    frame.put_bytes(8, payload)
    return frame.to_buf()


def _make_chat_msg(text: str = "Hello!", room_id: int = 555) -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_protobuf(1, _pb_common(room_id=room_id, msg_id=10))
    pb.put_protobuf(2, _pb_user(uid=11, unique_id="chatter", nickname="Chatter"))
    pb.put_utf8(3, text)
    return _pb_message("WebcastChatMessage", pb.to_buf(), msg_id=10)


def _make_gift_msg(gift_id: int = 5655, gift_name: str = "Rose", count: int = 3, room_id: int = 555) -> ProtoBuf:
    gift_info = ProtoBuf()
    gift_info.put_utf8(2, gift_name)
    gift_info.put_utf8(16, gift_name)

    pb = ProtoBuf()
    pb.put_protobuf(1, _pb_common(room_id=room_id, msg_id=11))
    pb.put_varint(2, gift_id)
    pb.put_varint(5, count)
    pb.put_protobuf(7, _pb_user(uid=22, unique_id="gifter", nickname="Gifter"))
    pb.put_protobuf(15, gift_info)
    return _pb_message("WebcastGiftMessage", pb.to_buf(), msg_id=11)


def _make_like_msg(count: int = 5, total: int = 50, room_id: int = 555) -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_protobuf(1, _pb_common(room_id=room_id, msg_id=12))
    pb.put_varint(2, count)
    pb.put_varint(3, total)
    pb.put_protobuf(5, _pb_user(uid=33, unique_id="liker", nickname="Liker"))
    return _pb_message("WebcastLikeMessage", pb.to_buf(), msg_id=12)


def _make_member_msg(member_count: int = 42, room_id: int = 555) -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_protobuf(1, _pb_common(room_id=room_id, msg_id=13))
    pb.put_protobuf(2, _pb_user(uid=44, unique_id="joiner", nickname="Joiner"))
    pb.put_varint(3, member_count)
    pb.put_varint(10, 1)
    pb.put_utf8(11, "joined")
    return _pb_message("WebcastMemberMessage", pb.to_buf(), msg_id=13)


def _make_room_stats_msg(total: int = 123, room_id: int = 555) -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_protobuf(1, _pb_common(room_id=room_id, msg_id=14))
    pb.put_varint(3, total)
    pb.put_utf8(4, str(total))
    pb.put_varint(7, total)
    return _pb_message("WebcastRoomUserSeqMessage", pb.to_buf(), msg_id=14)


# ---------------------------------------------------------------------------
# --help tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("script", "expected_snippet"),
    [
        ("shop_catalog_export.py", "--include-seller"),
        ("live_stream_monitor.py", "--replay"),
    ],
)
def test_examples_help_exits_zero(script: str, expected_snippet: str) -> None:
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    proc = subprocess.run(
        [sys.executable, str(ROOT / "examples" / script), "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0
    assert expected_snippet in proc.stdout


# ---------------------------------------------------------------------------
# shop_catalog_export.py tests
# ---------------------------------------------------------------------------


class _FakeShop:
    def __init__(
        self,
        *,
        pages: dict[int, dict[str, Any]] | None = None,
        details: dict[str, dict[str, Any] | Exception] | None = None,
        reviews: dict[str, dict[str, Any] | Exception] | None = None,
        sellers: dict[str, dict[str, Any] | Exception] | None = None,
    ) -> None:
        self.pages = pages or {}
        self.details = details or {}
        self.reviews = reviews or {}
        self.sellers = sellers or {}
        self.search_calls: list[dict[str, Any]] = []
        self.detail_calls: list[tuple[str, str | None]] = []
        self.review_calls: list[tuple[str, int, str | None]] = []
        self.seller_calls: list[tuple[str, str | None]] = []

    def search_products(
        self,
        keyword: str,
        *,
        cursor: int = 0,
        size: int = 20,
        sort_type: int = 0,
        region: str | None = None,
    ) -> dict[str, Any]:
        self.search_calls.append(
            {
                "keyword": keyword,
                "cursor": cursor,
                "size": size,
                "sort_type": sort_type,
                "region": region,
            }
        )
        return self.pages.get(cursor, {"data": {"products": [], "has_more": False}})

    def product_detail(self, product_id: str | int, *, region: str | None = None) -> dict[str, Any]:
        pid = str(product_id)
        self.detail_calls.append((pid, region))
        val = self.details[pid]
        if isinstance(val, Exception):
            raise val
        return val

    def product_reviews(
        self,
        product_id: str | int,
        *,
        cursor: int = 0,
        size: int = 20,
        sort_type: int = 1,
        filter_type: int = 0,
        region: str | None = None,
    ) -> dict[str, Any]:
        pid = str(product_id)
        self.review_calls.append((pid, size, region))
        val = self.reviews[pid]
        if isinstance(val, Exception):
            raise val
        return val

    def seller_info(self, seller_id: str | int, *, region: str | None = None) -> dict[str, Any]:
        sid = str(seller_id)
        self.seller_calls.append((sid, region))
        val = self.sellers[sid]
        if isinstance(val, Exception):
            raise val
        return val


class _FakeShopClient:
    def __init__(self, shop: _FakeShop) -> None:
        self.shop = shop
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_shop_dry_run_offline_redacts_proxy_and_writes_no_file(tmp_path: Path) -> None:
    out_file = tmp_path / "should_not_exist.csv"
    stdout = io.StringIO()
    stderr = io.StringIO()
    with (
        patch.dict(os.environ, CLEAN_ENV, clear=False),
        redirect_stdout(stdout),
        redirect_stderr(stderr),
    ):
        rc = shop_mod.main(
            [
                "wireless earbuds",
                "--region",
                "us",
                "--platform",
                "ios",
                "--limit",
                "15",
                "--include-detail",
                "--include-reviews",
                "--reviews-limit",
                "3",
                "--include-seller",
                "--format",
                "csv",
                "--output",
                str(out_file),
                "--proxy",
                "http://alice:supersecret@proxy.example:8080",
                "--dry-run",
            ]
        )

    assert rc == 0
    assert not out_file.exists()
    plan = json.loads(stdout.getvalue())
    assert plan["dry_run"] is True
    assert plan["keyword"] == "wireless earbuds"
    assert plan["region"] == "US"
    assert plan["region_shop_enabled"] is True
    assert plan["platform"] == "ios"
    assert plan["limit"] == 15
    assert plan["format"] == "csv"
    assert plan["enrichments"] == {
        "detail": True,
        "reviews": True,
        "reviews_limit": 3,
        "seller": True,
    }
    assert plan["proxy"] == "http://proxy.example:8080"
    assert "supersecret" not in stdout.getvalue()
    assert "supersecret" not in stderr.getvalue()


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["earbuds", "--keyword", "headphones"],
        ["earbuds", "--region", "USA"],
        ["earbuds", "--limit", "0"],
        ["earbuds", "--page-size", "101"],
        ["earbuds", "--reviews-limit", "0"],
        ["earbuds", "--timeout", "0"],
        ["earbuds"],  # missing API key when not --dry-run
    ],
)
def test_shop_validation_errors_return_2(argv: list[str]) -> None:
    with patch.dict(os.environ, CLEAN_ENV, clear=False), redirect_stderr(io.StringIO()):
        rc = shop_mod.main(argv)
    assert rc == 2


def test_shop_collect_pagination_dedupe_and_enrichment_jsonl(tmp_path: Path) -> None:
    shop = _FakeShop(
        pages={
            0: {
                "data": {
                    "products": [
                        {
                            "product_id": "101",
                            "title": "Earbuds A",
                            "seller_id": "S1",
                            "price": {"real_price": "19.99", "currency": "USD"},
                            "sold_count": 500,
                            "rating": 4.7,
                        },
                        {
                            "product_id": "102",
                            "title": "Earbuds B",
                            "seller_id": "S1",
                            "price": {"real_price": "29.99", "currency": "USD"},
                            "sold_count": 120,
                            "rating": 4.5,
                        },
                    ],
                    "has_more": True,
                    "cursor": 2,
                }
            },
            2: {
                "data": {
                    "products": [
                        # duplicate id should be skipped
                        {"product_id": "102", "title": "Earbuds B dup", "seller_id": "S1"},
                        {
                            "product_id": "103",
                            "title": "Earbuds C",
                            "seller_id": "S2",
                            "price": "39.99",
                            "currency": "USD",
                        },
                    ],
                    "has_more": False,
                }
            },
        },
        details={
            "101": {
                "data": {
                    "product_info": {
                        "product_id": "101",
                        "title": "Earbuds A Pro",
                        "seller_id": "S1",
                        "price": {"real_price": "21.99", "currency": "USD"},
                        "sold_count": 550,
                        "rate": 4.8,
                    }
                }
            },
            "102": ServerError("upstream 502"),
            "103": {"data": {"product_info": {"product_id": "103", "title": "Earbuds C Full"}}},
        },
        reviews={
            "101": {"data": {"reviews": [{"id": "r1", "text": "Great"}], "total": 10}},
            "102": {"data": {"reviews": [], "total": 0}},
            "103": ServerError("reviews unavailable"),
        },
        sellers={
            "S1": {
                "data": {
                    "seller_info": {
                        "seller_id": "S1",
                        "shop_name": "Audio Hub",
                        "shop_rating": 4.9,
                        "product_count": 40,
                        "sold_count": 9000,
                        "follower_count": 1200,
                    }
                }
            },
            "S2": {
                "data": {
                    "seller_info": {
                        "seller_id": "S2",
                        "shop_name": "Sound Studio",
                        "shop_rating": 4.6,
                    }
                }
            },
        },
    )
    fake_client = _FakeShopClient(shop)
    out_file = tmp_path / "catalog.jsonl"

    with (
        patch.dict(os.environ, {**CLEAN_ENV, "TIKTOKFLOW_API_KEY": "sk_test_key"}, clear=False),
        patch.object(shop_mod, "TikTokAPI", return_value=fake_client) as api_factory,
        redirect_stderr(io.StringIO()),
    ):
        rc = shop_mod.main(
            [
                "earbuds",
                "--region",
                "GB",
                "--platform",
                "ios",
                "--limit",
                "3",
                "--page-size",
                "2",
                "--include-detail",
                "--include-reviews",
                "--reviews-limit",
                "5",
                "--include-seller",
                "--no-raw",
                "--format",
                "jsonl",
                "--output",
                str(out_file),
            ]
        )

    assert rc == 0
    assert fake_client.closed is True
    assert api_factory.call_args.kwargs["platform"] == "ios"
    assert api_factory.call_args.kwargs["region"] == "GB"
    # Seller S1 cached across products 101 and 102
    assert [sid for sid, _ in shop.seller_calls] == ["S1", "S2"]

    rows = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert [r["product_id"] for r in rows] == ["101", "102", "103"]
    assert "raw" not in rows[0]
    assert rows[0]["title"] == "Earbuds A Pro"
    assert rows[0]["price"] == "21.99"
    assert rows[0]["seller_name"] == "Audio Hub"
    assert rows[0]["review_count"] == 1
    assert rows[0]["reviews_total"] == 10
    assert rows[0]["source"] == "detail"

    assert rows[1]["detail_error"] == "upstream 502"
    assert rows[1]["seller_name"] == "Audio Hub"
    assert rows[2]["reviews_error"] == "reviews unavailable"


def test_shop_csv_export_and_limit(tmp_path: Path) -> None:
    shop = _FakeShop(
        pages={
            0: {
                "data": {
                    "products": [
                        {
                            "product_id": "201",
                            "title": "Matcha Whisk",
                            "seller_id": "S9",
                            "price": {"real_price": "12.50", "currency": "USD"},
                            "sold_count": 77,
                            "rating": 4.9,
                        },
                        {
                            "product_id": "202",
                            "title": "Extra Ignored",
                            "seller_id": "S9",
                        },
                    ],
                    "has_more": True,
                    "cursor": 2,
                }
            }
        },
        reviews={"201": {"data": {"reviews": [{"id": "rv1", "rating": 5}], "total": 1}}},
        sellers={"S9": {"data": {"seller_info": {"seller_id": "S9", "shop_name": "Tea Lab"}}}},
    )
    fake_client = _FakeShopClient(shop)
    out_file = tmp_path / "out.csv"

    with (
        patch.dict(os.environ, {**CLEAN_ENV, "TIKTOKFLOW_API_KEY": "sk_test_key"}, clear=False),
        patch.object(shop_mod, "TikTokAPI", return_value=fake_client),
        redirect_stderr(io.StringIO()),
    ):
        rc = shop_mod.main(
            [
                "matcha",
                "--limit",
                "1",
                "--include-reviews",
                "--include-seller",
                "--format",
                "csv",
                "--output",
                str(out_file),
            ]
        )

    assert rc == 0
    with out_file.open("r", encoding="utf-8", newline="") as handle:
        reader = list(csv.DictReader(handle))
    assert len(reader) == 1
    assert reader[0]["product_id"] == "201"
    assert reader[0]["title"] == "Matcha Whisk"
    assert reader[0]["price"] == "12.50"
    assert reader[0]["seller_name"] == "Tea Lab"
    assert reader[0]["review_count"] == "1"
    assert json.loads(reader[0]["reviews"]) == [{"id": "rv1", "rating": 5}]


@pytest.mark.parametrize(
    ("exc", "expected_rc"),
    [
        (AuthError("bad key"), 3),
        (QuotaExceededError("quota hit", plan="free", limit=100, remaining=0), 4),
    ],
)
def test_shop_fatal_errors_exit_codes(exc: Exception, expected_rc: int) -> None:
    class _FailingShop:
        def search_products(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise exc

    fake_client = _FakeShopClient(_FailingShop())  # type: ignore[arg-type]
    with (
        patch.dict(os.environ, {**CLEAN_ENV, "TIKTOKFLOW_API_KEY": "sk_test_key"}, clear=False),
        patch.object(shop_mod, "TikTokAPI", return_value=fake_client),
        redirect_stderr(io.StringIO()),
    ):
        rc = shop_mod.main(["earbuds"])
    assert rc == expected_rc
    assert fake_client.closed is True


# ---------------------------------------------------------------------------
# live_stream_monitor.py tests
# ---------------------------------------------------------------------------


def _block_websockets_import(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def _guarded(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "websockets" or name.startswith("websockets."):
            raise AssertionError("websockets must not be imported in offline mode")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _guarded)


def test_live_dry_run_redacts_url_and_headers_without_websockets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _block_websockets_import(monkeypatch)
    out_file = tmp_path / "never_written.jsonl"
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        rc = live_mod.main(
            [
                "--room-id",
                "7412345678901234567",
                "--ws-url",
                "wss://ws.example.test/webcast/im/push/v2/?signature=TOP_SECRET_SIG",
                "--event-types",
                "chat,gift,room_stats",
                "--duration",
                "45",
                "--header",
                "Cookie: sessionid=SUPER_SECRET_COOKIE",
                "--output",
                str(out_file),
                "--dry-run",
            ]
        )

    assert rc == 0
    assert not out_file.exists()
    plan = json.loads(stdout.getvalue())
    assert plan["dry_run"] is True
    assert plan["mode"] == "live"
    assert plan["room_id"] == "7412345678901234567"
    assert plan["event_types"] == ["chat", "gift", "viewer_count"]
    assert plan["duration"] == 45.0
    assert plan["header_names"] == ["Cookie"]
    assert "TOP_SECRET_SIG" not in stdout.getvalue()
    assert "SUPER_SECRET_COOKIE" not in stdout.getvalue()
    assert "SUPER_SECRET_COOKIE" not in stderr.getvalue()


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--room-id", "123"],  # missing --ws-url
        ["--ws-url", "wss://ws.example.test/push/"],  # missing --room-id
        ["--room-id", "123", "--ws-url", "https://ws.example.test/push/"],  # wrong scheme
        ["--room-id", "123", "--ws-url", "wss://ws.example.test/push/", "--duration", "0"],
        ["--room-id", "123", "--ws-url", "wss://ws.example.test/push/", "--max-events", "0"],
        ["--room-id", "123", "--ws-url", "wss://ws.example.test/push/", "--header", "BadHeaderNoColon"],
        ["--replay", "/nonexistent/path/frames.b64"],
    ],
)
def test_live_validation_errors_return_2(argv: list[str]) -> None:
    with redirect_stderr(io.StringIO()):
        rc = live_mod.main(argv)
    assert rc == 2


def test_live_replay_base64_and_gzip_without_websockets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _block_websockets_import(monkeypatch)
    frame1 = _pb_push_frame([_make_chat_msg("hi chat"), _make_like_msg(count=4)], seq_id=1)
    frame2 = _pb_push_frame(
        [_make_gift_msg(gift_id=9, gift_name="Diamond", count=2), _make_room_stats_msg(total=321)],
        seq_id=2,
        compress_gzip=True,
    )
    frame3 = _pb_push_frame([_make_member_msg(member_count=55)], seq_id=3)

    replay_file = tmp_path / "frames.b64"
    replay_file.write_text(
        "\n".join(
            [
                "# captured sample frames",
                "",
                base64.b64encode(frame1).decode("ascii"),
                base64.b64encode(frame2).decode("ascii"),
                base64.b64encode(frame3).decode("ascii"),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "events.jsonl"

    with redirect_stderr(io.StringIO()):
        rc = live_mod.main(
            [
                "--replay",
                str(replay_file),
                "--room-id",
                "555",
                "--event-types",
                "chat,gift,room_stats",
                "--no-raw",
                "--output",
                str(out_file),
            ]
        )

    assert rc == 0
    events = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert [e["event_type"] for e in events] == ["chat", "gift", "viewer_count"]
    assert all(e["source"] == "replay" for e in events)
    assert all("raw" not in e for e in events)
    assert events[0]["text"] == "hi chat"
    assert events[1]["gift_id"] == 9
    assert events[1]["gift_count"] == 2
    assert events[2]["viewer_count"] == 321


def test_live_replay_raw_binary_and_max_events(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _block_websockets_import(monkeypatch)
    raw_frame = _pb_push_frame([_make_chat_msg("first"), _make_chat_msg("second")], seq_id=1)
    bin_file = tmp_path / "frame.bin"
    bin_file.write_bytes(raw_frame)

    stdout = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
        rc = live_mod.main(
            [
                "--replay",
                str(bin_file),
                "--max-events",
                "1",
            ]
        )

    assert rc == 0
    lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert len(lines) == 1
    assert lines[0]["event_type"] == "chat"
    assert lines[0]["text"] == "first"
    assert "raw" in lines[0]


def test_live_replay_invalid_base64_format_returns_1(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad.b64"
    bad_file.write_text("!!!not-base64!!!\n", encoding="utf-8")
    with redirect_stderr(io.StringIO()):
        rc = live_mod.main(
            [
                "--replay",
                str(bad_file),
                "--replay-format",
                "base64",
            ]
        )
    assert rc == 1


class _FakeWebSocket:
    def __init__(self, frames: list[bytes], *, hang: bool = False) -> None:
        self._frames = list(frames)
        self._hang = hang
        self.sent: list[bytes] = []
        self.closed = False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for frame in self._frames:
            yield frame
        if self._hang:
            await asyncio.sleep(60)

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def close(self) -> None:
        self.closed = True


def test_live_stream_mocked_async_client_and_duration(tmp_path: Path) -> None:
    frames = [
        _pb_push_frame([_make_chat_msg("live hello"), _make_member_msg(member_count=10)], seq_id=1),
        _pb_push_frame([_make_gift_msg(gift_id=7, gift_name="Rose", count=1)], seq_id=2),
        _pb_push_frame([_make_room_stats_msg(total=99)], seq_id=3),
    ]
    ws = _FakeWebSocket(frames, hang=False)

    async def _fake_connect(url: str, **kwargs: Any) -> _FakeWebSocket:
        return ws

    client = AsyncLiveStreamClient(ws_connect=_fake_connect, send_heartbeat=False, auto_ack=False)
    out_file = tmp_path / "live.jsonl"
    emitted, counts = asyncio.run(
        live_mod.stream_live_to_output(
            client,
            ws_url="wss://ws.example.test/push/",
            room_id="555",
            event_types={"chat", "gift", "viewer_count"},
            output_path=str(out_file),
            include_raw=True,
        )
    )
    assert emitted == 3
    assert dict(counts) == {"chat": 1, "gift": 1, "viewer_count": 1}
    records = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert [r["source"] for r in records] == ["live", "live", "live"]
    assert ws.closed is True

    # Duration timeout test with hanging socket
    hanging_ws = _FakeWebSocket([frames[0]], hang=True)

    async def _hang_connect(url: str, **kwargs: Any) -> _FakeWebSocket:
        return hanging_ws

    hanging_client = AsyncLiveStreamClient(ws_connect=_hang_connect, send_heartbeat=False, auto_ack=False)
    out_timeout = tmp_path / "timeout.jsonl"
    emitted2, counts2 = asyncio.run(
        live_mod.stream_live_to_output(
            hanging_client,
            ws_url="wss://ws.example.test/push/",
            room_id="555",
            duration=0.1,
            output_path=str(out_timeout),
        )
    )
    assert emitted2 == 2
    assert counts2["chat"] == 1
    assert counts2["member"] == 1
    assert hanging_ws.closed is True
