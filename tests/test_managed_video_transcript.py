"""Tests for managed video_detail / transcript signer, CLI, MCP, and docs."""
from __future__ import annotations

import inspect
import io
import json
import os
import sys
import types
import unittest
from pathlib import Path
from typing import get_type_hints
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from tiktokflow import (
    DEFAULT_SIGNING_SERVER,
    AuthError,
    InvalidRequest,
    QuotaExceededError,
    ServerError,
)
from tiktokflow.cli import (
    fetch_managed_transcript,
    fetch_managed_video_detail,
    main as cli_main,
)
from tiktokflow.mcp_server import (
    build_mcp_server,
    managed_transcript,
    managed_video_detail,
)
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner

ROOT = Path(__file__).resolve().parents[1]
SIGN_URL = "https://sign.example.com"
AWEME = "7665075736742530317"
UPGRADE_URL = "https://t.me/tiktok_private_api_bot?start=upgrade"

VIDEO_PAYLOAD = {
    "aweme_id": AWEME,
    "desc": "example video",
    "create_time": 1700000000,
    "author": {
        "uid": "107955",
        "unique_id": "nasa",
        "nickname": "NASA",
        "sec_uid": "MS4wLjABAAAAexample",
        "verified": True,
    },
    "video": {
        "width": 1080,
        "height": 1920,
        "ratio": "1080p",
        "duration": 15000,
        "codec": "h264",
        "format": "mp4",
    },
    "statistics": {
        "play_count": 1000,
        "digg_count": 50,
        "comment_count": 5,
        "share_count": 2,
        "collect_count": 3,
    },
    "music": {"id": "123", "title": "sound", "author": "artist", "duration": 15},
    "text_extra": [{"hashtag_name": "space"}],
    "source": "managed",
    "cost": 1,
}

TRANSCRIPT_PAYLOAD = {
    "aweme_id": AWEME,
    "language": "eng-US",
    "format": "webvtt",
    "cues": [
        {"start": 0.0, "end": 1.5, "text": "hello"},
        {"start": 1.5, "end": 3.0, "text": "world"},
    ],
    "text": "hello world",
    "tracks": [{"language": "eng-US", "format": "webvtt"}],
    "webvtt": "WEBVTT\n\n00:00:00.000 --> 00:00:01.500\nhello\n",
    "source": "managed",
    "cost": 1,
}

EMPTY_TRANSCRIPT = {
    "aweme_id": AWEME,
    "language": "",
    "format": "",
    "cues": [],
    "text": "",
    "tracks": [],
    "webvtt": "",
    "source": "managed",
    "cost": 1,
}


def _quota_headers(*, plan="free", limit=2500, remaining=2495, reset="1798761600"):
    return {
        "X-Plan": plan,
        "X-Quota-Limit": str(limit),
        "X-Quota-Remaining": str(remaining),
        "X-Quota-Reset": reset,
    }


def _recording_handler(payload, seen, *, status=200, headers=None):
    def handler(request):
        seen.append(request)
        return httpx.Response(
            status,
            json=payload,
            headers=_quota_headers() if headers is None else headers,
        )

    return handler


def _make_sync_signer(handler):
    signer = RemoteSigner(SIGN_URL, "sk_test")
    headers = dict(signer._client.headers)
    signer._client.close()
    signer._client = httpx.Client(
        transport=httpx.MockTransport(handler), headers=headers,
    )
    return signer


async def _make_async_signer(handler):
    signer = AsyncRemoteSigner(SIGN_URL, "sk_test")
    headers = dict(signer._client.headers)
    await signer._client.aclose()
    signer._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), headers=headers,
    )
    return signer


def _quota_error(endpoint="transcript"):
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


def _server_error(endpoint="video_detail"):
    return ServerError(
        "signing server: " + endpoint + " unavailable (HTTP 503): managed_read_unavailable",
        code="managed_read_unavailable",
        http_status=503,
    )


def _mock_cli_signer():
    signer = MagicMock()
    signer.__enter__.return_value = signer
    signer.__exit__.return_value = None
    return signer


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


def _flat(text):
    return " ".join(text.split())


