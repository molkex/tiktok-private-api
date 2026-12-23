"""Offline tests for ``examples/upload_video_proxy.py --mode photo``."""
from __future__ import annotations

import contextlib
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

from tiktokflow import QuotaStatus

ROOT = Path(__file__).resolve().parents[1]
CLEAN_ENV = {
    "TIKTOKFLOW_PROXY": "",
    "TIKTOKFLOW_PROXIES": "",
    "TIKTOKFLOW_SESSION": "",
    "TIKTOKFLOW_API_KEY": "",
    "TIKTOKFLOW_SIGNING_SERVER": "",
}


def _load_example():
    path = ROOT / "examples" / "upload_video_proxy.py"
    spec = importlib.util.spec_from_file_location("example_photo_mode", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_image(directory: str, name: str = "img.jpg", data: bytes = b"\xff\xd8\xff\xd9") -> Path:
    path = Path(directory) / name
    path.write_bytes(data)
    return path


class TestPhotoModeExample(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_example()

    def setUp(self) -> None:
        self.enterContext(patch("tiktokflow.core.media.shutil.which", return_value=None))

    def test_parser_mode_defaults_and_choices(self) -> None:
        parser = self.mod.build_parser()
        args = parser.parse_args(["a.jpg", "--title", "T"])
        self.assertEqual(args.mode, "video")
        args = parser.parse_args(["a.jpg", "b.jpg", "--title", "T", "--mode", "photo"])
        self.assertEqual(args.mode, "photo")
        self.assertEqual(args.video, ["a.jpg", "b.jpg"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["a.jpg", "--title", "T", "--mode", "story"])

    def test_photo_dry_run_accepts_non_mp4_and_validates_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img = _write_image(td)
            with patch.dict(os.environ, CLEAN_ENV), self.assertLogs("upload_video_proxy", level="INFO") as logs:
                rc = self.mod.main([
                    str(img), "--title", "Photo post", "--mode", "photo", "--dry-run",
                ])
            self.assertEqual(rc, 0)
            out = "\n".join(logs.output)
            self.assertIn("Pre-flight OK: img.jpg", out)
            self.assertIn("mode=photo", out)

            empty = _write_image(td, "empty.jpg", b"")
            with patch.dict(os.environ, CLEAN_ENV), self.assertLogs("upload_video_proxy", level="ERROR") as err:
                rc = self.mod.main([str(empty), "--title", "T", "--mode", "photo", "--dry-run"])
            self.assertEqual(rc, 2)
            self.assertIn("Photo pre-flight failed", "\n".join(err.output))

    def test_sync_photo_mode_calls_upload_photo(self) -> None:
        calls: dict = {}

        class FakeUpload:
            def upload_photo(self, paths: list[str], **kwargs: object) -> dict[str, object]:
                calls["paths"] = paths
                calls["kwargs"] = kwargs
                return {"status_code": 0, "aweme_id": "photo-1"}

            def upload_video(self, *args: object, **kwargs: object) -> dict[str, object]:
                raise AssertionError("upload_video must not be called in photo mode")

        class FakeClient:
            def __init__(self) -> None:
                self.upload = FakeUpload()
                self.closed = False

            def close(self) -> None:
                self.closed = True

        fake_client = FakeClient()
        fake_signer = SimpleNamespace(
            last_quota=QuotaStatus(plan="pro", limit=500000, remaining=499000, reset_at=""),
            closed=False,
        )
        fake_signer.close = lambda: setattr(fake_signer, "closed", True)
        env = {
            **CLEAN_ENV,
            "TIKTOKFLOW_API_KEY": "sk_test_placeholder",
            "TIKTOKFLOW_SESSION": "raw_session_placeholder",
        }
        with tempfile.TemporaryDirectory() as td:
            img = _write_image(td)
            with patch.object(self.mod, "RemoteSigner", return_value=fake_signer), \
                    patch.object(self.mod, "build_sync_client", return_value=fake_client), \
                    patch.dict(os.environ, env), \
                    self.assertLogs("upload_video_proxy", level="INFO") as logs:
                rc = self.mod.main([
                    str(img), "--title", "Photo", "--mode", "photo",
                    "--hashtags", "fyp", "--music-id", "m1",
                    "--privacy", "1", "--disable-comment",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(calls["paths"], [str(img)])
            kwargs = calls["kwargs"]
            self.assertEqual(kwargs["title"], "Photo")
            self.assertEqual(kwargs["hashtags"], ["fyp"])
            self.assertEqual(kwargs["music_id"], "m1")
            self.assertEqual(kwargs["privacy"], 1)
            self.assertIs(kwargs["disable_comment"], True)
            self.assertNotIn("validate", kwargs)
            self.assertNotIn("disable_duet", kwargs)
            self.assertNotIn("cover_ts_ms", kwargs)
            self.assertIn("Uploading img.jpg", "\n".join(logs.output))
            self.assertIn("mode=photo", "\n".join(logs.output))
            summary_lines = [line for line in logs.output if "Summary: " in line]
            summary = json.loads(summary_lines[0].split("Summary: ", 1)[1])
            self.assertEqual(summary["uploads"][0]["video"], "img.jpg")
            self.assertTrue(fake_client.closed)
            self.assertTrue(fake_signer.closed)

    def test_async_photo_mode_calls_upload_photo(self) -> None:
        calls: dict = {}

        class FakeAsyncUpload:
            async def upload_photo(self, paths: list[str], **kwargs: object) -> dict[str, object]:
                calls["paths"] = paths
                calls["kwargs"] = kwargs
                return {"status_code": 0, "aweme_id": "photo-2"}

            async def upload_video(self, *args: object, **kwargs: object) -> dict[str, object]:
                raise AssertionError("upload_video must not be called in photo mode")

        class FakeAsyncClient:
            def __init__(self) -> None:
                self.upload = FakeAsyncUpload()
                self.closed = False

            async def close(self) -> None:
                self.closed = True

        class FakeAsyncSigner:
            last_quota = QuotaStatus(plan="pro", limit=500000, remaining=498000, reset_at="")

            def __init__(self) -> None:
                self.closed = False

            async def aclose(self) -> None:
                self.closed = True

        fake_client = FakeAsyncClient()
        fake_signer = FakeAsyncSigner()
        env = {
            **CLEAN_ENV,
            "TIKTOKFLOW_API_KEY": "sk_test_placeholder",
            "TIKTOKFLOW_SESSION": "raw_session_placeholder",
        }
        with tempfile.TemporaryDirectory() as td:
            img = _write_image(td, "async.jpg")
            with patch.object(self.mod, "AsyncRemoteSigner", return_value=fake_signer), \
                    patch.object(self.mod, "build_async_client", return_value=fake_client), \
                    patch.dict(os.environ, env), \
                    self.assertLogs("upload_video_proxy", level="INFO") as logs:
                rc = self.mod.main([
                    str(img), "--title", "Async photo", "--mode", "photo", "--async",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(calls["paths"], [str(img)])
            self.assertEqual(calls["kwargs"]["title"], "Async photo")
            self.assertNotIn("validate", calls["kwargs"])
            self.assertIn("(android, async)", "\n".join(logs.output))
            self.assertTrue(fake_client.closed)
            self.assertTrue(fake_signer.closed)


if __name__ == "__main__":
    unittest.main()
