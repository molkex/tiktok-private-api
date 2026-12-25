"""Offline tests for W68 iOS 48.3.0 live-capture wire parity (search stream, params, headers)."""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from tiktokflow.android.device import Device
from tiktokflow.api.async_endpoints import AsyncSearchAPI
from tiktokflow.api.feed import FeedAPI
from tiktokflow.api.search import SearchAPI
from tiktokflow.errors import AuthError, ServerError
from tiktokflow.ios.device import IOSDevice
from tiktokflow.transport.base import MobileTransport, _device_common_params

LIVE_483_COMMON_ORDER = [
    "version_code", "language", "app_name", "app_version", "op_region",
    "carrier_region", "residence", "channel", "mcc_mnc", "tz_offset",
    "device_id", "account_region", "sys_region", "aid", "locale",
    "screen_width", "uoo", "openudid", "cdid", "os_api", "idfv", "ac",
    "os_version", "app_language", "content_language", "tz_name",
    "current_region", "device_platform", "build_number", "device_type",
    "iid", "idfa",
]
LIVE_483_SEARCH_OMIT = {"openudid", "cdid", "idfv", "idfa"}
LEGACY_ONLY_COMMON = {
    "os", "ssmix", "_rticket", "resolution", "dpi", "device_brand", "is_pad",
    "app_type", "region", "carrier_region1", "ts", "cronet_version",
    "ttnet_version", "last_install_time",
}


def _ios483_ru(**kwargs):
    defaults = dict(
        device_type="iPhone9,4",
        os_version="15.8.8",
        app_version="48.3.0",
        region="RU",
        language="ru",
        sys_region="PL",
    )
    defaults.update(kwargs)
    return IOSDevice(**defaults)


class _FakeSyncTransport:
    def __init__(self, device, *, post_results=None, get_results=None):
        self.device = device
        self.proxy = None
        self.calls: list[tuple[str, str, dict, dict]] = []
        self._post_results = list(post_results or [{"data": [{"type": 1}]}])
        self._get_results = list(get_results or [{"data": [{"legacy": True}]}])

    def post(self, url, *, data=None, headers=None, **kwargs):
        call_kwargs = {"headers": dict(headers or {}), **kwargs}
        self.calls.append(("POST", url, dict(data or {}), call_kwargs))
        result = self._post_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def get(self, url, *, params=None, **kwargs):
        call_kwargs = {"headers": dict(kwargs.get("headers") or {}), **kwargs}
        self.calls.append(("GET", url, dict(params or {}), call_kwargs))
        result = self._get_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class _FakeAsyncTransport(_FakeSyncTransport):
    async def post(self, url, *, data=None, headers=None, **kwargs):
        call_kwargs = {"headers": dict(headers or {}), **kwargs}
        self.calls.append(("POST", url, dict(data or {}), call_kwargs))
        result = self._post_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def get(self, url, *, params=None, **kwargs):
        call_kwargs = {"headers": dict(kwargs.get("headers") or {}), **kwargs}
        self.calls.append(("GET", url, dict(params or {}), call_kwargs))
        result = self._get_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class TestIOS483CommonParams(unittest.TestCase):
    def test_live_483_common_block_has_exact_32_keys_and_live_values(self) -> None:
        dev = _ios483_ru(store_country_code="RU")
        params = dev.common_params()
        self.assertEqual(list(params.keys()), LIVE_483_COMMON_ORDER)
        self.assertEqual(len(params), 32)
        self.assertTrue(LEGACY_ONLY_COMMON.isdisjoint(params.keys()))
        self.assertEqual(params["language"], "ru")
        self.assertEqual(params["app_language"], "ru")
        self.assertEqual(params["content_language"], "ru,uk")
        self.assertEqual(params["account_region"], "ru")
        self.assertEqual(params["sys_region"], "PL")
        self.assertEqual(params["op_region"], "RU")
        self.assertEqual(params["residence"], "RU")
        self.assertEqual(params["current_region"], "RU")
        self.assertEqual(params["carrier_region"], "")
        self.assertEqual(params["mcc_mnc"], "")
        self.assertEqual(params["screen_width"], "1242")
        self.assertEqual(params["os_api"], "18")
        self.assertEqual(params["device_platform"], "iphone")
        self.assertEqual(params["build_number"], "483034")

    def test_search_stream_variant_has_28_keys_without_device_ids(self) -> None:
        dev = _ios483_ru()
        params = dev.common_params(variant="search_stream")
        self.assertEqual(len(params), 28)
        self.assertTrue(LIVE_483_SEARCH_OMIT.isdisjoint(params.keys()))
        expected = [k for k in LIVE_483_COMMON_ORDER if k not in LIVE_483_SEARCH_OMIT]
        self.assertEqual(list(params.keys()), expected)

    def test_other_regions_do_not_inherit_ru_content_language_or_break_keys(self) -> None:
        dev = IOSDevice(
            device_type="iPhone15,2",
            os_version="18.1",
            app_version="48.3.0",
            region="DE",
            language="de",
        )
        params = dev.common_params()
        self.assertEqual(list(params.keys()), LIVE_483_COMMON_ORDER)
        self.assertEqual(params["content_language"], "de")
        self.assertEqual(params["account_region"], "de")
        self.assertEqual(params["language"], "de")

        explicit = _ios483_ru(content_language="ru,en")
        self.assertEqual(explicit.common_params()["content_language"], "ru,en")

        explicit_carrier = _ios483_ru(carrier_region="RU", mcc_mnc="25001")
        self.assertEqual(explicit_carrier.common_params()["carrier_region"], "RU")
        self.assertEqual(explicit_carrier.common_params()["mcc_mnc"], "25001")

    def test_legacy_480_common_params_unchanged(self) -> None:
        dev = IOSDevice(app_version="48.0.0", region="RU", language="ru")
        params = dev.common_params()
        self.assertIn("os", params)
        self.assertIn("ssmix", params)
        self.assertIn("region", params)
        self.assertIn("cronet_version", params)
        self.assertIn("ttnet_version", params)
        self.assertIn("last_install_time", params)
        self.assertEqual(params["content_language"], "ru")
        self.assertGreater(len(params), 32)

    def test_android_common_params_not_affected(self) -> None:
        dev = Device(region="RU")
        params = dev.common_params()
        self.assertNotIn("content_language", params)
        self.assertEqual(params["device_platform"], "android")


