"""Offline unit tests for ShopAPI and AsyncShopAPI."""
from __future__ import annotations

import asyncio
import inspect
import json
import unittest
from types import SimpleNamespace
from typing import Any

from tiktokflow.android.async_client import AsyncAndroidClient
from tiktokflow.android.client import AndroidClient
from tiktokflow.android.device import Device
from tiktokflow.api import AsyncShopAPI, ShopAPI
from tiktokflow.api.shop import (
    PRODUCT_DETAIL_PATH,
    PRODUCT_REVIEWS_PATH,
    SEARCH_PRODUCTS_PATH,
    SELLER_INFO_PATH,
    SELLER_PRODUCTS_PATH,
    SHOP_ENABLED_REGIONS,
    parse_product_detail,
    parse_product_list,
    parse_review_list,
    parse_seller_info,
)
from tiktokflow.core.constants import SEARCH_BASE, USDS_BASE
from tiktokflow.errors import AuthError, InvalidRequest, ServerError
from tiktokflow.ios.async_client import AsyncIOSClient
from tiktokflow.ios.client import IOSClient
from tiktokflow.ios.device import IOSDevice


class _DummySigner:
    def sign(self, **kwargs: Any) -> tuple[dict[str, str], int]:
        return ({}, 0)


class _FakeSyncTransport:
    def __init__(
        self,
        *,
        region: str = "",
        responses: list[Any] | None = None,
    ) -> None:
        self.device = SimpleNamespace(region=region)
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses or [])

    def _next(self) -> Any:
        if not self._responses:
            return {"status_code": 0, "data": {}}
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def get(self, path: str, **kwargs: Any) -> Any:
        self.calls.append({"method": "GET", "path": path, **kwargs})
        return self._next()

    def post(self, path: str, **kwargs: Any) -> Any:
        self.calls.append({"method": "POST", "path": path, **kwargs})
        return self._next()


class _FakeAsyncTransport:
    def __init__(
        self,
        *,
        region: str = "",
        responses: list[Any] | None = None,
    ) -> None:
        self.device = SimpleNamespace(region=region)
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses or [])

    def _next(self) -> Any:
        if not self._responses:
            return {"status_code": 0, "data": {}}
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def get(self, path: str, **kwargs: Any) -> Any:
        self.calls.append({"method": "GET", "path": path, **kwargs})
        return self._next()

    async def post(self, path: str, **kwargs: Any) -> Any:
        self.calls.append({"method": "POST", "path": path, **kwargs})
        return self._next()


class TestShopAPIPairingAndWiring(unittest.TestCase):
    def test_sync_and_async_signature_parity(self) -> None:
        sync_methods = {
            name: inspect.signature(member)
            for name, member in inspect.getmembers(ShopAPI, predicate=inspect.isfunction)
            if not name.startswith("_")
        }
        async_methods = {
            name: inspect.signature(member)
            for name, member in inspect.getmembers(AsyncShopAPI, predicate=inspect.isfunction)
            if not name.startswith("_")
        }
        self.assertEqual(set(sync_methods), set(async_methods))
        expected = {
            "product_detail",
            "product_reviews",
            "seller_products",
            "seller_info",
            "search_products",
        }
        self.assertEqual(set(sync_methods), expected)
        for name in expected:
            self.assertEqual(sync_methods[name], async_methods[name], f"Signature mismatch for {name}")
            self.assertTrue(inspect.iscoroutinefunction(getattr(AsyncShopAPI, name)))

    def test_clients_wire_shop_api(self) -> None:
        signer = _DummySigner()
        android_dev = Device(region="US")
        ios_dev = IOSDevice(region="US")

        ac = AndroidClient(android_dev, signer=signer)
        aac = AsyncAndroidClient(android_dev, signer=signer)
        ic = IOSClient(ios_dev, signer=signer)
        aic = AsyncIOSClient(ios_dev, signer=signer)
        try:
            self.assertIsInstance(ac.shop, ShopAPI)
            self.assertIsInstance(aac.shop, AsyncShopAPI)
            self.assertIsInstance(ic.shop, ShopAPI)
            self.assertIsInstance(aic.shop, AsyncShopAPI)
            self.assertIs(ac.shop._t, ac.transport)
            self.assertIs(aac.shop._t, aac.transport)
            self.assertIs(ic.shop._t, ic.transport)
            self.assertIs(aic.shop._t, aic.transport)
        finally:
            ac.close()
            ic.close()
            asyncio.run(aac.close())
            asyncio.run(aic.close())

    def test_module_documents_region_dependence(self) -> None:
        import tiktokflow.api.shop as shop_mod

        self.assertIn("US", SHOP_ENABLED_REGIONS)
        self.assertIn("GB", SHOP_ENABLED_REGIONS)
        doc = (shop_mod.__doc__ or "").lower()
        self.assertIn("region-dependent", doc)
        self.assertIn("offline-verified", doc)


