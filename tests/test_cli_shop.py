"""Offline unit tests for TikTok Shop CLI subcommands and pyproject extras."""
from __future__ import annotations

import io
import json
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from tiktokflow import cli
from tiktokflow.api.shop import ShopAPI
from tiktokflow.errors import AuthError, QuotaExceededError, ServerError

ROOT = Path(__file__).resolve().parents[1]


def _make_mock_client(shop: MagicMock | None = None) -> MagicMock:
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    client.shop = shop
    client.transport = MagicMock()
    return client


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class TestShopCliParser(unittest.TestCase):
    def test_default_arguments_match_shop_api_and_mcp(self) -> None:
        parser = cli._build_parser()

        a_search = parser.parse_args(["shop-search", "sneakers"])
        self.assertEqual(a_search.command, "shop-search")
        self.assertEqual(a_search.keyword, "sneakers")
        self.assertEqual(a_search.cursor, 0)
        self.assertEqual(a_search.size, 20)
        self.assertEqual(a_search.sort_type, 0)
        self.assertEqual(a_search.platform, "android")

        a_prod = parser.parse_args(["shop-product", "1729384756"])
        self.assertEqual(a_prod.command, "shop-product")
        self.assertEqual(a_prod.product_id, "1729384756")
        self.assertEqual(a_prod.source_type, 0)

        a_rev = parser.parse_args(["shop-reviews", "1729384756"])
        self.assertEqual(a_rev.command, "shop-reviews")
        self.assertEqual(a_rev.product_id, "1729384756")
        self.assertEqual(a_rev.cursor, 0)
        self.assertEqual(a_rev.size, 20)
        self.assertEqual(a_rev.sort_type, 1)
        self.assertEqual(a_rev.filter_type, 0)

        a_seller = parser.parse_args(["shop-seller", "7495123456"])
        self.assertEqual(a_seller.command, "shop-seller")
        self.assertEqual(a_seller.seller_id, "7495123456")

        a_sp = parser.parse_args(["shop-seller-products", "7495123456"])
        self.assertEqual(a_sp.command, "shop-seller-products")
        self.assertEqual(a_sp.seller_id, "7495123456")
        self.assertEqual(a_sp.cursor, 0)
        self.assertEqual(a_sp.size, 20)
        self.assertEqual(a_sp.sort_field, 0)

    def test_common_flags_accepted_after_subcommand(self) -> None:
        parser = cli._build_parser()
        args = parser.parse_args(
            [
                "shop-search",
                "shoes",
                "--cursor",
                "40",
                "--size",
                "10",
                "--sort-type",
                "2",
                "--platform",
                "ios",
                "--region",
                "GB",
                "--proxy",
                "http://127.0.0.1:8080",
                "--api-key",
                "test-key",
                "--signing-server",
                "https://sign.example",
            ]
        )
        self.assertEqual(args.cursor, 40)
        self.assertEqual(args.size, 10)
        self.assertEqual(args.sort_type, 2)
        self.assertEqual(args.platform, "ios")
        self.assertEqual(args.region, "GB")
        self.assertEqual(args.proxy, "http://127.0.0.1:8080")
        self.assertEqual(args.api_key, "test-key")
        self.assertEqual(args.signing_server, "https://sign.example")

    def test_common_flags_accepted_before_subcommand(self) -> None:
        parser = cli._build_parser()
        args = parser.parse_args(
            [
                "--platform",
                "ios",
                "--region",
                "US",
                "shop-product",
                "999",
                "--source-type",
                "3",
            ]
        )
        self.assertEqual(args.platform, "ios")
        self.assertEqual(args.region, "US")
        self.assertEqual(args.product_id, "999")
        self.assertEqual(args.source_type, 3)