class TestManagedVideoTranscriptSigner(unittest.TestCase):
    def test_video_detail_returns_payload_as_is_with_auth_header_and_params(self):
        seen = []
        signer = _make_sync_signer(_recording_handler(VIDEO_PAYLOAD, seen))
        try:
            result = signer.video_detail(AWEME)
        finally:
            signer.close()
        self.assertEqual(result, VIDEO_PAYLOAD)
        self.assertEqual(list(result), list(VIDEO_PAYLOAD))
        self.assertEqual(len(seen), 1)
        req = seen[0]
        self.assertEqual(req.method, "GET")
        self.assertEqual(req.url.path, "/v1/data/video_detail")
        self.assertEqual(dict(req.url.params), {"aweme_id": AWEME})
        self.assertEqual(req.headers["X-API-Key"], "sk_test")
        self.assertEqual(req.headers["Content-Type"], "application/json")
        self.assertIsNotNone(signer.last_quota)
        self.assertEqual(signer.last_quota.to_dict(), {
            "plan": "free", "limit": 2500, "remaining": 2495, "reset_at": "1798761600",
        })

    def test_transcript_omits_empty_lang_and_trims_nonempty_lang(self):
        seen = []
        signer = _make_sync_signer(_recording_handler(TRANSCRIPT_PAYLOAD, seen))
        try:
            self.assertEqual(signer.transcript(AWEME), TRANSCRIPT_PAYLOAD)
            self.assertEqual(signer.transcript(AWEME, lang=""), TRANSCRIPT_PAYLOAD)
            self.assertEqual(signer.transcript(AWEME, lang="   "), TRANSCRIPT_PAYLOAD)
            self.assertEqual(signer.transcript(AWEME, lang=None), TRANSCRIPT_PAYLOAD)
            self.assertEqual(signer.transcript(AWEME, lang=" eng-US "), TRANSCRIPT_PAYLOAD)
            self.assertEqual(signer.transcript(AWEME, lang="rus-RUS"), TRANSCRIPT_PAYLOAD)
        finally:
            signer.close()
        self.assertEqual(len(seen), 6)
        self.assertEqual(
            [dict(r.url.params) for r in seen],
            [
                {"aweme_id": AWEME},
                {"aweme_id": AWEME},
                {"aweme_id": AWEME},
                {"aweme_id": AWEME},
                {"aweme_id": AWEME, "lang": "eng-US"},
                {"aweme_id": AWEME, "lang": "rus-RUS"},
            ],
        )
        self.assertTrue(all(r.url.path == "/v1/data/transcript" for r in seen))
        self.assertTrue(all(r.headers["X-API-Key"] == "sk_test" for r in seen))

    def test_transcript_returns_valid_empty_payload_with_cost(self):
        seen = []
        signer = _make_sync_signer(_recording_handler(EMPTY_TRANSCRIPT, seen))
        try:
            result = signer.transcript(AWEME)
        finally:
            signer.close()
        self.assertEqual(result, EMPTY_TRANSCRIPT)
        self.assertEqual(result["format"], "")
        self.assertEqual(result["cues"], [])
        self.assertEqual(result["webvtt"], "")
        self.assertEqual(result["cost"], 1)

    def test_validation_rejects_bad_ids_and_lang_without_request(self):
        seen = []
        signer = _make_sync_signer(_recording_handler(VIDEO_PAYLOAD, seen))
        try:
            for bad in ("", "   ", None, True, False, [], {}):
                with self.subTest(bad=bad):
                    with self.assertRaises(InvalidRequest):
                        signer.video_detail(bad)
                    with self.assertRaises(InvalidRequest):
                        signer.transcript(bad)
            with self.assertRaises(InvalidRequest):
                signer.transcript(AWEME, lang=123)
            with self.assertRaises(InvalidRequest):
                signer.transcript(AWEME, lang=True)
            self.assertEqual(seen, [])
        finally:
            signer.close()

    def test_integer_and_prefixed_aweme_id_are_normalized(self):
        seen = []
        signer = _make_sync_signer(_recording_handler(VIDEO_PAYLOAD, seen))
        try:
            signer.video_detail(AWEME)
            signer.video_detail(int(AWEME))
            signer.video_detail("  " + AWEME + "  ")
        finally:
            signer.close()
        self.assertEqual([dict(r.url.params) for r in seen], [{"aweme_id": AWEME}] * 3)

    def test_quota_and_server_errors_propagate_for_both_endpoints(self):
        quota_body = {
            "error": "quota_exceeded",
            "plan": "free",
            "limit": 2500,
            "remaining": 0,
            "upgrade_url": UPGRADE_URL,
        }
        for method in ("video_detail", "transcript"):
            with self.subTest(method=method, status=402):
                seen = []
                signer = _make_sync_signer(_recording_handler(quota_body, seen, status=402, headers=_quota_headers(remaining=0)))
                try:
                    with self.assertRaises(QuotaExceededError) as cm:
                        getattr(signer, method)(AWEME)
                finally:
                    signer.close()
                self.assertEqual(cm.exception.plan, "free")
                self.assertEqual(cm.exception.remaining, 0)
                self.assertEqual(cm.exception.upgrade_url, UPGRADE_URL)
                self.assertEqual(cm.exception.http_status, 402)
                self.assertIsNotNone(signer.last_quota)
                self.assertEqual(signer.last_quota.remaining, 0)
                self.assertEqual(len(seen), 1)

            with self.subTest(method=method, status=503):
                seen = []
                body = {
                    "error": "managed_read_unavailable",
                    "detail": "managed read session pool is empty",
                }
                signer = _make_sync_signer(_recording_handler(body, seen, status=503, headers={}))
                try:
                    with self.assertRaises(ServerError) as cm:
                        getattr(signer, method)(AWEME)
                finally:
                    signer.close()
                self.assertEqual(cm.exception.http_status, 503)
                self.assertIn("managed read session pool is empty", str(cm.exception))
                self.assertIn("managed_read_unavailable", str(cm.exception))
                self.assertEqual(len(seen), 1)

            with self.subTest(method=method, status=401):
                seen = []
                signer = _make_sync_signer(_recording_handler({"error": "unauthorized"}, seen, status=401, headers={}))
                try:
                    with self.assertRaises(AuthError):
                        getattr(signer, method)(AWEME)
                finally:
                    signer.close()
                self.assertEqual(len(seen), 1)

            with self.subTest(method=method, status=422):
                seen = []
                body = {"error": "invalid_aweme_id", "detail": "aweme_id must be numeric"}
                signer = _make_sync_signer(_recording_handler(body, seen, status=422, headers={}))
                try:
                    with self.assertRaises(InvalidRequest) as cm:
                        getattr(signer, method)(AWEME)
                finally:
                    signer.close()
                self.assertIn("aweme_id must be numeric", str(cm.exception))
                self.assertEqual(cm.exception.http_status, 422)
                self.assertEqual(len(seen), 1)

            with self.subTest(method=method, malformed_200=True):
                seen = []
                signer = _make_sync_signer(_recording_handler({}, seen, status=200, headers=_quota_headers()))
                try:
                    with self.assertRaises(ServerError):
                        getattr(signer, method)(AWEME)
                finally:
                    signer.close()
                self.assertEqual(len(seen), 1)

    def test_error_responses_are_not_charged_when_no_quota_headers(self):
        seen = []
        signer = _make_sync_signer(
            _recording_handler({"error": "managed_read_unavailable", "detail": "busy"}, seen, status=503, headers={})
        )
        try:
            with self.assertRaises(ServerError):
                signer.video_detail(AWEME)
        finally:
            signer.close()
        self.assertIsNone(signer.last_quota)
        self.assertEqual(len(seen), 1)


