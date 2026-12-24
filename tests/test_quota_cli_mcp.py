"""Unit tests for quota headers/warnings, QuotaExceededError, CLI, MCP server, and agent docs."""
from __future__ import annotations

import asyncio
import io
import json
import sys
import types
import unittest
import warnings
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

import tiktokflow
from tiktokflow import AuthError, QuotaExceededError, QuotaStatus, RateLimitError
from tiktokflow.cli import main as cli_main
from tiktokflow.core.quota import maybe_warn_quota, parse_quota_headers
from tiktokflow.mcp_server import (
    build_mcp_server,
    get_comments,
    get_feed,
    get_quota,
    get_user,
    get_user_posts,
    get_video,
    main as mcp_main,
    search_videos,
)
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner
from tiktokflow.web.signer import RemoteWebSigner

ROOT = Path(__file__).resolve().parents[1]


class TestQuotaParsingAndWarnings(unittest.TestCase):
    def test_parse_quota_headers_defensive_with_mocks_and_invalid_values(self) -> None:
        self.assertIsNone(parse_quota_headers(None))
        self.assertIsNone(parse_quota_headers(MagicMock()))
        self.assertIsNone(parse_quota_headers({"x-quota-limit": "not-an-int"}))

        hdrs = httpx.Headers({
            "X-Plan": "starter",
            "X-Quota-Limit": "100000",
            "X-Quota-Remaining": "15000",
            "X-Quota-Reset": "2027-01-01T00:00:00Z",
        })
        status = parse_quota_headers(hdrs)
        self.assertIsInstance(status, QuotaStatus)
        assert status is not None
        self.assertEqual(status.plan, "starter")
        self.assertEqual(status.limit, 100000)
        self.assertEqual(status.remaining, 15000)
        self.assertEqual(status.reset_at, "2027-01-01T00:00:00Z")

    def test_maybe_warn_quota_emits_once_at_or_below_20_percent(self) -> None:
        warned: set[str] = set()
        ok = QuotaStatus(plan="free", limit=2500, remaining=600, reset_at="2027-01-01T00:00:00Z")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertFalse(maybe_warn_quota(ok, warned=warned))
        self.assertEqual(caught, [])

        low = QuotaStatus(plan="free", limit=2500, remaining=500, reset_at="2027-01-01T00:00:00Z")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertTrue(maybe_warn_quota(low, warned=warned))
            self.assertFalse(maybe_warn_quota(low, warned=warned))
        self.assertEqual(len(caught), 1)
        self.assertIn("500/2500", str(caught[0].message))
        self.assertIn("@tiktok_private_api_bot", str(caught[0].message))


