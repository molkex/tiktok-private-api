"""Unit tests for creator-posts --all and full-profile CLI commands."""
from __future__ import annotations

import io
import json
import os
import unittest
from unittest.mock import MagicMock, patch

import httpx

from tiktokflow import (
    DEFAULT_SIGNING_SERVER,
    AuthError,
    InvalidRequest,
    ManagedReadUnavailableError,
    QuotaExceededError,
)
from tiktokflow.cli import (
    fetch_all_creator_posts,
    fetch_full_profile,
)
from tiktokflow.cli import (
    main as cli_main,
)
from tiktokflow.transport.signer import RemoteSigner

SIGN_URL = "https://sign.example.com"
SEC = "MS4wLjABAAAAexample123"
PROFILE_URL = f"{SIGN_URL}/v1/data/user_profile"
POSTS_URL = f"{SIGN_URL}/v1/data/creator_posts"
UPGRADE_URL = "https://t.me/tiktok_private_api_bot?start=upgrade"


def _quota_headers(*, plan: str = "free", limit: int = 2500, remaining: int = 2495) -> dict[str, str]:
    return {
        "X-Plan": plan,
        "X-Quota-Limit": str(limit),
        "X-Quota-Remaining": str(remaining),
        "X-Quota-Reset": "1798761600",
    }


