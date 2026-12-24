"""Offline unit tests for examples/direct_post_publish.py."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from tiktokflow.api.direct_post import PostStatus, VideoPost, VideoTransferError
from tiktokflow.errors import AuthError, RateLimitError

ROOT = Path(__file__).resolve().parents[1]


def _load_example(filename: str) -> ModuleType:
    path = ROOT / "examples" / filename
    spec = importlib.util.spec_from_file_location(f"example_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _FakeDirectPostAPI:
    def __init__(
        self,
        *,
        creator: dict | None = None,
        publish_id: str = "job-123",
        publish_error: Exception | None = None,
        statuses: list[PostStatus | Exception] | None = None,
        creator_error: Exception | None = None,
    ) -> None:
        self.creator = creator or {
            "creator_username": "demo_creator",
            "creator_nickname": "Demo Creator",
            "privacy_level_options": ["SELF_ONLY", "PUBLIC_TO_EVERYONE"],
            "max_video_post_duration_sec": 60,
            "comment_disabled": False,
            "duet_disabled": True,
            "stitch_disabled": True,
        }
        self.publish_id = publish_id
        self.publish_error = publish_error
        self.creator_error = creator_error
        self.statuses = list(statuses or [PostStatus("PUBLISH_COMPLETE", ("9001",))])
        self.calls: list[tuple[str, object]] = []
        self.closed = False

    def creator_info(self) -> dict:
        self.calls.append(("creator_info", None))
        if self.creator_error is not None:
            raise self.creator_error
        return dict(self.creator)

    def publish_video(self, path: str | Path, *, post: VideoPost) -> str:
        self.calls.append(("publish_video", (str(path), post)))
        if self.publish_error is not None:
            raise self.publish_error
        return self.publish_id

    def get_status(self, publish_id: str) -> PostStatus:
        self.calls.append(("get_status", publish_id))
        item = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if isinstance(item, Exception):
            raise item
        return item

    def close(self) -> None:
        self.closed = True


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class TestDirectPostPublishExample(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_example("direct_post_publish.py")

    def _make_video(self, tmpdir: str, name: str = "clip.mp4", size: int = 128) -> Path:
        path = Path(tmpdir) / name
        path.write_bytes(b"\x00" * size)
        return path

    def _run(
        self,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
        api: _FakeDirectPostAPI | None = None,
        clock: _FakeClock | None = None,
    ) -> tuple[int, str]:
        buf = io.StringIO()
        clean_env = {
            "TIKTOK_OAUTH_ACCESS_TOKEN": "",
            "TIKTOK_ACCESS_TOKEN": "",
        }
        if env:
            clean_env.update(env)
        factory = (lambda _tok: api) if api is not None else None
        fake_clock = clock or _FakeClock()
        with patch.dict(os.environ, clean_env, clear=False), redirect_stdout(buf):
            code = self.mod.main(
                argv,
                api_factory=factory,
                sleep=fake_clock.sleep,
                clock=fake_clock,
            )
        return code, buf.getvalue()

    def test_cli_parser_defaults_and_flags(self) -> None:
        parser = self.mod.build_parser()
        args = parser.parse_args(
            [
                "--video-file",
                "clip.mp4",
                "--title",
                "Hello",
                "--privacy",
                "SELF_ONLY",
                "--duration-sec",
                "12.5",
                "--consent",
                "--poll-status",
                "--dry-run",
            ]
        )
        self.assertEqual(args.video_file, "clip.mp4")
        self.assertEqual(args.title, "Hello")
        self.assertEqual(args.privacy, "SELF_ONLY")
        self.assertEqual(args.duration_sec, 12.5)
        self.assertTrue(args.consent)
        self.assertTrue(args.poll_status)
        self.assertTrue(args.dry_run)

    def test_dry_run_default_is_safe_read_only_creator_info(self) -> None:
        with self.assertLogs("direct_post_publish", level="INFO"):
            code, out = self._run(["--dry-run"])
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["mode"], "creator-info")
        self.assertEqual(
            plan["planned_endpoints"],
            ["POST /v2/post/publish/creator_info/query/"],
        )

    def test_dry_run_publish_validates_video_without_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            video = self._make_video(tmpdir)
            with self.assertLogs("direct_post_publish", level="INFO"):
                code, out = self._run(
                    [
                        "--video-file",
                        str(video),
                        "--title",
                        "Test video",
                        "--privacy",
                        "SELF_ONLY",
                        "--duration-sec",
                        "14.2",
                        "--consent",
                        "--poll-status",
                        "--dry-run",
                    ]
                )
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["mode"], "publish")
        self.assertEqual(plan["video"]["size"], 128)
        self.assertEqual(plan["privacy_level"], "SELF_ONLY")
        self.assertTrue(plan["poll_status"])
        self.assertEqual(len(plan["planned_endpoints"]), 4)

    def test_missing_token_returns_usage_error(self) -> None:
        with self.assertLogs("direct_post_publish", level="ERROR") as logs:
            code, out = self._run(["--creator-info"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertTrue(any("Missing OAuth access token" in line for line in logs.output))

    def test_token_flag_and_env_never_logged_or_printed(self) -> None:
        secret = "fake-oauth-token-value-for-test"
        api = _FakeDirectPostAPI()
        with self.assertLogs("direct_post_publish", level="DEBUG") as logs:
            code, out = self._run(["--token", secret, "--creator-info"], api=api)
        self.assertEqual(code, 0)
        self.assertNotIn(secret, out)
        self.assertFalse(any(secret in line for line in logs.output))

    def test_creator_info_reads_env_and_does_not_mutate(self) -> None:
        api = _FakeDirectPostAPI()
        with self.assertLogs("direct_post_publish", level="INFO"):
            code, out = self._run(
                [],
                env={"TIKTOK_OAUTH_ACCESS_TOKEN": "placeholder-token"},
                api=api,
            )
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["mode"], "creator-info")
        self.assertEqual(data["creator_info"]["creator_username"], "demo_creator")
        self.assertEqual(api.calls, [("creator_info", None)])
        self.assertTrue(api.closed)

    def test_publish_and_poll_status_until_complete(self) -> None:
        api = _FakeDirectPostAPI(
            publish_id="job-777",
            statuses=[
                PostStatus("PROCESSING_UPLOAD"),
                PostStatus("PUBLISH_COMPLETE", ("999888777",)),
            ],
        )
        clock = _FakeClock()
        with tempfile.TemporaryDirectory() as tmpdir:
            video = self._make_video(tmpdir)
            out_path = Path(tmpdir) / "result.json"
            with self.assertLogs("direct_post_publish", level="INFO"):
                code, out = self._run(
                    [
                        "--video-file",
                        str(video),
                        "--title",
                        "Launch clip",
                        "--privacy",
                        "SELF_ONLY",
                        "--duration-sec",
                        "15",
                        "--consent",
                        "--allow-comment",
                        "--poll-status",
                        "--poll-interval",
                        "2",
                        "--output",
                        str(out_path),
                    ],
                    env={"TIKTOK_OAUTH_ACCESS_TOKEN": "placeholder-token"},
                    api=api,
                    clock=clock,
                )
            self.assertEqual(code, 0)
            self.assertEqual(out, "")
            saved = json.loads(out_path.read_text(encoding="utf-8"))

        self.assertEqual(saved["mode"], "publish")
        self.assertEqual(saved["publish_id"], "job-777")
        self.assertTrue(saved["published"])
        self.assertEqual(saved["status"], "PUBLISH_COMPLETE")
        self.assertEqual(saved["public_post_ids"], ["999888777"])
        self.assertEqual(saved["polls"], 2)
        self.assertEqual(
            [name for name, _ in api.calls],
            ["creator_info", "publish_video", "get_status", "get_status"],
        )
        post = api.calls[1][1][1]
        assert isinstance(post, VideoPost)
        self.assertEqual(post.creator_username, "demo_creator")
        self.assertTrue(post.allow_comment)
        self.assertTrue(post.consent)

    def test_publish_requires_consent_and_rejects_mode_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            video = self._make_video(tmpdir)
            with self.assertLogs("direct_post_publish", level="ERROR"):
                code, _ = self._run(
                    [
                        "--video-file",
                        str(video),
                        "--title",
                        "No consent",
                        "--privacy",
                        "SELF_ONLY",
                        "--duration-sec",
                        "10",
                    ]
                )
            self.assertEqual(code, 2)
            with self.assertLogs("direct_post_publish", level="ERROR"):
                code, _ = self._run(
                    ["--video-file", str(video), "--publish-id", "job-1"]
                )
            self.assertEqual(code, 2)

    def test_transfer_error_never_resubmits_and_polls_existing_job(self) -> None:
        api = _FakeDirectPostAPI(
            publish_error=VideoTransferError("job-existing"),
            statuses=[PostStatus("FAILED", fail_reason="frame_rate_check_failed")],
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            video = self._make_video(tmpdir)
            with self.assertLogs("direct_post_publish", level="WARNING"):
                code, out = self._run(
                    [
                        "--video-file",
                        str(video),
                        "--title",
                        "Retry guard",
                        "--privacy",
                        "SELF_ONLY",
                        "--duration-sec",
                        "10",
                        "--consent",
                        "--poll-status",
                    ],
                    env={"TIKTOK_ACCESS_TOKEN": "placeholder-token"},
                    api=api,
                )
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["publish_id"], "job-existing")
        self.assertTrue(data["transfer_unconfirmed"])
        self.assertEqual(data["status"], "FAILED")
        self.assertEqual(
            [name for name, _ in api.calls],
            ["creator_info", "publish_video", "get_status"],
        )

    def test_status_mode_handles_rate_limit_and_auth_error(self) -> None:
        api = _FakeDirectPostAPI(
            statuses=[
                RateLimitError("rate limited", http_status=429, retry_after=3.0),
                PostStatus("PUBLISH_COMPLETE"),
            ]
        )
        clock = _FakeClock()
        with self.assertLogs("direct_post_publish", level="WARNING"):
            code, out = self._run(
                [
                    "--publish-id",
                    "job-rl",
                    "--poll-status",
                    "--poll-interval",
                    "1",
                    "--poll-timeout",
                    "30",
                ],
                env={"TIKTOK_OAUTH_ACCESS_TOKEN": "placeholder-token"},
                api=api,
                clock=clock,
            )
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(data["published"])
        self.assertEqual(data["rate_limit_waits"], 1)
        self.assertEqual(clock.now, 3.0)

        auth_api = _FakeDirectPostAPI(creator_error=AuthError("denied", http_status=401))
        with self.assertLogs("direct_post_publish", level="ERROR"):
            code, _ = self._run(
                ["--creator-info"],
                env={"TIKTOK_OAUTH_ACCESS_TOKEN": "placeholder-token"},
                api=auth_api,
            )
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