class TestSignerQuotaAndErrors(unittest.TestCase):
    def test_remote_signer_records_quota_warns_and_maps_402_401_429(self) -> None:
        signer = RemoteSigner("https://sign.example.com", "sk_test")
        signer._client = MagicMock()

        ok_resp = httpx.Response(
            200,
            json={"headers": {"X-Argus": "a"}, "ts": 1700000000},
            headers={
                "X-Plan": "free",
                "X-Quota-Limit": "2500",
                "X-Quota-Remaining": "400",
                "X-Quota-Reset": "2027-01-01T00:00:00Z",
            },
        )
        signer._client.post.return_value = ok_resp
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            hdrs, ts = signer.sign(query_string="aid=1233")
            signer.sign(query_string="aid=1233")
        self.assertEqual(hdrs["X-Argus"], "a")
        self.assertEqual(ts, 1700000000)
        self.assertEqual(len(caught), 1)
        self.assertEqual(signer.last_quota.plan, "free")
        self.assertEqual(signer.last_quota.remaining, 400)

        # 402 -> QuotaExceededError (subclass of RateLimitError)
        resp_402 = httpx.Response(
            402,
            json={
                "error": "quota_exceeded",
                "plan": "free",
                "limit": 2500,
                "remaining": 0,
                "reset_at": "2027-01-01T00:00:00Z",
                "upgrade_url": "https://t.me/tiktok_private_api_bot?start=upgrade",
            },
            headers={"X-Plan": "free", "X-Quota-Limit": "2500", "X-Quota-Remaining": "0"},
        )
        signer._client.post.return_value = resp_402
        with self.assertRaises(QuotaExceededError) as ctx:
            signer.sign(query_string="aid=1233")
        self.assertIsInstance(ctx.exception, RateLimitError)
        self.assertEqual(ctx.exception.http_status, 402)
        self.assertEqual(ctx.exception.plan, "free")
        self.assertEqual(ctx.exception.limit, 2500)
        self.assertEqual(ctx.exception.remaining, 0)
        self.assertIn("upgrade", ctx.exception.upgrade_url)
        self.assertEqual(signer.last_quota.remaining, 0)

        # 402 headerless JSON with integer reset_at -> QuotaExceededError preserves str(reset_at)
        signer._client.post.return_value = httpx.Response(
            402,
            json={
                "error": "quota_exceeded",
                "plan": "free",
                "limit": 2500,
                "remaining": 0,
                "reset_at": 1798761600,
            },
        )
        with self.assertRaises(QuotaExceededError) as ictx:
            signer.sign(query_string="aid=1233")
        self.assertEqual(ictx.exception.reset_at, "1798761600")

        # 429 quota_exceeded body -> QuotaExceededError; 429 burst -> RateLimitError
        signer._client.post.return_value = httpx.Response(
            429, json={"error": "quota_exceeded", "plan": "free", "limit": 2500, "remaining": 0},
        )
        with self.assertRaises(QuotaExceededError):
            signer.sign(query_string="aid=1233")

        signer._client.post.return_value = httpx.Response(
            429, json={"detail": "slow down"}, headers={"Retry-After": "3"},
        )
        with self.assertRaises(RateLimitError) as rctx:
            signer.sign(query_string="aid=1233")
        self.assertNotIsInstance(rctx.exception, QuotaExceededError)
        self.assertEqual(rctx.exception.retry_after, 3.0)

        # 401 -> AuthError
        signer._client.post.return_value = httpx.Response(401, json={"detail": "unauthorized"})
        with self.assertRaises(AuthError) as actx:
            signer.sign(query_string="aid=1233")
        self.assertEqual(actx.exception.http_status, 401)

        # check_auth
        signer._client.get.return_value = httpx.Response(
            200,
            json={"ok": True, "plan": "starter", "limit": 100000, "remaining": 99950},
            headers={"X-Plan": "starter", "X-Quota-Limit": "100000", "X-Quota-Remaining": "99950"},
        )
        auth_info = signer.check_auth()
        self.assertTrue(auth_info["ok"])
        self.assertEqual(signer.last_quota.plan, "starter")

    def test_async_remote_signer_and_web_signer_quota_and_errors(self) -> None:
        async def _run() -> None:
            asigner = AsyncRemoteSigner("https://sign.example.com", "sk_test")
            asigner._client = MagicMock()
            asigner._client.get = AsyncMock(return_value=httpx.Response(
                200,
                json={"ok": True, "plan": "pro", "limit": 500000, "remaining": 499000},
                headers={"X-Plan": "pro", "X-Quota-Limit": "500000", "X-Quota-Remaining": "499000"},
            ))
            info = await asigner.check_auth()
            self.assertEqual(info["plan"], "pro")
            self.assertEqual(asigner.last_quota.limit, 500000)

            asigner._client.post = AsyncMock(return_value=httpx.Response(
                402, json={"error": "quota_exceeded", "plan": "pro", "limit": 500000, "remaining": 0},
            ))
            with self.assertRaises(QuotaExceededError):
                await asigner.sign(query_string="aid=1233")

        asyncio.run(_run())

        wsigner = RemoteWebSigner("https://sign.example.com", "sk_test")
        wsigner._client = MagicMock()
        wsigner._client.post.return_value = httpx.Response(
            402, json={"error": "quota_exceeded", "plan": "free", "limit": 2500, "remaining": 0},
        )
        with self.assertRaises(QuotaExceededError):
            wsigner.sign("https://www.tiktok.com/api/item/detail/")