def _profile_payload(sec_uid: str = SEC, *, cost: int = 1) -> dict:
    return {
        "user": {
            "uid": "107955",
            "unique_id": "nasa",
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


def _posts_page(items: list[str], *, next_cursor: int = 0, has_more: int = 0, cost: int = 2) -> dict:
    return {
        "aweme_list": [{"aweme_id": item} for item in items],
        "has_more": has_more,
        "max_cursor": next_cursor,
        "cost": cost,
    }


def _mock_signer() -> MagicMock:
    signer = MagicMock()
    signer.__enter__.return_value = signer
    signer.__exit__.return_value = None
    return signer


def _real_signer(responses: list[httpx.Response]) -> RemoteSigner:
    signer = RemoteSigner(SIGN_URL, "sk_test")
    original = signer._client
    signer._client = MagicMock()
    original.close()
    signer._client.get.side_effect = list(responses)
    return signer


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with patch("sys.stdout", out), patch("sys.stderr", err):
        rc = cli_main(list(argv))
    return rc, out.getvalue(), err.getvalue()


def _run_cli_help(argv: list[str]) -> tuple[int | str | None, str]:
    out = io.StringIO()
    code: int | str | None = None
    with patch("sys.stdout", out), patch("sys.stderr", io.StringIO()):
        try:
            cli_main(list(argv))
        except SystemExit as exc:
            code = exc.code
    if code is None:
        raise AssertionError("SystemExit was not raised")
    return code, " ".join(out.getvalue().split())


def _quota_error(endpoint: str = "creator_posts") -> QuotaExceededError:
    return QuotaExceededError(
        f"signing server: {endpoint} quota exhausted",
        plan="free",
        limit=2500,
        remaining=0,
        reset_at="1798761600",
        upgrade_url=UPGRADE_URL,
        code="quota_exceeded",
        http_status=402,
    )


def _unavailable_error(endpoint: str = "creator_posts") -> ManagedReadUnavailableError:
    return ManagedReadUnavailableError(
        f"signing server: {endpoint} unavailable (HTTP 503): managed_read_unavailable",
        endpoint=endpoint,
        retry_after=30,
        code="managed_read_unavailable",
        http_status=503,
    )


class TestCreatorPostsAndFullProfileHelp(unittest.TestCase):
    def test_help_lists_full_profile_and_creator_posts_all(self) -> None:
        code, top = _run_cli_help(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("full-profile", top)

        code_cp, cp = _run_cli_help(["creator-posts", "--help"])
        self.assertEqual(code_cp, 0)
        for token in ("--all", "--max-items", "--max-pages", "--count", "--cursor", "all_creator_posts"):
            with self.subTest(token=token):
                self.assertIn(token, cp)

        code_fp, fp = _run_cli_help(["full-profile", "--help"])
        self.assertEqual(code_fp, 0)
        for token in (
            "identifier",
            "--max-pages",
            "--max-items",
            "--count",
            "--cursor",
            "--raw-profile",
            "full_profile_with_posts",
            "Free and paid",
        ):
            with self.subTest(token=token):
                self.assertIn(token, fp)


class TestCreatorPostsAllCLI(unittest.TestCase):
    def test_all_flag_calls_all_creator_posts_with_defaults_and_skips_web_client(self) -> None:
        signer = _mock_signer()
        posts = [{"aweme_id": "1"}, {"aweme_id": "2"}]
        signer.all_creator_posts.return_value = posts
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls, \
                patch("tiktokflow.web.WebClient") as web_cls:
            rc, out, err = _run_cli(["--api-key", "sk_test", "creator-posts", "@nasa", "--all"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        web_cls.assert_not_called()
        signer_cls.assert_called_once_with(DEFAULT_SIGNING_SERVER, "sk_test")
        signer.all_creator_posts.assert_called_once_with(
            "@nasa", max_pages=50, count=20, max_items=None, max_cursor=0,
        )
        signer.creator_posts.assert_not_called()
        self.assertEqual(
            json.loads(out),
            {"identifier": "@nasa", "aweme_list": posts, "post_count": 2},
        )

    def test_all_flag_forwards_pagination_options_and_env_auth(self) -> None:
        signer = _mock_signer()
        signer.all_creator_posts.return_value = [{"aweme_id": "10"}]
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_env"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            rc, out, err = _run_cli([
                "creator-posts", SEC,
                "--all",
                "--max-pages", "3",
                "--max-items", "5",
                "--count", "10",
                "--max-cursor", "77",
                "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc, 0, err)
        signer_cls.assert_called_once_with(SIGN_URL, "sk_env")
        signer.all_creator_posts.assert_called_once_with(
            SEC, max_pages=3, count=10, max_items=5, max_cursor=77,
        )
        self.assertEqual(json.loads(out)["post_count"], 1)

    def test_all_flag_real_signer_resolves_handle_and_paginates(self) -> None:
        signer = _real_signer([
            httpx.Response(200, json=_profile_payload(SEC), headers=_quota_headers(remaining=2499)),
            httpx.Response(200, json=_posts_page(["a", "b"], next_cursor=100, has_more=1)),
            httpx.Response(200, json=_posts_page(["c"], next_cursor=200, has_more=0)),
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "creator-posts", "@nasa",
                "--all", "--count", "2", "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["identifier"], "@nasa")
        self.assertEqual([p["aweme_id"] for p in payload["aweme_list"]], ["a", "b", "c"])
        self.assertEqual(payload["post_count"], 3)
        calls = signer._client.get.call_args_list
        self.assertEqual(calls[0].args[0], PROFILE_URL)
        self.assertEqual(calls[0].kwargs["params"], {"username": "nasa"})
        self.assertEqual(calls[1].args[0], POSTS_URL)
        self.assertEqual(calls[1].kwargs["params"], {"sec_user_id": SEC, "max_cursor": 0, "count": 2})
        self.assertEqual(calls[2].kwargs["params"], {"sec_user_id": SEC, "max_cursor": 100, "count": 2})

    def test_all_flag_validation_and_error_exit_codes(self) -> None:
        # --max-items without --all fails before RemoteSigner
        with patch("tiktokflow.cli.RemoteSigner") as signer_cls:
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "creator-posts", SEC, "--max-items", "5",
            ])
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertEqual(json.loads(err)["error"], "InvalidRequest")
        self.assertIn("--all", json.loads(err)["message"])
        signer_cls.assert_not_called()

        # Negative --max-pages or --max-items with --all fail before RemoteSigner
        for extra in (("--max-pages", "-1"), ("--max-items", "-2")):
            with self.subTest(extra=extra), patch("tiktokflow.cli.RemoteSigner") as signer_cls:
                rc, out, err = _run_cli([
                    "--api-key", "sk_test", "creator-posts", SEC, "--all", *extra,
                ])
                self.assertEqual(rc, 1)
                self.assertEqual(out, "")
                self.assertEqual(json.loads(err)["error"], "InvalidRequest")
                signer_cls.assert_not_called()

        # Missing API key exits 2 before RemoteSigner
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": ""}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner") as signer_cls:
            rc, out, err = _run_cli(["creator-posts", SEC, "--all"])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(err)["error"], "AuthError")
        signer_cls.assert_not_called()

        # QuotaExceededError -> exit 2, ManagedReadUnavailableError -> exit 1 ("ServerError")
        q_signer = _mock_signer()
        q_signer.all_creator_posts.side_effect = _quota_error()
        with patch("tiktokflow.cli.RemoteSigner", return_value=q_signer):
            rc, out, err = _run_cli(["--api-key", "sk_test", "creator-posts", SEC, "--all"])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(err)["error"], "QuotaExceededError")

        s_signer = _mock_signer()
        s_signer.all_creator_posts.side_effect = _unavailable_error()
        with patch("tiktokflow.cli.RemoteSigner", return_value=s_signer):
            rc, out, err = _run_cli(["--api-key", "sk_test", "creator-posts", SEC, "--all"])
        self.assertEqual(rc, 1)
        payload = json.loads(err)
        self.assertEqual(payload["error"], "ServerError")
        self.assertEqual(payload["http_status"], 503)
        self.assertFalse(payload["charged"])

    def test_fetch_all_creator_posts_direct_validation_and_server_override(self) -> None:
        signer = _mock_signer()
        signer.all_creator_posts.return_value = [{"aweme_id": "1"}]
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            res = fetch_all_creator_posts(
                "@nasa", api_key="sk_dir", signing_server=SIGN_URL, max_pages=0,
            )
        signer_cls.assert_called_once_with(SIGN_URL, "sk_dir")
        signer.all_creator_posts.assert_called_once_with(
            "@nasa", max_pages=0, count=20, max_items=None, max_cursor=0,
        )
        self.assertEqual(res, {"identifier": "@nasa", "aweme_list": [{"aweme_id": "1"}], "post_count": 1})
        with self.assertRaises(AuthError):
            fetch_all_creator_posts("@nasa", api_key="")
        with self.assertRaises(InvalidRequest):
            fetch_all_creator_posts("   ", api_key="sk_dir")


class TestFullProfileCLI(unittest.TestCase):
    def test_full_profile_defaults_and_flag_forwarding(self) -> None:
        bundle = {
            "user": _profile_payload()["user"],
            "sec_user_id": SEC,
            "posts": [{"aweme_id": "1"}],
            "post_count": 1,
            "pages_fetched": 1,
            "has_more": False,
            "next_cursor": 0,
            "cost": 3,
        }
        signer = _mock_signer()
        signer.full_profile_with_posts.return_value = bundle
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            rc, out, err = _run_cli(["--api-key", "sk_test", "full-profile", "@nasa"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), bundle)
        signer_cls.assert_called_once_with(DEFAULT_SIGNING_SERVER, "sk_test")
        signer.full_profile_with_posts.assert_called_once_with(
            "@nasa",
            max_pages=50,
            count=20,
            max_items=None,
            max_cursor=0,
            raw_profile=False,
        )

        signer2 = _mock_signer()
        signer2.full_profile_with_posts.return_value = bundle
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_env"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer2) as signer_cls2:
            rc2, out2, err2 = _run_cli([
                "full-profile", SEC,
                "--max-pages", "4",
                "--max-items", "12",
                "--count", "10",
                "--cursor", "9",
                "--raw-profile",
                "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc2, 0, err2)
        signer_cls2.assert_called_once_with(SIGN_URL, "sk_env")
        signer2.full_profile_with_posts.assert_called_once_with(
            SEC,
            max_pages=4,
            count=10,
            max_items=12,
            max_cursor=9,
            raw_profile=True,
        )
        self.assertEqual(json.loads(out2), bundle)

    def test_full_profile_real_signer_end_to_end_and_profile_only(self) -> None:
        signer = _real_signer([
            httpx.Response(200, json=_profile_payload(SEC, cost=1), headers=_quota_headers()),
            httpx.Response(200, json=_posts_page(["1", "2"], next_cursor=50, has_more=1, cost=2)),
            httpx.Response(200, json=_posts_page(["3"], next_cursor=90, has_more=0, cost=2)),
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "full-profile", "nasa",
                "--count", "2", "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["sec_user_id"], SEC)
        self.assertEqual(payload["user"]["unique_id"], "nasa")
        self.assertEqual([p["aweme_id"] for p in payload["posts"]], ["1", "2", "3"])
        self.assertEqual(payload["post_count"], 3)
        self.assertEqual(payload["pages_fetched"], 2)
        self.assertFalse(payload["has_more"])
        self.assertEqual(payload["next_cursor"], 90)
        self.assertEqual(payload["cost"], 5)
        self.assertEqual(signer._client.get.call_count, 3)

        only_profile = _real_signer([
            httpx.Response(200, json=_profile_payload(SEC, cost=1), headers=_quota_headers()),
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=only_profile):
            rc2, out2, err2 = _run_cli([
                "--api-key", "sk_test", "full-profile", "@nasa",
                "--max-pages", "0", "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc2, 0, err2)
        p2 = json.loads(out2)
        self.assertEqual(p2["posts"], [])
        self.assertEqual(p2["pages_fetched"], 0)
        self.assertEqual(p2["cost"], 1)
        self.assertEqual(only_profile._client.get.call_count, 1)

    def test_full_profile_validation_and_error_exit_codes(self) -> None:
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": ""}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner") as signer_cls:
            rc, out, err = _run_cli(["full-profile", "@nasa"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertEqual(json.loads(err)["error"], "AuthError")
        signer_cls.assert_not_called()

        for argv in (
            ["--api-key", "sk_test", "full-profile", "   "],
            ["--api-key", "sk_test", "full-profile", "@nasa", "--max-pages", "-1"],
            ["--api-key", "sk_test", "full-profile", "@nasa", "--max-items", "-1"],
        ):
            with self.subTest(argv=argv), patch("tiktokflow.cli.RemoteSigner") as signer_cls:
                rc, out, err = _run_cli(argv)
                self.assertEqual(rc, 1)
                self.assertEqual(out, "")
                self.assertEqual(json.loads(err)["error"], "InvalidRequest")
                signer_cls.assert_not_called()

        q_signer = _mock_signer()
        q_signer.full_profile_with_posts.side_effect = _quota_error("user_profile")
        with patch("tiktokflow.cli.RemoteSigner", return_value=q_signer):
            rc, out, err = _run_cli(["--api-key", "sk_test", "full-profile", "@nasa"])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(err)["error"], "QuotaExceededError")

        s_signer = _mock_signer()
        s_signer.full_profile_with_posts.side_effect = _unavailable_error("user_profile")
        with patch("tiktokflow.cli.RemoteSigner", return_value=s_signer):
            rc, out, err = _run_cli(["--api-key", "sk_test", "full-profile", "@nasa"])
        self.assertEqual(rc, 1)
        payload = json.loads(err)
        self.assertEqual(payload["error"], "ServerError")
        self.assertEqual(payload["http_status"], 503)
        self.assertEqual(payload["retry_after"], 30)
        self.assertFalse(payload["charged"])

    def test_fetch_full_profile_direct_validation(self) -> None:
        with self.assertRaises(AuthError):
            fetch_full_profile("@nasa", api_key="")
        with self.assertRaises(InvalidRequest):
            fetch_full_profile("", api_key="sk_test")
        with self.assertRaises(InvalidRequest):
            fetch_full_profile("@nasa", api_key="sk_test", max_pages=-1)


if __name__ == "__main__":
    unittest.main()
