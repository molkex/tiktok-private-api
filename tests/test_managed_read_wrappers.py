"""Unit tests for managed-read RemoteSigner wrappers: user_profile, comments, iter_comments."""
from __future__ import annotations

import unittest
import warnings
from unittest.mock import AsyncMock, MagicMock, call

import httpx

from tiktokflow import (
    AuthError,
    InvalidRequest,
    QuotaExceededError,
    RateLimitError,
    ServerError,
)
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner

SIGN_URL = "https://sign.example.com"
SEC = "MS4wLjABAAAAexample"
AWEME = "7300000000000000001"
USER_PROFILE_ENDPOINT = f"{SIGN_URL}/v1/data/user_profile"
COMMENTS_ENDPOINT = f"{SIGN_URL}/v1/data/comments"
UPGRADE_URL = "https://t.me/tiktok_private_api_bot?start=upgrade"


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


def _user_payload(**overrides):
    user = {
        "uid": "107955",
        "unique_id": "tiktok",
        "nickname": "TikTok",
        "signature": "Make Your Day",
        "sec_uid": SEC,
        "follower_count": 100,
        "following_count": 5,
        "aweme_count": 10,
        "total_favorited": 1000,
        "verified": True,
    }
    user.update(overrides.pop("user", {}))
    payload = {"user": user, "cost": 1}
    payload.update(overrides)
    return payload


def _comment(cid="c1", **overrides):
    item = {
        "cid": cid,
        "text": f"comment {cid}",
        "aweme_id": AWEME,
        "create_time": 1700000000,
        "digg_count": 3,
        "reply_comment_total": 1,
        "user": {"uid": "42", "unique_id": "alice", "nickname": "Alice"},
    }
    item.update(overrides)
    return item


def _comments_payload(cids=("c1",), *, cursor=0, has_more=0, cost=2):
    return {
        "comments": [_comment(cid) for cid in cids],
        "cursor": cursor,
        "has_more": has_more,
        "cost": cost,
    }