class TestShopAPIRequests(unittest.TestCase):
    def test_product_detail_explicit_region_sync_and_async(self) -> None:
        payload = {"status_code": 0, "data": {"product_info": {"product_id": "1729"}}}
        st = _FakeSyncTransport(region="DE", responses=[payload])
        at = _FakeAsyncTransport(region="DE", responses=[payload])

        res_sync = ShopAPI(st).product_detail(" 1729 ", region="gb", source_type=2)
        res_async = asyncio.run(AsyncShopAPI(at).product_detail(" 1729 ", region="gb", source_type=2))

        self.assertEqual(res_sync, payload)
        self.assertEqual(res_async, payload)
        self.assertEqual(st.calls, at.calls)

        call = st.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["path"], PRODUCT_DETAIL_PATH)
        self.assertEqual(call["params"], {"region": "GB"})
        self.assertEqual(call["full_sign"], True)
        self.assertEqual(
            call["headers"],
            {"Content-Type": "application/json", "x-tt-store-region": "gb"},
        )
        self.assertEqual(
            call["content"],
            json.dumps(
                {"product_id": ["1729"], "source_type": 2, "region": "GB"},
                separators=(",", ":"),
            ).encode("utf-8"),
        )

    def test_product_detail_device_region_fallback_and_empty_region(self) -> None:
        st_us = _FakeSyncTransport(region="us")
        ShopAPI(st_us).product_detail(123456)
        call_us = st_us.calls[0]
        self.assertEqual(call_us["params"], {"region": "US"})
        self.assertEqual(call_us["headers"], {"Content-Type": "application/json"})
        self.assertEqual(json.loads(call_us["content"]), {"product_id": ["123456"], "source_type": 0, "region": "US"})

        st_none = _FakeSyncTransport(region="")
        ShopAPI(st_none).product_detail("999")
        call_none = st_none.calls[0]
        self.assertIsNone(call_none["params"])
        self.assertEqual(call_none["headers"], {"Content-Type": "application/json"})
        self.assertEqual(json.loads(call_none["content"]), {"product_id": ["999"], "source_type": 0})

    def test_product_reviews_sync_and_async(self) -> None:
        resp = {"status_code": 0, "data": {"reviews": [{"id": "r1"}], "has_more": True, "next_cursor": 20}}
        st = _FakeSyncTransport(responses=[resp])
        at = _FakeAsyncTransport(responses=[resp])

        r_sync = ShopAPI(st).product_reviews("p-1", cursor=20, size=10, sort_type=2, filter_type=1, region="US")
        r_async = asyncio.run(
            AsyncShopAPI(at).product_reviews("p-1", cursor=20, size=10, sort_type=2, filter_type=1, region="US")
        )

        self.assertEqual(r_sync, resp)
        self.assertEqual(r_async, resp)
        self.assertEqual(st.calls, at.calls)

        call = st.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["path"], PRODUCT_REVIEWS_PATH)
        self.assertEqual(call["params"], {"region": "US"})
        self.assertEqual(call["full_sign"], True)
        self.assertEqual(
            json.loads(call["content"]),
            {
                "product_id": "p-1",
                "cursor": 20,
                "size": 10,
                "sort_type": 2,
                "filter_type": 1,
                "region": "US",
            },
        )

    def test_seller_products_sync_and_async(self) -> None:
        resp = {"status_code": 0, "data": {"products": [{"product_id": "p1"}], "has_more": False}}
        st = _FakeSyncTransport(responses=[resp])
        at = _FakeAsyncTransport(responses=[resp])

        r_sync = ShopAPI(st).seller_products("s-1", cursor=5, size=15, sort_field=3, region="ID")
        r_async = asyncio.run(
            AsyncShopAPI(at).seller_products("s-1", cursor=5, size=15, sort_field=3, region="ID")
        )

        self.assertEqual(r_sync, resp)
        self.assertEqual(r_async, resp)
        self.assertEqual(st.calls, at.calls)

        call = st.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["path"], SELLER_PRODUCTS_PATH)
        self.assertEqual(call["params"], {"region": "ID"})
        self.assertEqual(call["full_sign"], True)
        self.assertEqual(
            call["headers"],
            {"Content-Type": "application/json", "x-tt-store-region": "id"},
        )
        self.assertEqual(
            json.loads(call["content"]),
            {"seller_id": "s-1", "cursor": 5, "size": 15, "sort_field": 3, "region": "ID"},
        )

    def test_seller_info_sync_and_async(self) -> None:
        resp = {"status_code": 0, "data": {"seller_info": {"seller_id": "s-1", "shop_name": "Demo Shop"}}}
        st = _FakeSyncTransport(responses=[resp])
        at = _FakeAsyncTransport(responses=[resp])

        r_sync = ShopAPI(st).seller_info("s-1", region="MY")
        r_async = asyncio.run(AsyncShopAPI(at).seller_info("s-1", region="MY"))

        self.assertEqual(r_sync, resp)
        self.assertEqual(r_async, resp)
        self.assertEqual(st.calls, at.calls)

        call = st.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["path"], SELLER_INFO_PATH)
        self.assertEqual(call["params"], {"seller_id": "s-1", "region": "MY"})
        self.assertEqual(call["headers"], {"x-tt-store-region": "my"})
        self.assertEqual(call["full_sign"], True)

    def test_search_products_primary_and_usds_fallback(self) -> None:
        resp = {"status_code": 0, "data": {"search_result": [{"product_id": "p1"}]}}
        for exc in (AuthError("auth"), ServerError("boom")):
            st = _FakeSyncTransport(responses=[exc, resp])
            at = _FakeAsyncTransport(responses=[exc, resp])

            r_sync = ShopAPI(st).search_products("  headphones  ", cursor=40, size=25, sort_type=1, region="US")
            r_async = asyncio.run(
                AsyncShopAPI(at).search_products("  headphones  ", cursor=40, size=25, sort_type=1, region="US")
            )

            self.assertEqual(r_sync, resp)
            self.assertEqual(r_async, resp)
            self.assertEqual(st.calls, at.calls)
            self.assertEqual(len(st.calls), 2)
            self.assertEqual(st.calls[0]["path"], f"{SEARCH_BASE}{SEARCH_PRODUCTS_PATH}")
            self.assertEqual(st.calls[1]["path"], f"{USDS_BASE}{SEARCH_PRODUCTS_PATH}")
            expected_params = {
                "keyword": "headphones",
                "offset": 40,
                "count": 25,
                "sort_type": 1,
                "search_source": "ecom_search",
                "region": "US",
            }
            self.assertEqual(st.calls[0]["params"], expected_params)
            self.assertEqual(st.calls[1]["params"], expected_params)
            self.assertEqual(st.calls[0]["headers"], {"x-tt-store-region": "us"})

    def test_search_products_does_not_swallow_invalid_request(self) -> None:
        st = _FakeSyncTransport(responses=[InvalidRequest("bad")])
        at = _FakeAsyncTransport(responses=[InvalidRequest("bad")])
        with self.assertRaises(InvalidRequest):
            ShopAPI(st).search_products("case")
        with self.assertRaises(InvalidRequest):
            asyncio.run(AsyncShopAPI(at).search_products("case"))

    def test_non_dict_transport_response_is_wrapped(self) -> None:
        st = _FakeSyncTransport(responses=[["unexpected"]])
        at = _FakeAsyncTransport(responses=[["unexpected"]])
        self.assertEqual(ShopAPI(st).seller_info("s-1"), {"data": ["unexpected"]})
        self.assertEqual(asyncio.run(AsyncShopAPI(at).seller_info("s-1")), {"data": ["unexpected"]})


