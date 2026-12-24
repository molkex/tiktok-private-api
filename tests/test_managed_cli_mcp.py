"""Unit tests for managed-profile / managed-comments CLI and MCP tools."""
from __future__ import annotations

import inspect
import io
import json
import os
import sys
import types
import unittest
from typing import get_type_hints
from unittest.mock import MagicMock, patch

import httpx

from tiktokflow import (
    DEFAULT_SIGNING_SERVER,
    AuthError,
    InvalidRequest,
    QuotaExceededError,
    ServerError,
)
from tiktokflow.cli import (
    fetch_managed_comments,
    fetch_managed_profile,
    main as cli_main,
)
from tiktokflow.mcp_server import (
    build_mcp_server,
    managed_comments,
    managed_profile,
)
from tiktokflow.transport.signer import RemoteSigner

SIGN_URL = "https://sign.example.com"
SEC = "MS4wLjABAAAAexample"
AWEME = "7665075736742530317"
UPGRADE_URL = "https://t.me/tiktok_private_api_bot?start=upgrade"


def _profile_payload():
    return {
        "user": {
            "uid": "107955",
            "unique_id": "nasa",
            "nickname": "NASA",
            "signature": "Explore the universe",
            "sec_uid": SEC,
            "follower_count": 100,
            "following_count": 5,
            "aweme_count": 10,
            "total_favorited": 1000,
            "verified": True,
        },
        "cost": 1,
    }


def _quota_headers(*, plan="free", limit=2500, remaining=2495, reset="1798761600"):
    return {
        "X-Plan": plan,
        "X-Quota-Limit": str(limit),
        "X-Quota-Remaining": str(remaining),
        "X-Quota-Reset": reset,
    }


def _raw_comment(cid):
    return {
        "cid": cid,
        "text": "comment " + cid,
        "aweme_id": AWEME,
        "user": {"uid": "1", "unique_id": "u", "nickname": "n"},
    }


def _server_comments_page(cids, *, cursor=0, has_more=0, cost=2):
    return {
        "comments": [_raw_comment(cid) for cid in cids],
        "cursor": cursor,
        "has_more": has_more,
        "cost": cost,
    }


def _normalized_page(cids, *, cursor=0, has_more=0, cost=2):
    return {
        "comments": [
            {
                "cid": cid,
                "text": "comment " + cid,
                "aweme_id": AWEME,
                "create_time": 0,
                "digg_count": 0,
                "reply_comment_total": 0,
                "user": {"uid": "1", "unique_id": "u", "nickname": "n"},
            }
            for cid in cids
        ],
        "cursor": cursor,
        "has_more": has_more,
        "cost": cost,
    }


def _mock_cli_signer():
    signer = MagicMock()
    signer.__enter__.return_value = signer
    signer.__exit__.return_value = None
    return signer


def _real_signer(responses):
    signer = RemoteSigner(SIGN_URL, "sk_test")
    original = signer._client
    signer._client = MagicMock()
    original.close()
    signer._client.get.side_effect = list(responses)
    return signer


def _ok_comments(cids, *, cursor=0, has_more=0, cost=2):
    return httpx.Response(
        200,
        json=_server_comments_page(cids, cursor=cursor, has_more=has_more, cost=cost),
        headers=_quota_headers(),
    )


def _run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with patch("sys.stdout", out), patch("sys.stderr", err):
        rc = cli_main(list(argv))
    return rc, out.getvalue(), err.getvalue()


def _run_cli_help(argv):
    out = io.StringIO()
    code = None
    with patch("sys.stdout", out), patch("sys.stderr", io.StringIO()):
        try:
            cli_main(list(argv))
        except SystemExit as exc:
            code = exc.code
    if code is None:
        raise AssertionError("SystemExit was not raised")
    return code, out.getvalue()


def _quota_error(endpoint="comments"):
    return QuotaExceededError(
        "signing server: " + endpoint + " quota exhausted",
        plan="free",
        limit=2500,
        remaining=0,
        reset_at="1798761600",
        upgrade_url=UPGRADE_URL,
        code="quota_exceeded",
        http_status=402,
    )


def _server_error(endpoint="comments"):
    return ServerError(
        "signing server: " + endpoint + " unavailable (HTTP 503): managed_read_unavailable",
        code="managed_read_unavailable",
        http_status=503,
    )