class TestRemoteSignerUserProfile(unittest.TestCase):
    def test_user_profile_username_normalized_and_quota_headers(self) -> None:
        signer = _remote_signer()
        payload = _user_payload()
        signer._client.get.return_value = httpx.Response(200, json=payload, headers=_quota_headers())
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = signer.user_profile("  @nasa  ")
        self.assertEqual(result, payload)
        signer._client.get.assert_called_once_with(
            USER_PROFILE_ENDPOINT, params={"username": "nasa"},
        )
        self.assertEqual(caught, [])
        quota = signer.last_quota
        assert quota is not None
        self.assertEqual(
            (quota.plan, quota.limit, quota.remaining, quota.reset_at),
            ("starter", 100000, 99000, "1798761600"),
        )

    def test_user_profile_sends_only_nonempty_params_and_keeps_sec_as_is(self) -> None:
        signer = _remote_signer()
        payload = _user_payload()
        signer._client.get.return_value = httpx.Response(200, json=payload)
        self.assertEqual(signer.user_profile("@nasa", f"  {SEC}  "), payload)
        self.assertEqual(
            signer._client.get.call_args_list[-1],
            call(USER_PROFILE_ENDPOINT, params={"username": "nasa", "sec_user_id": SEC}),
        )
        self.assertEqual(signer.user_profile(sec_user_id=SEC), payload)
        self.assertEqual(
            signer._client.get.call_args_list[-1],
            call(USER_PROFILE_ENDPOINT, params={"sec_user_id": SEC}),
        )
        self.assertEqual(signer.user_profile("   ", sec_user_id=f" {SEC} "), payload)
        self.assertEqual(
            signer._client.get.call_args_list[-1],
            call(USER_PROFILE_ENDPOINT, params={"sec_user_id": SEC}),
        )
        self.assertEqual(signer.user_profile(username="@@nasa", sec_user_id="   "), payload)
        self.assertEqual(
            signer._client.get.call_args_list[-1],
            call(USER_PROFILE_ENDPOINT, params={"username": "nasa"}),
        )

    def test_user_profile_rejects_invalid_arguments_without_request(self) -> None:
        signer = _remote_signer()
        cases = [
            ((), {}),
            (("",), {}),
            (("   ",), {}),
            (("@",), {}),
            ((" @ ",), {}),
            (("", "   "), {}),
            ((None,), {}),
            ((123,), {}),
            ((), {"username": [], "sec_user_id": {}}),
        ]
        for args, kwargs in cases:
            with self.subTest(args=args, kwargs=kwargs), self.assertRaises(InvalidRequest) as ctx:
                signer.user_profile(*args, **kwargs)
            self.assertIn("username or sec_user_id", str(ctx.exception))
        signer._client.get.assert_not_called()

    def test_user_profile_402_plan_required_raises_quota_exceeded(self) -> None:
        signer = _remote_signer()
        payload = {
            "error": "plan_required",
            "plan": "free",
            "required_plans": ["starter", "pro", "scale", "payg", "paid"],
            "upgrade_url": UPGRADE_URL,
        }
        signer._client.get.return_value = httpx.Response(402, json=payload, headers={"X-Plan": "free"})
        with self.assertRaises(QuotaExceededError) as ctx:
            signer.user_profile("@nasa")
        exc = ctx.exception
        self.assertEqual(exc.http_status, 402)
        self.assertEqual(exc.code, "plan_required")
        self.assertEqual(exc.plan, "free")
        self.assertIsNone(exc.limit)
        self.assertEqual(exc.remaining, 0)
        self.assertEqual(exc.reset_at, "")
        self.assertEqual(exc.upgrade_url, UPGRADE_URL)
        self.assertEqual(exc.required_plans, payload["required_plans"])
        self.assertIn("user_profile requires a paid plan", str(exc))
        self.assertIn("starter, pro, scale, payg, paid", str(exc))
        assert signer.last_quota is not None
        self.assertEqual((signer.last_quota.plan, signer.last_quota.limit), ("free", None))

    def test_user_profile_402_quota_exceeded_and_429_and_403(self) -> None:
        signer = _remote_signer()
        body = {
            "error": "quota_exceeded",
            "plan": "starter",
            "limit": 100000,
            "remaining": 1,
            "reset_at": 1798761600,
            "upgrade_url": UPGRADE_URL,
        }
        headers = _quota_headers(plan="starter", limit=100000, remaining=1, reset="1798761600")
        signer._client.get.return_value = httpx.Response(402, json=body, headers=headers)
        with self.assertRaises(QuotaExceededError) as ctx:
            signer.user_profile(sec_user_id=SEC)
        exc = ctx.exception
        self.assertEqual(exc.http_status, 402)
        self.assertEqual(exc.code, "quota_exceeded")
        self.assertEqual(exc.plan, "starter")
        self.assertEqual(exc.limit, 100000)
        self.assertEqual(exc.remaining, 1)
        self.assertEqual(exc.reset_at, "1798761600")
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 1)

        signer._client.get.return_value = httpx.Response(
            429, json={"detail": "slow down"}, headers={"Retry-After": "2"},
        )
        with self.assertRaises(RateLimitError) as rctx:
            signer.user_profile(sec_user_id=SEC)
        self.assertNotIsInstance(rctx.exception, QuotaExceededError)
        self.assertEqual(rctx.exception.retry_after, 2.0)

        signer._client.get.return_value = httpx.Response(403, json={"detail": "forbidden"})
        with self.assertRaises(AuthError) as actx:
            signer.user_profile(sec_user_id=SEC)
        self.assertEqual(actx.exception.http_status, 403)

    def test_user_profile_400_422_and_503_errors(self) -> None:
        signer = _remote_signer()
        signer._client.get.return_value = httpx.Response(400, json={"detail": "username is blank"})
        with self.assertRaises(InvalidRequest) as ctx400:
            signer.user_profile("@nasa")
        self.assertEqual(ctx400.exception.http_status, 400)
        self.assertIn("user_profile: username is blank", str(ctx400.exception))

        signer._client.get.return_value = httpx.Response(
            422, json={"detail": [{"loc": ["query", "sec_user_id"], "msg": "too long"}]},
        )
        with self.assertRaises(InvalidRequest) as ctx422:
            signer.user_profile(sec_user_id=SEC)
        self.assertEqual(ctx422.exception.http_status, 422)
        self.assertIn("sec_user_id", str(ctx422.exception))

        body = {"error": "managed_read_unavailable", "detail": "managed read session pool is unavailable"}
        signer._client.get.return_value = httpx.Response(503, json=body, headers=_quota_headers())
        with self.assertRaises(ServerError) as ctx503:
            signer.user_profile("@nasa")
        exc = ctx503.exception
        self.assertNotIsInstance(exc, QuotaExceededError)
        self.assertEqual(exc.http_status, 503)
        self.assertEqual(exc.code, "managed_read_unavailable")
        self.assertIn("user_profile unavailable (HTTP 503)", str(exc))
        self.assertIn("managed read session pool is unavailable", str(exc))
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.plan, "starter")

        signer._client.get.return_value = httpx.Response(503, text="upstream down")
        with self.assertRaises(ServerError) as ctx_text:
            signer.user_profile("@nasa")
        self.assertEqual(ctx_text.exception.code, "service_unavailable")
        self.assertIn("upstream down", str(ctx_text.exception))

    def test_user_profile_malformed_200_raises_server_error(self) -> None:
        signer = _remote_signer()
        responses = [
            httpx.Response(200, text="not json"),
            httpx.Response(200, json=[]),
            httpx.Response(200, json={}),
            httpx.Response(200, json={"cost": 1}),
            httpx.Response(200, json={"user": "not-a-dict", "cost": 1}),
        ]
        for response in responses:
            signer._client.get.return_value = response
            with self.subTest(text=response.text[:40]), self.assertRaises(ServerError) as ctx:
                signer.user_profile("@nasa")
            self.assertEqual(ctx.exception.http_status, 200)
            self.assertIn("user_profile returned an unexpected response", str(ctx.exception))
        signer._client.get.return_value = httpx.Response(200, json={"cost": 1})
        with self.assertRaises(ServerError):
            signer.user_profile("@nasa", raw=True)

    def test_user_profile_normalizes_fields_and_supports_raw_mode(self) -> None:
        signer = _remote_signer()
        raw = {
            "user": {
                "uid": 123,
                "unique_id": "u",
                "nickname": None,
                "follower_count": "42",
                "verified": 1,
                "avatar": "kept",
            },
            "cost": "1",
            "extra": "kept",
        }
        signer._client.get.return_value = httpx.Response(200, json=raw)
        result = signer.user_profile(sec_user_id=SEC)
        self.assertEqual(
            result,
            {
                "user": {
                    "uid": "123",
                    "unique_id": "u",
                    "nickname": "",
                    "signature": "",
                    "sec_uid": "",
                    "follower_count": 42,
                    "following_count": 0,
                    "aweme_count": 0,
                    "total_favorited": 0,
                    "verified": True,
                    "avatar": "kept",
                },
                "cost": 1,
                "extra": "kept",
            },
        )
        raw_result = signer.user_profile(sec_user_id=SEC, raw=True)
        self.assertEqual(raw_result, raw)
        self.assertIsInstance(raw_result["user"]["uid"], int)
        self.assertIsNone(raw_result["user"]["nickname"])

    def test_user_profile_low_quota_warning(self) -> None:
        signer = _remote_signer()
        payload = _user_payload()
        signer._client.get.return_value = httpx.Response(
            200, json=payload, headers=_quota_headers(remaining=400),
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            signer.user_profile("@nasa")
        self.assertEqual(len(caught), 1)
        self.assertIn("400/100000", str(caught[0].message))


class TestRemoteSignerComments(unittest.TestCase):
    def test_comments_success_params_normalization_and_quota(self) -> None:
        signer = _remote_signer()
        payload = _comments_payload(["c1", "c2"], cursor=20, has_more=1)
        signer._client.get.return_value = httpx.Response(
            200, json=payload, headers=_quota_headers(remaining=98000),
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = signer.comments(f"  {AWEME}  ", cursor=10, count=5)
        self.assertEqual(result, payload)
        signer._client.get.assert_called_once_with(
            COMMENTS_ENDPOINT,
            params={"aweme_id": AWEME, "cursor": 10, "count": 5},
        )
        self.assertEqual(caught, [])
        quota = signer.last_quota
        assert quota is not None
        self.assertEqual(
            (quota.plan, quota.limit, quota.remaining, quota.reset_at),
            ("starter", 100000, 98000, "1798761600"),
        )

    def test_comments_defaults_int_aweme_id_and_empty_list_success(self) -> None:
        signer = _remote_signer()
        payload = {"comments": [], "cursor": 0, "has_more": 0, "cost": 2}
        signer._client.get.return_value = httpx.Response(200, json=payload)
        self.assertEqual(signer.comments(AWEME), payload)
        self.assertEqual(
            signer._client.get.call_args_list[-1],
            call(COMMENTS_ENDPOINT, params={"aweme_id": AWEME, "cursor": 0, "count": 20}),
        )
        self.assertEqual(signer.comments(7300000000000000123), payload)
        self.assertEqual(
            signer._client.get.call_args_list[-1],
            call(COMMENTS_ENDPOINT, params={"aweme_id": "7300000000000000123", "cursor": 0, "count": 20}),
        )
        self.assertEqual(signer.comments(AWEME, cursor="7", count="50"), payload)
        self.assertEqual(
            signer._client.get.call_args_list[-1],
            call(COMMENTS_ENDPOINT, params={"aweme_id": AWEME, "cursor": 7, "count": 50}),
        )

    def test_comments_rejects_invalid_arguments_without_request(self) -> None:
        signer = _remote_signer()
        cases = [
            (("",), {}),
            (("   ",), {}),
            ((None,), {}),
            ((True,), {}),
            (([],), {}),
            (({},), {}),
            ((AWEME,), {"cursor": -1}),
            ((AWEME,), {"cursor": "bad"}),
            ((AWEME,), {"cursor": True}),
            ((AWEME,), {"cursor": None}),
            ((AWEME,), {"count": 0}),
            ((AWEME,), {"count": 51}),
            ((AWEME,), {"count": True}),
            ((AWEME,), {"count": "bad"}),
        ]
        for args, kwargs in cases:
            with self.subTest(args=args, kwargs=kwargs), self.assertRaises(InvalidRequest):
                signer.comments(*args, **kwargs)
        signer._client.get.assert_not_called()

    def test_comments_402_plan_required_and_quota_exceeded(self) -> None:
        signer = _remote_signer()
        payload = {
            "error": "plan_required",
            "plan": "free",
            "required_plans": ["starter", "pro"],
            "upgrade_url": UPGRADE_URL,
        }
        signer._client.get.return_value = httpx.Response(402, json=payload, headers={"X-Plan": "free"})
        with self.assertRaises(QuotaExceededError) as ctx:
            signer.comments(AWEME)
        exc = ctx.exception
        self.assertEqual(exc.http_status, 402)
        self.assertEqual(exc.code, "plan_required")
        self.assertEqual(exc.plan, "free")
        self.assertEqual(exc.remaining, 0)
        self.assertEqual(exc.required_plans, ["starter", "pro"])
        self.assertIn("comments requires a paid plan", str(exc))
        self.assertIn("starter, pro", str(exc))
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.plan, "free")

        body = {
            "error": "quota_exceeded",
            "plan": "pro",
            "limit": 500000,
            "remaining": 0,
            "reset_at": 1798761600,
            "upgrade_url": UPGRADE_URL,
        }
        headers = _quota_headers(plan="pro", limit=500000, remaining=0)
        signer._client.get.return_value = httpx.Response(402, json=body, headers=headers)
        with self.assertRaises(QuotaExceededError) as qctx:
            signer.comments(AWEME, cursor=3, count=5)
        qexc = qctx.exception
        self.assertEqual(qexc.code, "quota_exceeded")
        self.assertEqual(qexc.plan, "pro")
        self.assertEqual(qexc.limit, 500000)
        self.assertEqual(qexc.remaining, 0)
        self.assertEqual(qexc.reset_at, "1798761600")
        signer._client.get.assert_called_with(
            COMMENTS_ENDPOINT, params={"aweme_id": AWEME, "cursor": 3, "count": 5},
        )

    def test_comments_503_429_403_400_422_errors(self) -> None:
        signer = _remote_signer()
        body = {"error": "managed_read_unavailable", "detail": "managed read session pool is empty"}
        headers = _quota_headers(plan="starter", limit=100000, remaining=90000)
        signer._client.get.return_value = httpx.Response(503, json=body, headers=headers)
        with self.assertRaises(ServerError) as ctx503:
            signer.comments(AWEME)
        exc = ctx503.exception
        self.assertNotIsInstance(exc, QuotaExceededError)
        self.assertEqual(exc.http_status, 503)
        self.assertEqual(exc.code, "managed_read_unavailable")
        self.assertIn("comments unavailable (HTTP 503)", str(exc))
        self.assertIn("managed read session pool is empty", str(exc))
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 90000)

        signer._client.get.return_value = httpx.Response(503, text="upstream down")
        with self.assertRaises(ServerError) as ctx_text:
            signer.comments(AWEME)
        self.assertEqual(ctx_text.exception.code, "service_unavailable")
        self.assertIn("upstream down", str(ctx_text.exception))

        signer._client.get.return_value = httpx.Response(
            429, json={"detail": "rate limit exceeded"}, headers={"Retry-After": "5"},
        )
        with self.assertRaises(RateLimitError) as rctx:
            signer.comments(AWEME)
        self.assertNotIsInstance(rctx.exception, QuotaExceededError)
        self.assertEqual(rctx.exception.retry_after, 5.0)

        signer._client.get.return_value = httpx.Response(403, json={"detail": "forbidden"})
        with self.assertRaises(AuthError) as actx:
            signer.comments(AWEME)
        self.assertEqual(actx.exception.http_status, 403)

        signer._client.get.return_value = httpx.Response(400, json={"detail": "aweme_id is required"})
        with self.assertRaises(InvalidRequest) as ctx400:
            signer.comments(AWEME)
        self.assertEqual(ctx400.exception.http_status, 400)
        self.assertIn("comments: aweme_id is required", str(ctx400.exception))

        signer._client.get.return_value = httpx.Response(
            422, json={"detail": [{"loc": ["query", "count"], "msg": "must be <= 50"}]},
        )
        with self.assertRaises(InvalidRequest) as ctx422:
            signer.comments(AWEME)
        self.assertEqual(ctx422.exception.http_status, 422)
        self.assertIn("count", str(ctx422.exception))

    def test_comments_malformed_200_raises_server_error(self) -> None:
        signer = _remote_signer()
        responses = [
            httpx.Response(200, text="not json"),
            httpx.Response(200, json=[]),
            httpx.Response(200, json={}),
            httpx.Response(200, json={"cost": 2}),
            httpx.Response(200, json={"comments": "nope", "cost": 2}),
            httpx.Response(200, json={"comments": [1], "cost": 2}),
        ]
        for response in responses:
            signer._client.get.return_value = response
            with self.subTest(text=response.text[:40]), self.assertRaises(ServerError) as ctx:
                signer.comments(AWEME)
            self.assertEqual(ctx.exception.http_status, 200)
            self.assertIn("comments returned an unexpected response", str(ctx.exception))
        signer._client.get.return_value = httpx.Response(200, json={"comments": "nope"})
        with self.assertRaises(ServerError):
            signer.comments(AWEME, raw=True)

    def test_comments_normalizes_items_and_supports_raw_mode(self) -> None:
        signer = _remote_signer()
        raw = {
            "comments": [
                {
                    "cid": 7,
                    "text": "hi",
                    "aweme_id": AWEME,
                    "create_time": "1700000000",
                    "digg_count": 2,
                    "reply_comment_total": 0,
                    "user": {"uid": 42, "unique_id": "alice", "nickname": "Alice", "extra": "x"},
                    "extra": "y",
                },
                {"cid": "c2"},
            ],
            "cursor": "5",
            "has_more": True,
            "cost": "2",
            "extra": "top",
        }
        signer._client.get.return_value = httpx.Response(200, json=raw)
        result = signer.comments(AWEME)
        self.assertEqual(
            result,
            {
                "comments": [
                    {
                        "cid": "7",
                        "text": "hi",
                        "aweme_id": AWEME,
                        "create_time": 1700000000,
                        "digg_count": 2,
                        "reply_comment_total": 0,
                        "user": {"uid": "42", "unique_id": "alice", "nickname": "Alice", "extra": "x"},
                        "extra": "y",
                    },
                    {
                        "cid": "c2",
                        "text": "",
                        "aweme_id": "",
                        "create_time": 0,
                        "digg_count": 0,
                        "reply_comment_total": 0,
                        "user": {"uid": "", "unique_id": "", "nickname": ""},
                    },
                ],
                "cursor": 5,
                "has_more": 1,
                "cost": 2,
                "extra": "top",
            },
        )
        raw_result = signer.comments(AWEME, raw=True)
        self.assertEqual(raw_result, raw)
        self.assertIs(raw_result["has_more"], True)
        self.assertEqual(raw_result["comments"][0]["cid"], 7)

    def test_comments_low_quota_warning(self) -> None:
        signer = _remote_signer()
        signer._client.get.return_value = httpx.Response(
            200, json=_comments_payload(["c1"]), headers=_quota_headers(remaining=400),
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            signer.comments(AWEME)
        self.assertEqual(len(caught), 1)
        self.assertIn("400/100000", str(caught[0].message))


class TestIterComments(unittest.TestCase):
    def test_iter_follows_cursor_until_has_more_false(self) -> None:
        signer = _remote_signer()
        signer.comments = MagicMock(side_effect=[
            _comments_payload(["c1", "c2"], cursor=111, has_more=1),
            _comments_payload(["c3"], cursor=222, has_more=1),
            _comments_payload(["c4"], cursor=333, has_more=0),
        ])
        items = list(signer.iter_comments(AWEME, count=2))
        self.assertEqual([item["cid"] for item in items], ["c1", "c2", "c3", "c4"])
        self.assertEqual(
            signer.comments.call_args_list,
            [
                call(AWEME, cursor=0, count=2),
                call(AWEME, cursor=111, count=2),
                call(AWEME, cursor=222, count=2),
            ],
        )

    def test_iter_respects_max_pages_cursor_and_default_page_cap(self) -> None:
        signer = _remote_signer()

        def _page_for(aweme, *, cursor, count):
            return _comments_payload([f"c{cursor}"], cursor=cursor + 10, has_more=1)

        signer.comments = MagicMock(side_effect=_page_for)
        self.assertEqual(
            [item["cid"] for item in signer.iter_comments(AWEME, 2, count=3, cursor=50)],
            ["c50", "c60"],
        )
        self.assertEqual(
            signer.comments.call_args_list,
            [call(AWEME, cursor=50, count=3), call(AWEME, cursor=60, count=3)],
        )
        signer.comments.reset_mock()
        self.assertEqual(
            [item["cid"] for item in signer.iter_comments(AWEME, max_pages=1, count=5)],
            ["c0"],
        )
        signer.comments.assert_called_once_with(AWEME, cursor=0, count=5)
        signer.comments.reset_mock()
        default_items = list(signer.iter_comments(AWEME))
        self.assertEqual(len(default_items), 10)
        self.assertEqual(signer.comments.call_count, 10)

    def test_iter_limit_stops_mid_page_and_at_exact_boundary(self) -> None:
        signer = _remote_signer()
        signer.comments = MagicMock(side_effect=[
            _comments_payload(["c1", "c2"], cursor=111, has_more=1),
            _comments_payload(["c3", "c4"], cursor=222, has_more=1),
            _comments_payload(["c5"], cursor=333, has_more=0),
        ])
        items = list(signer.iter_comments(AWEME, max_pages=5, limit=3))
        self.assertEqual([item["cid"] for item in items], ["c1", "c2", "c3"])
        self.assertEqual(signer.comments.call_count, 2)

        signer.comments.reset_mock()
        signer.comments.side_effect = [
            _comments_payload(["c1", "c2"], cursor=111, has_more=1),
            _comments_payload(["c3"], cursor=222, has_more=0),
        ]
        self.assertEqual(
            [item["cid"] for item in signer.iter_comments(AWEME, limit=2)],
            ["c1", "c2"],
        )
        self.assertEqual(signer.comments.call_count, 1)

        signer.comments.reset_mock()
        signer.comments.side_effect = [
            _comments_payload(["c1", "c2"], cursor=111, has_more=1),
        ]
        self.assertEqual(
            [item["cid"] for item in signer.iter_comments(AWEME, limit=1)],
            ["c1"],
        )
        self.assertEqual(signer.comments.call_count, 1)

    def test_iter_stops_on_empty_page_has_more_false_cursor_stall_and_invalid_page(self) -> None:
        cases = [
            (_comments_payload([], cursor=111, has_more=1), []),
            (_comments_payload(["c1"], cursor=111, has_more=0), ["c1"]),
            (_comments_payload(["c1"], cursor=111, has_more=False), ["c1"]),
            (_comments_payload(["c1"], cursor=111, has_more="0"), ["c1"]),
            (_comments_payload(["c1"], cursor=111, has_more=None), ["c1"]),
            (_comments_payload(["c1"], cursor=0, has_more=1), ["c1"]),
            ({"comments": [{"cid": "c1"}], "has_more": 1}, ["c1"]),
            (None, []),
        ]
        for page, expected in cases:
            with self.subTest(page=page):
                signer = _remote_signer()
                signer.comments = MagicMock(return_value=page)
                items = list(signer.iter_comments(AWEME, max_pages=5))
                self.assertEqual(signer.comments.call_count, 1)
                self.assertEqual([item["cid"] for item in items], expected)

        signer = _remote_signer()
        signer.comments = MagicMock(side_effect=[
            _comments_payload(["c1"], cursor=111, has_more=1),
            _comments_payload(["c2"], cursor=111, has_more=1),
        ])
        items = list(signer.iter_comments(AWEME, max_pages=5))
        self.assertEqual([item["cid"] for item in items], ["c1", "c2"])
        self.assertEqual(signer.comments.call_count, 2)

    def test_iter_real_http_path_updates_quota_and_params(self) -> None:
        signer = _remote_signer()
        signer._client.get.side_effect = [
            httpx.Response(
                200, json=_comments_payload(["c1", "c2"], cursor=111, has_more=1),
                headers=_quota_headers(remaining=90000),
            ),
            httpx.Response(
                200, json=_comments_payload(["c3"], cursor=222, has_more=0),
                headers=_quota_headers(remaining=88000),
            ),
        ]
        items = list(signer.iter_comments(AWEME, max_pages=5, count=2, cursor=7))
        self.assertEqual([item["cid"] for item in items], ["c1", "c2", "c3"])
        calls = signer._client.get.call_args_list
        self.assertEqual(calls[0].args[0], COMMENTS_ENDPOINT)
        self.assertEqual(calls[0].kwargs["params"], {"aweme_id": AWEME, "cursor": 7, "count": 2})
        self.assertEqual(calls[1].kwargs["params"], {"aweme_id": AWEME, "cursor": 111, "count": 2})
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 88000)

    def test_iter_argument_validation_is_eager(self) -> None:
        signer = _remote_signer()
        signer.comments = MagicMock()
        cases = [
            (("",), {}),
            ((None,), {}),
            ((True,), {}),
            ((AWEME,), {"max_pages": 0}),
            ((AWEME,), {"max_pages": -1}),
            ((AWEME,), {"max_pages": True}),
            ((AWEME,), {"max_pages": "bad"}),
            ((AWEME,), {"max_pages": None}),
            ((AWEME,), {"limit": 0}),
            ((AWEME,), {"limit": -2}),
            ((AWEME,), {"limit": True}),
            ((AWEME,), {"limit": "bad"}),
            ((AWEME,), {"count": 0}),
            ((AWEME,), {"count": 51}),
            ((AWEME,), {"count": True}),
            ((AWEME,), {"cursor": -1}),
            ((AWEME,), {"cursor": True}),
            ((AWEME,), {"cursor": "bad"}),
        ]
        for args, kwargs in cases:
            with self.subTest(args=args, kwargs=kwargs), self.assertRaises(InvalidRequest):
                signer.iter_comments(*args, **kwargs)
        signer.comments.assert_not_called()

    def test_iter_propagates_errors_from_later_page(self) -> None:
        signer = _remote_signer()
        signer.comments = MagicMock(side_effect=[
            _comments_payload(["c1"], cursor=111, has_more=1),
            QuotaExceededError(
                "signing server: comments requires a paid plan",
                plan="free", limit=None, remaining=0, reset_at="",
                upgrade_url=UPGRADE_URL, code="plan_required", http_status=402,
            ),
        ])
        iterator = signer.iter_comments(AWEME, max_pages=2)
        self.assertEqual(next(iterator)["cid"], "c1")
        with self.assertRaises(QuotaExceededError) as ctx:
            next(iterator)
        self.assertEqual(ctx.exception.http_status, 402)
        self.assertEqual(signer.comments.call_count, 2)