class TestManagedVideoTranscriptSignerAsync(unittest.IsolatedAsyncioTestCase):
    async def test_async_video_detail_and_transcript_path_params_headers(self):
        payloads = [VIDEO_PAYLOAD, TRANSCRIPT_PAYLOAD, EMPTY_TRANSCRIPT]
        seen = []
        queue = list(payloads)

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=queue.pop(0), headers=_quota_headers())

        signer = await _make_async_signer(handler)
        try:
            video = await signer.video_detail(AWEME)
            no_lang = await signer.transcript(AWEME)
            with_lang = await signer.transcript(AWEME, lang=" eng-US ")
        finally:
            await signer.aclose()
        self.assertEqual(video, VIDEO_PAYLOAD)
        self.assertEqual(no_lang, TRANSCRIPT_PAYLOAD)
        self.assertEqual(with_lang, EMPTY_TRANSCRIPT)
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[0].url.path, "/v1/data/video_detail")
        self.assertEqual(dict(seen[0].url.params), {"aweme_id": AWEME})
        self.assertEqual(seen[1].url.path, "/v1/data/transcript")
        self.assertEqual(dict(seen[1].url.params), {"aweme_id": AWEME})
        self.assertEqual(dict(seen[2].url.params), {"aweme_id": AWEME, "lang": "eng-US"})
        for req in seen:
            self.assertEqual(req.method, "GET")
            self.assertEqual(req.headers["X-API-Key"], "sk_test")
        self.assertEqual(signer.last_quota.plan, "free")
        self.assertEqual(signer.last_quota.remaining, 2495)

    async def test_async_validation_without_request(self):
        seen = []
        signer = await _make_async_signer(_recording_handler(VIDEO_PAYLOAD, seen))
        try:
            for bad in ("", "  ", None, True):
                with self.assertRaises(InvalidRequest):
                    await signer.video_detail(bad)
                with self.assertRaises(InvalidRequest):
                    await signer.transcript(bad)
            with self.assertRaises(InvalidRequest):
                await signer.transcript(AWEME, lang=42)
            self.assertEqual(seen, [])
        finally:
            await signer.aclose()

    async def test_async_errors_propagate(self):
        quota_body = {
            "error": "quota_exceeded",
            "plan": "free",
            "limit": 2500,
            "remaining": 0,
            "upgrade_url": UPGRADE_URL,
        }
        seen = []
        queue = [
            httpx.Response(402, json=quota_body, headers=_quota_headers(remaining=0)),
            httpx.Response(503, json={"error": "managed_read_unavailable", "detail": "pool empty"}, headers={}),
            httpx.Response(401, json={"error": "unauthorized"}, headers={}),
        ]

        def handler(request):
            seen.append(request)
            return queue.pop(0)

        signer = await _make_async_signer(handler)
        try:
            with self.assertRaises(QuotaExceededError) as cm:
                await signer.video_detail(AWEME)
            self.assertEqual(cm.exception.plan, "free")
            self.assertEqual(cm.exception.remaining, 0)
            self.assertEqual(cm.exception.upgrade_url, UPGRADE_URL)
            with self.assertRaises(ServerError) as cm2:
                await signer.transcript(AWEME)
            self.assertEqual(cm2.exception.http_status, 503)
            self.assertIn("pool empty", str(cm2.exception))
            with self.assertRaises(AuthError):
                await signer.transcript(AWEME, lang="eng-US")
            self.assertEqual(len(seen), 3)
            self.assertEqual(dict(seen[2].url.params), {"aweme_id": AWEME, "lang": "eng-US"})
            self.assertEqual(signer.last_quota.remaining, 0)
        finally:
            await signer.aclose()

    async def test_async_transcript_empty_valid_payload(self):
        seen = []
        signer = await _make_async_signer(_recording_handler(EMPTY_TRANSCRIPT, seen))
        try:
            result = await signer.transcript(AWEME)
        finally:
            await signer.aclose()
        self.assertEqual(result, EMPTY_TRANSCRIPT)
        self.assertEqual(result["cost"], 1)
        self.assertEqual(dict(seen[0].url.params), {"aweme_id": AWEME})


