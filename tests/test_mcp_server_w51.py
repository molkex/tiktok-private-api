"""Offline unit tests for MCP server v0.8.6-0.8.9 tools (W51)."""
from __future__ import annotations

import gzip
import inspect
import json
import os
import sys
import types
import unittest
from typing import Any, get_type_hints
from unittest.mock import MagicMock, patch

from tiktokflow.api.live_ws import METHOD_CHAT, METHOD_LIKE
from tiktokflow.core.crypto.protobuf import ProtoBuf
from tiktokflow.errors import AuthError, InvalidRequest, QuotaExceededError, ServerError
from tiktokflow.mcp_server import (
    all_creator_posts,
    build_mcp_server,
    full_profile_with_posts,
    live_decode_frame,
    shop_product_detail,
    shop_product_reviews,
    shop_search_products,
    shop_seller_info,
)

SEC = "MS4wLjABAAAAw51example"
UPGRADE_URL = "https://t.me/tiktok_private_api_bot?start=upgrade"

EXPECTED_TOOLS = [
    "get_user",
    "get_video",
    "search_videos",
    "get_feed",
    "get_user_posts",
    "get_comments",
    "get_transcript",
    "get_trending",
    "get_music",
    "get_hashtag",
    "get_quota",
    "creator_posts",
    "managed_profile",
    "managed_comments",
    "managed_video_detail",
    "managed_transcript",
    "full_profile_with_posts",
    "all_creator_posts",
    "shop_search_products",
    "shop_product_detail",
    "shop_product_reviews",
    "shop_seller_info",
    "live_decode_frame",
    "direct_post_creator_info",
    "direct_post_status",
    "direct_post_publish",
]


def _pb_common(room_id: int = 740000123456, msg_id: int = 999) -> ProtoBuf:
    pb = ProtoBuf()
    pb.put_varint(2, msg_id)
    pb.put_varint(3, room_id)
    pb.put_varint(4, 1730000000)
    return pb


def _pb_user(uid: int = 12345, unique_id: str = "alice_tt", nickname: str = "Alice") -> ProtoBuf:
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


def _build_push_frame_bytes(
    *,
    seq_id: int = 7,
    log_id: int = 4242,
    compress_gzip: bool = False,
    payload_type: str = "msg",
    room_id: int = 1001,
    chat_text: str = "Hello MCP!",
    include_like: bool = True,
    need_ack: bool = True,
) -> bytes:
    messages: list[ProtoBuf] = []
    chat = ProtoBuf()
    chat.put_protobuf(1, _pb_common(room_id=room_id, msg_id=10))
    chat.put_protobuf(2, _pb_user(uid=101, unique_id="chatter", nickname="Chatter"))
    chat.put_utf8(3, chat_text)
    messages.append(_pb_message(METHOD_CHAT, chat.to_buf(), msg_id=10))

    if include_like:
        like = ProtoBuf()
        like.put_protobuf(1, _pb_common(room_id=room_id, msg_id=11))
        like.put_varint(2, 5)
        like.put_varint(3, 120)
        like.put_protobuf(5, _pb_user(uid=202, unique_id="liker", nickname="Liker"))
        messages.append(_pb_message(METHOD_LIKE, like.to_buf(), msg_id=11))

    resp = ProtoBuf()
    for msg in messages:
        resp.put_protobuf(1, msg)
    resp.put_utf8(2, "cur_42")
    resp.put_utf8(5, "ext_42")
    resp.put_varint(8, 10000)
    if need_ack:
        resp.put_varint(9, 1)

    payload = resp.to_buf()
    hdrs: dict[str, str] = {}
    if compress_gzip:
        payload = gzip.compress(payload)
        hdrs["compress_type"] = "gzip"

    frame = ProtoBuf()
    frame.put_varint(1, seq_id)
    frame.put_varint(2, log_id)
    for k, v in hdrs.items():
        kv = ProtoBuf()
        kv.put_utf8(1, k)
        kv.put_utf8(2, v)
        frame.put_protobuf(5, kv)
    frame.put_utf8(7, payload_type)
    frame.put_bytes(8, payload)
    return frame.to_buf()