class TestAsyncRemoteSignerManagedRead(unittest.IsolatedAsyncioTestCase):
    async def test_async_user_profile_success_validation_quota_and_raw(self) -> None:
        signer = await _async_signer()
        payload = _user_payload()
        signer._client.get.return_value = httpx.Response(200, json=payload, headers=_quota_headers())
        result = await signer.user_profile("@nasa")
        self.assertEqual(result, payload)
        signer._client.get.assert_awaited_once_with(
            USER_PROFILE_ENDPOINT, params={"username": "nasa"},
        )
        assert signer.last_quota is not None
        self.assertEqual((signer.last_quota.plan, signer.last_quota.remaining), ("starter", 99000))

        self.assertEqual(await signer.user_profile(sec_user_id=f" {SEC} "), payload)
        self.assertEqual(
            signer._client.get.await_args_list[-1],
            call(USER_PROFILE_ENDPOINT, params={"sec_user_id": SEC}),
        )
        with self.assertRaises(InvalidRequest):
            await signer.user_profile()
        with self.assertRaises(InvalidRequest):
            await signer.user_profile("   ")
        self.assertEqual(signer._client.get.await_count, 2)

        raw = {"user": {"uid": 123}, "cost": "1", "extra": True}
        signer._client.get.return_value = httpx.Response(200, json=raw)
        self.assertEqual(await signer.user_profile(sec_user_id=SEC, raw=True), raw)
        normalized = await signer.user_profile(sec_user_id=SEC)
        self.assertEqual(normalized["user"]["uid"], "123")
        self.assertEqual(normalized["user"]["nickname"], "")
        self.assertFalse(normalized["user"]["verified"])
        self.assertEqual(normalized["cost"], 1)

    async def test_async_user_profile_errors_and_malformed(self) -> None:
        signer = await _async_signer()
        signer._client.get.return_value = httpx.Response(
            402,
            json={
                "error": "plan_required",
                "plan": "free",
                "required_plans": ["starter", "pro"],
                "upgrade_url": UPGRADE_URL,
            },
            headers={"X-Plan": "free"},
        )
        with self.assertRaises(QuotaExceededError) as ctx:
            await signer.user_profile("@nasa")
        self.assertEqual(ctx.exception.code, "plan_required")
        self.assertEqual(ctx.exception.required_plans, ["starter", "pro"])
        self.assertIn("user_profile requires a paid plan", str(ctx.exception))

        signer._client.get.return_value = httpx.Response(
            402,
            json={"error": "quota_exceeded", "plan": "starter", "limit": 100000, "remaining": 0},
        )
        with self.assertRaises(QuotaExceededError) as qctx:
            await signer.user_profile("@nasa")
        self.assertEqual(qctx.exception.code, "quota_exceeded")
        self.assertEqual(qctx.exception.limit, 100000)

        signer._client.get.return_value = httpx.Response(
            503,
            json={"error": "managed_read_unavailable", "detail": "managed read session pool is unavailable"},
        )
        with self.assertRaises(ServerError) as sctx:
            await signer.user_profile("@nasa")
        self.assertEqual(sctx.exception.http_status, 503)
        self.assertEqual(sctx.exception.code, "managed_read_unavailable")
        self.assertIn("user_profile unavailable (HTTP 503)", str(sctx.exception))

        signer._client.get.return_value = httpx.Response(200, text="not json")
        with self.assertRaises(ServerError) as mctx:
            await signer.user_profile("@nasa")
        self.assertEqual(mctx.exception.http_status, 200)
        self.assertIn("unexpected response", str(mctx.exception))

    async def test_async_comments_success_empty_validation_quota_and_raw(self) -> None:
        signer = await _async_signer()
        payload = _comments_payload(["c1"], cursor=20, has_more=1)
        signer._client.get.return_value = httpx.Response(
            200, json=payload, headers=_quota_headers(remaining=97000),
        )
        result = await signer.comments(f" {AWEME} ", cursor=5, count=10)
        self.assertEqual(result, payload)
        signer._client.get.assert_awaited_once_with(
            COMMENTS_ENDPOINT,
            params={"aweme_id": AWEME, "cursor": 5, "count": 10},
        )
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 97000)

        empty = {"comments": [], "cursor": 0, "has_more": 0, "cost": 2}
        signer._client.get.return_value = httpx.Response(200, json=empty)
        self.assertEqual(await signer.comments(AWEME), empty)
        self.assertEqual(await signer.comments(7300000000000000123), empty)
        self.assertEqual(
            signer._client.get.await_args_list[-1],
            call(COMMENTS_ENDPOINT, params={"aweme_id": "7300000000000000123", "cursor": 0, "count": 20}),
        )

        with self.assertRaises(InvalidRequest):
            await signer.comments("  ")
        with self.assertRaises(InvalidRequest):
            await signer.comments(AWEME, count=0)
        with self.assertRaises(InvalidRequest):
            await signer.comments(AWEME, cursor=-1)
        self.assertEqual(signer._client.get.await_count, 3)

        raw = {"comments": [{"cid": 7, "user": {"uid": 42}}], "cursor": "5", "has_more": True, "cost": "2"}
        signer._client.get.return_value = httpx.Response(200, json=raw)
        self.assertEqual(await signer.comments(AWEME, raw=True), raw)
        normalized = await signer.comments(AWEME)
        self.assertEqual(normalized["comments"][0]["cid"], "7")
        self.assertEqual(normalized["comments"][0]["user"], {"uid": "42", "unique_id": "", "nickname": ""})
        self.assertEqual((normalized["cursor"], normalized["has_more"], normalized["cost"]), (5, 1, 2))

    async def test_async_comments_errors_and_malformed(self) -> None:
        signer = await _async_signer()
        signer._client.get.return_value = httpx.Response(
            402,
            json={"error": "plan_required", "plan": "free", "required_plans": ["starter"], "upgrade_url": UPGRADE_URL},
            headers={"X-Plan": "free"},
        )
        with self.assertRaises(QuotaExceededError) as ctx:
            await signer.comments(AWEME)
        self.assertEqual(ctx.exception.code, "plan_required")
        self.assertEqual(ctx.exception.plan, "free")
        self.assertIn("comments requires a paid plan", str(ctx.exception))

        signer._client.get.return_value = httpx.Response(
            503, json={"error": "managed_read_unavailable", "detail": "managed read session pool is empty"},
        )
        with self.assertRaises(ServerError) as sctx:
            await signer.comments(AWEME)
        self.assertEqual(sctx.exception.http_status, 503)
        self.assertEqual(sctx.exception.code, "managed_read_unavailable")
        self.assertIn("comments unavailable (HTTP 503)", str(sctx.exception))

        signer._client.get.return_value = httpx.Response(200, json={"comments": "nope"})
        with self.assertRaises(ServerError) as mctx:
            await signer.comments(AWEME)
        self.assertEqual(mctx.exception.http_status, 200)
        self.assertIn("comments returned an unexpected response", str(mctx.exception))

        signer._client.get.return_value = httpx.Response(200, json=[])
        with self.assertRaises(ServerError):
            await signer.comments(AWEME)

    async def test_async_iter_comments_paginates_limits_stops_and_validates(self) -> None:
        signer = await _async_signer()
        signer._client.get.side_effect = [
            httpx.Response(
                200, json=_comments_payload(["c1", "c2"], cursor=111, has_more=1),
                headers=_quota_headers(remaining=90000),
            ),
            httpx.Response(
                200, json=_comments_payload(["c3", "c4"], cursor=222, has_more=1),
                headers=_quota_headers(remaining=89000),
            ),
            httpx.Response(
                200, json=_comments_payload(["c5"], cursor=333, has_more=1),
                headers=_quota_headers(remaining=88000),
            ),
        ]
        got = [item async for item in signer.iter_comments(AWEME, max_pages=2, count=2)]
        self.assertEqual([item["cid"] for item in got], ["c1", "c2", "c3", "c4"])
        params = [call.kwargs["params"] for call in signer._client.get.await_args_list]
        self.assertEqual(
            params,
            [
                {"aweme_id": AWEME, "cursor": 0, "count": 2},
                {"aweme_id": AWEME, "cursor": 111, "count": 2},
            ],
        )
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 89000)

        limited = await _async_signer()
        limited.comments = AsyncMock(side_effect=[
            _comments_payload(["c1", "c2"], cursor=111, has_more=1),
            _comments_payload(["c3", "c4"], cursor=222, has_more=1),
        ])
        got_limited = [item async for item in limited.iter_comments(AWEME, max_pages=5, limit=3)]
        self.assertEqual([item["cid"] for item in got_limited], ["c1", "c2", "c3"])
        self.assertEqual(limited.comments.await_count, 2)

        stalled = await _async_signer()
        stalled.comments = AsyncMock(side_effect=[
            _comments_payload(["c1"], cursor=111, has_more=1),
            _comments_payload(["c2"], cursor=111, has_more=1),
        ])
        got_stalled = [item async for item in stalled.iter_comments(AWEME, max_pages=5)]
        self.assertEqual([item["cid"] for item in got_stalled], ["c1", "c2"])
        self.assertEqual(stalled.comments.await_count, 2)

        empty = await _async_signer()
        empty.comments = AsyncMock(return_value=_comments_payload([], cursor=111, has_more=1))
        self.assertEqual([item async for item in empty.iter_comments(AWEME, max_pages=5)], [])
        self.assertEqual(empty.comments.await_count, 1)

        for args, kwargs in [
            (("",), {}),
            ((AWEME,), {"max_pages": 0}),
            ((AWEME,), {"max_pages": True}),
            ((AWEME,), {"limit": 0}),
            ((AWEME,), {"limit": -1}),
            ((AWEME,), {"count": 0}),
            ((AWEME,), {"count": 51}),
            ((AWEME,), {"cursor": -1}),
        ]:
            with self.subTest(args=args, kwargs=kwargs), self.assertRaises(InvalidRequest):
                empty.iter_comments(*args, **kwargs)
        self.assertEqual(empty.comments.await_count, 1)

    async def test_async_iter_comments_propagates_errors(self) -> None:
        signer = await _async_signer()
        signer.comments = AsyncMock(side_effect=[
            _comments_payload(["c1"], cursor=111, has_more=1),
            QuotaExceededError(
                "signing server: comments requires a paid plan",
                plan="free", limit=None, remaining=0, reset_at="",
                upgrade_url=UPGRADE_URL, code="plan_required", http_status=402,
            ),
        ])
        iterator = signer.iter_comments(AWEME, max_pages=2)
        self.assertEqual((await iterator.__anext__())["cid"], "c1")
        with self.assertRaises(QuotaExceededError) as ctx:
            await iterator.__anext__()
        self.assertEqual(ctx.exception.http_status, 402)
        self.assertEqual(signer.comments.await_count, 2)


if __name__ == "__main__":
    unittest.main()