def _flat(text):
    return " ".join(text.split())


class TestManagedCLIHelp(unittest.TestCase):
    def test_top_level_help_lists_new_commands_with_free_paid_and_costs(self):
        code, text = _run_cli_help(["--help"])
        self.assertEqual(code, 0)
        text = _flat(text)
        self.assertIn("managed-profile", text)
        self.assertIn("managed-comments", text)
        self.assertIn("managed read", text)
        self.assertIn("Free and paid", text)
        self.assertIn("1 quota unit", text)
        self.assertIn("2 quota units/page", text)

    def test_managed_profile_help_mentions_managed_free_paid_sec_id_and_cost(self):
        code, text = _run_cli_help(["managed-profile", "--help"])
        self.assertEqual(code, 0)
        text = _flat(text)
        self.assertIn("managed read", text)
        self.assertIn("Free and paid", text)
        self.assertIn("1 quota unit", text)
        self.assertIn("--sec-user-id", text)
        self.assertIn("identifier", text)

    def test_managed_comments_help_mentions_managed_free_paid_and_per_page_cost(self):
        code, text = _run_cli_help(["managed-comments", "--help"])
        self.assertEqual(code, 0)
        text = _flat(text)
        self.assertIn("managed read", text)
        self.assertIn("Free and paid", text)
        self.assertIn("2 quota units per fetched page", text)
        for flag in ("--cursor", "--count", "--limit", "--max-pages", "aweme_id"):
            with self.subTest(flag=flag):
                self.assertIn(flag, text)
        self.assertIn("iter_comments", text)


class TestManagedProfileCLI(unittest.TestCase):
    def _invoke(self, argv, *, result=None, side_effect=None):
        signer = _mock_cli_signer()
        if side_effect is not None:
            signer.user_profile.side_effect = side_effect
        else:
            signer.user_profile.return_value = _profile_payload() if result is None else result
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            rc, out, err = _run_cli(argv)
        return signer, signer_cls, rc, out, err

    def test_handle_positional_outputs_profile_json(self):
        signer, signer_cls, rc, out, err = self._invoke(
            ["--api-key", "sk_test", "managed-profile", "@nasa"]
        )
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), _profile_payload())
        signer.user_profile.assert_called_once_with(username="nasa", sec_user_id="")
        self.assertEqual(signer_cls.call_args.args, (DEFAULT_SIGNING_SERVER, "sk_test"))

    def test_username_sec_id_and_both_are_forwarded(self):
        cases = [
            (["nasa"], {"username": "nasa", "sec_user_id": ""}),
            (["@nasa"], {"username": "nasa", "sec_user_id": ""}),
            ([SEC], {"username": "", "sec_user_id": SEC}),
            (["--sec-user-id", SEC], {"username": "", "sec_user_id": SEC}),
            (["@nasa", "--sec-user-id", SEC], {"username": "nasa", "sec_user_id": SEC}),
            (["nasa", "--sec-user-id", SEC], {"username": "nasa", "sec_user_id": SEC}),
            ([SEC, "--sec-user-id", SEC], {"username": "", "sec_user_id": SEC}),
        ]
        for extra, expected in cases:
            with self.subTest(extra=extra):
                signer = _mock_cli_signer()
                signer.user_profile.return_value = _profile_payload()
                with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
                    rc, out, err = _run_cli(["--api-key", "sk_test", "managed-profile", *extra])
                self.assertEqual(rc, 0, err)
                self.assertEqual(json.loads(out), _profile_payload())
                signer.user_profile.assert_called_once_with(**expected)

    def test_env_api_key_and_signing_server_override(self):
        signer = _mock_cli_signer()
        signer.user_profile.return_value = _profile_payload()
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_env"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            rc, out, err = _run_cli([
                "managed-profile", "@nasa", "--signing-server", "https://sign.other.example",
            ])
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), _profile_payload())
        signer_cls.assert_called_once_with("https://sign.other.example", "sk_env")
        signer.user_profile.assert_called_once_with(username="nasa", sec_user_id="")

    def test_missing_identifier_and_conflicting_sec_id_fail_before_request(self):
        signer, signer_cls, rc, out, err = self._invoke(
            ["--api-key", "sk_test", "managed-profile"]
        )
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "InvalidRequest")
        self.assertIn("username", payload["message"])
        signer.user_profile.assert_not_called()

        signer, signer_cls, rc, out, err = self._invoke(
            ["--api-key", "sk_test", "managed-profile", SEC, "--sec-user-id", "MS4wLjABAAAAother"]
        )
        self.assertEqual(rc, 1)
        payload = json.loads(err)
        self.assertEqual(payload["error"], "InvalidRequest")
        self.assertIn("not both", payload["message"])
        signer.user_profile.assert_not_called()

    def test_missing_key_exits_2_without_request(self):
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": ""}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner") as signer_cls:
            rc, out, err = _run_cli(["managed-profile", "@nasa"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "AuthError")
        self.assertIn("Missing API key", payload["message"])
        signer_cls.assert_not_called()

    def test_quota_and_server_errors_map_to_exit_codes_and_payloads(self):
        signer, _, rc, out, err = self._invoke(
            ["--api-key", "sk_test", "managed-profile", "@nasa"],
            side_effect=_quota_error("user_profile"),
        )
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "QuotaExceededError")
        self.assertEqual(payload["plan"], "free")
        self.assertEqual(payload["remaining"], 0)
        self.assertEqual(payload["upgrade_url"], UPGRADE_URL)

        signer, _, rc, out, err = self._invoke(
            ["--api-key", "sk_test", "managed-profile", "@nasa"],
            side_effect=_server_error("user_profile"),
        )
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "ServerError")
        self.assertEqual(payload["http_status"], 503)
        self.assertIn("unavailable", payload["message"])

    def test_real_signer_path_with_mocked_http_response_and_quota_headers(self):
        signer = _real_signer([
            httpx.Response(200, json=_profile_payload(), headers=_quota_headers()),
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-profile", "@nasa",
                "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), _profile_payload())
        calls = signer._client.get.call_args_list
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].args[0], SIGN_URL + "/v1/data/user_profile")
        self.assertEqual(calls[0].kwargs["params"], {"username": "nasa"})

    def test_fetch_managed_profile_direct_auth_and_server_override(self):
        signer = _mock_cli_signer()
        signer.user_profile.return_value = _profile_payload()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            result = fetch_managed_profile(
                SEC, api_key="sk_direct", signing_server="https://sign.other.example",
            )
        self.assertEqual(result, _profile_payload())
        signer_cls.assert_called_once_with("https://sign.other.example", "sk_direct")
        signer.user_profile.assert_called_once_with(username="", sec_user_id=SEC)
        with self.assertRaises(AuthError):
            fetch_managed_profile("@nasa", api_key="", signing_server="https://sign.other.example")


