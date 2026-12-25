"""Offline unit tests for regional search host routing, RemoteWebSigner defaults, and pure-Python varint decoding."""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import tiktokflow
from tiktokflow.api.async_endpoints import AsyncSearchAPI
from tiktokflow.api.search import SearchAPI
from tiktokflow.core.constants import SEARCH_BASE, USDS_BASE
from tiktokflow.core.proto_decode import _decode_varint, decode_generic, decode_raw
from tiktokflow.core.region import resolve_search_base_url
from tiktokflow.errors import AuthError
from tiktokflow.web.signer import RemoteWebSigner


class TestRegionalSearchRouting(unittest.TestCase):
    def test_resolve_search_base_url_by_idc_and_region(self) -> None:
        self.assertEqual(resolve_search_base_url("eu-ttp"), "https://search16-normal-no1a.tiktokv.eu")
        self.assertEqual(resolve_search_base_url("", region="DE"), "https://search16-normal-no1a.tiktokv.eu")
        self.assertEqual(resolve_search_base_url("", region="PL"), "https://search16-normal-no1a.tiktokv.eu")
        self.assertEqual(resolve_search_base_url("alisg"), "https://search16-normal-c-alisg.tiktokv.com")
        self.assertEqual(resolve_search_base_url("", region="SG"), "https://search16-normal-c-alisg.tiktokv.com")
        self.assertEqual(resolve_search_base_url("maliva"), SEARCH_BASE)
        self.assertEqual(resolve_search_base_url("", region="US"), SEARCH_BASE)
        self.assertEqual(resolve_search_base_url(""), SEARCH_BASE)

    def test_sync_search_routes_eu_and_falls_back_on_auth_error(self) -> None:
        transport = MagicMock()
        transport.device = SimpleNamespace(store_idc="eu-ttp", region="DE")
        transport.proxy = "http://proxy.test:8080"
        transport.get.return_value = {"status_code": 0, "sug_list": [{"content": "cats"}]}

        api = SearchAPI(transport)
        res = api.suggestions("cats", count=5)
        self.assertEqual(res["status_code"], 0)
        self.assertEqual(
            transport.get.call_args.args[0],
            "https://search16-normal-no1a.tiktokv.eu/aweme/v1/search/sug/",
        )

        # Fallback from EU search host -> SEARCH_BASE on AuthError
        transport.get.reset_mock()
        transport.get.side_effect = [AuthError("403"), {"status_code": 0, "sug_list": []}]
        api.suggestions("cats", count=5)
        self.assertEqual(
            [c.args[0] for c in transport.get.call_args_list],
            [
                "https://search16-normal-no1a.tiktokv.eu/aweme/v1/search/sug/",
                f"{SEARCH_BASE}/aweme/v1/search/sug/",
            ],
        )

        # Fallback from SEARCH_BASE -> USDS_BASE for US device
        transport.device = SimpleNamespace(store_idc="maliva", region="US")
        transport.get.reset_mock()
        transport.get.side_effect = [AuthError("403"), {"status_code": 0, "sug_list": []}]
        api.suggestions("cats", count=5)
        self.assertEqual(
            [c.args[0] for c in transport.get.call_args_list],
            [
                f"{SEARCH_BASE}/aweme/v1/search/sug/",
                f"{USDS_BASE}/aweme/v1/search/sug/",
            ],
        )

    def test_sync_search_videos_forwards_proxy_to_web_fallback(self) -> None:
        transport = MagicMock()
        transport.device = SimpleNamespace(store_idc="eu-ttp", region="DE")
        transport.proxy = "http://proxy.test:8080"
        transport.get.return_value = {"_empty": True, "status_code": -1}

        api = SearchAPI(transport)
        with patch("tiktokflow.web.scraper._get_json", return_value={"item_list": [{"id": "1"}]}) as mock_get:
            res = api.videos("cats", count=3)
        self.assertEqual(res["_source"], "web_api")
        self.assertEqual(mock_get.call_args.kwargs["proxy"], "http://proxy.test:8080")

    def test_async_search_routes_eu_and_forwards_proxy(self) -> None:
        transport = MagicMock()
        transport.device = SimpleNamespace(store_idc="", region="DE")
        transport.proxy = "http://proxy.test:9090"
        transport.get = AsyncMock(return_value={"_empty": True, "status_code": -1})

        api = AsyncSearchAPI(transport)
        with patch("tiktokflow.web.scraper._get_json", return_value={"item_list": [{"id": "2"}]}) as mock_get:
            res = asyncio.run(api.videos("cats", count=3))
        self.assertEqual(
            transport.get.call_args.args[0],
            "https://search16-normal-no1a.tiktokv.eu/aweme/v1/search/item/",
        )
        self.assertEqual(res["_source"], "web_api")
        self.assertEqual(mock_get.call_args.kwargs["proxy"], "http://proxy.test:9090")


class TestRemoteWebSignerDefaults(unittest.TestCase):
    def test_default_endpoint_is_v1_web_sign_with_sdk_version_header(self) -> None:
        signer = RemoteWebSigner("https://sign.example.test", "sk_test")
        try:
            self.assertEqual(signer._endpoint, "/v1/web/sign")
            self.assertEqual(signer._client.headers.get("x-sdk-version"), tiktokflow.__version__)
        finally:
            signer.close()


class TestPurePythonVarintDecoder(unittest.TestCase):
    def test_decode_varint_and_raw_protobuf(self) -> None:
        # 150 encoded as varint = 0x96 0x01
        val, pos = _decode_varint(b"\x96\x01\xff", 0)
        self.assertEqual((val, pos), (150, 2))

        with self.assertRaises(ValueError):
            _decode_varint(b"\x80", 0)
        with self.assertRaises(ValueError):
            _decode_varint(b"\x80" * 12, 0)

        # Field 1 varint 150, Field 2 string "ok"
        wire = b"\x08\x96\x01\x12\x02ok"
        raw = decode_raw(wire)
        self.assertEqual(raw[1], [150])
        self.assertEqual(raw[2], ["ok"])
        gen = decode_generic(wire)
        self.assertEqual(gen["_raw"]["1"], [150])
        self.assertEqual(gen["_raw"]["2"], ["ok"])


if __name__ == "__main__":
    unittest.main()
