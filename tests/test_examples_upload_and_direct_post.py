"""Offline tests for examples/upload_video_proxy.py and examples/direct_post_oauth.py.

No real network: upload tests inject fake sync/async clients around the example's
UploadAPI / AsyncUploadAPI call path, and Direct Post tests run the real
DirectPostAPI against an httpx.MockTransport. Tokens/keys in these tests are
placeholders and are asserted absent from logs/stdout.
"""
from __future__ import annotations

import contextlib
import csv
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from tiktokflow import (
    DEFAULT_SIGNING_SERVER,
    AuthError,
    InvalidRequest,
    QuotaExceededError,
    QuotaStatus,
    RateLimitError,
    ServerError,
)
from tiktokflow.api import DirectPostAPI

ROOT = Path(__file__).resolve().parents[1]
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"

CLEAN_PROXY_ENV = {
    "TIKTOKFLOW_PROXY": "",
    "TIKTOKFLOW_PROXIES": "",
    "TIKTOKFLOW_SESSION": "",
    "TIKTOKFLOW_API_KEY": "",
    "TIKTOKFLOW_SIGNING_SERVER": "",
}


def _load_example(name: str):
    path = ROOT / "examples" / name
    spec = importlib.util.spec_from_file_location("example_" + name.replace(".py", ""), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_mp4(directory: str, name: str = "clip.mp4", data: bytes = MP4_BYTES) -> Path:
    path = Path(directory) / name
    path.write_bytes(data)
    return path


# ---------------------------------------------------------------------------
# examples/upload_video_proxy.py
# ---------------------------------------------------------------------------

class TestUploadVideoProxyExample(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_example("upload_video_proxy.py")

    def setUp(self) -> None:
        # Deterministic pre-flight: do not depend on a local ffprobe install.
        self.enterContext(patch("tiktokflow.core.media.shutil.which", return_value=None))

    def test_preflight_hashtags_and_quota_logging(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good = _write_mp4(td)
            meta = self.mod.preflight_video(str(good))
            self.assertEqual(meta["size"], len(MP4_BYTES))
            self.assertEqual(meta["major_brand"], "mp42")
            self.assertEqual(meta["path"], str(good))
            bad = _write_mp4(td, "bad.mp4", b"not an mp4")
            empty = _write_mp4(td, "empty.mp4", b"")
            for path in (bad, empty, Path(td) / "missing.mp4"):
                with self.subTest(path=path.name), self.assertRaises(InvalidRequest):
                    self.mod.preflight_video(str(path))

        self.assertEqual(self.mod.parse_hashtags(["fyp, #demo", "fyp", "#AI"]), ["fyp", "demo", "AI"])
        self.assertEqual(self.mod.parse_hashtags(None), [])
        self.assertEqual(self.mod.parse_hashtags(["#one two,three"]), ["one", "two", "three"])

        signer = SimpleNamespace(
            last_quota=QuotaStatus(
                plan="starter",
                limit=100000,
                remaining=25000,
                reset_at="2027-01-01T00:00:00Z",
            )
        )
        with self.assertLogs("upload_video_proxy", level="INFO") as logs:
            self.mod.log_quota(signer, label="signing")
        out = "\n".join(logs.output)
        self.assertIn("signing quota: plan=starter limit=100000 remaining=25000 reset_at=2027-01-01T00:00:00Z", out)
        with self.assertLogs("upload_video_proxy", level="INFO") as logs:
            self.mod.log_quota(SimpleNamespace(last_quota=None))
        self.assertIn("unavailable", "\n".join(logs.output))

    def test_proxy_resolution_and_socks_dependency_check(self) -> None:
        args = SimpleNamespace(proxy=[], proxies_file="")
        with patch.dict(os.environ, CLEAN_PROXY_ENV):
            self.assertEqual(self.mod.resolve_proxies(args), [])
        with patch.dict(os.environ, {**CLEAN_PROXY_ENV, "TIKTOKFLOW_PROXIES": "http://127.0.0.1:18080, socks5://127.0.0.1:11080"}):
            self.assertEqual(
                self.mod.resolve_proxies(args),
                ["http://127.0.0.1:18080", "socks5://127.0.0.1:11080"],
            )
        with patch.dict(os.environ, {**CLEAN_PROXY_ENV, "TIKTOKFLOW_PROXY": "http://127.0.0.1:19090"}):
            self.assertEqual(self.mod.resolve_proxies(args), ["http://127.0.0.1:19090"])
        with tempfile.TemporaryDirectory() as td:
            proxy_file = Path(td) / "proxies.txt"
            proxy_file.write_text(
                "# comment\nhttp://127.0.0.1:28080\n\nsocks5://127.0.0.1:21080\n", encoding="utf-8"
            )
            args2 = SimpleNamespace(proxy=["http://127.0.0.1:29090"], proxies_file=str(proxy_file))
            with patch.dict(os.environ, CLEAN_PROXY_ENV):
                self.assertEqual(
                    self.mod.resolve_proxies(args2),
                    ["http://127.0.0.1:29090", "http://127.0.0.1:28080", "socks5://127.0.0.1:21080"],
                )
        with patch("importlib.util.find_spec", return_value=None):
            with self.assertRaises(ValueError) as caught:
                self.mod.ensure_async_proxy_support(["socks5://127.0.0.1:1080"])
            self.assertIn("socksio", str(caught.exception))
            self.assertIn("httpx[socks]", str(caught.exception))
            self.mod.ensure_async_proxy_support(["http://127.0.0.1:8080"])
        with patch("importlib.util.find_spec", return_value=object()):
            self.mod.ensure_async_proxy_support(["socks5://127.0.0.1:1080", "socks5h://127.0.0.1:1081"])

    def test_dry_run_and_local_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good = _write_mp4(td)
            bad = _write_mp4(td, "bad.mp4", b"not an mp4")
            with patch.dict(os.environ, CLEAN_PROXY_ENV):
                with self.assertLogs("upload_video_proxy", level="INFO") as logs:
                    rc = self.mod.main([
                        str(good), "--title", "Demo clip",
                        "--proxy", "socks5://testuser:testpass@127.0.0.1:1080",
                        "--proxy", "http://127.0.0.1:8080",
                        "--hashtags", "fyp, #demo",
                        "--privacy", "1",
                        "--rate-limit", "2",
                        "--dry-run",
                    ])
                self.assertEqual(rc, 0)
                out = "\n".join(logs.output)
                self.assertIn("Pre-flight OK: clip.mp4", out)
                self.assertIn("Dry run", out)
                self.assertIn("2 proxy(ies) [http, socks5]", out)
                self.assertIn("hashtags=['fyp', 'demo']", out)
                self.assertIn("privacy=1", out)
                self.assertNotIn("testpass", out)
                self.assertNotIn("127.0.0.1", out)

                with self.assertLogs("upload_video_proxy", level="ERROR") as err:
                    rc_bad_video = self.mod.main([str(bad), "--title", "x", "--dry-run"])
                self.assertEqual(rc_bad_video, 2)
                self.assertIn("Video pre-flight failed", "\n".join(err.output))

                with self.assertLogs("upload_video_proxy", level="ERROR") as err:
                    rc_bad_proxy = self.mod.main([
                        str(good), "--title", "x", "--dry-run",
                        "--proxy", "ftp://testuser:testpass@127.0.0.1:21",
                    ])
                self.assertEqual(rc_bad_proxy, 2)
                self.assertIn("Proxy configuration error", "\n".join(err.output))
                self.assertNotIn("testpass", "\n".join(err.output))

                with self.assertLogs("upload_video_proxy", level="ERROR") as err:
                    rc_bad_opt = self.mod.main([str(good), "--title", "x", "--rate-limit", "-1", "--dry-run"])
                self.assertEqual(rc_bad_opt, 2)
                self.assertIn("--rate-limit", "\n".join(err.output))

                with patch.dict(os.environ, {**CLEAN_PROXY_ENV, "TIKTOKFLOW_API_KEY": "sk_test_placeholder"}):
                    with self.assertLogs("upload_video_proxy", level="ERROR") as err:
                        rc_no_session = self.mod.main([str(good), "--title", "x"])
                self.assertEqual(rc_no_session, 2)
                self.assertIn("authenticated creator session", "\n".join(err.output))

                with patch.dict(os.environ, {**CLEAN_PROXY_ENV, "TIKTOKFLOW_SESSION": "raw_session_placeholder"}):
                    with self.assertLogs("upload_video_proxy", level="ERROR") as err:
                        rc_no_key = self.mod.main([str(good), "--title", "x"])
                self.assertEqual(rc_no_key, 2)
                self.assertIn("Missing API key", "\n".join(err.output))

                session_env = {**CLEAN_PROXY_ENV, "TIKTOKFLOW_API_KEY": "sk_test_placeholder", "TIKTOKFLOW_SESSION": "raw_session_placeholder"}
                with patch.dict(os.environ, session_env), patch("importlib.util.find_spec", return_value=None):
                    with self.assertLogs("upload_video_proxy", level="ERROR") as err:
                        rc_socks = self.mod.main([
                            str(good), "--title", "x", "--async",
                            "--proxy", "socks5://127.0.0.1:1080",
                        ])
                self.assertEqual(rc_socks, 2)
                self.assertIn("socksio", "\n".join(err.output))

    def test_sync_upload_flow_passes_validate_quota_and_closes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good = _write_mp4(td)
            calls: dict[str, object] = {}

            class FakeUpload:
                def upload_video(self, path: str, **kwargs: object) -> dict[str, object]:
                    calls["path"] = path
                    calls["kwargs"] = kwargs
                    return {"status_code": 0, "aweme_id": "777"}

            class FakeClient:
                def __init__(self) -> None:
                    self.upload = FakeUpload()
                    self.closed = False

                def close(self) -> None:
                    self.closed = True

            fake_client = FakeClient()
            fake_signer = SimpleNamespace(
                last_quota=QuotaStatus(
                    plan="starter",
                    limit=100000,
                    remaining=42000,
                    reset_at="2027-01-01T00:00:00Z",
                ),
                closed=False,
            )
            fake_signer.close = lambda: setattr(fake_signer, "closed", True)

            def fake_build_sync(args, signer, proxies):
                calls["signer"] = signer
                calls["proxies"] = list(proxies)
                calls["session"] = args.session
                return fake_client

            env = {
                **CLEAN_PROXY_ENV,
                "TIKTOKFLOW_API_KEY": "sk_test_placeholder",
                "TIKTOKFLOW_SESSION": "raw_session_placeholder",
            }
            with patch.object(self.mod, "RemoteSigner", return_value=fake_signer) as signer_cls, \
                    patch.object(self.mod, "build_sync_client", side_effect=fake_build_sync), \
                    patch.dict(os.environ, env), \
                    self.assertLogs("upload_video_proxy", level="INFO") as logs:
                rc = self.mod.main([
                    str(good), "--title", "Hello", "--hashtags", "fyp,demo",
                    "--privacy", "1", "--music-id", "m1",
                    "--disable-comment", "--disable-duet", "--disable-stitch",
                    "--cover-ts-ms", "1500",
                    "--proxy", "http://127.0.0.1:8080",
                    "--rate-limit", "2", "--platform", "android",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(calls["path"], str(good))
            kwargs = calls["kwargs"]
            assert isinstance(kwargs, dict)
            self.assertIs(kwargs["validate"], True)
            self.assertEqual(kwargs["title"], "Hello")
            self.assertEqual(kwargs["hashtags"], ["fyp", "demo"])
            self.assertEqual(kwargs["privacy"], 1)
            self.assertEqual(kwargs["music_id"], "m1")
            self.assertIs(kwargs["disable_comment"], True)
            self.assertIs(kwargs["disable_duet"], True)
            self.assertIs(kwargs["disable_stitch"], True)
            self.assertEqual(kwargs["cover_ts_ms"], 1500)
            self.assertIs(calls["signer"], fake_signer)
            self.assertEqual(calls["proxies"], ["http://127.0.0.1:8080"])
            self.assertEqual(calls["session"], "raw_session_placeholder")
            signer_args, signer_kwargs = signer_cls.call_args
            self.assertEqual(signer_args[0], DEFAULT_SIGNING_SERVER)
            self.assertEqual(signer_args[1], "sk_test_placeholder")
            self.assertEqual(signer_kwargs["timeout"], 10.0)
            self.assertTrue(fake_client.closed)
            self.assertTrue(fake_signer.closed)
            out = "\n".join(logs.output)
            self.assertIn("Uploading clip.mp4 via FakeUpload (android, sync)", out)
            self.assertIn("Upload finished: status_code=0 aweme_id=777", out)
            self.assertIn("signing quota: plan=starter limit=100000 remaining=42000 reset_at=2027-01-01T00:00:00Z", out)
            self.assertNotIn("sk_test_placeholder", out)
            self.assertNotIn("raw_session_placeholder", out)
            self.assertNotIn("127.0.0.1", out)

    def test_async_upload_flow_uses_async_api_and_closes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good = _write_mp4(td)
            calls: dict[str, object] = {}
            slept: list[float] = []

            class FakeAsyncUpload:
                async def upload_video(self, path: str, **kwargs: object) -> dict[str, object]:
                    calls["path"] = path
                    calls["kwargs"] = kwargs
                    return {"status_code": 0, "aweme_id": "888"}

            class FakeAsyncClient:
                def __init__(self) -> None:
                    self.upload = FakeAsyncUpload()
                    self.closed = False

                async def close(self) -> None:
                    self.closed = True

            class FakeAsyncSigner:
                last_quota = QuotaStatus(
                    plan="pro",
                    limit=500000,
                    remaining=499000,
                    reset_at="2027-02-01T00:00:00Z",
                )

                def __init__(self) -> None:
                    self.closed = False

                async def aclose(self) -> None:
                    self.closed = True

            fake_client = FakeAsyncClient()
            fake_signer = FakeAsyncSigner()

            def fake_build_async(args, signer, proxies):
                calls["signer"] = signer
                calls["proxies"] = list(proxies)
                calls["platform"] = args.platform
                return fake_client

            env = {
                **CLEAN_PROXY_ENV,
                "TIKTOKFLOW_API_KEY": "sk_test_placeholder",
                "TIKTOKFLOW_SESSION": "raw_session_placeholder",
            }
            with patch.object(self.mod, "AsyncRemoteSigner", return_value=fake_signer) as signer_cls, \
                    patch.object(self.mod, "build_async_client", side_effect=fake_build_async), \
                    patch.dict(os.environ, env), \
                    self.assertLogs("upload_video_proxy", level="INFO") as logs:
                rc = self.mod.main([
                    str(good), "--title", "Async clip", "--async", "--platform", "ios",
                    "--privacy", "0", "--proxy", "http://127.0.0.1:8080",
                    "--hashtags", "#fyp",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(calls["path"], str(good))
            self.assertEqual(calls["platform"], "ios")
            self.assertEqual(calls["proxies"], ["http://127.0.0.1:8080"])
            kwargs = calls["kwargs"]
            assert isinstance(kwargs, dict)
            self.assertIs(kwargs["validate"], True)
            self.assertEqual(kwargs["title"], "Async clip")
            self.assertEqual(kwargs["hashtags"], ["fyp"])
            self.assertEqual(kwargs["privacy"], 0)
            self.assertIs(calls["signer"], fake_signer)
            self.assertTrue(fake_client.closed)
            self.assertTrue(fake_signer.closed)
            signer_args, signer_kwargs = signer_cls.call_args
            self.assertEqual(signer_args[0], DEFAULT_SIGNING_SERVER)
            self.assertEqual(signer_args[1], "sk_test_placeholder")
            self.assertEqual(signer_kwargs["timeout"], 10.0)
            out = "\n".join(logs.output)
            self.assertIn("(ios, async)", out)
            self.assertIn("Upload finished: status_code=0 aweme_id=888", out)
            self.assertIn("signing quota: plan=pro limit=500000 remaining=499000", out)
            self.assertNotIn("sk_test_placeholder", out)
            self.assertEqual(slept, [])

    def test_error_exit_codes_quota_logging_and_cleanup(self) -> None:
        cases = [
            (
                QuotaExceededError(
                    "monthly quota exceeded", plan="free", limit=2500, remaining=0,
                    reset_at="2027-01-01T00:00:00Z", upgrade_url="https://example.test/upgrade",
                ),
                4,
                ["Signing quota exhausted", "plan=free", "remaining=0", "upgrade: https://example.test/upgrade"],
            ),
            (AuthError("invalid signing key", http_status=401), 3, ["Authentication failed"]),
            (RateLimitError("slow down", retry_after=12.5, http_status=429), 5, ["retry_after=12.5s"]),
            (InvalidRequest("video rejected"), 1, ["Upload rejected", "video rejected"]),
            (ServerError("upstream 502", http_status=502), 1, ["Upload failed"]),
            (OSError("connection reset"), 1, ["Network/filesystem error"]),
        ]
        for exc, expected_rc, needles in cases:
            with self.subTest(exc=type(exc).__name__), tempfile.TemporaryDirectory() as td:
                good = _write_mp4(td)
                holder: dict[str, object] = {}

                class FailingUpload:
                    def upload_video(self, path: str, **kwargs: object) -> dict[str, object]:
                        raise exc

                class FakeClient:
                    def __init__(self) -> None:
                        self.upload = FailingUpload()
                        self.closed = False

                    def close(self) -> None:
                        self.closed = True

                fake_client = FakeClient()
                fake_signer = SimpleNamespace(
                    last_quota=QuotaStatus(
                        plan="free",
                        limit=2500,
                        remaining=12,
                        reset_at="2027-01-01T00:00:00Z",
                    ),
                    closed=False,
                )
                fake_signer.close = lambda: setattr(fake_signer, "closed", True)
                holder["client"] = fake_client
                holder["signer"] = fake_signer
                env = {
                    **CLEAN_PROXY_ENV,
                    "TIKTOKFLOW_API_KEY": "sk_test_placeholder",
                    "TIKTOKFLOW_SESSION": "raw_session_placeholder",
                }
                with patch.object(self.mod, "RemoteSigner", return_value=fake_signer), \
                        patch.object(self.mod, "build_sync_client", return_value=fake_client), \
                        patch.dict(os.environ, env), \
                        self.assertLogs("upload_video_proxy", level="INFO") as logs:
                    rc = self.mod.main([str(good), "--title", "x"])
                self.assertEqual(rc, expected_rc)
                out = "\n".join(logs.output)
                for needle in needles:
                    self.assertIn(needle, out)
                self.assertIn("signing quota: plan=free limit=2500 remaining=12", out)
                self.assertTrue(fake_client.closed)
                self.assertTrue(fake_signer.closed)
                self.assertNotIn("sk_test_placeholder", out)
                self.assertNotIn("raw_session_placeholder", out)


# ---------------------------------------------------------------------------
# examples/direct_post_oauth.py
# ---------------------------------------------------------------------------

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


class _DirectPostHarness:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []
        self.tokens: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        assert isinstance(response, httpx.Response)
        return response

    def factory(self, token: str) -> DirectPostAPI:
        self.tokens.append(token)
        return DirectPostAPI(token, transport=httpx.MockTransport(self.handler))

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]

    def methods(self) -> list[str]:
        return [request.method for request in self.requests]


class TestDirectPostOAuthExample(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_example("direct_post_oauth.py")

    def _fake_clock(self):
        state = {"t": 0.0}
        sleeps: list[float] = []

        def fake_sleep(delay: float) -> None:
            sleeps.append(round(delay, 6))
            state["t"] += delay

        return state, sleeps, fake_sleep, (lambda: state["t"])

    def _publish_argv(self, path: Path, *extra: str) -> list[str]:
        return [
            str(path), "--title", "Example caption", "--privacy", "SELF_ONLY",
            "--duration-sec", "10", "--consent", *extra,
        ]

    def test_successful_publish_polls_until_complete_and_prints_json_summary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_mp4(td, "sample.mp4", b"media")
            harness = _DirectPostHarness([
                _ok(CREATOR),
                _ok(CREATOR),
                _ok(INIT),
                httpx.Response(201),
                _ok({"status": "PROCESSING_UPLOAD"}),
                _ok({"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [123, 456]}),
            ])
            state, sleeps, fake_sleep, fake_clock = self._fake_clock()
            stdout = io.StringIO()
            env = {"TIKTOK_ACCESS_TOKEN": "placeholder-oauth-token"}
            with patch.dict(os.environ, env), \
                    self.assertLogs("direct_post_oauth", level="INFO") as logs, \
                    contextlib.redirect_stdout(stdout):
                rc = self.mod.main(
                    self._publish_argv(
                        video, "--json", "--allow-comment", "--is-aigc",
                        "--poll-interval", "2", "--poll-timeout", "20", "--max-polls", "5",
                    ),
                    api_factory=harness.factory,
                    sleep=fake_sleep,
                    clock=fake_clock,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(harness.tokens, ["placeholder-oauth-token"])
            self.assertEqual(
                harness.paths(),
                [
                    "/v2/post/publish/creator_info/query/",
                    "/v2/post/publish/creator_info/query/",
                    "/v2/post/publish/video/init/",
                    "/video/",
                    "/v2/post/publish/status/fetch/",
                    "/v2/post/publish/status/fetch/",
                ],
            )
            self.assertEqual(harness.methods(), ["POST", "POST", "POST", "PUT", "POST", "POST"])
            for request in harness.requests:
                if request.method != "PUT":
                    self.assertEqual(request.headers["authorization"], "Bearer placeholder-oauth-token")
            self.assertEqual(sleeps, [2.0])
            init_body = json.loads(harness.requests[2].content)
            self.assertEqual(init_body["post_info"]["title"], "Example caption")
            self.assertEqual(init_body["post_info"]["privacy_level"], "SELF_ONLY")
            self.assertIs(init_body["post_info"]["disable_comment"], False)
            self.assertIs(init_body["post_info"]["disable_duet"], True)
            self.assertIs(init_body["post_info"]["disable_stitch"], True)
            self.assertIs(init_body["post_info"]["is_aigc"], True)
            self.assertEqual(harness.requests[3].content, b"media")
            status_body = json.loads(harness.requests[4].content)
            self.assertEqual(status_body, {"publish_id": "job-1"})
            summary = json.loads(stdout.getvalue().strip())
            self.assertEqual(summary["publish_id"], "job-1")
            self.assertEqual(summary["status"], "PUBLISH_COMPLETE")
            self.assertTrue(summary["published"])
            self.assertEqual(summary["public_post_ids"], ["123", "456"])
            self.assertFalse(summary["timed_out"])
            self.assertEqual(summary["polls"], 2)
            self.assertEqual(summary["creator_username"], "creator")
            self.assertEqual(summary["privacy_level"], "SELF_ONLY")
            out = "\n".join(logs.output)
            self.assertIn("Authorized creator: @creator (Example)", out)
            self.assertIn("publish_id=job-1", out)
            self.assertIn("PUBLISH_COMPLETE", out)
            self.assertIn("public_post_ids=123,456", out)
            self.assertNotIn("placeholder-oauth-token", out)
            self.assertNotIn("placeholder-oauth-token", stdout.getvalue())

    def test_failed_status_returns_one_and_logs_reason(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_mp4(td, "sample.mp4", b"media")
            harness = _DirectPostHarness([
                _ok(CREATOR),
                _ok(CREATOR),
                _ok(INIT),
                httpx.Response(201),
                _ok({"status": "FAILED", "fail_reason": "video_pull_failed"}),
            ])
            _state, sleeps, fake_sleep, fake_clock = self._fake_clock()
            env = {"TIKTOK_ACCESS_TOKEN": "placeholder-oauth-token"}
            with patch.dict(os.environ, env), \
                    self.assertLogs("direct_post_oauth", level="INFO") as logs:
                rc = self.mod.main(
                    self._publish_argv(video, "--poll-interval", "2", "--poll-timeout", "20"),
                    api_factory=harness.factory,
                    sleep=fake_sleep,
                    clock=fake_clock,
                )
            self.assertEqual(rc, 1)
            self.assertEqual(sleeps, [])
            out = "\n".join(logs.output)
            self.assertIn("status=FAILED fail_reason=video_pull_failed", out)
            self.assertIn("Publishing failed publish_id=job-1 fail_reason=video_pull_failed", out)
            self.assertEqual(harness.paths()[-1], "/v2/post/publish/status/fetch/")

    def test_transfer_failure_keeps_job_and_polls_without_resubmitting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_mp4(td, "sample.mp4", b"media")
            harness = _DirectPostHarness([
                _ok(CREATOR),
                _ok(CREATOR),
                _ok(INIT),
                httpx.Response(500),
                _ok({"status": "PUBLISH_COMPLETE", "publically_available_post_id": [9]}),
            ])
            _state, sleeps, fake_sleep, fake_clock = self._fake_clock()
            env = {"TIKTOK_ACCESS_TOKEN": "placeholder-oauth-token"}
            with patch.dict(os.environ, env), \
                    self.assertLogs("direct_post_oauth", level="INFO") as logs:
                rc = self.mod.main(
                    self._publish_argv(video, "--poll-interval", "2", "--poll-timeout", "20"),
                    api_factory=harness.factory,
                    sleep=fake_sleep,
                    clock=fake_clock,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(sleeps, [])
            # One upload attempt only: no re-init and no second PUT after the transfer error.
            self.assertEqual(harness.methods().count("PUT"), 1)
            self.assertEqual(harness.paths().count("/v2/post/publish/video/init/"), 1)
            self.assertEqual(harness.paths()[-1], "/v2/post/publish/status/fetch/")
            out = "\n".join(logs.output)
            self.assertIn("NOT resubmitting", out)
            self.assertIn("publish_id=job-1", out)
            self.assertIn("Published publish_id=job-1", out)

    def test_polling_timeout_returns_four_with_last_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_mp4(td, "sample.mp4", b"media")
            harness = _DirectPostHarness([
                _ok(CREATOR),
                _ok(CREATOR),
                _ok(INIT),
                httpx.Response(201),
                _ok({"status": "PROCESSING_UPLOAD"}),
                _ok({"status": "PROCESSING_DOWNLOAD"}),
                _ok({"status": "PROCESSING_DOWNLOAD"}),
            ])
            _state, sleeps, fake_sleep, fake_clock = self._fake_clock()
            stdout = io.StringIO()
            env = {"TIKTOK_ACCESS_TOKEN": "placeholder-oauth-token"}
            with patch.dict(os.environ, env), \
                    self.assertLogs("direct_post_oauth", level="INFO") as logs, \
                    contextlib.redirect_stdout(stdout):
                rc = self.mod.main(
                    self._publish_argv(
                        video, "--json", "--poll-interval", "2", "--poll-timeout", "5", "--max-polls", "10",
                    ),
                    api_factory=harness.factory,
                    sleep=fake_sleep,
                    clock=fake_clock,
                )
            self.assertEqual(rc, 4)
            self.assertEqual(sleeps, [2.0, 2.0, 1.0])
            summary = json.loads(stdout.getvalue().strip())
            self.assertEqual(summary["status"], "PROCESSING_DOWNLOAD")
            self.assertFalse(summary["published"])
            self.assertTrue(summary["timed_out"])
            self.assertEqual(summary["polls"], 3)
            out = "\n".join(logs.output)
            self.assertIn("still PROCESSING_DOWNLOAD after 3 poll(s)", out)
            self.assertIn("--check-status job-1", out)

    def test_poll_rate_limit_respects_retry_after_and_server_error_is_retried(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_mp4(td, "sample.mp4", b"media")
            harness = _DirectPostHarness([
                _ok(CREATOR),
                _ok(CREATOR),
                _ok(INIT),
                httpx.Response(201),
                httpx.Response(429, headers={"Retry-After": "7"}),
                httpx.Response(503),
                _ok({"status": "PUBLISH_COMPLETE"}),
            ])
            _state, sleeps, fake_sleep, fake_clock = self._fake_clock()
            stdout = io.StringIO()
            env = {"TIKTOK_ACCESS_TOKEN": "placeholder-oauth-token"}
            with patch.dict(os.environ, env), \
                    self.assertLogs("direct_post_oauth", level="INFO") as logs, \
                    contextlib.redirect_stdout(stdout):
                rc = self.mod.main(
                    self._publish_argv(
                        video, "--json", "--poll-interval", "1", "--poll-timeout", "30", "--max-polls", "10",
                    ),
                    api_factory=harness.factory,
                    sleep=fake_sleep,
                    clock=fake_clock,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(sleeps, [7.0, 1.0])
            summary = json.loads(stdout.getvalue().strip())
            self.assertTrue(summary["published"])
            self.assertEqual(summary["polls"], 3)
            self.assertEqual(summary["rate_limit_waits"], 1)
            out = "\n".join(logs.output)
            self.assertIn("Status poll rate limited for publish_id=job-1", out)
            self.assertIn("Transient status poll error for publish_id=job-1", out)
            self.assertIn("PUBLISH_COMPLETE", out)

    def test_check_status_mode_polls_existing_publish_id_only(self) -> None:
        harness = _DirectPostHarness([
            httpx.Response(429, headers={"Retry-After": "3"}),
            _ok({"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [55]}),
        ])
        _state, sleeps, fake_sleep, fake_clock = self._fake_clock()
        env = {"TIKTOK_ACCESS_TOKEN": "placeholder-oauth-token"}
        with patch.dict(os.environ, env), self.assertLogs("direct_post_oauth", level="INFO") as logs:
            rc = self.mod.main(
                ["--check-status", "job-9", "--poll-interval", "1", "--poll-timeout", "10"],
                api_factory=harness.factory,
                sleep=fake_sleep,
                clock=fake_clock,
            )
        self.assertEqual(rc, 0)
        self.assertEqual(harness.paths(), ["/v2/post/publish/status/fetch/", "/v2/post/publish/status/fetch/"])
        self.assertEqual(json.loads(harness.requests[0].content), {"publish_id": "job-9"})
        self.assertEqual(sleeps, [3.0])
        self.assertIn("Checking existing publish_id=job-9", "\n".join(logs.output))
        self.assertEqual(harness.tokens, ["placeholder-oauth-token"])

    def test_token_from_file_and_missing_or_invalid_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            token_file = Path(td) / "token.txt"
            token_file.write_text("file-token-placeholder\n", encoding="utf-8")
            harness = _DirectPostHarness([_ok({"status": "PUBLISH_COMPLETE"})])
            _state, _sleeps, fake_sleep, fake_clock = self._fake_clock()
            env = {"TIKTOK_ACCESS_TOKEN": "placeholder-oauth-token"}
            with patch.dict(os.environ, env), self.assertLogs("direct_post_oauth", level="INFO") as logs:
                rc = self.mod.main(
                    ["--check-status", "job-1", "--access-token-file", str(token_file)],
                    api_factory=harness.factory,
                    sleep=fake_sleep,
                    clock=fake_clock,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(harness.tokens, ["file-token-placeholder"])
            self.assertEqual(harness.requests[0].headers["authorization"], "Bearer file-token-placeholder")
            self.assertNotIn("file-token-placeholder", "\n".join(logs.output))

            # Missing token: fails before creating the API and never echoes a value.
            called = []
            missing_env = {"DSH_TEST_MISSING_TOKEN": ""}
            with patch.dict(os.environ, missing_env):
                with self.assertLogs("direct_post_oauth", level="ERROR") as err:
                    rc_missing = self.mod.main(
                        ["--check-status", "job-1", "--token-env", "DSH_TEST_MISSING_TOKEN"],
                        api_factory=lambda tok: called.append(tok),
                    )
            self.assertEqual(rc_missing, 2)
            self.assertEqual(called, [])
            self.assertIn("Missing OAuth access token", "\n".join(err.output))

            # Invalid token content: rejected before creating the API, value not echoed.
            bad_token_file = Path(td) / "bad_token.txt"
            bad_token_file.write_text("bad token placeholder\n", encoding="utf-8")
            with patch.dict(os.environ, missing_env):
                with self.assertLogs("direct_post_oauth", level="ERROR") as err:
                    rc_bad_token = self.mod.main(
                        ["--check-status", "job-1", "--token-env", "DSH_TEST_MISSING_TOKEN", "--access-token-file", str(bad_token_file)],
                        api_factory=lambda tok: called.append(tok),
                    )
            self.assertEqual(rc_bad_token, 2)
            self.assertEqual(called, [])
            self.assertIn("whitespace or non-printable", "\n".join(err.output))
            self.assertNotIn("bad token placeholder", "\n".join(err.output))

    def test_auth_error_returns_three_before_polling(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_mp4(td, "sample.mp4", b"media")
            harness = _DirectPostHarness([
                httpx.Response(401, json={"error": {"code": "access_token_invalid"}}),
            ])
            _state, _sleeps, fake_sleep, fake_clock = self._fake_clock()
            env = {"TIKTOK_ACCESS_TOKEN": "placeholder-oauth-token"}
            with patch.dict(os.environ, env), self.assertLogs("direct_post_oauth", level="INFO") as logs:
                rc = self.mod.main(
                    self._publish_argv(video),
                    api_factory=harness.factory,
                    sleep=fake_sleep,
                    clock=fake_clock,
                )
            self.assertEqual(rc, 3)
            self.assertEqual(harness.paths(), ["/v2/post/publish/creator_info/query/"])
            out = "\n".join(logs.output)
            self.assertIn("OAuth/permission error", out)
            self.assertIn("access_token_invalid", out)
            self.assertNotIn("placeholder-oauth-token", out)

    def test_local_validation_and_creator_limits_fail_before_upload(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_mp4(td, "sample.mp4", b"media")
            calls: list[object] = []

            def factory(token: str):
                calls.append(token)
                raise AssertionError("api factory must not be called for local validation errors")

            env = {"TIKTOK_ACCESS_TOKEN": "placeholder-oauth-token"}
            with patch.dict(os.environ, env):
                # Missing consent.
                with self.assertLogs("direct_post_oauth", level="ERROR") as err:
                    rc = self.mod.main(
                        [str(video), "--title", "x", "--privacy", "SELF_ONLY", "--duration-sec", "10"],
                        api_factory=factory,
                    )
                self.assertEqual(rc, 2)
                self.assertIn("consent", "\n".join(err.output))
                # Missing title / privacy / duration.
                for argv in (
                    [str(video), "--privacy", "SELF_ONLY", "--duration-sec", "10", "--consent"],
                    [str(video), "--title", "x", "--duration-sec", "10", "--consent"],
                    [str(video), "--title", "x", "--privacy", "SELF_ONLY", "--consent"],
                ):
                    with self.subTest(argv=argv), self.assertLogs("direct_post_oauth", level="ERROR") as err:
                        self.assertEqual(self.mod.main(argv, api_factory=factory), 2)
                # Non-finite / out-of-range duration.
                for duration in ("nan", "inf", "0", "601", "-1"):
                    with self.subTest(duration=duration), self.assertLogs("direct_post_oauth", level="ERROR"):
                        rc = self.mod.main(
                            [str(video), "--title", "x", "--privacy", "SELF_ONLY", "--duration-sec", duration, "--consent"],
                            api_factory=factory,
                        )
                        self.assertEqual(rc, 2)
                # Missing/bad/empty/unsupported files.
                bad_suffix = _write_mp4(td, "clip.txt", b"media")
                empty = _write_mp4(td, "empty.mp4", b"")
                for path in (Path(td) / "missing.mp4", bad_suffix, empty):
                    with self.subTest(path=path.name), self.assertLogs("direct_post_oauth", level="ERROR") as err:
                        rc = self.mod.main(
                            [str(path), "--title", "x", "--privacy", "SELF_ONLY", "--duration-sec", "10", "--consent"],
                            api_factory=factory,
                        )
                        self.assertEqual(rc, 2)
                        self.assertIn("Video pre-flight failed", "\n".join(err.output))
                # --check-status combined with a video is rejected.
                with self.assertLogs("direct_post_oauth", level="ERROR"):
                    rc = self.mod.main([str(video), "--check-status", "job-1"], api_factory=factory)
                self.assertEqual(rc, 2)
            self.assertEqual(calls, [])

            # Dry run needs neither token nor API factory.
            with patch.dict(os.environ, {"TIKTOK_ACCESS_TOKEN": ""}):
                with self.assertLogs("direct_post_oauth", level="INFO") as logs:
                    rc = self.mod.main(self._publish_argv(video, "--dry-run"), api_factory=factory)
            self.assertEqual(rc, 0)
            self.assertIn("Dry run", "\n".join(logs.output))
            self.assertEqual(calls, [])

            # Creator-level constraints from VideoPost/creator_info are enforced before init.
            for extra in (["--privacy", "PUBLIC_TO_EVERYONE"], ["--duration-sec", "61"], ["--allow-duet"], ["--creator", "someone_else"]):
                responses = [_ok(CREATOR), _ok(CREATOR)]
                if extra[0] == "--duration-sec":
                    base = [str(video), "--title", "x", "--privacy", "SELF_ONLY", "--consent", *extra]
                elif extra[0] == "--privacy":
                    base = [str(video), "--title", "x", "--duration-sec", "10", "--consent", *extra]
                else:
                    base = [str(video), "--title", "x", "--privacy", "SELF_ONLY", "--duration-sec", "10", "--consent", *extra]
                harness = _DirectPostHarness(responses)
                _state, _sleeps, fake_sleep, fake_clock = self._fake_clock()
                with self.subTest(extra=extra), patch.dict(os.environ, env), \
                        self.assertLogs("direct_post_oauth", level="INFO") as logs:
                    rc = self.mod.main(base, api_factory=harness.factory, sleep=fake_sleep, clock=fake_clock)
                self.assertEqual(rc, 2)
                self.assertIn("Request rejected or invalid", "\n".join(logs.output))
                self.assertEqual(harness.methods().count("PUT"), 0)
                self.assertNotIn("/v2/post/publish/video/init/", harness.paths())


if __name__ == "__main__":
    unittest.main()