class TestShopCliDispatch(unittest.TestCase):
    def test_shop_search_dispatch_and_json_stdout(self) -> None:
        shop = MagicMock()
        shop.search_products.return_value = {"products": [{"product_id": "1"}], "has_more": False}
        client = _make_mock_client(shop)

        with patch.object(cli, "_open_client", return_value=client) as open_mock:
            code, out, err = _run_cli(
                [
                    "shop-search",
                    "wireless earbuds",
                    "--cursor",
                    "20",
                    "--size",
                    "15",
                    "--sort-type",
                    "2",
                    "--platform",
                    "ios",
                    "--region",
                    "US",
                    "--proxy",
                    "http://127.0.0.1:8080",
                    "--api-key",
                    "k1",
                    "--signing-server",
                    "https://sign.example",
                ]
            )

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), {"products": [{"product_id": "1"}], "has_more": False})
        open_mock.assert_called_once_with(
            api_key="k1",
            signing_server="https://sign.example",
            platform="ios",
            proxy="http://127.0.0.1:8080",
            region="US",
        )
        shop.search_products.assert_called_once_with(
            keyword="wireless earbuds",
            cursor=20,
            size=15,
            sort_type=2,
            region="US",
        )

    def test_shop_product_dispatch_defaults(self) -> None:
        shop = MagicMock()
        shop.product_detail.return_value = {"data": {"product_id": "1729384756"}}
        client = _make_mock_client(shop)

        with patch.object(cli, "_open_client", return_value=client):
            code, out, err = _run_cli(["shop-product", "1729384756"])

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), {"data": {"product_id": "1729384756"}})
        shop.product_detail.assert_called_once_with(
            product_id="1729384756",
            source_type=0,
            region=None,
        )

    def test_shop_product_custom_source_type_and_region(self) -> None:
        shop = MagicMock()
        shop.product_detail.return_value = {"ok": True}
        client = _make_mock_client(shop)

        with patch.object(cli, "_open_client", return_value=client):
            code, out, err = _run_cli(
                ["shop-product", "1729384756", "--source-type", "5", "--region", "GB"]
            )

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), {"ok": True})
        shop.product_detail.assert_called_once_with(
            product_id="1729384756",
            source_type=5,
            region="GB",
        )

    def test_shop_reviews_dispatch(self) -> None:
        shop = MagicMock()
        shop.product_reviews.return_value = {"reviews": [{"id": "r1"}]}
        client = _make_mock_client(shop)

        with patch.object(cli, "_open_client", return_value=client):
            code, out, err = _run_cli(
                [
                    "shop-reviews",
                    "1729384756",
                    "--cursor",
                    "10",
                    "--size",
                    "5",
                    "--sort-type",
                    "2",
                    "--filter-type",
                    "1",
                    "--region",
                    "SG",
                ]
            )

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), {"reviews": [{"id": "r1"}]})
        shop.product_reviews.assert_called_once_with(
            product_id="1729384756",
            cursor=10,
            size=5,
            sort_type=2,
            filter_type=1,
            region="SG",
        )

    def test_shop_seller_dispatch(self) -> None:
        shop = MagicMock()
        shop.seller_info.return_value = {"seller_id": "7495123456", "name": "Demo Shop"}
        client = _make_mock_client(shop)

        with patch.object(cli, "_open_client", return_value=client):
            code, out, err = _run_cli(["shop-seller", "7495123456", "--region", "US"])

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), {"seller_id": "7495123456", "name": "Demo Shop"})
        shop.seller_info.assert_called_once_with(
            seller_id="7495123456",
            region="US",
        )

    def test_shop_seller_products_dispatch(self) -> None:
        shop = MagicMock()
        shop.seller_products.return_value = {"products": [{"product_id": "p1"}], "has_more": True}
        client = _make_mock_client(shop)

        with patch.object(cli, "_open_client", return_value=client):
            code, out, err = _run_cli(
                [
                    "shop-seller-products",
                    "7495123456",
                    "--cursor",
                    "20",
                    "--size",
                    "30",
                    "--sort-field",
                    "1",
                    "--region",
                    "ID",
                ]
            )

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), {"products": [{"product_id": "p1"}], "has_more": True})
        shop.seller_products.assert_called_once_with(
            seller_id="7495123456",
            cursor=20,
            size=30,
            sort_field=1,
            region="ID",
        )

    def test_fallback_constructs_shop_api_when_client_shop_missing(self) -> None:
        client = _make_mock_client(shop=None)
        client.transport.device = None
        client.transport.get.return_value = {"data": {"seller_id": "77"}}

        with patch.object(cli, "_open_client", return_value=client):
            code, out, err = _run_cli(["shop-seller", "77", "--region", "US"])

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), {"data": {"seller_id": "77"}})
        client.transport.get.assert_called_once()