class TestCLIAndMCP(unittest.TestCase):
    def test_cli_subcommands_json_stdout_and_error_exit(self) -> None:
        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None
        mock_client.user.info.return_value = {"user": {"unique_id": "tiktok"}}
        mock_client.video.detail.return_value = {"aweme_detail": {"aweme_id": "123"}}
        mock_client.search.general.return_value = {"data": [{"item": 1}]}
        mock_client.feed.for_you.return_value = {"aweme_list": [{"aweme_id": "999"}]}
        mock_client.video.public_posts.return_value = {"aweme_list": [{"aweme_id": "777"}], "_partial": True}
        mock_client.comment.list.return_value = {"comments": [{"cid": "c1"}]}

        with patch("tiktokflow.cli.TikTokAPI", return_value=mock_client):
            for argv, key in (
                (["--api-key", "sk_t", "user", "tiktok"], "user"),
                (["--api-key", "sk_t", "video", "123"], "aweme_detail"),
                (["--api-key", "sk_t", "search", "ai", "--count", "5"], "data"),
                (["--api-key", "sk_t", "feed", "--count", "3"], "aweme_list"),
                (["--api-key", "sk_t", "user-posts", "tiktok", "--count", "5"], "aweme_list"),
                (["--api-key", "sk_t", "comments", "123", "--count", "10"], "comments"),
            ):
                buf = io.StringIO()
                with patch("sys.stdout", buf):
                    rc = cli_main(argv)
                self.assertEqual(rc, 0)
                parsed = json.loads(buf.getvalue())
                self.assertIn(key, parsed)

        mock_signer = MagicMock()
        mock_signer.__enter__.return_value = mock_signer
        mock_signer.__exit__.return_value = None
        mock_signer.check_auth.return_value = {"ok": True, "plan": "free", "remaining": 2400}
        mock_signer.last_quota = QuotaStatus(plan="free", limit=2500, remaining=2400)
        buf = io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=mock_signer), patch("sys.stdout", buf):
            rc = cli_main(["--api-key", "sk_t", "quota"])
        self.assertEqual(rc, 0)
        q = json.loads(buf.getvalue())
        self.assertEqual(q["plan"], "free")
        self.assertEqual(q["limit"], 2500)

        err_buf = io.StringIO()
        mock_client.user.info.side_effect = QuotaExceededError(
            "quota exceeded", plan="free", limit=2500, remaining=0, upgrade_url="https://t.me/bot",
        )
        with patch("tiktokflow.cli.TikTokAPI", return_value=mock_client), patch("sys.stderr", err_buf):
            rc = cli_main(["--api-key", "sk_t", "user", "tiktok"])
        self.assertEqual(rc, 2)
        err_json = json.loads(err_buf.getvalue())
        self.assertEqual(err_json["error"], "QuotaExceededError")
        self.assertEqual(err_json["plan"], "free")

    def test_cli_doctor_missing_skip_live_errors_and_live_checks(self) -> None:
        # 1. Missing key -> exit 2 with bot hint
        buf = io.StringIO()
        with patch.dict("os.environ", {"TIKTOKFLOW_API_KEY": ""}, clear=False), patch("sys.stdout", buf):
            rc = cli_main(["doctor"])
        self.assertEqual(rc, 2)
        res = json.loads(buf.getvalue())
        self.assertFalse(res["ok"])
        self.assertFalse(res["checks"]["api_key"]["ok"])
        self.assertIn("@tiktok_private_api_bot", res["hints"][0])

        # 2. --skip-live with valid auth -> exit 0
        mock_signer = MagicMock()
        mock_signer.__enter__.return_value = mock_signer
        mock_signer.__exit__.return_value = None
        mock_signer.check_auth.return_value = {"ok": True, "plan": "pro", "limit": 500000, "remaining": 499000}
        mock_signer.last_quota = QuotaStatus(plan="pro", limit=500000, remaining=499000, reset_at="2027-01-01")
        buf = io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=mock_signer), patch("sys.stdout", buf):
            rc = cli_main(["--api-key", "sk_valid_1234", "doctor", "--skip-live"])
        self.assertEqual(rc, 0)
        res2 = json.loads(buf.getvalue())
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["checks"]["auth"]["plan"], "pro")
        self.assertTrue(res2["checks"]["feed"]["skipped"])

        # 3. 402 QuotaExceededError -> exit 2 with upgrade hint
        mock_signer.check_auth.side_effect = QuotaExceededError(
            "exhausted", plan="free", limit=2500, remaining=0, upgrade_url="https://t.me/bot",
        )
        buf = io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=mock_signer), patch("sys.stdout", buf):
            rc = cli_main(["--api-key", "sk_valid_1234", "doctor"])
        self.assertEqual(rc, 2)
        res3 = json.loads(buf.getvalue())
        self.assertFalse(res3["ok"])
        self.assertEqual(res3["checks"]["auth"]["error"], "QuotaExceededError")
        self.assertIn("/upgrade", res3["hints"][0])

        # 4. Live checks pass -> exit 0; feed empty -> exit 1 with proxy hint
        mock_signer.check_auth.side_effect = None
        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None
        mock_client.feed.for_you.return_value = {"aweme_list": [{"aweme_id": "1"}]}
        mock_client.user.profile_other.return_value = {"user": {"uid": "107955", "unique_id": "tiktok"}}
        buf = io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=mock_signer), \
                patch("tiktokflow.cli.TikTokAPI", return_value=mock_client), \
                patch("sys.stdout", buf):
            rc = cli_main(["--api-key", "sk_valid_1234", "doctor"])
        self.assertEqual(rc, 0)
        res4 = json.loads(buf.getvalue())
        self.assertTrue(res4["ok"])
        self.assertEqual(res4["checks"]["feed"]["count"], 1)
        self.assertEqual(res4["checks"]["profile"]["unique_id"], "tiktok")

        mock_client.feed.for_you.return_value = {"aweme_list": []}
        buf = io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=mock_signer), \
                patch("tiktokflow.cli.TikTokAPI", return_value=mock_client), \
                patch("sys.stdout", buf):
            rc = cli_main(["--api-key", "sk_valid_1234", "doctor"])
        self.assertEqual(rc, 1)
        res5 = json.loads(buf.getvalue())
        self.assertFalse(res5["ok"])
        self.assertFalse(res5["checks"]["feed"]["ok"])
        self.assertTrue(res5["hints"])

    def test_mcp_tools_and_server_registration(self) -> None:
        with patch("tiktokflow.mcp_server.fetch_user", return_value={"user": {"unique_id": "tiktok"}}), \
                patch("tiktokflow.mcp_server.fetch_video", return_value={"aweme_detail": {"aweme_id": "1"}}), \
                patch("tiktokflow.mcp_server.fetch_search", return_value={"data": []}), \
                patch("tiktokflow.mcp_server.fetch_feed", return_value={"aweme_list": []}), \
                patch("tiktokflow.mcp_server.fetch_user_posts", return_value={"aweme_list": [{"aweme_id": "5"}]}), \
                patch("tiktokflow.mcp_server.fetch_comments", return_value={"comments": [{"cid": "c1"}]}), \
                patch("tiktokflow.mcp_server.fetch_quota", return_value={"plan": "starter", "remaining": 99999}):
            self.assertEqual(get_user("tiktok")["user"]["unique_id"], "tiktok")
            self.assertEqual(get_video("1")["aweme_detail"]["aweme_id"], "1")
            self.assertEqual(search_videos("ai")["data"], [])
            self.assertEqual(get_feed()["aweme_list"], [])
            self.assertEqual(get_user_posts("tiktok")["aweme_list"][0]["aweme_id"], "5")
            self.assertEqual(get_comments("1")["comments"][0]["cid"], "c1")
            self.assertEqual(get_quota()["plan"], "starter")

        with patch(
            "tiktokflow.mcp_server.fetch_quota",
            side_effect=QuotaExceededError("exhausted", plan="free", limit=2500, remaining=0, upgrade_url="https://t.me/bot"),
        ):
            res = get_quota()
            self.assertEqual(res["error"], "QuotaExceededError")
            self.assertEqual(res["upgrade_url"], "https://t.me/bot")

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

        fake_fastmcp = types.ModuleType("mcp.server.fastmcp")
        fake_fastmcp.FastMCP = _FakeFastMCP  # type: ignore[attr-defined]
        fake_server = types.ModuleType("mcp.server")
        fake_pkg = types.ModuleType("mcp")
        with patch.dict(sys.modules, {"mcp": fake_pkg, "mcp.server": fake_server, "mcp.server.fastmcp": fake_fastmcp}):
            srv = build_mcp_server()
            self.assertEqual(srv.name, "tiktokflow")
            self.assertEqual(
                registered,
                [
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
                ],
            )

        err_buf = io.StringIO()
        with patch("tiktokflow.mcp_server.build_mcp_server", side_effect=ImportError("install mcp")), \
                patch("sys.stderr", err_buf):
            self.assertEqual(mcp_main(), 1)
        self.assertIn("install mcp", err_buf.getvalue())

    def test_packaging_and_agent_docs_present(self) -> None:
        self.assertIn("QuotaExceededError", tiktokflow.__all__)
        self.assertIn("QuotaStatus", tiktokflow.__all__)
        self.assertTrue((ROOT / "SKILL.md").is_file())
        self.assertTrue((ROOT / "llms.txt").is_file())
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('tiktokflow = "tiktokflow.cli:main"', pyproject)
        self.assertIn('tiktokflow-mcp = "tiktokflow.mcp_server:main"', pyproject)
        self.assertIn('mcp = ["mcp>=1.0"]', pyproject)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("2,500 req/mo", readme)
        self.assertIn("mcp-flow-google", readme)
        self.assertIn("tiktokflow-mcp", readme)


if __name__ == "__main__":
    unittest.main()
