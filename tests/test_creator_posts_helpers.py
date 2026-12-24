"""Unit tests for sync/async creator-posts & full-profile pagination helpers."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

import httpx

from tiktokflow import (
    InvalidRequest,
    ManagedReadUnavailableError,
    QuotaExceededError,
)
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner

SIGN_URL = "https://sign.example.com"
SEC = "MS4wLjABAAAAexample123"
PROFILE_URL = f"{SIGN_URL}/v1/data/user_profile"
POSTS_URL = f"{SIGN_URL}/v1/data/creator_posts"


def _quota_headers(*, plan: str = "starter", limit: int = 100000, remaining: int = 99000) -> dict[str, str]:
    return {
        "X-Plan": plan,
        "X-Quota-Limit": str(limit),
        "X-Quota-Remaining": str(remaining),
        "X-Quota-Reset": "1798761600",
    }


def _profile_resp(sec_uid: str = SEC, *, unique_id: str = "nasa", cost: int = 1) -> dict:
    return {
        "user": {
            "uid": "107955",
            "unique_id": unique_id,
            "nickname": "NASA",
            "signature": "Explore",
            "sec_uid": sec_uid,
            "follower_count": 1000,
            "following_count": 10,
            "aweme_count": 5,
            "total_favorited": 50000,
            "verified": True,
        },
        "cost": cost,
    }


def _posts_page(items: list[str], *, next_cursor: int | bool | None = 0, has_more: int | bool = 0, cost: int = 2) -> dict:
    return {
        "aweme_list": [{"aweme_id": item} for item in items],
        "has_more": has_more,
        "max_cursor": next_cursor,
        "cost": cost,
    }


def _sync_signer() -> RemoteSigner:
    signer = RemoteSigner(SIGN_URL, "sk_test")
    orig = signer._client
    signer._client = MagicMock()
    orig.close()
    return signer


async def _async_signer() -> AsyncRemoteSigner:
    signer = AsyncRemoteSigner(SIGN_URL, "sk_test")
    orig = signer._client
    signer._client = MagicMock()
    signer._client.get = AsyncMock()
    signer._client.aclose = AsyncMock()
    await orig.aclose()
    return signer


class TestSyncCreatorPostsHelpers(unittest.TestCase):
    def test_iter_creator_posts_resolves_handle_and_skips_resolve_for_sec_uid(self) -> None:
        signer = _sync_signer()
        signer._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC), headers=_quota_headers(remaining=99999)),
            httpx.Response(200, json=_posts_page(["1", "2"], next_cursor=100, has_more=1)),
            httpx.Response(200, json=_posts_page(["3"], next_cursor=200, has_more=0)),
        ]
        items = list(signer.iter_creator_posts("  @@nasa  ", count=2))
        self.assertEqual([i["aweme_id"] for i in items], ["1", "2", "3"])
        calls = signer._client.get.call_args_list
        self.assertEqual(calls[0].args[0], PROFILE_URL)
        self.assertEqual(calls[0].kwargs["params"], {"username": "nasa"})
        self.assertEqual(calls[1].args[0], POSTS_URL)
        self.assertEqual(calls[1].kwargs["params"], {"sec_user_id": SEC, "max_cursor": 0, "count": 2})
        self.assertEqual(calls[2].kwargs["params"], {"sec_user_id": SEC, "max_cursor": 100, "count": 2})

        direct = _sync_signer()
        direct._client.get.side_effect = [
            httpx.Response(200, json=_posts_page(["10"], next_cursor=0, has_more=0)),
        ]
        got = list(direct.iter_creator_posts(SEC))
        self.assertEqual([i["aweme_id"] for i in got], ["10"])
        self.assertEqual(direct._client.get.call_count, 1)
        self.assertEqual(direct._client.get.call_args.args[0], POSTS_URL)

    def test_iter_creator_posts_handle_zero_limits_and_unresolvable(self) -> None:
        signer = _sync_signer()
        self.assertEqual(list(signer.iter_creator_posts("@nasa", max_pages=0)), [])
        self.assertEqual(list(signer.iter_creator_posts("@nasa", max_items=0)), [])
        self.assertEqual(list(signer.iter_creator_posts("@nasa", limit=0)), [])
        signer._client.get.assert_not_called()

        signer._client.get.return_value = httpx.Response(200, json=_profile_resp(sec_uid=""))
        with self.assertRaises(InvalidRequest) as ctx:
            list(signer.iter_creator_posts("@ghost"))
        self.assertIn("could not resolve username 'ghost'", str(ctx.exception))
        self.assertEqual(signer._client.get.call_count, 1)

    def test_iter_creator_posts_max_items_conflict_and_cursor_cycle(self) -> None:
        signer = _sync_signer()
        with self.assertRaises(InvalidRequest):
            signer.iter_creator_posts(SEC, limit=2, max_items=3)
        signer._client.get.assert_not_called()

        signer._client.get.side_effect = [
            httpx.Response(200, json=_posts_page(["a", "b"], next_cursor=10, has_more=1)),
            httpx.Response(200, json=_posts_page(["c", "d"], next_cursor=20, has_more=1)),
            httpx.Response(200, json=_posts_page(["e"], next_cursor=10, has_more=1)),
        ]
        self.assertEqual(
            [i["aweme_id"] for i in signer.iter_creator_posts(SEC, max_pages=10)],
            ["a", "b", "c", "d", "e"],
        )
        self.assertEqual(signer._client.get.call_count, 3)

        signer2 = _sync_signer()
        signer2._client.get.side_effect = [
            httpx.Response(200, json=_posts_page(["a", "b"], next_cursor=10, has_more=1)),
            httpx.Response(200, json=_posts_page(["c", "d"], next_cursor=20, has_more=1)),
        ]
        self.assertEqual(
            [i["aweme_id"] for i in signer2.iter_creator_posts(SEC, max_items=3)],
            ["a", "b", "c"],
        )

        signer3 = _sync_signer()
        signer3._client.get.return_value = httpx.Response(
            200, json=_posts_page(["x"], next_cursor=True, has_more=1),
        )
        self.assertEqual([i["aweme_id"] for i in signer3.iter_creator_posts(SEC, max_pages=5)], ["x"])
        self.assertEqual(signer3._client.get.call_count, 1)

    def test_all_creator_posts_handle_default_cap_and_validation(self) -> None:
        signer = _sync_signer()
        signer._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC)),
            httpx.Response(200, json=_posts_page(["1", "2"], next_cursor=11, has_more=1)),
            httpx.Response(200, json=_posts_page(["3"], next_cursor=22, has_more=0)),
        ]
        posts = signer.all_creator_posts("@nasa", count=2)
        self.assertEqual([p["aweme_id"] for p in posts], ["1", "2", "3"])

        capped = _sync_signer()
        capped._client.get.side_effect = [
            httpx.Response(200, json=_posts_page([f"p{i}"], next_cursor=i + 1, has_more=1))
            for i in range(60)
        ]
        got_capped = capped.all_creator_posts(SEC)
        self.assertEqual(len(got_capped), 50)
        self.assertEqual(capped._client.get.call_count, 50)

        bad = _sync_signer()
        for args, kwargs in (
            (("",), {}),
            (("@",), {}),
            ((SEC,), {"max_pages": -1}),
            ((SEC,), {"max_pages": True}),
            ((SEC,), {"max_items": -1}),
            ((SEC,), {"max_items": False}),
            ((SEC,), {"count": 51}),
            ((SEC,), {"max_cursor": -1}),
        ):
            with self.subTest(args=args, kwargs=kwargs), self.assertRaises(InvalidRequest):
                bad.all_creator_posts(*args, **kwargs)
        bad._client.get.assert_not_called()

    def test_full_profile_with_posts_handle_single_profile_call_and_cost(self) -> None:
        signer = _sync_signer()
        signer._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC, cost=1), headers=_quota_headers(remaining=95)),
            httpx.Response(200, json=_posts_page(["1", "2"], next_cursor=100, has_more=1, cost=2)),
            httpx.Response(200, json=_posts_page(["3"], next_cursor=200, has_more=0, cost=2), headers=_quota_headers(remaining=91)),
        ]
        result = signer.full_profile_with_posts("nasa", count=2)
        self.assertEqual(result["sec_user_id"], SEC)
        self.assertEqual(result["user"]["unique_id"], "nasa")
        self.assertEqual([p["aweme_id"] for p in result["posts"]], ["1", "2", "3"])
        self.assertEqual(result["post_count"], 3)
        self.assertEqual(result["pages_fetched"], 2)
        self.assertFalse(result["has_more"])
        self.assertEqual(result["next_cursor"], 200)
        self.assertEqual(result["cost"], 5)
        self.assertEqual(signer._client.get.call_count, 3)
        self.assertEqual(signer._client.get.call_args_list[0].args[0], PROFILE_URL)
        self.assertEqual(signer._client.get.call_args_list[0].kwargs["params"], {"username": "nasa"})
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 91)

    def test_full_profile_with_posts_edge_cases(self) -> None:
        # sec_user_id passed directly with missing sec_uid in profile falls back to caller's sec_uid
        signer = _sync_signer()
        signer._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(sec_uid="")),
            httpx.Response(200, json=_posts_page(["1"], next_cursor=10, has_more=0)),
        ]
        res = signer.full_profile_with_posts(SEC)
        self.assertEqual(res["sec_user_id"], SEC)
        self.assertEqual(signer._client.get.call_args_list[0].kwargs["params"], {"sec_user_id": SEC})

        # Unresolvable handle stops before calling creator_posts
        unres = _sync_signer()
        unres._client.get.return_value = httpx.Response(200, json=_profile_resp(sec_uid=""))
        with self.assertRaises(InvalidRequest) as ctx:
            unres.full_profile_with_posts("@missing")
        self.assertIn("could not resolve username 'missing'", str(ctx.exception))
        self.assertEqual(unres._client.get.call_count, 1)

        # Mid-page max_items reports has_more=True and keeps page cursor so caller won't drop items
        mid = _sync_signer()
        mid._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC)),
            httpx.Response(200, json=_posts_page(["a", "b", "c"], next_cursor=50, has_more=1)),
        ]
        mid_res = mid.full_profile_with_posts("@nasa", max_items=2)
        self.assertEqual([p["aweme_id"] for p in mid_res["posts"]], ["a", "b"])
        self.assertTrue(mid_res["has_more"])
        self.assertEqual(mid_res["next_cursor"], 0)
        self.assertEqual(mid_res["pages_fetched"], 1)

        # Exact page boundary max_items advances cursor and keeps server has_more
        exact = _sync_signer()
        exact._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC)),
            httpx.Response(200, json=_posts_page(["a", "b"], next_cursor=50, has_more=1)),
        ]
        exact_res = exact.full_profile_with_posts("@nasa", max_items=2)
        self.assertEqual([p["aweme_id"] for p in exact_res["posts"]], ["a", "b"])
        self.assertTrue(exact_res["has_more"])
        self.assertEqual(exact_res["next_cursor"], 50)

        # max_pages=0 fetches profile only
        zero = _sync_signer()
        zero._client.get.return_value = httpx.Response(200, json=_profile_resp(SEC))
        zero_res = zero.full_profile_with_posts("@nasa", max_pages=0)
        self.assertEqual(zero_res["posts"], [])
        self.assertEqual(zero_res["post_count"], 0)
        self.assertEqual(zero_res["pages_fetched"], 0)
        self.assertFalse(zero_res["has_more"])
        self.assertEqual(zero_res["cost"], 1)
        self.assertEqual(zero._client.get.call_count, 1)

        # max_pages=1 when server has more reports has_more=True and next_cursor
        one = _sync_signer()
        one._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC)),
            httpx.Response(200, json=_posts_page(["a"], next_cursor=77, has_more=1)),
        ]
        one_res = one.full_profile_with_posts("@nasa", max_pages=1)
        self.assertTrue(one_res["has_more"])
        self.assertEqual(one_res["next_cursor"], 77)

        # raw_profile=True preserves raw types
        raw_s = _sync_signer()
        raw_payload = {"user": {"uid": 123, "sec_uid": SEC}, "cost": 1}
        raw_s._client.get.side_effect = [
            httpx.Response(200, json=raw_payload),
            httpx.Response(200, json=_posts_page([], next_cursor=0, has_more=0)),
        ]
        raw_res = raw_s.full_profile_with_posts("@nasa", raw_profile=True)
        self.assertIsInstance(raw_res["user"]["uid"], int)
        self.assertEqual(raw_res["posts"], [])
        self.assertFalse(raw_res["has_more"])

        # Upstream 503 / 402 propagate
        err_s = _sync_signer()
        err_s._client.get.return_value = httpx.Response(
            503, json={"error": "managed_read_unavailable", "detail": "no pool"},
        )
        with self.assertRaises(ManagedReadUnavailableError):
            err_s.full_profile_with_posts("@nasa")

        q_s = _sync_signer()
        q_s._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC)),
            httpx.Response(402, json={"error": "quota_exceeded", "plan": "starter", "limit": 100, "remaining": 0}),
        ]
        with self.assertRaises(QuotaExceededError):
            q_s.full_profile_with_posts("@nasa")


class TestAsyncCreatorPostsHelpers(unittest.IsolatedAsyncioTestCase):
    async def test_async_iter_and_all_creator_posts_resolve_handle_and_cycle_guard(self) -> None:
        signer = await _async_signer()
        signer._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC)),
            httpx.Response(200, json=_posts_page(["1", "2"], next_cursor=10, has_more=1)),
            httpx.Response(200, json=_posts_page(["3"], next_cursor=20, has_more=1)),
            httpx.Response(200, json=_posts_page(["4"], next_cursor=10, has_more=1)),
        ]
        posts = await signer.all_creator_posts("@nasa", count=2)
        self.assertEqual([p["aweme_id"] for p in posts], ["1", "2", "3", "4"])
        self.assertEqual(signer._client.get.await_args_list[0].args[0], PROFILE_URL)
        self.assertEqual(signer._client.get.await_args_list[0].kwargs["params"], {"username": "nasa"})
        self.assertEqual(signer._client.get.await_count, 4)

        limited = await _async_signer()
        limited._client.get.side_effect = [
            httpx.Response(200, json=_posts_page(["a", "b"], next_cursor=10, has_more=1)),
            httpx.Response(200, json=_posts_page(["c", "d"], next_cursor=20, has_more=1)),
        ]
        got = [item async for item in limited.iter_creator_posts(SEC, max_items=3)]
        self.assertEqual([i["aweme_id"] for i in got], ["a", "b", "c"])

        bad = await _async_signer()
        bad._client.get.return_value = httpx.Response(200, json=_profile_resp(sec_uid=""))
        with self.assertRaises(InvalidRequest):
            await bad.all_creator_posts("@unknown")

        with self.assertRaises(InvalidRequest):
            bad.iter_creator_posts(SEC, limit=1, max_items=2)

    async def test_async_full_profile_with_posts_and_errors(self) -> None:
        signer = await _async_signer()
        signer._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC, cost=1)),
            httpx.Response(200, json=_posts_page(["10", "20"], next_cursor=50, has_more=1, cost=2)),
            httpx.Response(200, json=_posts_page(["30"], next_cursor=90, has_more=0, cost=2)),
        ]
        res = await signer.full_profile_with_posts("@nasa", count=2)
        self.assertEqual(res["sec_user_id"], SEC)
        self.assertEqual(res["user"]["unique_id"], "nasa")
        self.assertEqual([p["aweme_id"] for p in res["posts"]], ["10", "20", "30"])
        self.assertEqual(res["post_count"], 3)
        self.assertEqual(res["pages_fetched"], 2)
        self.assertFalse(res["has_more"])
        self.assertEqual(res["next_cursor"], 90)
        self.assertEqual(res["cost"], 5)

        unres = await _async_signer()
        unres._client.get.return_value = httpx.Response(200, json=_profile_resp(sec_uid=""))
        with self.assertRaises(InvalidRequest):
            await unres.full_profile_with_posts("missing_user")
        self.assertEqual(unres._client.get.await_count, 1)

        mid = await _async_signer()
        mid._client.get.side_effect = [
            httpx.Response(200, json=_profile_resp(SEC)),
            httpx.Response(200, json=_posts_page(["a", "b", "c"], next_cursor=50, has_more=1)),
        ]
        mid_res = await mid.full_profile_with_posts(SEC, max_items=2)
        self.assertEqual([p["aweme_id"] for p in mid_res["posts"]], ["a", "b"])
        self.assertTrue(mid_res["has_more"])
        self.assertEqual(mid_res["next_cursor"], 0)

        err = await _async_signer()
        err._client.get.return_value = httpx.Response(
            503, json={"error": "managed_read_unavailable", "detail": "down"},
        )
        with self.assertRaises(ManagedReadUnavailableError):
            await err.full_profile_with_posts("@nasa")

        capped = await _async_signer()
        capped._client.get.side_effect = [
            httpx.Response(200, json=_posts_page([f"p{i}"], next_cursor=i + 1, has_more=1))
            for i in range(60)
        ]
        self.assertEqual(len(await capped.all_creator_posts(SEC)), 50)
        self.assertEqual(capped._client.get.await_count, 50)


if __name__ == "__main__":
    unittest.main()