class TestManagedCommentsCLI(unittest.TestCase):
    def test_default_single_page_uses_comments_and_returns_combined_shape(self):
        signer = _mock_cli_signer()
        page = _normalized_page(["c1", "c2"], cursor=123, has_more=1, cost=2)
        signer.comments.return_value = page
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            rc, out, err = _run_cli(["--api-key", "sk_test", "managed-comments", AWEME])
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertEqual(payload, {
            "aweme_id": AWEME,
            "comments": page["comments"],
            "cursor": 123,
            "has_more": 1,
            "cost": 2,
            "pages": 1,
        })
        self.assertEqual(list(payload), ["aweme_id", "comments", "cursor", "has_more", "cost", "pages"])
        signer.comments.assert_called_once_with(AWEME, cursor=0, count=20)
        signer.iter_comments.assert_not_called()
        self.assertEqual(signer_cls.call_args.args, (DEFAULT_SIGNING_SERVER, "sk_test"))

    def test_single_page_forwards_cursor_count_and_truncates_to_limit(self):
        signer = _mock_cli_signer()
        page = _normalized_page(["c1", "c2", "c3", "c4", "c5"], cursor=555, has_more=0, cost=2)
        signer.comments.return_value = page
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
                "--cursor", "7", "--count", "5", "--limit", "2",
            ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual([c["cid"] for c in payload["comments"]], ["c1", "c2"])
        self.assertEqual(payload["cursor"], 555)
        self.assertEqual(payload["has_more"], 0)
        self.assertEqual(payload["cost"], 2)
        self.assertEqual(payload["pages"], 1)
        signer.comments.assert_called_once_with(AWEME, cursor=7, count=5)

    def test_multi_page_aggregates_via_iter_comments_and_sums_cost(self):
        signer = _real_signer([
            _ok_comments(["c1", "c2"], cursor=111, has_more=1),
            _ok_comments(["c3", "c4"], cursor=222, has_more=1),
            _ok_comments(["c5"], cursor=333, has_more=0),
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
                "--count", "2", "--limit", "10", "--max-pages", "5",
                "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["aweme_id"], AWEME)
        self.assertEqual([c["cid"] for c in payload["comments"]], ["c1", "c2", "c3", "c4", "c5"])
        self.assertEqual(payload["cursor"], 333)
        self.assertEqual(payload["has_more"], 0)
        self.assertEqual(payload["cost"], 6)
        self.assertEqual(payload["pages"], 3)
        calls = signer._client.get.call_args_list
        self.assertEqual(
            [c.kwargs["params"] for c in calls],
            [
                {"aweme_id": AWEME, "cursor": 0, "count": 2},
                {"aweme_id": AWEME, "cursor": 111, "count": 2},
                {"aweme_id": AWEME, "cursor": 222, "count": 2},
            ],
        )

    def test_multi_page_limit_stops_mid_page_and_reports_next_cursor(self):
        signer = _real_signer([
            _ok_comments(["c1", "c2"], cursor=111, has_more=1),
            _ok_comments(["c3", "c4"], cursor=222, has_more=1),
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
                "--count", "2", "--limit", "3", "--max-pages", "5",
            ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual([c["cid"] for c in payload["comments"]], ["c1", "c2", "c3"])
        self.assertEqual(payload["cursor"], 222)
        self.assertEqual(payload["has_more"], 1)
        self.assertEqual(payload["cost"], 4)
        self.assertEqual(payload["pages"], 2)
        self.assertEqual(signer._client.get.call_count, 2)

    def test_multi_page_max_pages_caps_requests(self):
        signer = _real_signer([
            _ok_comments(["c1", "c2"], cursor=111, has_more=1),
            _ok_comments(["c3", "c4"], cursor=222, has_more=1),
            _ok_comments(["c5"], cursor=333, has_more=0),
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
                "--count", "2", "--limit", "10", "--max-pages", "2",
            ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual([c["cid"] for c in payload["comments"]], ["c1", "c2", "c3", "c4"])
        self.assertEqual(payload["cursor"], 222)
        self.assertEqual(payload["has_more"], 1)
        self.assertEqual(payload["cost"], 4)
        self.assertEqual(payload["pages"], 2)
        self.assertEqual(signer._client.get.call_count, 2)

    def test_multi_page_stops_on_no_more_pages_and_stalled_cursor(self):
        signer = _real_signer([_ok_comments(["c1", "c2"], cursor=99, has_more=0)])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
                "--count", "2", "--limit", "10", "--max-pages", "5",
            ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual([c["cid"] for c in payload["comments"]], ["c1", "c2"])
        self.assertEqual(payload["cursor"], 99)
        self.assertEqual(payload["has_more"], 0)
        self.assertEqual(payload["cost"], 2)
        self.assertEqual(payload["pages"], 1)
        self.assertEqual(signer._client.get.call_count, 1)

        stalled = _real_signer([_ok_comments(["c1", "c2"], cursor=0, has_more=1)])
        with patch("tiktokflow.cli.RemoteSigner", return_value=stalled):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
                "--count", "2", "--limit", "10", "--max-pages", "5",
            ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual([c["cid"] for c in payload["comments"]], ["c1", "c2"])
        self.assertEqual(payload["cursor"], 0)
        self.assertEqual(payload["has_more"], 0)
        self.assertEqual(payload["cost"], 2)
        self.assertEqual(payload["pages"], 1)
        self.assertEqual(stalled._client.get.call_count, 1)

    def test_multi_page_empty_final_page_stops_and_has_more_false(self):
        signer = _real_signer([
            _ok_comments(["c1", "c2"], cursor=111, has_more=1),
            _ok_comments([], cursor=222, has_more=1),
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
                "--count", "2", "--limit", "10", "--max-pages", "5",
            ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual([c["cid"] for c in payload["comments"]], ["c1", "c2"])
        self.assertEqual(payload["cursor"], 222)
        self.assertEqual(payload["has_more"], 0)
        self.assertEqual(payload["cost"], 4)
        self.assertEqual(payload["pages"], 2)
        self.assertEqual(signer._client.get.call_count, 2)

    def test_multi_page_second_page_error_exits_nonzero_with_clean_json(self):
        quota = httpx.Response(
            402,
            json={
                "error": "quota_exceeded",
                "plan": "free",
                "limit": 2500,
                "remaining": 0,
                "upgrade_url": UPGRADE_URL,
            },
            headers=_quota_headers(remaining=0),
        )
        signer = _real_signer([
            _ok_comments(["c1", "c2"], cursor=111, has_more=1),
            quota,
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
                "--count", "2", "--limit", "10", "--max-pages", "5",
            ])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "QuotaExceededError")
        self.assertEqual(payload["plan"], "free")
        self.assertEqual(payload["remaining"], 0)
        self.assertEqual(payload["upgrade_url"], UPGRADE_URL)
        self.assertEqual(signer._client.get.call_count, 2)

    def test_single_page_errors_map_to_exit_codes(self):
        signer = _mock_cli_signer()
        signer.comments.side_effect = _quota_error()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
                "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "QuotaExceededError")
        self.assertEqual(payload["plan"], "free")
        self.assertEqual(payload["upgrade_url"], UPGRADE_URL)

        signer = _mock_cli_signer()
        signer.comments.side_effect = _server_error()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-comments", AWEME,
            ])
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "ServerError")
        self.assertEqual(payload["http_status"], 503)
        self.assertIn("unavailable", payload["message"])

    def test_invalid_limit_and_max_pages_fail_before_signer_construction(self):
        for flag, value in (("--max-pages", "0"), ("--max-pages", "-1"), ("--limit", "0")):
            with self.subTest(flag=flag, value=value):
                with patch("tiktokflow.cli.RemoteSigner") as signer_cls:
                    rc, out, err = _run_cli([
                        "--api-key", "sk_test", "managed-comments", AWEME,
                        flag, value,
                    ])
                self.assertEqual(rc, 1)
                self.assertEqual(out, "")
                payload = json.loads(err)
                self.assertEqual(payload["error"], "InvalidRequest")
                self.assertIn(flag, payload["message"])
                signer_cls.assert_not_called()

    def test_invalid_count_and_cursor_are_rejected_without_http_request(self):
        cases = [
            (["--count", "0"], "count must be an integer between 1 and 50"),
            (["--count", "51"], "count must be an integer between 1 and 50"),
            (["--cursor", "-1"], "cursor must be >= 0"),
        ]
        for extra, expected in cases:
            with self.subTest(extra=extra):
                signer = _real_signer([])
                with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
                    rc, out, err = _run_cli([
                        "--api-key", "sk_test", "managed-comments", AWEME, *extra,
                    ])
                self.assertEqual(rc, 1)
                self.assertEqual(out, "")
                payload = json.loads(err)
                self.assertEqual(payload["error"], "InvalidRequest")
                self.assertIn(expected, payload["message"])
                signer._client.get.assert_not_called()
                # Multi-page path validates eagerly too.
                signer2 = _real_signer([])
                with patch("tiktokflow.cli.RemoteSigner", return_value=signer2):
                    rc2, out2, err2 = _run_cli([
                        "--api-key", "sk_test", "managed-comments", AWEME,
                        "--max-pages", "3", "--limit", "50", *extra,
                    ])
                self.assertEqual(rc2, 1)
                self.assertEqual(out2, "")
                payload2 = json.loads(err2)
                self.assertEqual(payload2["error"], "InvalidRequest")
                signer2._client.get.assert_not_called()

    def test_missing_key_exits_2_without_request(self):
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": ""}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner") as signer_cls:
            rc, out, err = _run_cli(["managed-comments", AWEME])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "AuthError")
        self.assertIn("Missing API key", payload["message"])
        signer_cls.assert_not_called()

    def test_fetch_managed_comments_direct_signing_server_override_and_validation(self):
        signer = _mock_cli_signer()
        signer.comments.return_value = _normalized_page(["c1"], cursor=9, has_more=0, cost=2)
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            result = fetch_managed_comments(
                AWEME, api_key="sk_direct", signing_server="https://sign.other.example",
            )
        self.assertEqual(result["aweme_id"], AWEME)
        self.assertEqual(result["pages"], 1)
        signer_cls.assert_called_once_with("https://sign.other.example", "sk_direct")
        signer.comments.assert_called_once_with(AWEME, cursor=0, count=20)
        with self.assertRaises(AuthError):
            fetch_managed_comments(AWEME, api_key="", signing_server="https://sign.other.example")
        with patch("tiktokflow.cli.RemoteSigner") as signer_cls2:
            with self.assertRaises(InvalidRequest):
                fetch_managed_comments("   ", api_key="sk_test")
            signer_cls2.assert_not_called()

    def test_custom_signer_iter_comments_fallback_metadata(self):
        signer = _mock_cli_signer()
        signer.iter_comments.return_value = iter([
            {"cid": "c1"},
            {"cid": "c2"},
            {"cid": "c3"},
        ])
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            result = fetch_managed_comments(
                AWEME, count=2, limit=3, max_pages=3,
                api_key="sk_test", signing_server=SIGN_URL,
            )
        self.assertEqual([c["cid"] for c in result["comments"]], ["c1", "c2", "c3"])
        self.assertEqual(result["pages"], 2)
        self.assertEqual(result["cost"], 4)
        self.assertEqual(result["cursor"], 0)
        self.assertEqual(result["has_more"], 0)
        signer.iter_comments.assert_called_once_with(
            AWEME, max_pages=3, count=2, limit=3, cursor=0,
        )


class TestManagedMCP(unittest.TestCase):
    def test_build_mcp_server_registers_all_tools_in_order(self):
        registered = []

        class _FakeFastMCP:
            def __init__(self, name):
                self.name = name

            def tool(self):
                def _dec(fn):
                    registered.append(fn.__name__)
                    return fn
                return _dec

            def run(self, **kw):
                pass

        fastmcp = types.ModuleType("mcp.server.fastmcp")
        fastmcp.FastMCP = _FakeFastMCP
        server_mod = types.ModuleType("mcp.server")
        pkg = types.ModuleType("mcp")
        with patch.dict(sys.modules, {"mcp": pkg, "mcp.server": server_mod, "mcp.server.fastmcp": fastmcp}):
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

    def test_managed_profile_signature_annotations_and_docstring(self):
        sig = inspect.signature(managed_profile)
        self.assertEqual(list(sig.parameters), ["username", "sec_user_id"])
        self.assertEqual(sig.parameters["username"].default, "")
        self.assertEqual(sig.parameters["sec_user_id"].default, "")
        hints = get_type_hints(managed_profile)
        self.assertIs(hints["username"], str)
        self.assertIs(hints["sec_user_id"], str)
        doc = inspect.getdoc(managed_profile) or ""
        self.assertIn("managed read", doc)
        self.assertIn("Free", doc)
        self.assertIn("1 quota unit", doc)
        self.assertIn("sec_user_id", doc)

    def test_managed_comments_signature_annotations_and_docstring(self):
        sig = inspect.signature(managed_comments)
        self.assertEqual(
            list(sig.parameters),
            ["aweme_id", "cursor", "count", "limit", "max_pages"],
        )
        self.assertEqual(sig.parameters["aweme_id"].default, inspect.Parameter.empty)
        self.assertEqual(sig.parameters["cursor"].default, 0)
        self.assertEqual(sig.parameters["count"].default, 20)
        self.assertEqual(sig.parameters["limit"].default, 20)
        self.assertEqual(sig.parameters["max_pages"].default, 1)
        hints = get_type_hints(managed_comments)
        self.assertIs(hints["aweme_id"], str)
        for name in ("cursor", "count", "limit", "max_pages"):
            self.assertIs(hints[name], int)
        doc = inspect.getdoc(managed_comments) or ""
        self.assertIn("managed read", doc)
        self.assertIn("Free", doc)
        self.assertIn("2 quota units", doc)
        self.assertIn("iter_comments", doc)
        self.assertIn("limit", doc)
        self.assertIn("max_pages", doc)

    def test_mcp_managed_profile_success_through_cli_and_forwarding(self):
        signer = _mock_cli_signer()
        signer.user_profile.return_value = _profile_payload()
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            result = managed_profile("@nasa")
        self.assertEqual(result, _profile_payload())
        signer.user_profile.assert_called_once_with(username="nasa", sec_user_id="")

        with patch("tiktokflow.mcp_server.fetch_managed_profile", return_value={"user": {}, "cost": 1}) as fetch:
            res = managed_profile("nasa", sec_user_id=SEC)
        self.assertEqual(res, {"user": {}, "cost": 1})
        fetch.assert_called_once_with("nasa", sec_user_id=SEC)

    def test_mcp_managed_profile_error_payloads(self):
        with patch("tiktokflow.mcp_server.fetch_managed_profile", side_effect=_quota_error("user_profile")):
            res = managed_profile("@nasa")
        self.assertEqual(res["error"], "QuotaExceededError")
        self.assertEqual(res["plan"], "free")
        self.assertEqual(res["remaining"], 0)
        self.assertEqual(res["upgrade_url"], UPGRADE_URL)
        self.assertNotIn("traceback", json.dumps(res).lower())

        with patch("tiktokflow.mcp_server.fetch_managed_profile", side_effect=_server_error("user_profile")):
            res2 = managed_profile("@nasa")
        self.assertEqual(res2["error"], "ServerError")
        self.assertEqual(res2["http_status"], 503)
        self.assertIn("unavailable", res2["message"])

        with patch("tiktokflow.mcp_server.fetch_managed_profile", side_effect=AuthError("Missing API key", http_status=401)):
            res3 = managed_profile("@nasa")
        self.assertEqual(res3["error"], "AuthError")
        self.assertEqual(res3["http_status"], 401)
        self.assertIn("Missing API key", res3["message"])

    def test_mcp_managed_comments_success_through_cli_and_forwarding(self):
        signer = _mock_cli_signer()
        page = _normalized_page(["c1", "c2"], cursor=42, has_more=1, cost=2)
        signer.comments.return_value = page
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            result = managed_comments(AWEME)
        self.assertEqual(result["aweme_id"], AWEME)
        self.assertEqual([c["cid"] for c in result["comments"]], ["c1", "c2"])
        self.assertEqual(result["cursor"], 42)
        self.assertEqual(result["has_more"], 1)
        self.assertEqual(result["cost"], 2)
        self.assertEqual(result["pages"], 1)
        signer.comments.assert_called_once_with(AWEME, cursor=0, count=20)

        with patch("tiktokflow.mcp_server.fetch_managed_comments", return_value={"comments": []}) as fetch:
            res = managed_comments(AWEME, cursor=5, count=10, limit=50, max_pages=3)
        self.assertEqual(res, {"comments": []})
        fetch.assert_called_once_with(AWEME, cursor=5, count=10, limit=50, max_pages=3)

    def test_mcp_managed_comments_error_payloads(self):
        with patch("tiktokflow.mcp_server.fetch_managed_comments", side_effect=_quota_error()):
            res = managed_comments(AWEME)
        self.assertEqual(res["error"], "QuotaExceededError")
        self.assertEqual(res["plan"], "free")
        self.assertEqual(res["upgrade_url"], UPGRADE_URL)

        with patch("tiktokflow.mcp_server.fetch_managed_comments", side_effect=_server_error()):
            res2 = managed_comments(AWEME)
        self.assertEqual(res2["error"], "ServerError")
        self.assertEqual(res2["http_status"], 503)
        self.assertIn("unavailable", res2["message"])

        err = httpx.Response(
            503,
            json={"error": "managed_read_unavailable", "detail": "managed read session pool is empty"},
        )
        signer = _real_signer([err])
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            res3 = managed_comments(AWEME)
        self.assertEqual(res3["error"], "ServerError")
        self.assertEqual(res3["http_status"], 503)
        self.assertIn("managed read session pool is empty", res3["message"])

    def test_mcp_managed_comments_multi_page_through_real_signer(self):
        signer = _real_signer([
            _ok_comments(["c1", "c2"], cursor=111, has_more=1),
            _ok_comments(["c3"], cursor=222, has_more=0),
        ])
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            res = managed_comments(
                AWEME, count=2, limit=10, max_pages=3,
            )
        self.assertEqual([c["cid"] for c in res["comments"]], ["c1", "c2", "c3"])
        self.assertEqual(res["pages"], 2)
        self.assertEqual(res["cost"], 4)
        self.assertEqual(res["cursor"], 222)
        self.assertEqual(res["has_more"], 0)


if __name__ == "__main__":
    unittest.main()