class TestIOS483Headers(unittest.TestCase):
    def test_live_483_headers_include_new_and_omit_unobserved(self) -> None:
        dev = _ios483_ru(session_id="sid_live", token="xtt_live", store_country_code="RU")
        dev.import_cookies("sessionid=sid_live; store-country-code=ru; store-idc=alisg")
        hdrs = dev.headers(method="POST")
        lower = {k.lower(): v for k, v in hdrs.items()}

        self.assertEqual(lower["x-vc-bdturing-sdk-version"], "2.4.5")
        self.assertEqual(lower["x-tt-pba-encode"], "4020")
        self.assertEqual(lower["rpc-persist-pns-region-1"], "RU|2017370|524894")
        self.assertEqual(lower["rpc-persist-pns-region-2"], "RU|2017370|524894")
        self.assertEqual(lower["rpc-persist-pns-region-3"], "RU|2017370|524894")
        self.assertEqual(lower["x-tt-request-tag"], "n=0")
        self.assertEqual(lower["pns-att-enable"], "")
        self.assertEqual(lower["x-ttnet-request-api-type"], "request_api_type_json")
        self.assertTrue(lower["tt-request-time"].isdigit())
        self.assertEqual(len(lower["tt-request-time"]), 13)
        self.assertEqual(lower["x-ss-cookie"], lower["cookie"])
        self.assertEqual(lower["cookie"], dev.cookie_string())
        self.assertEqual(lower["x-metasec-event-source"], "native")
        self.assertEqual(lower["x-metasec-tspk-non-native"], "1")
        self.assertEqual(lower["x-metasec-tspk-original-url"], "")
        self.assertTrue(lower["x-metasec-tspk-task-id"].isdigit())
        self.assertEqual(lower["content-type"], "application/x-www-form-urlencoded")
        self.assertEqual(lower["x-tt-token"], "xtt_live")

        for gone in (
            "x-ss-req-ticket", "x-ss-dp", "x-bd-kmsv", "x-tt-trace-id",
            "x-tt-store-region", "x-tt-store-region-src", "x-tt-dm-status",
            "accept-encoding", "rpc-persist-pyxis-policy-v-tnc",
        ):
            self.assertNotIn(gone, lower)

    def test_non_ru_483_headers_pns_and_no_cookie_duplicate_when_empty(self) -> None:
        dev = IOSDevice(app_version="48.3.0", region="DE", language="de")
        dev.cookie_string = lambda: ""
        hdrs = dev.headers()
        self.assertEqual(hdrs["rpc-persist-pns-region-1"], "DE|2921044")
        self.assertNotIn("X-SS-Cookie", hdrs)

    def test_legacy_480_ios_headers_keep_old_set(self) -> None:
        dev = IOSDevice(app_version="48.0.0", region="PL", language="pl", session_id="sid")
        hdrs = dev.headers()
        lower = {k.lower() for k in hdrs}
        self.assertEqual(hdrs["x-tt-pba-encode"], "0020")
        self.assertEqual(hdrs["x-vc-bdturing-sdk-version"], "2.4.4")
        self.assertEqual(hdrs["x-tt-request-tag"], "n=0;s=0")
        self.assertEqual(hdrs["pns-att-enable"], "0")
        for old in ("x-ss-req-ticket", "x-ss-dp", "x-bd-kmsv", "x-tt-trace-id",
                    "x-tt-store-region", "x-tt-store-region-src", "x-tt-dm-status"):
            self.assertIn(old, lower)
        self.assertNotIn("tt-request-time", lower)
        self.assertNotIn("x-ss-cookie", lower)

    def test_cookie_fallback_adds_live_logged_in_names(self) -> None:
        dev = _ios483_ru(
            store_country_code="RU",
            install_id="7312345678901234567",
            buyer_token="buyer",
            passport_csrf_token="csrf1",
            passport_csrf_token_default="csrf1",
            tt_session_tlb_tag="tag1",
        )
        ck = dev.cookie_string()
        for name in (
            "BUYER_TOKEN=buyer",
            "passport_csrf_token=csrf1",
            "passport_csrf_token_default=csrf1",
            "tt_session_tlb_tag=tag1",
        ):
            self.assertIn(name, ck)


