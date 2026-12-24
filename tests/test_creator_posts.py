"""Unit tests for RemoteSigner.creator_posts / iter_creator_posts, CLI, and MCP."""
from __future__ import annotations

import io
import json
import sys
import types
import unittest
import warnings
from unittest.mock import AsyncMock, MagicMock, call, patch

import httpx

from tiktokflow import (
    AuthError,
    InvalidRequest,
    QuotaExceededError,
    RateLimitError,
    ServerError,
)
from tiktokflow.cli import fetch_creator_posts, main as cli_main
from tiktokflow.mcp_server import build_mcp_server, creator_posts
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner

SIGN_URL = "https://sign.example.com"
SEC = "MS4wLjABAAAAexample"
ENDPOINT = f"{SIGN_URL}/v1/data/creator_posts"


def _page(items, *, next_cursor=0, has_more=0, cost=2):
    return {
        "aweme_list": [{"aweme_id": item} for item in items],
        "has_more": has_more,
        "max_cursor": next_cursor,
        "cost": cost,
    }


def _quota_headers(*, plan="starter", limit=100000, remaining=99000, reset="1798761600"):
    return {
        "X-Plan": plan,
        "X-Quota-Limit": str(limit),
        "X-Quota-Remaining": str(remaining),
        "X-Quota-Reset": reset,
    }


def _remote_signer():
    signer = RemoteSigner(SIGN_URL, "sk_test")
    original = signer._client
    signer._client = MagicMock()
    original.close()
    return signer


async def _async_signer():
    signer = AsyncRemoteSigner(SIGN_URL, "sk_test")
    original = signer._client
    signer._client = MagicMock()
    signer._client.get = AsyncMock()
    signer._client.aclose = AsyncMock()
    await original.aclose()
    return signer


def _mock_cli_signer(*, page=None, side_effect=None):
    signer = MagicMock()
    signer.__enter__.return_value = signer
    signer.__exit__.return_value = None
    if side_effect is not None:
        signer.creator_posts.side_effect = side_effect
    else:
        signer.creator_posts.return_value = page
    return signer