class TestShopCliErrors(unittest.TestCase):
    def test_web_platform_rejected_for_all_shop_commands(self) -> None:
        commands = [
            ["shop-search", "shoes", "--platform", "web"],
            ["shop-product", "123", "--platform", "web"],
            ["shop-reviews", "123", "--platform", "web"],
            ["shop-seller", "456", "--platform", "web"],
            ["shop-seller-products", "456", "--platform", "web"],
        ]
        for argv in commands:
            with self.subTest(argv=argv):
                with patch.object(cli, "_open_client") as open_mock:
                    code, out, err = _run_cli(argv)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                payload = json.loads(err)
                self.assertEqual(payload["error"], "InvalidRequest")
                self.assertIn("android", payload["message"])
                open_mock.assert_not_called()

    def test_shop_api_value_error_converted_to_invalid_request(self) -> None:
        client = _make_mock_client(shop=None)
        client.shop = ShopAPI(client.transport)
        client.transport.device = None

        cases = [
            ["shop-search", "   "],
            ["shop-search", "shoes", "--size", "101"],
            ["shop-reviews", "123", "--cursor", "-1"],
            ["shop-seller", "   "],
            ["shop-seller-products", "123", "--region", "USA"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                with patch.object(cli, "_open_client", return_value=client):
                    code, out, err = _run_cli(argv)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                payload = json.loads(err)
                self.assertEqual(payload["error"], "InvalidRequest")

    def test_auth_error_returns_exit_code_2(self) -> None:
        with patch.object(
            cli,
            "_open_client",
            side_effect=AuthError("Missing API key", http_status=401),
        ):
            code, out, err = _run_cli(["shop-search", "shoes"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "AuthError")
        self.assertEqual(payload["http_status"], 401)

    def test_quota_exceeded_returns_exit_code_2(self) -> None:
        shop = MagicMock()
        shop.product_detail.side_effect = QuotaExceededError(
            "Quota exceeded",
            plan="free",
            limit=2500,
            remaining=0,
            reset_at="2027-01-01T00:00:00Z",
            upgrade_url="https://t.me/tiktok_private_api_bot",
        )
        client = _make_mock_client(shop)
        with patch.object(cli, "_open_client", return_value=client):
            code, out, err = _run_cli(["shop-product", "123"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "QuotaExceededError")
        self.assertEqual(payload["plan"], "free")
        self.assertEqual(payload["remaining"], 0)

    def test_server_error_returns_exit_code_1(self) -> None:
        shop = MagicMock()
        shop.seller_info.side_effect = ServerError("upstream error", http_status=502)
        client = _make_mock_client(shop)
        with patch.object(cli, "_open_client", return_value=client):
            code, out, err = _run_cli(["shop-seller", "456"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "ServerError")
        self.assertEqual(payload["http_status"], 502)


class TestPyprojectLiveExtra(unittest.TestCase):
    def test_pyproject_metadata_and_live_extra(self) -> None:
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        project = data["project"]
        self.assertEqual(project["version"], "0.9.10")
        self.assertIn("14 API modules", project["description"])
        self.assertNotIn("13 API modules", project["description"])
        self.assertEqual(project["optional-dependencies"]["live"], ["websockets>=12.0"])


if __name__ == "__main__":
    unittest.main()