def _build_hb_frame_bytes(seq_id: int = 3, log_id: int = 99) -> bytes:
    frame = ProtoBuf()
    frame.put_varint(1, seq_id)
    frame.put_varint(2, log_id)
    frame.put_utf8(7, "hb")
    frame.put_bytes(8, b"")
    return frame.to_buf()


def _mock_client() -> MagicMock:
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = None
    return client


def _mock_signer() -> MagicMock:
    signer = MagicMock()
    signer.__enter__.return_value = signer
    signer.__exit__.return_value = None
    return signer


class TestMCPRegistrationAndSchemas(unittest.TestCase):
    def test_build_mcp_server_registers_all_26_tools_in_order(self) -> None:
        registered: list[Any] = []

        class _FakeFastMCP:
            def __init__(self, name: str) -> None:
                self.name = name

            def tool(self):
                def _dec(fn):
                    registered.append(fn)
                    return fn
                return _dec

            def run(self, **kw):
                pass

        fastmcp_mod = types.ModuleType("mcp.server.fastmcp")
        fastmcp_mod.FastMCP = _FakeFastMCP  # type: ignore[attr-defined]
        server_mod = types.ModuleType("mcp.server")
        pkg_mod = types.ModuleType("mcp")
        with patch.dict(
            sys.modules,
            {"mcp": pkg_mod, "mcp.server": server_mod, "mcp.server.fastmcp": fastmcp_mod},
        ):
            srv = build_mcp_server(name="tiktokflow-test")

        self.assertEqual(srv.name, "tiktokflow-test")
        self.assertEqual([fn.__name__ for fn in registered], EXPECTED_TOOLS)

    def test_new_tool_signatures_and_type_hints(self) -> None:
        cases = [
            (
                full_profile_with_posts,
                ["identifier", "max_pages", "count", "max_items", "max_cursor", "raw_profile"],
                {"max_pages": 50, "count": 20, "max_items": None, "max_cursor": 0, "raw_profile": False},
                {"identifier": str, "max_pages": int | None, "count": int, "max_items": int | None, "max_cursor": int, "raw_profile": bool},
            ),
            (
                all_creator_posts,
                ["sec_user_id", "max_cursor", "count", "max_pages", "max_items"],
                {"max_cursor": 0, "count": 20, "max_pages": 50, "max_items": None},
                {"sec_user_id": str, "max_cursor": int, "count": int, "max_pages": int | None, "max_items": int | None},
            ),
            (
                shop_search_products,
                ["keyword", "cursor", "size", "sort_type", "platform", "region", "proxy"],
                {"cursor": 0, "size": 20, "sort_type": 0, "platform": "android", "region": "", "proxy": ""},
                {"keyword": str, "cursor": int, "size": int, "sort_type": int, "platform": str, "region": str, "proxy": str},
            ),
            (
                shop_product_detail,
                ["product_id", "source_type", "platform", "region", "proxy"],
                {"source_type": 0, "platform": "android", "region": "", "proxy": ""},
                {"product_id": str, "source_type": int, "platform": str, "region": str, "proxy": str},
            ),
            (
                shop_product_reviews,
                ["product_id", "cursor", "size", "sort_type", "filter_type", "platform", "region", "proxy"],
                {"cursor": 0, "size": 20, "sort_type": 1, "filter_type": 0, "platform": "android", "region": "", "proxy": ""},
                {"product_id": str, "cursor": int, "size": int, "sort_type": int, "filter_type": int, "platform": str, "region": str, "proxy": str},
            ),
            (
                shop_seller_info,
                ["seller_id", "platform", "region", "proxy"],
                {"platform": "android", "region": "", "proxy": ""},
                {"seller_id": str, "platform": str, "region": str, "proxy": str},
            ),
            (
                live_decode_frame,
                ["frame_hex", "room_id"],
                {"room_id": ""},
                {"frame_hex": str, "room_id": str},
            ),
        ]
        for fn, params, defaults, expected_hints in cases:
            with self.subTest(tool=fn.__name__):
                sig = inspect.signature(fn)
                self.assertEqual(list(sig.parameters), params)
                for pname, default in defaults.items():
                    self.assertEqual(sig.parameters[pname].default, default)
                hints = get_type_hints(fn)
                self.assertEqual(hints["return"], dict[str, Any])
                for pname, hint in expected_hints.items():
                    self.assertEqual(hints[pname], hint)

    def test_shop_and_live_docstrings_note_constraints(self) -> None:
        for fn in (shop_search_products, shop_product_detail, shop_product_reviews, shop_seller_info):
            doc = inspect.getdoc(fn) or ""
            with self.subTest(tool=fn.__name__):
                self.assertIn("Region-dependent", doc)
                self.assertIn("US", doc)
                self.assertIn("offline-verified", doc.lower())

        live_doc = inspect.getdoc(live_decode_frame) or ""
        self.assertIn("no API key", live_doc)
        self.assertIn("no network", live_doc)
        self.assertIn("PushFrame", live_doc)


