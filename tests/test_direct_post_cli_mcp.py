"""Offline CLI/MCP tests for the official OAuth Direct Post API.

No real network: the real DirectPostAPI runs against an httpx.MockTransport.
OAuth tokens in these tests are placeholders.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import httpx

from tiktokflow import cli
from tiktokflow.api import DirectPostAPI
from tiktokflow.mcp_server import (
    direct_post_creator_info,
    direct_post_publish,
    direct_post_status,
)

TOKEN = "placeholder-oauth-token"
CREATOR = {
    "creator_username": "creator",
    "creator_nickname": "Example",
    "privacy_level_options": ["SELF_ONLY"],
    "comment_disabled": False,
    "duet_disabled": True,
    "stitch_disabled": True,
    "max_video_post_duration_sec": 60,
}
INIT = {"publish_id": "job-1", "upload_url": "https://open-upload.tiktokapis.com/video/?id=123"}


def _ok(data):
    return httpx.Response(200, json={"data": data, "error": {"code": "ok"}})


class _Harness:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []
        self.tokens: list[str] = []
        self.timeouts: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        assert isinstance(response, httpx.Response)
        return response

    def factory(self, token: str, *, timeout: float = 60) -> DirectPostAPI:
        self.tokens.append(token)
        self.timeouts.append(timeout)
        return DirectPostAPI(token, timeout=timeout, transport=httpx.MockTransport(self.handler))

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class _CliHarnessMixin:
    def _write_video(self, directory: str, name: str = "clip.mp4", data: bytes = b"media") -> Path:
        path = Path(directory) / name
        path.write_bytes(data)
        return path

    def _patch_api(self, harness: _Harness):
        return patch.object(cli, "DirectPostAPI", harness.factory)


class TestDirectPostCliParser(unittest.TestCase):
    def test_parser_defaults_and_flags(self) -> None:
        parser = cli._build_parser()

        info = parser.parse_args(["direct-post-creator-info"])
        self.assertEqual(info.command, "direct-post-creator-info")
        self.assertEqual(info.token_env, "TIKTOK_ACCESS_TOKEN")
        self.assertEqual(info.access_token_file, "")
        self.assertEqual(info.timeout, 60.0)

        status = parser.parse_args(["direct-post-status", "job-1", "--timeout", "12.5"])
        self.assertEqual(status.publish_id, "job-1")
        self.assertEqual(status.timeout, 12.5)

        publish = parser.parse_args(
            [
                "direct-post-publish",
                "clip.mp4",
                "--title",
                "Caption",
                "--privacy",
                "SELF_ONLY",
                "--duration-sec",
                "12.5",
                "--consent",
                "--creator",
                "creator",
                "--allow-comment",
                "--allow-duet",
                "--allow-stitch",
                "--brand-content-toggle",
                "--brand-organic-toggle",
                "--is-aigc",
                "--token-env",
                "MY_TOKEN",
                "--access-token-file",
                "/tmp/token-placeholder",
            ]
        )
        self.assertEqual(publish.command, "direct-post-publish")
        self.assertEqual(publish.video_path, "clip.mp4")
        self.assertEqual(publish.title, "Caption")
        self.assertEqual(publish.privacy, "SELF_ONLY")
        self.assertEqual(publish.duration_sec, 12.5)
        self.assertTrue(publish.consent)
        self.assertEqual(publish.creator, "creator")
        self.assertTrue(publish.allow_comment)
        self.assertTrue(publish.allow_duet)
        self.assertTrue(publish.allow_stitch)
        self.assertTrue(publish.brand_content_toggle)
        self.assertTrue(publish.brand_organic_toggle)
        self.assertTrue(publish.is_aigc)
        self.assertEqual(publish.token_env, "MY_TOKEN")
        self.assertEqual(publish.access_token_file, "/tmp/token-placeholder")

        default_publish = parser.parse_args(
            [
                "direct-post-publish",
                "clip.mp4",
                "--title",
                "Caption",
                "--privacy",
                "SELF_ONLY",
                "--duration-sec",
                "5",
            ]
        )
        self.assertFalse(default_publish.consent)
        self.assertFalse(default_publish.allow_comment)
        self.assertFalse(default_publish.allow_duet)
        self.assertFalse(default_publish.allow_stitch)
        self.assertFalse(default_publish.brand_content_toggle)
        self.assertFalse(default_publish.brand_organic_toggle)
        self.assertFalse(default_publish.is_aigc)
        self.assertEqual(default_publish.creator, "")


class TestDirectPostCli(_CliHarnessMixin, unittest.TestCase):
    def test_creator_info_uses_real_transport_and_env_token(self) -> None:
        harness = _Harness([_ok(CREATOR)])
        with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": TOKEN}), \
                self._patch_api(harness):
            code, out, err = _run_cli(["direct-post-creator-info", "--timeout", "15"])
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), CREATOR)
        self.assertEqual(harness.tokens, [TOKEN])
        self.assertEqual(harness.timeouts, [15.0])
        self.assertEqual(harness.paths(), ["/v2/post/publish/creator_info/query/"])
        request = harness.requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["authorization"], f"Bearer {TOKEN}")
        self.assertNotIn(TOKEN, out)
        self.assertNotIn(TOKEN, err)

    def test_status_command(self) -> None:
        harness = _Harness([
            _ok({"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [123, 456]}),
        ])
        with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": TOKEN}), \
                self._patch_api(harness):
            code, out, err = _run_cli(["direct-post-status", "job-1"])
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(json.loads(out), {
            "publish_id": "job-1",
            "status": "PUBLISH_COMPLETE",
            "published": True,
            "public_post_ids": ["123", "456"],
            "fail_reason": "",
        })
        self.assertEqual(harness.paths(), ["/v2/post/publish/status/fetch/"])
        self.assertEqual(json.loads(harness.requests[0].content), {"publish_id": "job-1"})

    def test_publish_command_resolves_creator_and_uploads(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = self._write_video(td, "clip.mp4", b"media")
            harness = _Harness([
                _ok(CREATOR),
                _ok(CREATOR),
                _ok(INIT),
                httpx.Response(201),
            ])
            with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": TOKEN}), \
                    self._patch_api(harness):
                code, out, err = _run_cli([
                    "direct-post-publish",
                    str(video),
                    "--title", "Example caption",
                    "--privacy", "SELF_ONLY",
                    "--duration-sec", "10",
                    "--consent",
                    "--allow-comment",
                    "--is-aigc",
                ])
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(err, "")
        data = json.loads(out)
        self.assertEqual(data["publish_id"], "job-1")
        self.assertEqual(data["creator_username"], "creator")
        self.assertEqual(data["privacy_level"], "SELF_ONLY")
        self.assertEqual(data["duration_sec"], 10.0)
        self.assertEqual(data["title"], "Example caption")
        self.assertEqual(harness.paths(), [
            "/v2/post/publish/creator_info/query/",
            "/v2/post/publish/creator_info/query/",
            "/v2/post/publish/video/init/",
            "/video/",
        ])
        init_body = json.loads(harness.requests[2].content)
        post_info = init_body["post_info"]
        self.assertEqual(post_info["title"], "Example caption")
        self.assertEqual(post_info["privacy_level"], "SELF_ONLY")
        self.assertIs(post_info["disable_comment"], False)
        self.assertIs(post_info["disable_duet"], True)
        self.assertIs(post_info["is_aigc"], True)
        self.assertEqual(init_body["source_info"]["video_size"], 5)
        self.assertEqual(harness.requests[3].method, "PUT")
        self.assertEqual(harness.requests[3].content, b"media")
        self.assertNotIn("authorization", harness.requests[3].headers)
        self.assertNotIn(TOKEN, out)

    def test_publish_uses_explicit_creator_and_token_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = self._write_video(td, "clip.mov", b"movie")
            token_file = Path(td) / "oauth.txt"
            token_file.write_text(f"{TOKEN}\n", encoding="utf-8")
            harness = _Harness([_ok(CREATOR), _ok(INIT), httpx.Response(201)])
            with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": ""}), \
                    self._patch_api(harness):
                code, out, err = _run_cli([
                    "direct-post-publish",
                    str(video),
                    "--title", "Explicit",
                    "--privacy", "SELF_ONLY",
                    "--duration-sec", "5",
                    "--consent",
                    "--creator", "creator",
                    "--access-token-file", str(token_file),
                ])
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(json.loads(out)["publish_id"], "job-1")
        self.assertEqual(harness.tokens, [TOKEN])
        # No extra creator_info lookup when --creator is supplied.
        self.assertEqual(harness.paths(), [
            "/v2/post/publish/creator_info/query/",
            "/v2/post/publish/video/init/",
            "/video/",
        ])

    def test_missing_token_auth_error_without_requests(self) -> None:
        harness = _Harness([])
        with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": ""}), \
                self._patch_api(harness):
            code, out, err = _run_cli(["direct-post-creator-info"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(json.loads(err)["error"], "AuthError")
        self.assertEqual(harness.requests, [])

    def test_missing_consent_is_rejected_before_network(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = self._write_video(td)
            harness = _Harness([])
            with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": TOKEN}), \
                    self._patch_api(harness):
                code, out, err = _run_cli([
                    "direct-post-publish",
                    str(video),
                    "--title", "No consent",
                    "--privacy", "SELF_ONLY",
                    "--duration-sec", "5",
                ])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "InvalidRequest")
        self.assertIn("consent", payload["message"].lower())
        self.assertEqual(harness.requests, [])

    def test_transfer_failure_error_payload_keeps_publish_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = self._write_video(td)
            harness = _Harness([_ok(CREATOR), _ok(INIT), httpx.Response(206)])
            with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": TOKEN}), \
                    self._patch_api(harness):
                code, out, err = _run_cli([
                    "direct-post-publish",
                    str(video),
                    "--title", "Transfer",
                    "--privacy", "SELF_ONLY",
                    "--duration-sec", "5",
                    "--consent",
                    "--creator", "creator",
                ])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"], "VideoTransferError")
        self.assertEqual(payload["publish_id"], "job-1")
        self.assertNotIn(TOKEN, err)


class TestDirectPostMcp(_CliHarnessMixin, unittest.TestCase):
    def test_mcp_creator_info_status_and_publish(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = self._write_video(td, "clip.mp4", b"media")
            harness = _Harness([
                _ok(CREATOR),
                _ok(CREATOR),
                _ok(CREATOR),
                _ok(INIT),
                httpx.Response(201),
                _ok({"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [123]}),
            ])
            with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": TOKEN}), \
                    self._patch_api(harness):
                info = direct_post_creator_info()
                published = direct_post_publish(
                    str(video),
                    "MCP caption",
                    "SELF_ONLY",
                    10,
                    consent=True,
                    allow_comment=True,
                    is_aigc=True,
                )
                status = direct_post_status("job-1")
        self.assertEqual(info, CREATOR)
        self.assertEqual(published["publish_id"], "job-1")
        self.assertEqual(published["creator_username"], "creator")
        self.assertEqual(status, {
            "publish_id": "job-1",
            "status": "PUBLISH_COMPLETE",
            "published": True,
            "public_post_ids": ["123"],
            "fail_reason": "",
        })
        self.assertEqual(harness.paths(), [
            "/v2/post/publish/creator_info/query/",
            "/v2/post/publish/creator_info/query/",
            "/v2/post/publish/creator_info/query/",
            "/v2/post/publish/video/init/",
            "/video/",
            "/v2/post/publish/status/fetch/",
        ])
        self.assertEqual(harness.requests[4].content, b"media")

    def test_mcp_error_payloads(self) -> None:
        with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": ""}), \
                self._patch_api(_Harness([])):
            res = direct_post_creator_info()
        self.assertEqual(res["error"], "AuthError")
        self.assertEqual(res["http_status"], 401)

        with tempfile.TemporaryDirectory() as td:
            video = self._write_video(td)
            with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": TOKEN}), \
                    self._patch_api(_Harness([])):
                res2 = direct_post_publish(
                    str(video), "No consent", "SELF_ONLY", 5, consent=False,
                )
        self.assertEqual(res2["error"], "InvalidRequest")

    def test_mcp_auth_error_from_service_is_mapped(self) -> None:
        error = {"code": "scope_not_authorized", "message": "placeholder"}
        harness = _Harness([httpx.Response(401, json={"error": error})])
        with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": TOKEN}), \
                self._patch_api(harness):
            res = direct_post_creator_info()
        self.assertEqual(res["error"], "AuthError")
        self.assertEqual(res["http_status"], 401)
        self.assertEqual(res["code"], "scope_not_authorized")


if __name__ == "__main__":
    unittest.main()