class TestShopAPIValidation(unittest.TestCase):
    def test_invalid_ids_rejected(self) -> None:
        st = _FakeSyncTransport()
        at = _FakeAsyncTransport()
        sync_api = ShopAPI(st)
        async_api = AsyncShopAPI(at)

        for bad in ("", "   ", None, True, False, 0, -5, 3.14):
            with self.assertRaises(ValueError):
                sync_api.product_detail(bad)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                asyncio.run(async_api.product_detail(bad))  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                sync_api.product_reviews(bad)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                asyncio.run(async_api.product_reviews(bad))  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                sync_api.seller_products(bad)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                asyncio.run(async_api.seller_products(bad))  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                sync_api.seller_info(bad)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                asyncio.run(async_api.seller_info(bad))  # type: ignore[arg-type]

        self.assertEqual(st.calls, [])
        self.assertEqual(at.calls, [])

    def test_invalid_keywords_rejected(self) -> None:
        st = _FakeSyncTransport()
        at = _FakeAsyncTransport()
        sync_api = ShopAPI(st)
        async_api = AsyncShopAPI(at)

        for bad in ("", "   \t\n", None, 123, ["phone"]):
            with self.assertRaises(ValueError):
                sync_api.search_products(bad)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                asyncio.run(async_api.search_products(bad))  # type: ignore[arg-type]

        self.assertEqual(st.calls, [])
        self.assertEqual(at.calls, [])

    def test_invalid_pagination_and_region_rejected(self) -> None:
        st = _FakeSyncTransport()
        at = _FakeAsyncTransport()
        sync_api = ShopAPI(st)
        async_api = AsyncShopAPI(at)

        for bad_cursor in (-1, True, False, "0"):
            with self.assertRaises(ValueError):
                sync_api.product_reviews("p1", cursor=bad_cursor)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                asyncio.run(async_api.search_products("lamp", cursor=bad_cursor))  # type: ignore[arg-type]

        for bad_size in (0, -1, 101, True, False, "20"):
            with self.assertRaises(ValueError):
                sync_api.seller_products("s1", size=bad_size)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                asyncio.run(async_api.product_reviews("p1", size=bad_size))  # type: ignore[arg-type]

        for bad_region in ("", "   ", "U", "USA", "12", 123):
            with self.assertRaises(ValueError):
                sync_api.product_detail("p1", region=bad_region)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                asyncio.run(async_api.seller_info("s1", region=bad_region))  # type: ignore[arg-type]

        self.assertEqual(st.calls, [])
        self.assertEqual(at.calls, [])