class TestManagedPaginationMCP(unittest.TestCase):
    def test_full_profile_with_posts_forwards_args_and_handles_signer(self) -> None:
        expected = {
            "user": {"unique_id": "nasa", "sec_uid": SEC},
            "sec_user_id": SEC,
            "posts": [{"aweme_id": "1"}, {"aweme_id": "2"}],
            "post_count": 2,
            "pages_fetched": 1,
            "has_more": False,
            "next_cursor": 0,
            "cost": 3,
        }
        with patch("tiktokflow.mcp_server.fetch_full_profile", return_value=expected) as fetch:
            res = full_profile_with_posts(
                "@nasa",
                max_pages=5,
                count=15,
                max_items=10,
                max_cursor=100,
                raw_profile=True,
            )
        self.assertEqual(res, expected)
        fetch.assert_called_once_with(
            "@nasa",
            max_pages=5,
            count=15,
            max_items=10,
            max_cursor=100,
            raw_profile=True,
        )

        signer = _mock_signer()
        signer.full_profile_with_posts.return_value = expected
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            res2 = full_profile_with_posts(SEC, max_pages=2, count=10)
        self.assertEqual(res2, expected)
        signer.full_profile_with_posts.assert_called_once_with(
            SEC,
            max_pages=2,
            count=10,
            max_items=None,
            max_cursor=0,
            raw_profile=False,
        )

    def test_full_profile_with_posts_error_payloads(self) -> None:
        quota = QuotaExceededError(
            "quota exhausted",
            plan="free",
            limit=2500,
            remaining=0,
            reset_at="1798761600",
            upgrade_url=UPGRADE_URL,
            code="quota_exceeded",
            http_status=402,
        )
        with patch("tiktokflow.mcp_server.fetch_full_profile", side_effect=quota):
            res = full_profile_with_posts("@nasa")
        self.assertEqual(res["error"], "QuotaExceededError")
        self.assertEqual(res["upgrade_url"], UPGRADE_URL)

        with patch("tiktokflow.mcp_server.fetch_full_profile", side_effect=InvalidRequest("bad args")):
            res2 = full_profile_with_posts("")
        self.assertEqual(res2["error"], "InvalidRequest")

        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": ""}, clear=False):
            res3 = full_profile_with_posts("@nasa")
        self.assertEqual(res3["error"], "AuthError")
        self.assertEqual(res3["http_status"], 401)

    def test_all_creator_posts_forwards_args_and_handles_signer(self) -> None:
        expected = {
            "identifier": SEC,
            "aweme_list": [{"aweme_id": "10"}],
            "post_count": 1,
        }
        with patch("tiktokflow.mcp_server.fetch_all_creator_posts", return_value=expected) as fetch:
            res = all_creator_posts(SEC, max_cursor=50, count=30, max_pages=3, max_items=25)
        self.assertEqual(res, expected)
        fetch.assert_called_once_with(
            SEC,
            max_cursor=50,
            count=30,
            max_pages=3,
            max_items=25,
        )

        signer = _mock_signer()
        signer.all_creator_posts.return_value = [{"aweme_id": "10"}]
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            res2 = all_creator_posts("@nasa", max_pages=4, max_items=20)
        self.assertEqual(res2["identifier"], "@nasa")
        self.assertEqual(res2["post_count"], 1)
        signer.all_creator_posts.assert_called_once_with(
            "@nasa",
            max_pages=4,
            count=20,
            max_items=20,
            max_cursor=0,
        )

    def test_all_creator_posts_error_payloads(self) -> None:
        err = ServerError("signing server down", http_status=503)
        with patch("tiktokflow.mcp_server.fetch_all_creator_posts", side_effect=err):
            res = all_creator_posts(SEC)
        self.assertEqual(res["error"], "ServerError")
        self.assertEqual(res["http_status"], 503)

        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": ""}, clear=False):
            res2 = all_creator_posts(SEC)
        self.assertEqual(res2["error"], "AuthError")


