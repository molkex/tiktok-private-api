"""Unit tests for RemoteSigner/AsyncRemoteSigner social sticky-write routes."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

import httpx

from tiktokflow import InvalidRequest, QuotaExceededError, ServerError
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner

SIGN_URL = "https://sign.example.com"
UPGRADE_URL = "https://t.me/tiktok_private_api_bot?start=upgrade"


def _quota_headers(*, remaining=499995):
    return {
        "X-Plan": "pro",
        "X-Quota-Limit": "500000",
        "X-Quota-Remaining": str(remaining),
        "X-Quota-Reset": "1798761600",
    }


def _sync_signer():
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
    signer._client.post = AsyncMock()
    signer._client.aclose = AsyncMock()
    await original.aclose()
    return signer


class TestRemoteSignerSocial(unittest.TestCase):
    def test_social_post_routes_payloads_and_quota_headers(self) -> None:
        signer = _sync_signer()
        job = {"job_id": 7, "position": 1, "eta_seconds": 11.0, "cost": 5}
        signer._client.post.return_value = httpx.Response(
            200, json=job, headers=_quota_headers(),
        )

        self.assertEqual(
            signer.social_follow(" 12345 ", sec_user_id="sec", action=0, channel_id=5, from_from=0, account_uid="acc"),
            job,
        )
        signer._client.post.assert_called_with(
            f"{SIGN_URL}/v1/social/follow",
            json={
                "user_id": "12345",
                "sec_user_id": "sec",
                "action": 0,
                "channel_id": 5,
                "from_from": 0,
                "account_uid": "acc",
            },
        )
        assert signer.last_quota is not None
        self.assertEqual(
            (signer.last_quota.plan, signer.last_quota.limit, signer.last_quota.remaining, signer.last_quota.reset_at),
            ("pro", 500000, 499995, "1798761600"),
        )

        self.assertEqual(signer.social_like(741234567890), job)
        signer._client.post.assert_called_with(
            f"{SIGN_URL}/v1/social/like",
            json={"aweme_id": "741234567890", "action": 1, "account_uid": "default"},
        )
        self.assertEqual(signer.social_comment("741", "hello world", account_uid="acc"), job)
        signer._client.post.assert_called_with(
            f"{SIGN_URL}/v1/social/comment",
            json={"aweme_id": "741", "text": "hello world", "account_uid": "acc"},
        )
        self.assertEqual(signer.social_collect("741", action=0), job)
        signer._client.post.assert_called_with(
            f"{SIGN_URL}/v1/social/collect",
            json={"aweme_id": "741", "action": 0, "account_uid": "default"},
        )

    def test_social_status_get_and_quota_headers(self) -> None:
        signer = _sync_signer()
        status = {"job_id": 7, "status": "done", "result": {"ok": True}}
        signer._client.get.return_value = httpx.Response(
            200, json=status, headers=_quota_headers(remaining=499990),
        )
        self.assertEqual(signer.social_status("7"), status)
        signer._client.get.assert_called_once_with(f"{SIGN_URL}/v1/social/status/7")
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 499990)

    def test_social_validation_errors_do_not_send_requests(self) -> None:
        signer = _sync_signer()
        cases = [
            lambda: signer.social_follow(),
            lambda: signer.social_follow("   "),
            lambda: signer.social_follow("1", action=2),
            lambda: signer.social_follow("1", channel_id="x"),
            lambda: signer.social_like(""),
            lambda: signer.social_like(True),
            lambda: signer.social_like("1", action=-1),
            lambda: signer.social_comment("1", "   "),
            lambda: signer.social_comment("1", None),
            lambda: signer.social_collect(" "),
            lambda: signer.social_status(0),
            lambda: signer.social_status(True),
            lambda: signer.social_status("abc"),
        ]
        for idx, call in enumerate(cases):
            with self.subTest(case=idx), self.assertRaises(InvalidRequest):
                call()
        signer._client.post.assert_not_called()
        signer._client.get.assert_not_called()

    def test_social_error_mapping_402_and_503_and_malformed(self) -> None:
        signer = _sync_signer()
        signer._client.post.return_value = httpx.Response(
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
            signer.social_like("741")
        self.assertEqual(ctx.exception.code, "plan_required")
        self.assertEqual(ctx.exception.plan, "free")
        self.assertEqual(ctx.exception.required_plans, ["starter", "pro"])
        self.assertEqual(ctx.exception.http_status, 402)
        self.assertIn("social_like requires a paid plan", str(ctx.exception))

        signer._client.post.return_value = httpx.Response(
            402,
            json={"error": "quota_exceeded", "plan": "starter", "limit": 100000, "remaining": 0},
        )
        with self.assertRaises(QuotaExceededError) as qctx:
            signer.social_follow("123")
        self.assertEqual(qctx.exception.code, "quota_exceeded")
        self.assertEqual(qctx.exception.limit, 100000)
        self.assertEqual(qctx.exception.http_status, 402)

        signer._client.post.return_value = httpx.Response(
            503,
            json={
                "error": "sticky_write_worker_offline",
                "detail": "Hosted sticky-write device worker is not attached yet.",
            },
        )
        with self.assertRaises(ServerError) as sctx:
            signer.social_collect("741")
        self.assertEqual(sctx.exception.code, "sticky_write_worker_offline")
        self.assertEqual(sctx.exception.http_status, 503)
        self.assertIn("social_collect unavailable (HTTP 503)", str(sctx.exception))
        self.assertIn("not attached yet", str(sctx.exception))

        signer._client.post.return_value = httpx.Response(200, text="not json")
        with self.assertRaises(ServerError) as mctx:
            signer.social_comment("741", "hi")
        self.assertEqual(mctx.exception.http_status, 200)
        self.assertIn("unexpected response", str(mctx.exception))

        signer._client.get.return_value = httpx.Response(
            503,
            json={
                "error": "sticky_write_worker_offline",
                "detail": "Hosted sticky-write device worker is unreachable.",
            },
        )
        with self.assertRaises(ServerError) as gctx:
            signer.social_status(7)
        self.assertEqual(gctx.exception.code, "sticky_write_worker_offline")
        self.assertIn("social_status unavailable (HTTP 503)", str(gctx.exception))


class TestAsyncRemoteSignerSocial(unittest.IsolatedAsyncioTestCase):
    async def test_async_social_routes_payloads_status_and_quota(self) -> None:
        signer = await _async_signer()
        job = {"job_id": 9, "position": 2, "eta_seconds": 22.0, "cost": 5}
        signer._client.post.return_value = httpx.Response(
            200, json=job, headers=_quota_headers(remaining=499980),
        )
        self.assertEqual(
            await signer.social_follow(user_id="123", sec_user_id="sec"),
            job,
        )
        signer._client.post.assert_awaited_with(
            f"{SIGN_URL}/v1/social/follow",
            json={
                "user_id": "123",
                "sec_user_id": "sec",
                "action": 1,
                "channel_id": 3,
                "from_from": -1,
                "account_uid": "default",
            },
        )
        assert signer.last_quota is not None
        self.assertEqual(signer.last_quota.remaining, 499980)

        self.assertEqual(await signer.social_like("741", action=0, account_uid="acc"), job)
        signer._client.post.assert_awaited_with(
            f"{SIGN_URL}/v1/social/like",
            json={"aweme_id": "741", "action": 0, "account_uid": "acc"},
        )
        self.assertEqual(await signer.social_comment(741, "nice"), job)
        signer._client.post.assert_awaited_with(
            f"{SIGN_URL}/v1/social/comment",
            json={"aweme_id": "741", "text": "nice", "account_uid": "default"},
        )
        self.assertEqual(await signer.social_collect("741"), job)

        status = {"job_id": 9, "status": "done", "result": {"ok": True}}
        signer._client.get.return_value = httpx.Response(
            200, json=status, headers=_quota_headers(),
        )
        self.assertEqual(await signer.social_status(9), status)
        signer._client.get.assert_awaited_once_with(f"{SIGN_URL}/v1/social/status/9")

    async def test_async_social_validation_and_errors(self) -> None:
        signer = await _async_signer()
        with self.assertRaises(InvalidRequest):
            await signer.social_follow()
        with self.assertRaises(InvalidRequest):
            await signer.social_comment("741", " ")
        with self.assertRaises(InvalidRequest):
            await signer.social_status(-1)
        self.assertEqual(signer._client.post.await_count, 0)
        self.assertEqual(signer._client.get.await_count, 0)

        signer._client.post.return_value = httpx.Response(
            402,
            json={
                "error": "plan_required",
                "plan": "free",
                "required_plans": ["starter", "pro"],
                "upgrade_url": UPGRADE_URL,
            },
        )
        with self.assertRaises(QuotaExceededError) as ctx:
            await signer.social_like("741")
        self.assertEqual(ctx.exception.code, "plan_required")
        self.assertEqual(ctx.exception.plan, "free")

        signer._client.post.return_value = httpx.Response(
            402,
            json={"error": "quota_exceeded", "plan": "starter", "limit": 100000, "remaining": 0},
        )
        with self.assertRaises(QuotaExceededError) as qctx:
            await signer.social_comment("741", "hi")
        self.assertEqual(qctx.exception.code, "quota_exceeded")

        signer._client.post.return_value = httpx.Response(
            503,
            json={
                "error": "sticky_write_worker_offline",
                "detail": "Hosted sticky-write device worker is not attached yet.",
            },
        )
        with self.assertRaises(ServerError) as sctx:
            await signer.social_follow("123")
        self.assertEqual(sctx.exception.http_status, 503)
        self.assertEqual(sctx.exception.code, "sticky_write_worker_offline")
        self.assertIn("social_follow unavailable (HTTP 503)", str(sctx.exception))
        self.assertIn("not attached yet", str(sctx.exception))

        signer._client.get.return_value = httpx.Response(200, text="not json")
        with self.assertRaises(ServerError) as mctx:
            await signer.social_status(1)
        self.assertIn("unexpected response", str(mctx.exception))


if __name__ == "__main__":
    unittest.main()