class TestShopResponseParsers(unittest.TestCase):
    def test_parse_product_detail_shapes(self) -> None:
        shape_nested = {
            "status_code": 0,
            "data": {
                "product_info": {
                    "product_id": "1001",
                    "title": "Wireless Earbuds",
                    "seller": {"seller_id": "2002"},
                    "price": {"real_price": "$19.99", "currency": "USD"},
                    "sold_count": 320,
                    "rate": 4.8,
                }
            },
        }
        parsed = parse_product_detail(shape_nested)
        self.assertEqual(parsed["product_id"], "1001")
        self.assertEqual(parsed["title"], "Wireless Earbuds")
        self.assertEqual(parsed["seller_id"], "2002")
        self.assertEqual(parsed["price"], "$19.99")
        self.assertEqual(parsed["currency"], "USD")
        self.assertEqual(parsed["sold_count"], 320)
        self.assertEqual(parsed["rating"], 4.8)
        self.assertEqual(parsed["raw"]["product_id"], "1001")

        shape_list = {
            "data": {"products": [{"id": "1002", "name": "Mug", "seller_id": "3003", "price": "9.50"}]}
        }
        self.assertEqual(parse_product_detail(shape_list)["product_id"], "1002")
        self.assertEqual(parse_product_detail(shape_list)["title"], "Mug")

        shape_top = {"product_info": {"product_id": "1003", "title": "Cap"}}
        self.assertEqual(parse_product_detail(shape_top)["product_id"], "1003")

        shape_flat = {"data": {"product_id": "1004", "title": "Pen"}}
        self.assertEqual(parse_product_detail(shape_flat)["product_id"], "1004")

        self.assertEqual(parse_product_detail({}), {})
        self.assertEqual(parse_product_detail({"data": {}}), {})
        self.assertEqual(parse_product_detail(None), {})  # type: ignore[arg-type]

    def test_parse_product_list_shapes(self) -> None:
        self.assertEqual(
            parse_product_list({"data": {"products": [{"id": "1"}], "next_cursor": 20, "has_more": True, "total": 55}}),
            {"products": [{"id": "1"}], "cursor": 20, "has_more": True, "total": 55},
        )
        self.assertEqual(
            parse_product_list({"data": {"search_result": [{"id": "2"}], "offset": 10, "has_more": False}}),
            {"products": [{"id": "2"}], "cursor": 10, "has_more": False, "total": None},
        )
        self.assertEqual(
            parse_product_list({"product_list": [{"id": "3"}], "cursor": 5, "total_count": 3}),
            {"products": [{"id": "3"}], "cursor": 5, "has_more": False, "total": 3},
        )
        self.assertEqual(
            parse_product_list({}),
            {"products": [], "cursor": None, "has_more": False, "total": None},
        )

    def test_parse_review_list_shapes(self) -> None:
        self.assertEqual(
            parse_review_list({"data": {"reviews": [{"id": "r1"}], "next_cursor": 20, "has_more": True, "review_count": 88}}),
            {"reviews": [{"id": "r1"}], "cursor": 20, "has_more": True, "total": 88},
        )
        self.assertEqual(
            parse_review_list({"data": {"review_items": [{"id": "r2"}], "cursor": 10, "has_more": False, "total": 10}}),
            {"reviews": [{"id": "r2"}], "cursor": 10, "has_more": False, "total": 10},
        )
        self.assertEqual(
            parse_review_list({"review_list": [{"id": "r3"}]}),
            {"reviews": [{"id": "r3"}], "cursor": None, "has_more": False, "total": None},
        )
        self.assertEqual(
            parse_review_list(None),  # type: ignore[arg-type]
            {"reviews": [], "cursor": None, "has_more": False, "total": None},
        )

    def test_parse_seller_info_shapes(self) -> None:
        seller_resp = {
            "data": {
                "seller_info": {
                    "seller_id": "s-10",
                    "shop_name": "Peak Audio",
                    "shop_rating": 4.9,
                    "on_sale_product_count": 42,
                    "total_sold": 12000,
                    "followers": 8500,
                }
            }
        }
        parsed = parse_seller_info(seller_resp)
        self.assertEqual(parsed["seller_id"], "s-10")
        self.assertEqual(parsed["name"], "Peak Audio")
        self.assertEqual(parsed["rating"], 4.9)
        self.assertEqual(parsed["product_count"], 42)
        self.assertEqual(parsed["sold_count"], 12000)
        self.assertEqual(parsed["follower_count"], 8500)

        shop_resp = {"data": {"shop_info": {"id": "s-20", "name": "Studio"}}}
        self.assertEqual(parse_seller_info(shop_resp)["seller_id"], "s-20")
        self.assertEqual(parse_seller_info(shop_resp)["name"], "Studio")

        flat_resp = {"data": {"seller_id": "s-30", "name": "Minimal"}}
        self.assertEqual(parse_seller_info(flat_resp)["seller_id"], "s-30")

        self.assertEqual(parse_seller_info({}), {})
        self.assertEqual(parse_seller_info(None), {})  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