class TestSearchStreamEndpoint(unittest.TestCase):
    def test_sync_general_auto_uses_stream_post_on_483(self) -> None:
        dev = _ios483_ru()
        tr = _FakeSyncTransport(dev, post_results=[{"data": [{"id": "1"}]}])
        res = SearchAPI(tr).general("coffee", offset=0, count=10)
        self.assertEqual(res, {"data": [{"id": "1"}]})
        self.assertEqual(len(tr.calls), 1)
        method, url = tr.calls[0][0], tr.calls[0][1]
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith("/aweme/v2/search/general/stream/"))
        data, kwargs = tr.calls[0][2], tr.calls[0][3]
        self.assertEqual(data["keyword"], "coffee")
        self.assertEqual(data["offset"], 0)
        self.assertEqual(data["count"], 10)
        self.assertEqual(data["search_source"], "unknown")
        self.assertTrue(data["search_session_id"].isdigit())
        self.assertEqual(data["query_correct_type"], 1)
        self.assertEqual(data["is_filter_search"], 0)
        self.assertEqual(kwargs["common_variant"], "search_stream")
        self.assertEqual(kwargs["headers"]["x-ttnet-request-api-type"], "request_api_type_stream")
        self.assertEqual(kwargs["headers"]["x-metasec-event-source"], "native")
        self.assertEqual(kwargs["headers"]["pns-att-enable"], "")

    def test_sync_general_stream_falls_back_to_legacy_get(self) -> None:
        dev = _ios483_ru()
        tr = _FakeSyncTransport(
            dev,
            post_results=[ServerError("403"), ServerError("403")],
            get_results=[{"data": [{"legacy": True}]}],
        )
        res = SearchAPI(tr).general("coffee", endpoint="auto", fallback=True)
        self.assertEqual(res, {"data": [{"legacy": True}]})
        self.assertEqual([c[0] for c in tr.calls], ["POST", "POST", "GET"])
        self.assertTrue(tr.calls[2][1].endswith("/aweme/v1/general/search/single/"))
        self.assertEqual(tr.calls[2][2]["search_source"], "normal_search")

    def test_sync_general_stream_explicit_and_no_fallback(self) -> None:
        dev = _ios483_ru()
        tr = _FakeSyncTransport(dev, post_results=[AuthError("403"), AuthError("403")])
        with self.assertRaises(AuthError):
            SearchAPI(tr).general("coffee", endpoint="stream", fallback=False)
        self.assertEqual([c[0] for c in tr.calls], ["POST", "POST"])

        tr_stream = _FakeSyncTransport(dev, post_results=[{"data": ["s"]}])
        dev_old = IOSDevice(app_version="48.0.0", region="RU")
        tr_old = _FakeSyncTransport(dev_old, get_results=[{"data": ["legacy"]}])
        self.assertEqual(SearchAPI(tr_old).general("coffee"), {"data": ["legacy"]})
        self.assertEqual([c[0] for c in tr_old.calls], ["GET"])
        self.assertEqual(
            SearchAPI(tr_stream).general("coffee", endpoint="stream"),
            {"data": ["s"]},
        )

    def test_stream_host_falls_back_on_auth_error(self) -> None:
        dev = _ios483_ru(store_idc="alisg")
        tr = _FakeSyncTransport(
            dev,
            post_results=[AuthError("403"), {"data": ["fallback-host"]}],
        )
        res = SearchAPI(tr).general("coffee")
        self.assertEqual(res, {"data": ["fallback-host"]})
        self.assertEqual(len(tr.calls), 2)
        self.assertTrue(tr.calls[0][1].startswith("https://search16-normal-c-alisg.tiktokv.com"))
        self.assertTrue(tr.calls[1][1].startswith("https://search.tiktokv.com"))

    def test_async_general_stream_post_and_fallback(self) -> None:
        dev = _ios483_ru()
        tr = _FakeAsyncTransport(dev, post_results=[{"data": ["async-stream"]}])
        res = asyncio.run(AsyncSearchAPI(tr).general("coffee"))
        self.assertEqual(res, {"data": ["async-stream"]})
        self.assertEqual(tr.calls[0][0], "POST")
        self.assertTrue(tr.calls[0][1].endswith("/aweme/v2/search/general/stream/"))
        self.assertEqual(tr.calls[0][3]["common_variant"], "search_stream")

        tr_fb = _FakeAsyncTransport(
            dev,
            post_results=[ServerError("500"), ServerError("500")],
            get_results=[{"data": ["async-legacy"]}],
        )
        res2 = asyncio.run(AsyncSearchAPI(tr_fb).general("coffee"))
        self.assertEqual(res2, {"data": ["async-legacy"]})
        self.assertEqual([c[0] for c in tr_fb.calls], ["POST", "POST", "GET"])

    def test_async_general_stream_direct_method(self) -> None:
        dev = _ios483_ru()
        tr = _FakeAsyncTransport(dev, post_results=[{"data": ["direct"]}])
        res = asyncio.run(
            AsyncSearchAPI(tr).general_stream(
                "coffee", search_session_id="1234567890123456789",
            )
        )
        self.assertEqual(res, {"data": ["direct"]})
        self.assertEqual(tr.calls[0][2]["search_session_id"], "1234567890123456789")