class TestManagedVideoTranscriptCLI(unittest.TestCase):
    def test_top_level_help_lists_new_commands_with_free_paid_and_cost(self):
        code, text = _run_cli_help(["--help"])
        self.assertEqual(code, 0)
        text = _flat(text)
        self.assertIn("managed-video-detail", text)
        self.assertIn("managed-transcript", text)
        self.assertIn("Free and paid", text)
        self.assertIn("1 quota unit", text)

    def test_managed_video_detail_help_mentions_managed_free_paid_and_cost(self):
        code, text = _run_cli_help(["managed-video-detail", "--help"])
        self.assertEqual(code, 0)
        text = _flat(text)
        self.assertIn("managed read", text)
        self.assertIn("Free and paid", text)
        self.assertIn("1 quota unit", text)
        self.assertIn("aweme_id", text)
        self.assertIn("statistics", text)

    def test_managed_transcript_help_mentions_webvtt_cues_free_paid_and_cost(self):
        code, text = _run_cli_help(["managed-transcript", "--help"])
        self.assertEqual(code, 0)
        text = _flat(text)
        self.assertIn("managed read", text)
        self.assertIn("Free and paid", text)
        self.assertIn("1 quota unit", text)
        self.assertIn("WebVTT", text)
        self.assertIn("cues", text)
        self.assertIn("--lang", text)
        self.assertIn("aweme_id", text)

    def test_video_detail_success_prints_payload_and_uses_default_server(self):
        signer = _mock_cli_signer()
        signer.video_detail.return_value = VIDEO_PAYLOAD
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            rc, out, err = _run_cli(["--api-key", "sk_test", "managed-video-detail", AWEME])
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), VIDEO_PAYLOAD)
        self.assertEqual(list(json.loads(out)), list(VIDEO_PAYLOAD))
        signer.video_detail.assert_called_once_with(AWEME)
        self.assertEqual(signer_cls.call_args.args, (DEFAULT_SIGNING_SERVER, "sk_test"))

    def test_transcript_forwards_lang_and_defaults_to_empty(self):
        signer = _mock_cli_signer()
        signer.transcript.return_value = TRANSCRIPT_PAYLOAD
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-transcript", AWEME, "--lang", "eng-US",
            ])
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), TRANSCRIPT_PAYLOAD)
        signer.transcript.assert_called_once_with(AWEME, lang="eng-US")

        signer2 = _mock_cli_signer()
        signer2.transcript.return_value = EMPTY_TRANSCRIPT
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer2):
            rc2, out2, err2 = _run_cli(["--api-key", "sk_test", "managed-transcript", AWEME])
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(json.loads(out2), EMPTY_TRANSCRIPT)
        signer2.transcript.assert_called_once_with(AWEME, lang="")

    def test_env_api_key_and_signing_server_override(self):
        signer = _mock_cli_signer()
        signer.video_detail.return_value = VIDEO_PAYLOAD
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_env"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            rc, out, err = _run_cli([
                "managed-video-detail", AWEME, "--signing-server", "https://sign.other.example",
            ])
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), VIDEO_PAYLOAD)
        signer_cls.assert_called_once_with("https://sign.other.example", "sk_env")
        signer.video_detail.assert_called_once_with(AWEME)

    def test_cli_real_signer_requests_and_output(self):
        seen = []
        signer = _make_sync_signer(_recording_handler(VIDEO_PAYLOAD, seen))
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            rc, out, err = _run_cli([
                "--api-key", "sk_test", "managed-video-detail", AWEME,
                "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), VIDEO_PAYLOAD)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].url.path, "/v1/data/video_detail")
        self.assertEqual(dict(seen[0].url.params), {"aweme_id": AWEME})
        self.assertEqual(seen[0].headers["X-API-Key"], "sk_test")

        seen2 = []
        signer2 = _make_sync_signer(_recording_handler(TRANSCRIPT_PAYLOAD, seen2))
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer2):
            rc2, out2, err2 = _run_cli([
                "--api-key", "sk_test", "managed-transcript", AWEME,
                "--lang", "eng-US", "--signing-server", SIGN_URL,
            ])
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(json.loads(out2), TRANSCRIPT_PAYLOAD)
        self.assertEqual(len(seen2), 1)
        self.assertEqual(seen2[0].url.path, "/v1/data/transcript")
        self.assertEqual(dict(seen2[0].url.params), {"aweme_id": AWEME, "lang": "eng-US"})

    def test_missing_key_exits_2_without_constructing_signer(self):
        for command in ("managed-video-detail", "managed-transcript"):
            with self.subTest(command=command):
                with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": ""}, clear=False), \
                        patch("tiktokflow.cli.RemoteSigner") as signer_cls:
                    rc, out, err = _run_cli([command, AWEME])
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                payload = json.loads(err)
                self.assertEqual(payload["error"], "AuthError")
                self.assertIn("Missing API key", payload["message"])
                signer_cls.assert_not_called()

    def test_blank_aweme_id_exits_1_without_constructing_signer(self):
        for command in ("managed-video-detail", "managed-transcript"):
            with self.subTest(command=command):
                with patch("tiktokflow.cli.RemoteSigner") as signer_cls:
                    rc, out, err = _run_cli(["--api-key", "sk_test", command, "   "])
                self.assertEqual(rc, 1)
                self.assertEqual(out, "")
                payload = json.loads(err)
                self.assertEqual(payload["error"], "InvalidRequest")
                self.assertIn("aweme_id", payload["message"])
                signer_cls.assert_not_called()

    def test_quota_and_server_errors_map_to_exit_codes_and_payloads(self):
        for command, method, err in (
            ("managed-video-detail", "video_detail", _quota_error("video_detail")),
            ("managed-transcript", "transcript", _quota_error("transcript")),
        ):
            with self.subTest(command=command, error="quota"):
                signer = _mock_cli_signer()
                getattr(signer, method).side_effect = err
                with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
                    rc, out, err_text = _run_cli(["--api-key", "sk_test", command, AWEME])
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                payload = json.loads(err_text)
                self.assertEqual(payload["error"], "QuotaExceededError")
                self.assertEqual(payload["plan"], "free")
                self.assertEqual(payload["remaining"], 0)
                self.assertEqual(payload["upgrade_url"], UPGRADE_URL)

            with self.subTest(command=command, error="server"):
                signer = _mock_cli_signer()
                getattr(signer, method).side_effect = _server_error(method)
                with patch("tiktokflow.cli.RemoteSigner", return_value=signer):
                    rc, out, err_text = _run_cli(["--api-key", "sk_test", command, AWEME])
                self.assertEqual(rc, 1)
                self.assertEqual(out, "")
                payload = json.loads(err_text)
                self.assertEqual(payload["error"], "ServerError")
                self.assertEqual(payload["http_status"], 503)
                self.assertIn("unavailable", payload["message"])

    def test_fetch_helpers_direct_auth_server_override_and_validation(self):
        signer = _mock_cli_signer()
        signer.video_detail.return_value = VIDEO_PAYLOAD
        signer.transcript.return_value = TRANSCRIPT_PAYLOAD
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer) as signer_cls:
            video = fetch_managed_video_detail(
                AWEME, api_key="sk_direct", signing_server="https://sign.other.example",
            )
            subs = fetch_managed_transcript(
                AWEME, lang="eng-US", api_key="sk_direct",
                signing_server="https://sign.other.example",
            )
        self.assertEqual(video, VIDEO_PAYLOAD)
        self.assertEqual(subs, TRANSCRIPT_PAYLOAD)
        self.assertEqual(
            signer_cls.call_args_list,
            [
                (("https://sign.other.example", "sk_direct"), {}),
                (("https://sign.other.example", "sk_direct"), {}),
            ],
        )
        signer.video_detail.assert_called_once_with(AWEME)
        signer.transcript.assert_called_once_with(AWEME, lang="eng-US")

        with patch("tiktokflow.cli.RemoteSigner") as signer_cls2:
            with self.assertRaises(AuthError):
                fetch_managed_video_detail(AWEME, api_key="")
            with self.assertRaises(AuthError):
                fetch_managed_transcript(AWEME, api_key="")
            with self.assertRaises(InvalidRequest):
                fetch_managed_video_detail("   ", api_key="sk_test")
            with self.assertRaises(InvalidRequest):
                fetch_managed_transcript("", api_key="sk_test")
            signer_cls2.assert_not_called()