class TestRemoteSignerCreatorPosts(unittest.TestCase):
    def test_creator_posts_success_passes_params_and_parses_quota_headers(self) -> None:
        signer = _remote_signer()
        page = _page(["7301", "7302"], next_cursor=1700000000000, has_more=1)
        signer._client.get.return_value = httpx.Response(200, json=page, headers=_quota_headers())
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = signer.creator_posts(SEC, max_cursor=0, count=20)
        self.assertEqual(result, page)
        signer._client.get.assert_called_once_with(
            ENDPOINT,
            params={"sec_user_id": SEC, "max_cursor": 0, "count": 20},
        )
        self.assertEqual(caught, [])
        quota = signer.last_quota
        assert quota is not None
        self.assertEqual(
            (quota.plan, quota.limit, quota.remaining, quota.reset_at),
            ("starter", 100000, 99000, "1798761600"),
        )

    def test_creator_posts_unlimited_headers_and_low_quota_warning(self) -> None:
        signer = _remote_signer()
        page = _page(["1"])
        signer._client.get.return_value = httpx.Response(
            200,
            json=page,
            headers={
                "X-Plan": "pro",
                "X-Quota-Limit": "unlimited",
                "X-Quota-Remaining": "unlimited",
                "X-Quota-Reset": "1798761600",
            },
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertEqual(signer.creator_posts(SEC), page)
        self.assertEqual(caught, [])
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.plan, "pro")
        self.assertIsNone(signer.last_quota.limit)
        self.assertIsNone(signer.last_quota.remaining)
        self.assertEqual(signer.last_quota.reset_at, "1798761600")

        low = _remote_signer()
        low._client.get.return_value = httpx.Response(
            200, json=page, headers=_quota_headers(remaining=400),
        )
        with warnings.catch_warnings(record=True) as caught_low:
            warnings.simplefilter("always")
            low.creator_posts(SEC)
        self.assertEqual(len(caught_low), 1)
        self.assertIn("400/100000", str(caught_low[0].message))

    def test_creator_posts_rejects_invalid_arguments_without_request(self) -> None:
        signer = _remote_signer()
        cases = [
            (("",), {}),
            (("   ",), {}),
            ((SEC,), {"max_cursor": -1}),
            ((SEC,), {"max_cursor": "bad"}),
            ((SEC,), {"max_cursor": True}),
            ((SEC,), {"count": 0}),
            ((SEC,), {"count": 51}),
            ((SEC,), {"count": True}),
        ]
        for args, kwargs in cases:
            with self.subTest(args=args, kwargs=kwargs), self.assertRaises(InvalidRequest):
                signer.creator_posts(*args, **kwargs)
        signer._client.get.assert_not_called()

    def test_creator_posts_402_plan_required_raises_quota_exceeded(self) -> None:
        signer = _remote_signer()
        payload = {
            "error": "plan_required",
            "plan": "free",
            "required_plans": ["starter", "pro", "scale", "payg", "paid"],
            "upgrade_url": "https://t.me/tiktok_private_api_bot?start=upgrade",
        }
        signer._client.get.return_value = httpx.Response(402, json=payload, headers={"X-Plan": "free"})
        with self.assertRaises(QuotaExceededError) as ctx:
            signer.creator_posts(SEC)
        exc = ctx.exception
        self.assertEqual(exc.http_status, 402)
        self.assertEqual(exc.code, "plan_required")
        self.assertEqual(exc.plan, "free")
        self.assertIsNone(exc.limit)
        self.assertEqual(exc.remaining, 0)
        self.assertEqual(exc.reset_at, "")
        self.assertEqual(exc.upgrade_url, payload["upgrade_url"])
        self.assertEqual(exc.required_plans, payload["required_plans"])
        self.assertIn("requires a paid plan", str(exc))
        self.assertIn("starter, pro, scale, payg, paid", str(exc))
        self.assertIn(payload["upgrade_url"], str(exc))
        assert signer.last_quota is not None
        self.assertEqual((signer.last_quota.plan, signer.last_quota.limit), ("free", None))

    def test_creator_posts_402_quota_exceeded_maps_quota_details(self) -> None:
        signer = _remote_signer()
        body = {
            "error": "quota_exceeded",
            "plan": "starter",
            "limit": 100000,
            "remaining": 1,
            "reset_at": 1798761600,
            "upgrade_url": "https://t.me/tiktok_private_api_bot?start=upgrade",
        }
        headers = _quota_headers(plan="starter", limit=100000, remaining=1, reset="1798761600")
        signer._client.get.return_value = httpx.Response(402, json=body, headers=headers)
        with self.assertRaises(QuotaExceededError) as ctx:
            signer.creator_posts(SEC)
        exc = ctx.exception
        self.assertEqual(exc.http_status, 402)
        self.assertEqual(exc.code, "quota_exceeded")
        self.assertEqual(exc.plan, "starter")
        self.assertEqual(exc.limit, 100000)
        self.assertEqual(exc.remaining, 1)
        self.assertEqual(exc.reset_at, "1798761600")
        self.assertEqual(exc.upgrade_url, body["upgrade_url"])
        self.assertIn("quota exceeded", str(exc))
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.limit, 100000)
        self.assertEqual(signer.last_quota.remaining, 1)

    def test_creator_posts_503_raises_clear_server_error(self) -> None:
        signer = _remote_signer()
        body = {"error": "managed_read_unavailable", "detail": "managed read upstream is unavailable"}
        signer._client.get.return_value = httpx.Response(503, json=body, headers=_quota_headers())
        with self.assertRaises(ServerError) as ctx:
            signer.creator_posts(SEC)
        exc = ctx.exception
        self.assertNotIsInstance(exc, QuotaExceededError)
        self.assertEqual(exc.http_status, 503)
        self.assertEqual(exc.code, "managed_read_unavailable")
        self.assertIn("creator_posts unavailable", str(exc))
        self.assertIn("HTTP 503", str(exc))
        self.assertIn("managed read upstream is unavailable", str(exc))
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.plan, "starter")

        for response, expected in (
            (httpx.Response(503, json={"detail": "key store disabled: KEYS_DATABASE_URL unset"}), "key store disabled"),
            (httpx.Response(503, text="upstream down"), "upstream down"),
        ):
            signer._client.get.return_value = response
            with self.assertRaises(ServerError) as subctx:
                signer.creator_posts(SEC)
            self.assertEqual(subctx.exception.http_status, 503)
            self.assertEqual(subctx.exception.code, "service_unavailable")
            self.assertIn(expected, str(subctx.exception))
            self.assertIn("HTTP 503", str(subctx.exception))

    def test_creator_posts_other_http_errors_map_to_sdk_errors(self) -> None:
        signer = _remote_signer()
        signer._client.get.return_value = httpx.Response(400, json={"detail": "sec_user_id is required"})
        with self.assertRaises(InvalidRequest) as ctx400:
            signer.creator_posts(SEC)
        self.assertEqual(ctx400.exception.http_status, 400)
        self.assertIn("sec_user_id is required", str(ctx400.exception))

        signer._client.get.return_value = httpx.Response(
            422, json={"detail": [{"loc": ["query", "count"], "msg": "must be <= 50"}]},
        )
        with self.assertRaises(InvalidRequest) as ctx422:
            signer.creator_posts(SEC)
        self.assertEqual(ctx422.exception.http_status, 422)
        self.assertIn("count", str(ctx422.exception))

        signer._client.get.return_value = httpx.Response(429, json={"detail": "rate limit exceeded"})
        with self.assertRaises(RateLimitError) as ctx429:
            signer.creator_posts(SEC)
        self.assertNotIsInstance(ctx429.exception, QuotaExceededError)
        self.assertEqual(ctx429.exception.http_status, 429)
        self.assertIn("rate limit exceeded", str(ctx429.exception))

        signer._client.get.return_value = httpx.Response(403, json={"detail": "invalid or revoked API key"})
        with self.assertRaises(AuthError) as ctx403:
            signer.creator_posts(SEC)
        self.assertEqual(ctx403.exception.http_status, 403)

    def test_creator_posts_malformed_200_raises_server_error(self) -> None:
        signer = _remote_signer()
        for response in (httpx.Response(200, text="not json"), httpx.Response(200, json=[])):
            signer._client.get.return_value = response
            with self.assertRaises(ServerError) as ctx:
                signer.creator_posts(SEC)
            self.assertEqual(ctx.exception.http_status, 200)
            self.assertIn("unexpected response", str(ctx.exception))