class TestTransportCommonVariant(unittest.TestCase):
    def test_device_common_params_helper_uses_search_variant_only_when_supported(self) -> None:
        dev = _ios483_ru()
        variant = _device_common_params(dev, "search_stream")
        self.assertEqual(len(variant), 28)
        self.assertEqual(len(_device_common_params(dev)), 32)

        plain = SimpleNamespace(common_params=lambda: {"aid": "1233"})
        self.assertEqual(_device_common_params(plain, "search_stream"), {"aid": "1233"})

    def test_mobile_transport_query_uses_28_key_search_variant(self) -> None:
        dev = _ios483_ru(store_country_code="RU")
        tr = MobileTransport(dev, signer=object(), base_url="https://search.tiktokv.com")
        tr._sign_and_guard = lambda **kwargs: ({}, 0)
        captured = {}

        def _fake_read(method, url, hdrs, body, json_data=None):
            captured["url"] = url
            return SimpleNamespace(
                status_code=200,
                content=b'{"status_code":0,"data":[]}',
                headers={"content-type": "application/json"},
            )

        tr._cffi_read = _fake_read
        res = tr.post(
            "/aweme/v2/search/general/stream/",
            data={"keyword": "coffee"},
            headers={"x-ttnet-request-api-type": "request_api_type_stream"},
            common_variant="search_stream",
        )
        self.assertEqual(res["status_code"], 0)
        qs = parse_qs(urlparse(captured["url"]).query, keep_blank_values=True)
        self.assertEqual(len(qs), 28)
        self.assertNotIn("openudid", qs)
        self.assertNotIn("cdid", qs)
        self.assertNotIn("idfv", qs)
        self.assertNotIn("idfa", qs)
        self.assertEqual(qs["content_language"], ["ru,uk"])
        self.assertEqual(qs["account_region"], ["ru"])

    def test_feed_483_adds_binary_api_type_header(self) -> None:
        dev = _ios483_ru()
        tr = _FakeSyncTransport(dev)
        FeedAPI(tr).for_you(count=6, pull_type=8)
        self.assertEqual(
            tr.calls[0][3]["headers"]["x-ttnet-request-api-type"],
            "request_api_type_binary",
        )


if __name__ == "__main__":
    unittest.main()