class TestManagedVideoTranscriptMCP(unittest.TestCase):
    def test_signatures_annotations_and_docstrings(self):
        video_sig = inspect.signature(managed_video_detail)
        self.assertEqual(list(video_sig.parameters), ["aweme_id"])
        self.assertEqual(video_sig.parameters["aweme_id"].default, inspect.Parameter.empty)
        video_hints = get_type_hints(managed_video_detail)
        self.assertIs(video_hints["aweme_id"], str)
        video_doc = inspect.getdoc(managed_video_detail) or ""
        for token in ("managed read", "Free", "paid", "1 quota unit", "aweme_id", "desc", "statistics", "music"):
            self.assertIn(token, video_doc)

        subs_sig = inspect.signature(managed_transcript)
        self.assertEqual(list(subs_sig.parameters), ["aweme_id", "lang"])
        self.assertEqual(subs_sig.parameters["lang"].default, "")
        subs_hints = get_type_hints(managed_transcript)
        self.assertIs(subs_hints["aweme_id"], str)
        self.assertIs(subs_hints["lang"], str)
        subs_doc = inspect.getdoc(managed_transcript) or ""
        for token in ("managed read", "Free", "paid", "1 quota unit", "lang", "WebVTT", "cues", "webvtt"):
            self.assertIn(token, subs_doc)

    def test_success_through_cli_and_forwarding(self):
        signer = _mock_cli_signer()
        signer.video_detail.return_value = VIDEO_PAYLOAD
        signer.transcript.return_value = TRANSCRIPT_PAYLOAD
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            video = managed_video_detail(AWEME)
            subs = managed_transcript(AWEME, lang="eng-US")
        self.assertEqual(video, VIDEO_PAYLOAD)
        self.assertEqual(subs, TRANSCRIPT_PAYLOAD)
        signer.video_detail.assert_called_once_with(AWEME)
        signer.transcript.assert_called_once_with(AWEME, lang="eng-US")

        with patch("tiktokflow.mcp_server.fetch_managed_video_detail", return_value={"aweme_id": AWEME, "cost": 1}) as fetch_video:
            res = managed_video_detail(AWEME)
        self.assertEqual(res, {"aweme_id": AWEME, "cost": 1})
        fetch_video.assert_called_once_with(AWEME)

        with patch("tiktokflow.mcp_server.fetch_managed_transcript", return_value={"aweme_id": AWEME, "cost": 1}) as fetch_subs:
            res2 = managed_transcript(AWEME)
        self.assertEqual(res2, {"aweme_id": AWEME, "cost": 1})
        fetch_subs.assert_called_once_with(AWEME, lang="")

    def test_error_payloads(self):
        for fn, name in (
            (managed_video_detail, "fetch_managed_video_detail"),
            (managed_transcript, "fetch_managed_transcript"),
        ):
            with self.subTest(fn=name, error="quota"):
                with patch("tiktokflow.mcp_server." + name, side_effect=_quota_error()):
                    res = fn(AWEME)
                self.assertEqual(res["error"], "QuotaExceededError")
                self.assertEqual(res["plan"], "free")
                self.assertEqual(res["upgrade_url"], UPGRADE_URL)
                self.assertNotIn("traceback", json.dumps(res).lower())

            with self.subTest(fn=name, error="server"):
                with patch("tiktokflow.mcp_server." + name, side_effect=_server_error()):
                    res = fn(AWEME)
                self.assertEqual(res["error"], "ServerError")
                self.assertEqual(res["http_status"], 503)
                self.assertIn("unavailable", res["message"])

            with self.subTest(fn=name, error="auth"):
                with patch("tiktokflow.mcp_server." + name, side_effect=AuthError("Missing API key", http_status=401)):
                    res = fn(AWEME)
                self.assertEqual(res["error"], "AuthError")
                self.assertEqual(res["http_status"], 401)
                self.assertIn("Missing API key", res["message"])

            with self.subTest(fn=name, error="invalid"):
                with patch("tiktokflow.mcp_server." + name, side_effect=InvalidRequest("aweme_id is required")):
                    res = fn(AWEME)
                self.assertEqual(res["error"], "InvalidRequest")
                self.assertIn("aweme_id", res["message"])

    def test_mcp_tools_call_real_signer_transport(self):
        seen = []
        signer = _make_sync_signer(_recording_handler(VIDEO_PAYLOAD, seen))
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer):
            video = managed_video_detail(AWEME)
        self.assertEqual(video, VIDEO_PAYLOAD)
        self.assertEqual(dict(seen[0].url.params), {"aweme_id": AWEME})

        seen2 = []
        signer2 = _make_sync_signer(_recording_handler(EMPTY_TRANSCRIPT, seen2))
        with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test"}, clear=False), \
                patch("tiktokflow.cli.RemoteSigner", return_value=signer2):
            subs = managed_transcript(AWEME)
        self.assertEqual(subs, EMPTY_TRANSCRIPT)
        self.assertEqual(dict(seen2[0].url.params), {"aweme_id": AWEME})

    def test_build_mcp_server_registers_26_tools_in_order(self):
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
        self.assertEqual(len(registered), 26)
        self.assertEqual(
            registered[14:16], ["managed_video_detail", "managed_transcript"],
        )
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


class TestManagedVideoTranscriptDocs(unittest.TestCase):
    def test_docs_do_not_advertise_telegram_stars_and_document_managed_endpoints(self):
        status = (ROOT / "STATUS.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        llms = (ROOT / "llms.txt").read_text(encoding="utf-8")
        for name, text in (
            ("STATUS.md", status),
            ("README.md", readme),
            ("SKILL.md", skill),
            ("llms.txt", llms),
        ):
            with self.subTest(doc=name):
                self.assertNotIn("Telegram Stars", text)
                self.assertNotIn("Stars or Crypto", text)
                self.assertIn("managed-video-detail", text)
                self.assertIn("managed-transcript", text)
                self.assertIn("managed_video_detail", text)
                self.assertIn("managed_transcript", text)
        self.assertIn("0%-fee direct USDT", status)
        self.assertIn("0%-fee direct", readme)
        self.assertIn("0%-fee direct USDT", skill)
        self.assertIn("26 tools", status)


if __name__ == "__main__":
    unittest.main()