class TestAsyncRemoteSignerCreatorPosts(unittest.IsolatedAsyncioTestCase):
    async def test_async_creator_posts_success_and_quota(self) -> None:
        signer = await _async_signer()
        page = _page(["1"], next_cursor=55, has_more=1)
        signer._client.get.return_value = httpx.Response(200, json=page, headers=_quota_headers())
        result = await signer.creator_posts(SEC, max_cursor=12, count=5)
        self.assertEqual(result, page)
        signer._client.get.assert_awaited_once_with(
            ENDPOINT,
            params={"sec_user_id": SEC, "max_cursor": 12, "count": 5},
        )
        assert signer.last_quota is not None
        self.assertEqual((signer.last_quota.plan, signer.last_quota.limit), ("starter", 100000))

    async def test_async_creator_posts_plan_required_503_and_validation(self) -> None:
        signer = await _async_signer()
        signer._client.get.return_value = httpx.Response(
            402,
            json={
                "error": "plan_required",
                "plan": "free",
                "required_plans": ["starter", "pro"],
                "upgrade_url": "https://t.me/up",
            },
            headers={"X-Plan": "free"},
        )
        with self.assertRaises(QuotaExceededError) as ctx:
            await signer.creator_posts(SEC)
        self.assertEqual(ctx.exception.code, "plan_required")
        self.assertEqual(ctx.exception.plan, "free")
        self.assertEqual(ctx.exception.http_status, 402)
        self.assertEqual(ctx.exception.required_plans, ["starter", "pro"])

        signer._client.get.return_value = httpx.Response(
            503,
            json={
                "error": "managed_read_unavailable",
                "detail": "managed read session is not configured or not logged in",
            },
        )
        with self.assertRaises(ServerError) as ctx503:
            await signer.creator_posts(SEC)
        self.assertEqual(ctx503.exception.http_status, 503)
        self.assertEqual(ctx503.exception.code, "managed_read_unavailable")
        self.assertIn("managed read session is not configured", str(ctx503.exception))

        with self.assertRaises(InvalidRequest):
            await signer.creator_posts("  ")
        with self.assertRaises(InvalidRequest):
            await signer.creator_posts(SEC, count=0)

    async def test_async_iter_creator_posts_paginates_limits_and_validates(self) -> None:
        signer = await _async_signer()
        signer._client.get.side_effect = [
            httpx.Response(200, json=_page(["a", "b"], next_cursor=111, has_more=1), headers=_quota_headers(remaining=90000)),
            httpx.Response(200, json=_page(["c", "d"], next_cursor=222, has_more=1), headers=_quota_headers(remaining=89000)),
            httpx.Response(200, json=_page(["e"], next_cursor=333, has_more=0), headers=_quota_headers(remaining=88000)),
        ]
        got = [item async for item in signer.iter_creator_posts(SEC, max_pages=5, count=2)]
        self.assertEqual([item["aweme_id"] for item in got], ["a", "b", "c", "d", "e"])
        params = [c.kwargs["params"] for c in signer._client.get.await_args_list]
        self.assertEqual([p["max_cursor"] for p in params], [0, 111, 222])
        self.assertEqual([p["count"] for p in params], [2, 2, 2])
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 88000)

        limited = await _async_signer()
        limited._client.get.side_effect = [
            httpx.Response(200, json=_page(["a", "b"], next_cursor=111, has_more=1)),
            httpx.Response(200, json=_page(["c", "d"], next_cursor=222, has_more=1)),
        ]
        got_limited = [item async for item in limited.iter_creator_posts(SEC, max_pages=2, limit=3)]
        self.assertEqual([item["aweme_id"] for item in got_limited], ["a", "b", "c"])
        self.assertEqual(limited._client.get.await_count, 2)
        got_zero = [item async for item in limited.iter_creator_posts(SEC, limit=0)]
        self.assertEqual(got_zero, [])
        got_pages_zero = [item async for item in limited.iter_creator_posts(SEC, max_pages=0)]
        self.assertEqual(got_pages_zero, [])
        self.assertEqual(limited._client.get.await_count, 2)
        with self.assertRaises(InvalidRequest):
            limited.iter_creator_posts(SEC, max_pages=-1)
        with self.assertRaises(InvalidRequest):
            limited.iter_creator_posts("")