class TestShopMCP(unittest.TestCase):
    def test_shop_tools_delegate_to_client_shop(self) -> None:
        client = _mock_client()
        client.shop.search_products.return_value = {"data": {"products": [{"product_id": "p1"}]}}
        client.shop.product_detail.return_value = {"data": {"product_info": {"product_id": "p1"}}}
        client.shop.product_reviews.return_value = {"data": {"reviews": [{"review_id": "r1"}]}}
        client.shop.seller_info.return_value = {"data": {"seller_info": {"seller_id": "s1"}}}

        with patch("tiktokflow.mcp_server._open_client", return_value=client) as open_cli:
            r_search = shop_search_products(
                "shoes", cursor=10, size=15, sort_type=2, platform="ios", region="US", proxy="http://p:8080",
            )
            r_detail = shop_product_detail("p1", source_type=1, platform="android", region="GB")
            r_reviews = shop_product_reviews("p1", cursor=5, size=10, sort_type=2, filter_type=1, region="US")
            r_seller = shop_seller_info("s1")

        self.assertEqual(r_search["data"]["products"][0]["product_id"], "p1")
        self.assertEqual(r_detail["data"]["product_info"]["product_id"], "p1")
        self.assertEqual(r_reviews["data"]["reviews"][0]["review_id"], "r1")
        self.assertEqual(r_seller["data"]["seller_info"]["seller_id"], "s1")

        self.assertEqual(open_cli.call_count, 4)
        self.assertEqual(
            open_cli.call_args_list[0].kwargs,
            {"platform": "ios", "region": "US", "proxy": "http://p:8080"},
        )
        client.shop.search_products.assert_called_once_with(
            keyword="shoes", cursor=10, size=15, sort_type=2, region="US",
        )
        client.shop.product_detail.assert_called_once_with(
            product_id="p1", source_type=1, region="GB",
        )
        client.shop.product_reviews.assert_called_once_with(
            product_id="p1", cursor=5, size=10, sort_type=2, filter_type=1, region="US",
        )
        client.shop.seller_info.assert_called_once_with(
            seller_id="s1", region=None,
        )

    def test_shop_falls_back_to_shop_api_when_client_lacks_shop_attr(self) -> None:
        class _BareClient:
            def __init__(self) -> None:
                self.transport = MagicMock()
                self.transport.device = types.SimpleNamespace(region="US")
                self.transport.get.return_value = {"data": {"seller_info": {"seller_id": "999"}}}

            def __enter__(self) -> "_BareClient":
                return self

            def __exit__(self, *args: object) -> None:
                pass

        bare = _BareClient()
        with patch("tiktokflow.mcp_server._open_client", return_value=bare):
            res = shop_seller_info("999", region="US")
        self.assertEqual(res["data"]["seller_info"]["seller_id"], "999")
        bare.transport.get.assert_called_once()

    def test_shop_rejects_web_platform_and_maps_validation_and_tiktok_errors(self) -> None:
        with patch("tiktokflow.mcp_server._open_client") as open_cli:
            for fn, args in (
                (shop_search_products, ("shoes",)),
                (shop_product_detail, ("p1",)),
                (shop_product_reviews, ("p1",)),
                (shop_seller_info, ("s1",)),
            ):
                res = fn(*args, platform="web")
                self.assertEqual(res["error"], "InvalidRequest")
                self.assertIn("android", res["message"])
            open_cli.assert_not_called()

        client = _mock_client()
        client.shop.search_products.side_effect = ValueError("keyword must not be empty")
        with patch("tiktokflow.mcp_server._open_client", return_value=client):
            res_val = shop_search_products("   ")
        self.assertEqual(res_val["error"], "InvalidRequest")
        self.assertIn("keyword", res_val["message"])

        client.shop.product_detail.side_effect = AuthError("unauthorized", http_status=401)
        with patch("tiktokflow.mcp_server._open_client", return_value=client):
            res_auth = shop_product_detail("p1")
        self.assertEqual(res_auth["error"], "AuthError")
        self.assertEqual(res_auth["http_status"], 401)