class TestIterCreatorPosts(unittest.TestCase):
    def test_iter_follows_cursor_until_has_more_false(self) -> None:
        signer = _remote_signer()
        pages = [
            _page(["a", "b"], next_cursor=111, has_more=1),
            _page(["c"], next_cursor=222, has_more=1),
            _page(["d"], next_cursor=333, has_more=0),
        ]
        signer.creator_posts = MagicMock(side_effect=pages)
        items = list(signer.iter_creator_posts(SEC, count=2))
        self.assertEqual([item["aweme_id"] for item in items], ["a", "b", "c", "d"])
        self.assertEqual(
            signer.creator_posts.call_args_list,
            [
                call(SEC, max_cursor=0, count=2),
                call(SEC, max_cursor=111, count=2),
                call(SEC, max_cursor=222, count=2),
            ],
        )

    def test_iter_respects_max_pages_positional_keyword_and_default(self) -> None:
        signer = _remote_signer()

        def _page_for(sec, *, max_cursor, count):
            return _page([f"p{max_cursor}"], next_cursor=max_cursor + 10, has_more=1)

        signer.creator_posts = MagicMock(side_effect=_page_for)
        self.assertEqual(
            [item["aweme_id"] for item in signer.iter_creator_posts(SEC, 2)],
            ["p0", "p10"],
        )
        self.assertEqual(signer.creator_posts.call_count, 2)

        signer.creator_posts.reset_mock()
        self.assertEqual(
            [item["aweme_id"] for item in signer.iter_creator_posts(SEC, max_pages=1, count=5, max_cursor=77)],
            ["p77"],
        )
        signer.creator_posts.assert_called_once_with(SEC, max_cursor=77, count=5)

        signer.creator_posts.reset_mock()
        default_items = list(signer.iter_creator_posts(SEC))
        self.assertEqual(len(default_items), 10)
        self.assertEqual(signer.creator_posts.call_count, 10)

        signer.creator_posts.reset_mock()
        self.assertEqual(list(signer.iter_creator_posts(SEC, max_pages=0)), [])
        self.assertEqual(list(signer.iter_creator_posts(SEC, limit=0)), [])
        signer.creator_posts.assert_not_called()

    def test_iter_limit_stops_mid_page_and_max_pages_none_runs_to_end(self) -> None:
        signer = _remote_signer()
        signer.creator_posts = MagicMock(side_effect=[
            _page(["a", "b"], next_cursor=111, has_more=1),
            _page(["c", "d"], next_cursor=222, has_more=1),
            _page(["e"], next_cursor=333, has_more=0),
        ])
        items = list(signer.iter_creator_posts(SEC, max_pages=5, limit=3))
        self.assertEqual([item["aweme_id"] for item in items], ["a", "b", "c"])
        self.assertEqual(signer.creator_posts.call_count, 2)

        signer.creator_posts.reset_mock()
        signer.creator_posts.side_effect = [
            _page(["a", "b"], next_cursor=111, has_more=1),
            _page(["c"], next_cursor=222, has_more=0),
        ]
        self.assertEqual(
            [item["aweme_id"] for item in signer.iter_creator_posts(SEC, limit=2)],
            ["a", "b"],
        )
        self.assertEqual(signer.creator_posts.call_count, 1)

        signer.creator_posts.reset_mock()
        signer.creator_posts.side_effect = [
            _page(["a"], next_cursor=111, has_more=1),
            _page(["b"], next_cursor=222, has_more=0),
        ]
        self.assertEqual(
            [item["aweme_id"] for item in signer.iter_creator_posts(SEC, max_pages=None)],
            ["a", "b"],
        )
        self.assertEqual(signer.creator_posts.call_count, 2)

    def test_iter_stops_on_empty_page_cursor_stall_and_invalid_page(self) -> None:
        cases = [
            (_page([], next_cursor=111, has_more=1), []),
            ({"aweme_list": [{"aweme_id": "a"}], "has_more": 1, "max_cursor": 0}, ["a"]),
            ({"aweme_list": [{"aweme_id": "a"}], "has_more": 1}, ["a"]),
            ({"aweme_list": [{"aweme_id": "a"}], "has_more": 0, "max_cursor": 111}, ["a"]),
            ({"aweme_list": [{"aweme_id": "a"}], "has_more": "0", "max_cursor": 111}, ["a"]),
            (None, []),
        ]
        for page, expected in cases:
            with self.subTest(page=page):
                signer = _remote_signer()
                signer.creator_posts = MagicMock(return_value=page)
                items = list(signer.iter_creator_posts(SEC, max_pages=5))
                self.assertEqual(signer.creator_posts.call_count, 1)
                self.assertEqual([item["aweme_id"] for item in items], expected)

    def test_iter_real_http_path_updates_quota_and_params(self) -> None:
        signer = _remote_signer()
        signer._client.get.side_effect = [
            httpx.Response(200, json=_page(["a", "b"], next_cursor=111, has_more=1), headers=_quota_headers(remaining=90000)),
            httpx.Response(200, json=_page(["c"], next_cursor=222, has_more=0), headers=_quota_headers(remaining=89000)),
        ]
        items = list(signer.iter_creator_posts(SEC, max_pages=5, count=2, max_cursor=7))
        self.assertEqual([item["aweme_id"] for item in items], ["a", "b", "c"])
        calls = signer._client.get.call_args_list
        self.assertEqual(calls[0].kwargs["params"], {"sec_user_id": SEC, "max_cursor": 7, "count": 2})
        self.assertEqual(calls[1].kwargs["params"], {"sec_user_id": SEC, "max_cursor": 111, "count": 2})
        self.assertEqual(calls[0].args[0], ENDPOINT)
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 89000)

    def test_iter_argument_validation_raises_at_call_time(self) -> None:
        signer = _remote_signer()
        signer.creator_posts = MagicMock()
        cases = [
            ((" ",), {}),
            ((SEC,), {"max_pages": -1}),
            ((SEC,), {"max_pages": True}),
            ((SEC,), {"limit": -1}),
            ((SEC,), {"limit": False}),
            ((SEC,), {"count": 0}),
        ]
        for args, kwargs in cases:
            with self.subTest(args=args, kwargs=kwargs), self.assertRaises(InvalidRequest):
                signer.iter_creator_posts(*args, **kwargs)
        signer.creator_posts.assert_not_called()