class TestLiveDecodeFrameMCP(unittest.TestCase):
    def test_live_decode_frame_offline_raw_and_gzip_no_api_key(self) -> None:
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": ""}, clear=False):
            raw_bytes = _build_push_frame_bytes(compress_gzip=False, room_id=5555, chat_text="Hi raw")
            res = live_decode_frame(raw_bytes.hex())
            self.assertEqual(res["frame"]["seq_id"], 7)
            self.assertEqual(res["frame"]["log_id"], 4242)
            self.assertEqual(res["frame"]["payload_type"], "msg")
            self.assertEqual(res["response"]["cursor"], "cur_42")
            self.assertTrue(res["response"]["need_ack"])
            self.assertEqual(res["response"]["message_count"], 2)
            self.assertEqual(len(res["events"]), 2)
            self.assertEqual(res["events"][0]["event_type"], "chat")
            self.assertEqual(res["events"][0]["text"], "Hi raw")
            self.assertEqual(res["events"][0]["room_id"], "5555")
            self.assertEqual(res["events"][1]["event_type"], "like")
            self.assertEqual(res["events"][1]["like_count"], 5)
            # Ensure output is strictly JSON-serializable.
            json.dumps(res)

            gz_bytes = _build_push_frame_bytes(compress_gzip=True, room_id=0, chat_text="Hi gzip")
            spaced = "0x" + " ".join(gz_bytes.hex()[i:i + 4] for i in range(0, len(gz_bytes.hex()), 4))
            res_gz = live_decode_frame(spaced, room_id="fallback_room")
            self.assertEqual(res_gz["frame"]["headers"]["compress_type"], "gzip")
            self.assertEqual(res_gz["events"][0]["text"], "Hi gzip")
            self.assertEqual(res_gz["events"][0]["room_id"], "fallback_room")

    def test_live_decode_frame_heartbeat_returns_null_response_and_no_events(self) -> None:
        hb = _build_hb_frame_bytes()
        res = live_decode_frame(hb.hex())
        self.assertEqual(res["frame"]["payload_type"], "hb")
        self.assertIsNone(res["response"])
        self.assertEqual(res["events"], [])

    def test_live_decode_frame_never_reads_stdin_and_handles_invalid_inputs(self) -> None:
        with patch("sys.stdin") as mock_stdin:
            mock_stdin.read.side_effect = AssertionError("stdin must not be read")
            for bad, expected_substr in (
                ("", "Empty PushFrame"),
                ("   \n\t ", "Empty PushFrame"),
                ("-", "Invalid hex"),
                ("0xZZZZ", "Invalid hex"),
                ("123", "Invalid hex"),
            ):
                with self.subTest(bad=bad):
                    res = live_decode_frame(bad)
                    self.assertEqual(res["error"], "InvalidRequest")
                    self.assertIn(expected_substr, res["message"])
            mock_stdin.read.assert_not_called()

        res_non_str = live_decode_frame(12345)  # type: ignore[arg-type]
        self.assertEqual(res_non_str["error"], "InvalidRequest")
        self.assertIn("hex string", res_non_str["message"])

        # Corrupt protobuf wire data (truncated varint/length-delimited)
        res_bad_pb = live_decode_frame("ff")
        self.assertEqual(res_bad_pb["error"], "InvalidRequest")


if __name__ == "__main__":
    unittest.main()