class TestCreatorPostsCLI(unittest.TestCase):
    def test_cli_accepts_at_handle_and_resolves_sec_user_id(self) -> None:
        page = _page(["1"])
        signer = _mock_cli_signer(page=page)
        out, err = io.StringIO(), io.StringIO()
        with patch("tiktokflow.web.WebClient.user_profile", return_value={"user": {"sec_uid": SEC}}), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer), \
                patch("sys.stdout", out), patch("sys.stderr", err):
            rc = cli_main(["--api-key", "sk_test", "creator-posts", "@nasa", "--count", "5"])
        self.assertEqual(rc, 0)
        signer.creator_posts.assert_called_once_with(SEC, max_cursor=0, count=5)
        self.assertEqual(json.loads(out.getvalue()), page)

    def test_cli_default_single_page_outputs_raw_page(self) -> None:
        page = _page(["7301", "7302"], next_cursor=1700000000000, has_more=1)
        signer = _mock_cli_signer(page=page)
        out, err = io.StringIO(), io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls, \
                patch("sys.stdout", out), patch("sys.stderr", err):
            rc = cli_main(["--api-key", "sk_test", "creator-posts", SEC])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue()), page)
        signer.creator_posts.assert_called_once_with(SEC, max_cursor=0, count=20)
        self.assertEqual(signer_cls.call_args.args[1], "sk_test")
        self.assertEqual(err.getvalue(), "")

    def test_cli_max_pages_aggregates_pages_and_forwards_cursor_and_count(self) -> None:
        page1 = _page(["1", "2"], next_cursor=111, has_more=1)
        page2 = _page(["3"], next_cursor=222, has_more=1)
        signer = _mock_cli_signer(side_effect=[page1, page2])
        out, err = io.StringIO(), io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer), \
                patch("sys.stdout", out), patch("sys.stderr", err):
            rc = cli_main([
                "--api-key", "sk_test", "creator-posts", SEC,
                "--max-pages", "2", "--count", "5", "--cursor", "7",
            ])
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["sec_user_id"], SEC)
        self.assertEqual([item["aweme_id"] for item in payload["aweme_list"]], ["1", "2", "3"])
        self.assertEqual(payload["has_more"], 1)
        self.assertEqual(payload["max_cursor"], 222)
        self.assertEqual(payload["cost"], 4)
        self.assertEqual(payload["page_count"], 2)
        self.assertEqual(payload["pages"], [page1, page2])
        self.assertEqual(
            signer.creator_posts.call_args_list,
            [call(SEC, max_cursor=7, count=5), call(SEC, max_cursor=111, count=5)],
        )
        self.assertEqual(err.getvalue(), "")

    def test_cli_max_pages_stops_when_has_more_is_false(self) -> None:
        page = _page(["only"], next_cursor=111, has_more=0)
        signer = _mock_cli_signer(side_effect=[page])
        out, err = io.StringIO(), io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer), \
                patch("sys.stdout", out), patch("sys.stderr", err):
            rc = cli_main(["--api-key", "sk_test", "creator-posts", SEC, "--max-pages", "3"])
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual([item["aweme_id"] for item in payload["aweme_list"]], ["only"])
        self.assertEqual(payload["has_more"], 0)
        self.assertEqual(payload["max_cursor"], 111)
        self.assertEqual(payload["cost"], 2)
        self.assertEqual(payload["page_count"], 1)
        self.assertEqual(signer.creator_posts.call_count, 1)

    def test_cli_quota_and_server_error_exit_codes(self) -> None:
        quota = QuotaExceededError(
            "signing server: creator_posts requires a paid plan",
            plan="free", limit=None, remaining=0, reset_at="",
            upgrade_url="https://t.me/up", code="plan_required", http_status=402,
        )
        signer = _mock_cli_signer(side_effect=quota)
        out, err = io.StringIO(), io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer), \
                patch("sys.stdout", out), patch("sys.stderr", err):
            rc = cli_main(["--api-key", "sk_test", "creator-posts", SEC])
        self.assertEqual(rc, 2)
        self.assertEqual(out.getvalue(), "")
        payload = json.loads(err.getvalue())
        self.assertEqual(payload["error"], "QuotaExceededError")
        self.assertEqual(payload["plan"], "free")
        self.assertEqual(payload["remaining"], 0)
        self.assertEqual(payload["upgrade_url"], "https://t.me/up")

        server_err = ServerError(
            "signing server: creator_posts unavailable (HTTP 503): managed_read_unavailable",
            code="managed_read_unavailable", http_status=503,
        )
        signer = _mock_cli_signer(side_effect=server_err)
        out, err = io.StringIO(), io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer), \
                patch("sys.stdout", out), patch("sys.stderr", err):
            rc = cli_main(["--api-key", "sk_test", "creator-posts", SEC, "--max-pages", "2"])
        self.assertEqual(rc, 1)
        payload = json.loads(err.getvalue())
        self.assertEqual(payload["error"], "ServerError")
        self.assertEqual(payload["http_status"], 503)
        self.assertIn("unavailable", payload["message"])

    def test_cli_missing_key_and_invalid_max_pages_fail_before_request(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with patch.dict("os.environ", {"TIKTOKFLOW_API_KEY": ""}, clear=False), \
                patch("sys.stdout", out), patch("sys.stderr", err), \
                patch("tiktokflow.cli.RemoteSigner") as signer_cls:
            rc = cli_main(["creator-posts", SEC])
        self.assertEqual(rc, 2)
        payload = json.loads(err.getvalue())
        self.assertEqual(payload["error"], "AuthError")
        self.assertIn("Missing API key", payload["message"])
        signer_cls.assert_not_called()

        signer = _mock_cli_signer(side_effect=[])
        out, err = io.StringIO(), io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls, \
                patch("sys.stdout", out), patch("sys.stderr", err):
            rc = cli_main(["--api-key", "sk_test", "creator-posts", SEC, "--max-pages", "0"])
        self.assertEqual(rc, 1)
        payload = json.loads(err.getvalue())
        self.assertEqual(payload["error"], "InvalidRequest")
        self.assertIn("--max-pages", payload["message"])
        signer_cls.assert_not_called()
        signer.creator_posts.assert_not_called()

    def test_fetch_creator_posts_direct_uses_signing_server_override(self) -> None:
        page = _page(["1"])
        signer = _mock_cli_signer(page=page)
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            result = fetch_creator_posts(
                SEC, api_key="sk_direct", signing_server="https://sign.other.example",
            )
        self.assertEqual(result, page)
        signer_cls.assert_called_once_with("https://sign.other.example", "sk_direct")


class TestCreatorPostsMCP(unittest.TestCase):
    def test_mcp_creator_posts_forwards_args_and_maps_errors(self) -> None:
        page = _page(["1"])
        with patch("tiktokflow.mcp_server.fetch_creator_posts", return_value=page) as fetch:
            self.assertEqual(creator_posts(SEC), page)
            fetch.assert_called_once_with(SEC, max_cursor=0, count=20, max_pages=1)
        with patch("tiktokflow.mcp_server.fetch_creator_posts", return_value=page) as fetch2:
            self.assertEqual(creator_posts(SEC, max_cursor=5, count=10, max_pages=2), page)
            fetch2.assert_called_once_with(SEC, max_cursor=5, count=10, max_pages=2)

        quota = QuotaExceededError(
            "signing server: creator_posts requires a paid plan",
            plan="free", limit=None, remaining=0, reset_at="",
            upgrade_url="https://t.me/up", code="plan_required", http_status=402,
        )
        with patch("tiktokflow.mcp_server.fetch_creator_posts", side_effect=quota):
            res = creator_posts(SEC)
        self.assertEqual(res["error"], "QuotaExceededError")
        self.assertEqual(res["plan"], "free")
        self.assertEqual(res["remaining"], 0)
        self.assertEqual(res["upgrade_url"], "https://t.me/up")

        server_err = ServerError(
            "signing server: creator_posts unavailable (HTTP 503)",
            code="managed_read_unavailable", http_status=503,
        )
        with patch("tiktokflow.mcp_server.fetch_creator_posts", side_effect=server_err):
            res2 = creator_posts(SEC)
        self.assertEqual(res2["error"], "ServerError")
        self.assertEqual(res2["http_status"], 503)
        self.assertIn("unavailable", res2["message"])

    def test_mcp_registers_creator_posts(self) -> None:
        registered: list[str] = []

        class _FakeFastMCP:
            def __init__(self, name: str) -> None:
                self.name = name

            def tool(self):
                def _dec(fn):
                    registered.append(fn.__name__)
                    return fn
                return _dec

            def run(self, **kw):
                pass

        fastmcp = types.ModuleType("mcp.server.fastmcp")
        fastmcp.FastMCP = _FakeFastMCP  # type: ignore[attr-defined]
        server_mod = types.ModuleType("mcp.server")
        pkg = types.ModuleType("mcp")
        with patch.dict(sys.modules, {"mcp": pkg, "mcp.server": server_mod, "mcp.server.fastmcp": fastmcp}):
            srv = build_mcp_server()
        self.assertEqual(srv.name, "tiktokflow")
        self.assertIn("creator_posts", registered)
        self.assertIn("managed_profile", registered)
        self.assertIn("managed_comments", registered)
        self.assertIn("managed_video_detail", registered)
        self.assertIn("managed_transcript", registered)
        self.assertEqual(
            registered[12:16],
            ["managed_profile", "managed_comments", "managed_video_detail", "managed_transcript"],
        )
        self.assertEqual(
            registered[-10:],
            [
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
            ],
        )
        self.assertEqual(len(registered), 26)


if __name__ == "__main__":
    unittest.main()
