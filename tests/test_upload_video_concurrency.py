"""Offline tests for batch/concurrency behavior in examples/upload_video_proxy.py.

No network and no real uploads: fake clients are injected through build_sync_client /
build_async_client (and patched IOSClient/AsyncIOSClient/AndroidClient/AsyncAndroidClient
for routing), while real sync/async signers are replaced with recording fakes.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from tiktokflow import (
    AuthError,
    InvalidRequest,
    QuotaExceededError,
    QuotaStatus,
    RateLimitError,
    ServerError,
)

ROOT = Path(__file__).resolve().parents[1]
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
TEST_KEY = "sk_test_placeholder"
TEST_SESSION = "raw_session_placeholder"

CLEAN_ENV = {
    "TIKTOKFLOW_PROXY": "",
    "TIKTOKFLOW_PROXIES": "",
    "TIKTOKFLOW_SESSION": "",
    "TIKTOKFLOW_API_KEY": "",
    "TIKTOKFLOW_SIGNING_SERVER": "",
}


def _load_example(name: str):
    path = ROOT / "examples" / name
    spec = importlib.util.spec_from_file_location("example_concurrency_" + name.replace(".py", ""), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_mp4(directory: str, name: str = "clip.mp4", data: bytes = MP4_BYTES) -> Path:
    path = Path(directory) / name
    path.write_bytes(data)
    return path


def _parse_summary(output: str) -> tuple[dict, list[str]]:
    raw_lines = [line.split("Summary: ", 1)[1] for line in output.splitlines() if "Summary: " in line]
    if len(raw_lines) != 1:
        raise AssertionError(f"expected exactly one Summary line, got {len(raw_lines)} in:\n{output}")
    return json.loads(raw_lines[0]), raw_lines


class _FakeSyncSigner:
    def __init__(self) -> None:
        self.last_quota = QuotaStatus(
            plan="starter", limit=100000, remaining=42000, reset_at="2027-01-01T00:00:00Z"
        )
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class _FakeAsyncSigner:
    def __init__(self) -> None:
        self.last_quota = QuotaStatus(
            plan="pro", limit=500000, remaining=499000, reset_at="2027-02-01T00:00:00Z"
        )
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


class _SyncHarness:
    """Fake sync client factory recording uploads, concurrency, proxies, and closes."""

    def __init__(self, behavior=None) -> None:
        self.behavior = behavior
        self.lock = threading.Lock()
        self.clients: list[_FakeSyncClient] = []
        self.calls: list[dict] = []
        self.builder_calls: list[dict] = []
        self.active = 0
        self.max_active = 0

    def build(self, args, signer, proxies):
        client = _FakeSyncClient(self, args, list(proxies))
        with self.lock:
            self.clients.append(client)
            self.builder_calls.append(
                {"args": args, "signer": signer, "proxies": list(proxies), "client": client}
            )
        return client


class _FakeSyncClient:
    def __init__(self, harness: _SyncHarness, args, proxies: list[str]) -> None:
        self._harness = harness
        self._args = args
        self.proxies = proxies
        self.upload = _FakeSyncUpload(self)
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class _FakeSyncUpload:
    def __init__(self, client: _FakeSyncClient) -> None:
        self._client = client

    def upload_video(self, path: str, **kwargs):
        h = self._client._harness
        try:
            index = [str(v) for v in self._client._args.video].index(str(path))
        except ValueError:
            index = -1
        call = {
            "index": index,
            "path": str(path),
            "title": kwargs.get("title"),
            "kwargs": dict(kwargs),
            "client": self._client,
            "ok": False,
        }
        with h.lock:
            h.calls.append(call)
            h.active += 1
            h.max_active = max(h.max_active, h.active)
        try:
            if h.behavior is not None:
                result = h.behavior(index, str(path), kwargs)
            else:
                result = {"status_code": 0, "aweme_id": f"aweme-{index}"}
            call["ok"] = True
            return result
        finally:
            with h.lock:
                h.active -= 1


class _AsyncHarness:
    """Fake async client factory recording uploads, concurrency, proxies, and closes."""

    def __init__(self, behavior=None) -> None:
        self.behavior = behavior
        self.lock = threading.Lock()
        self.clients: list[_FakeAsyncClient] = []
        self.calls: list[dict] = []
        self.builder_calls: list[dict] = []
        self.active = 0
        self.max_active = 0

    def build(self, args, signer, proxies):
        client = _FakeAsyncClient(self, args, list(proxies))
        with self.lock:
            self.clients.append(client)
            self.builder_calls.append(
                {"args": args, "signer": signer, "proxies": list(proxies), "client": client}
            )
        return client


class _FakeAsyncClient:
    def __init__(self, harness: _AsyncHarness, args, proxies: list[str]) -> None:
        self._harness = harness
        self._args = args
        self.proxies = proxies
        self.upload = _FakeAsyncUpload(self)
        self.closed = 0

    async def close(self) -> None:
        self.closed += 1


class _FakeAsyncUpload:
    def __init__(self, client: _FakeAsyncClient) -> None:
        self._client = client

    async def upload_video(self, path: str, **kwargs):
        h = self._client._harness
        try:
            index = [str(v) for v in self._client._args.video].index(str(path))
        except ValueError:
            index = -1
        call = {
            "index": index,
            "path": str(path),
            "title": kwargs.get("title"),
            "kwargs": dict(kwargs),
            "client": self._client,
            "ok": False,
        }
        with h.lock:
            h.calls.append(call)
            h.active += 1
            h.max_active = max(h.max_active, h.active)
        try:
            if h.behavior is not None:
                result = await h.behavior(index, str(path), kwargs)
            else:
                result = {"status_code": 0, "aweme_id": f"aweme-{index}"}
            call["ok"] = True
            return result
        finally:
            with h.lock:
                h.active -= 1


def _sync_client_class(label: str, record: dict):
    class FakeUpload:
        def upload_video(self, path: str, **kwargs):
            record["path"] = path
            record["kwargs"] = kwargs
            return {"status_code": 0, "aweme_id": "42"}

    class FakeClient:
        def __init__(self) -> None:
            self.upload = FakeUpload()
            self.closed = 0

        def close(self) -> None:
            self.closed += 1

    class FakeClientClass:
        @classmethod
        def from_session(cls, session, signer=None, **opts):
            record["label"] = label
            record["session"] = session
            record["signer"] = signer
            record["opts"] = opts
            client = FakeClient()
            record["client"] = client
            return client

    return FakeClientClass


def _async_client_class(label: str, record: dict):
    class FakeUpload:
        async def upload_video(self, path: str, **kwargs):
            record["path"] = path
            record["kwargs"] = kwargs
            return {"status_code": 0, "aweme_id": "42"}

    class FakeClient:
        def __init__(self) -> None:
            self.upload = FakeUpload()
            self.closed = 0

        async def close(self) -> None:
            self.closed += 1

    class FakeClientClass:
        @classmethod
        def from_session(cls, session, signer=None, **opts):
            record["label"] = label
            record["session"] = session
            record["signer"] = signer
            record["opts"] = opts
            client = FakeClient()
            record["client"] = client
            return client

    return FakeClientClass


class TestUploadVideoConcurrency(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_example("upload_video_proxy.py")

    def setUp(self) -> None:
        self.enterContext(patch("tiktokflow.core.media.shutil.which", return_value=None))

    def _run_main(self, harness, videos, extra_args, *, use_async: bool = False):
        env = {**CLEAN_ENV, "TIKTOKFLOW_API_KEY": TEST_KEY, "TIKTOKFLOW_SESSION": TEST_SESSION}
        signer = _FakeAsyncSigner() if use_async else _FakeSyncSigner()
        signer_attr = "AsyncRemoteSigner" if use_async else "RemoteSigner"
        build_attr = "build_async_client" if use_async else "build_sync_client"
        argv = [*(str(video) for video in videos), *extra_args]
        with patch.object(self.mod, signer_attr, return_value=signer), \
                patch.object(self.mod, build_attr, side_effect=harness.build), \
                patch.dict(os.environ, env), \
                self.assertLogs("upload_video_proxy", level="INFO") as logs:
            rc = self.mod.main(argv)
        return rc, "\n".join(logs.output), signer

    def test_parser_defaults_flags_and_helpers(self) -> None:
        parser = self.mod.build_parser()
        args = parser.parse_args(["clip.mp4", "--title", "Hello"])
        self.assertEqual(args.video, ["clip.mp4"])
        self.assertEqual(args.title, ["Hello"])
        self.assertEqual(args.platform, "android")
        self.assertEqual(args.concurrency, 1)
        self.assertFalse(args.use_async)
        args2 = parser.parse_args([
            "a.mp4", "b.mp4", "--title", "A", "--title", "B",
            "--platform", "ios", "--concurrency", "8", "--async",
        ])
        self.assertEqual(args2.video, ["a.mp4", "b.mp4"])
        self.assertEqual(args2.title, ["A", "B"])
        self.assertEqual(args2.platform, "ios")
        self.assertEqual(args2.concurrency, 8)
        self.assertTrue(args2.use_async)
        self.assertEqual(self.mod.MAX_CONCURRENCY, 8)
        for bad in (
            ["clip.mp4"],
            ["clip.mp4", "--title", "T", "--platform", "web"],
            ["clip.mp4", "--title", "T", "--concurrency", "many"],
        ):
            with self.subTest(argv=bad), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                parser.parse_args(bad)
            self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.mod.resolve_titles(["a", "b"], ["One"]), ["One", "One"])
        self.assertEqual(self.mod.resolve_titles(["a", "b"], ["First", "Second"]), ["First", "Second"])
        with self.assertRaises(ValueError):
            self.mod.resolve_titles(["a", "b"], ["A", "B", "C"])
        self.assertEqual(self.mod.proxies_for_upload(["p0", "p1", "p2"], 1), ["p1", "p2", "p0"])
        self.assertEqual(self.mod.proxies_for_upload([], 5), [])

    def test_concurrency_validation_cap_and_dry_run_acceptance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            first = _write_mp4(td, "one.mp4")
            second = _write_mp4(td, "two.mp4")
            with patch.dict(os.environ, CLEAN_ENV):
                for bad in ("0", "-1", "9"):
                    with self.subTest(bad=bad), self.assertLogs("upload_video_proxy", level="ERROR") as err:
                        rc = self.mod.main([str(first), str(second), "--title", "T", "--concurrency", bad, "--dry-run"])
                    self.assertEqual(rc, 2)
                    out = "\n".join(err.output)
                    self.assertIn("--concurrency", out)
                    self.assertIn("between 1 and 8", out)
                for good, expected in (("1", "concurrency=1 (effective=1)"), ("8", "concurrency=8 (effective=2)")):
                    with self.subTest(good=good), self.assertLogs("upload_video_proxy", level="INFO") as logs:
                        rc = self.mod.main([str(first), str(second), "--title", "T", "--concurrency", good, "--dry-run"])
                    self.assertEqual(rc, 0)
                    self.assertIn(expected, "\n".join(logs.output))

    def test_dry_run_batch_reports_config_and_preflights_all_files(self) -> None:
        with patch.dict(os.environ, CLEAN_ENV), \
                patch.object(self.mod, "RemoteSigner", side_effect=AssertionError("no signer in dry-run")), \
                patch.object(self.mod, "AsyncRemoteSigner", side_effect=AssertionError("no signer in dry-run")), \
                patch.object(self.mod, "build_sync_client", side_effect=AssertionError("no client in dry-run")), \
                patch.object(self.mod, "build_async_client", side_effect=AssertionError("no client in dry-run")), \
                tempfile.TemporaryDirectory() as td:
            one = _write_mp4(td, "one.mp4")
            two = _write_mp4(td, "two.mp4")
            three = _write_mp4(td, "three.mp4")
            with self.assertLogs("upload_video_proxy", level="INFO") as logs:
                rc = self.mod.main([
                    str(one), str(two), str(three), "--title", "Batch", "--concurrency", "8",
                    "--platform", "ios", "--proxy", "socks5://testuser:testpass@127.0.0.1:1080",
                    "--proxy", "http://127.0.0.1:8080", "--hashtags", "fyp, demo",
                    "--privacy", "1", "--dry-run",
                ])
            self.assertEqual(rc, 0)
            out = "\n".join(logs.output)
            for name in ("one.mp4", "two.mp4", "three.mp4"):
                self.assertIn(f"Pre-flight OK: {name}", out)
            self.assertIn("Dry run", out)
            self.assertIn("batch_size=3", out)
            self.assertIn("concurrency=8 (effective=3)", out)
            self.assertIn("platform=ios", out)
            self.assertIn("titles=1", out)
            self.assertIn("resolved_titles=3", out)
            self.assertIn("hashtags=['fyp', 'demo']", out)
            self.assertIn("privacy=1", out)
            self.assertIn("2 proxy(ies)", out)
            self.assertNotIn("testpass", out)
            self.assertNotIn("127.0.0.1", out)
            bad = _write_mp4(td, "bad.mp4", b"not an mp4")
            with self.assertLogs("upload_video_proxy", level="ERROR") as err:
                rc_bad = self.mod.main([str(one), str(bad), "--title", "Batch", "--concurrency", "2", "--dry-run"])
            self.assertEqual(rc_bad, 2)
            self.assertIn("Video pre-flight failed", "\n".join(err.output))

    def test_title_pairing_and_mismatch_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            first = _write_mp4(td, "first.mp4")
            second = _write_mp4(td, "second.mp4")
            with patch.dict(os.environ, CLEAN_ENV):
                mismatches = [
                    ([str(first), str(second), "--title", "A", "--title", "B", "--title", "C", "--dry-run"], "3 title value(s) for 2 video(s)"),
                    ([str(first), "--title", "A", "--title", "B", "--dry-run"], "2 title value(s) for 1 video(s)"),
                ]
                for argv, needle in mismatches:
                    with self.subTest(argv=argv), self.assertLogs("upload_video_proxy", level="ERROR") as err:
                        rc = self.mod.main(argv)
                    self.assertEqual(rc, 2)
                    out = "\n".join(err.output)
                    self.assertIn("--title", out)
                    self.assertIn(needle, out)
            shared_harness = _SyncHarness()
            rc, out, _ = self._run_main(shared_harness, [first, second], ["--title", "Shared"])
            self.assertEqual(rc, 0)
            self.assertEqual({c["title"] for c in shared_harness.calls}, {"Shared"})
            by_index = {c["index"]: c for c in shared_harness.calls}
            self.assertEqual(by_index[0]["kwargs"]["title"], "Shared")
            self.assertEqual(by_index[1]["kwargs"]["title"], "Shared")
            paired_harness = _SyncHarness()
            rc, out, _ = self._run_main(paired_harness, [first, second], ["--title", "First", "--title", "Second"])
            self.assertEqual(rc, 0)
            paired = {c["index"]: c for c in paired_harness.calls}
            self.assertEqual(paired[0]["title"], "First")
            self.assertEqual(paired[1]["title"], "Second")
            self.assertEqual(paired[0]["kwargs"]["title"], "First")
            self.assertEqual(paired[1]["kwargs"]["title"], "Second")
            self.assertEqual(paired[0]["path"], str(first))
            self.assertEqual(paired[1]["path"], str(second))

    def test_sync_overlap_independent_clients_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            one = _write_mp4(td, "one.mp4")
            two = _write_mp4(td, "two.mp4")
            barrier = threading.Barrier(2, timeout=2.0)

            def behavior(index, path, kwargs):
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
                return {"status_code": 0, "aweme_id": f"id-{index}"}

            harness = _SyncHarness(behavior)
            real_executor = self.mod.ThreadPoolExecutor
            seen: dict = {}

            def executor_factory(*args, **kwargs):
                seen["max_workers"] = kwargs.get("max_workers", args[0] if args else None)
                return real_executor(*args, **kwargs)

            with patch.object(self.mod, "ThreadPoolExecutor", side_effect=executor_factory):
                rc, out, signer = self._run_main(
                    harness, [one, two], ["--title", "Clip", "--concurrency", "2"]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(seen.get("max_workers"), 2)
            self.assertEqual(harness.max_active, 2)
            self.assertEqual(len(harness.calls), 2)
            self.assertEqual(len(harness.clients), 2)
            self.assertEqual(len({id(c) for c in harness.clients}), 2)
            self.assertEqual({id(c["client"]) for c in harness.calls}, {id(c) for c in harness.clients})
            self.assertTrue(all(call["ok"] for call in harness.calls))
            self.assertEqual([c.closed for c in harness.clients], [1, 1])
            self.assertTrue(all(b["signer"] is signer for b in harness.builder_calls))
            self.assertEqual(signer.closed, 1)
            summary, raw = _parse_summary(out)
            self.assertEqual(set(summary), {"async", "concurrency", "failed", "platform", "succeeded", "total", "uploads"})
            self.assertEqual(summary["platform"], "android")
            self.assertFalse(summary["async"])
            self.assertEqual(summary["concurrency"], 2)
            self.assertEqual(summary["total"], 2)
            self.assertEqual(summary["succeeded"], 2)
            self.assertEqual(summary["failed"], 0)
            self.assertEqual([u["video"] for u in summary["uploads"]], ["one.mp4", "two.mp4"])
            self.assertEqual([u["aweme_id"] for u in summary["uploads"]], ["id-0", "id-1"])
            for upload in summary["uploads"]:
                self.assertEqual(
                    set(upload),
                    {"video", "ok", "status_code", "aweme_id", "error_type", "error_message", "platform"},
                )
                self.assertTrue(upload["ok"])
                self.assertEqual(upload["platform"], "android")
            self.assertNotIn(td, raw[0])
            self.assertIn("Upload finished: status_code=0 aweme_id=id-0", out)
            self.assertIn("(android, sync)", out)
            self.assertNotIn(TEST_KEY, out)
            self.assertNotIn(TEST_SESSION, out)

    def test_sync_effective_concurrency_capped_by_batch_size(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            videos = [_write_mp4(td, f"clip{i}.mp4") for i in range(3)]
            harness = _SyncHarness(lambda index, path, kwargs: {"status_code": 0, "aweme_id": f"c-{index}"})
            real_executor = self.mod.ThreadPoolExecutor
            seen: dict = {}

            def executor_factory(*args, **kwargs):
                seen["max_workers"] = kwargs.get("max_workers", args[0] if args else None)
                return real_executor(*args, **kwargs)

            with patch.object(self.mod, "ThreadPoolExecutor", side_effect=executor_factory):
                rc, out, signer = self._run_main(harness, videos, ["--title", "T", "--concurrency", "8"])
            self.assertEqual(rc, 0)
            self.assertEqual(seen.get("max_workers"), 3)
            self.assertLessEqual(harness.max_active, 3)
            self.assertEqual(len(harness.clients), 3)
            self.assertEqual([c.closed for c in harness.clients], [1, 1, 1])
            self.assertEqual(signer.closed, 1)
            summary, raw = _parse_summary(out)
            self.assertEqual(summary["concurrency"], 3)
            self.assertEqual(summary["total"], 3)
            self.assertEqual(summary["succeeded"], 3)
            self.assertEqual(summary["failed"], 0)
            self.assertEqual([u["video"] for u in summary["uploads"]], ["clip0.mp4", "clip1.mp4", "clip2.mp4"])
            self.assertNotIn(td, raw[0])

    def test_async_overlap_bounded_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            videos = [_write_mp4(td, f"a{i}.mp4") for i in range(3)]
            second_started = asyncio.Event()

            async def behavior(index, path, kwargs):
                if index == 0:
                    try:
                        await asyncio.wait_for(second_started.wait(), timeout=1.0)
                    except TimeoutError:
                        pass
                elif index == 1:
                    second_started.set()
                await asyncio.sleep(0.02)
                return {"status_code": 0, "aweme_id": f"async-{index}"}

            harness = _AsyncHarness(behavior)
            with patch.object(self.mod, "ThreadPoolExecutor", side_effect=AssertionError("async path must not use threads")):
                rc, out, signer = self._run_main(
                    harness, videos,
                    ["--title", "A", "--title", "B", "--title", "C", "--async", "--concurrency", "2"],
                    use_async=True,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(harness.max_active, 2)
            self.assertEqual(len(harness.calls), 3)
            self.assertEqual(len(harness.clients), 3)
            self.assertEqual(len({id(c) for c in harness.clients}), 3)
            self.assertEqual({id(c["client"]) for c in harness.calls}, {id(c) for c in harness.clients})
            self.assertTrue(all(call["ok"] for call in harness.calls))
            self.assertEqual([c.closed for c in harness.clients], [1, 1, 1])
            self.assertTrue(all(b["signer"] is signer for b in harness.builder_calls))
            self.assertEqual(signer.closed, 1)
            by_index = {c["index"]: c for c in harness.calls}
            self.assertEqual([by_index[i]["title"] for i in range(3)], ["A", "B", "C"])
            summary, raw = _parse_summary(out)
            self.assertTrue(summary["async"])
            self.assertEqual(summary["concurrency"], 2)
            self.assertEqual(summary["total"], 3)
            self.assertEqual(summary["succeeded"], 3)
            self.assertEqual(summary["failed"], 0)
            self.assertEqual([u["video"] for u in summary["uploads"]], ["a0.mp4", "a1.mp4", "a2.mp4"])
            self.assertEqual([u["aweme_id"] for u in summary["uploads"]], ["async-0", "async-1", "async-2"])
            self.assertNotIn(td, raw[0])
            self.assertIn("(android, async)", out)
            self.assertNotIn(TEST_KEY, out)
            self.assertNotIn(TEST_SESSION, out)

    def test_async_concurrency_one_is_sequential(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            videos = [_write_mp4(td, f"s{i}.mp4") for i in range(2)]

            async def behavior(index, path, kwargs):
                await asyncio.sleep(0.01)
                return {"status_code": 0, "aweme_id": f"seq-{index}"}

            harness = _AsyncHarness(behavior)
            rc, out, signer = self._run_main(
                harness, videos, ["--title", "T", "--async", "--concurrency", "1"], use_async=True
            )
            self.assertEqual(rc, 0)
            self.assertEqual(harness.max_active, 1)
            self.assertEqual(len(harness.clients), 2)
            self.assertEqual([c.closed for c in harness.clients], [1, 1])
            self.assertEqual(signer.closed, 1)
            summary, _ = _parse_summary(out)
            self.assertTrue(summary["async"])
            self.assertEqual(summary["concurrency"], 1)
            self.assertEqual(summary["total"], 2)
            self.assertEqual(summary["succeeded"], 2)

    def test_sync_proxy_rotation_per_upload_offset(self) -> None:
        proxies = ["http://127.0.0.1:18080", "socks5://127.0.0.1:11080", "http://127.0.0.1:28080"]
        expected = [
            [proxies[0], proxies[1], proxies[2]],
            [proxies[1], proxies[2], proxies[0]],
            [proxies[2], proxies[0], proxies[1]],
            [proxies[0], proxies[1], proxies[2]],
        ]
        with tempfile.TemporaryDirectory() as td:
            videos = [_write_mp4(td, f"p{i}.mp4") for i in range(4)]
            harness = _SyncHarness()
            extra = ["--title", "T", "--concurrency", "2"]
            for proxy in proxies:
                extra.extend(["--proxy", proxy])
            rc, out, signer = self._run_main(harness, videos, extra)
            self.assertEqual(rc, 0)
            by_index = {c["index"]: c for c in harness.calls}
            for index in range(4):
                self.assertEqual(by_index[index]["client"].proxies, expected[index])
            self.assertEqual(
                sorted(tuple(b["proxies"]) for b in harness.builder_calls),
                sorted(tuple(pool) for pool in expected),
            )
            self.assertEqual([c.closed for c in harness.clients], [1, 1, 1, 1])
            self.assertEqual(signer.closed, 1)
            self.assertIn("3 proxy(ies)", out)
            self.assertNotIn("127.0.0.1", out)
            self.assertNotIn("socks5://", out)
            summary, raw = _parse_summary(out)
            self.assertEqual(summary["total"], 4)
            self.assertEqual(summary["succeeded"], 4)
            self.assertNotIn("127.0.0.1", raw[0])

    def test_async_proxy_rotation_per_upload_offset(self) -> None:
        proxies = ["http://127.0.0.1:18080", "http://127.0.0.1:28080"]
        expected = [
            [proxies[0], proxies[1]],
            [proxies[1], proxies[0]],
            [proxies[0], proxies[1]],
        ]
        with tempfile.TemporaryDirectory() as td:
            videos = [_write_mp4(td, f"ap{i}.mp4") for i in range(3)]

            async def behavior(index, path, kwargs):
                await asyncio.sleep(0)
                return {"status_code": 0, "aweme_id": f"ap-{index}"}

            harness = _AsyncHarness(behavior)
            extra = ["--title", "T", "--async", "--concurrency", "2"]
            for proxy in proxies:
                extra.extend(["--proxy", proxy])
            rc, out, signer = self._run_main(harness, videos, extra, use_async=True)
            self.assertEqual(rc, 0)
            by_index = {c["index"]: c for c in harness.calls}
            for index in range(3):
                self.assertEqual(by_index[index]["client"].proxies, expected[index])
            self.assertEqual(
                sorted(tuple(b["proxies"]) for b in harness.builder_calls),
                sorted(tuple(pool) for pool in expected),
            )
            self.assertEqual([c.closed for c in harness.clients], [1, 1, 1])
            self.assertEqual(signer.closed, 1)
            self.assertIn("2 proxy(ies)", out)
            self.assertNotIn("127.0.0.1", out)
            summary, raw = _parse_summary(out)
            self.assertEqual(summary["total"], 3)
            self.assertEqual(summary["succeeded"], 3)
            self.assertNotIn("127.0.0.1", raw[0])

    def test_sync_partial_failure_summary_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            videos = [_write_mp4(td, name) for name in ("ok1.mp4", "bad.mp4", "ok2.mp4")]

            def behavior(index, path, kwargs):
                if index == 1:
                    raise AuthError(
                        "invalid signing key sk_test_placeholder via http://testuser:testpass@127.0.0.1:8080/v1/sign",
                        http_status=401,
                    )
                return {"status_code": 0, "aweme_id": f"aweme-{index}"}

            harness = _SyncHarness(behavior)
            rc, out, signer = self._run_main(harness, videos, ["--title", "T", "--concurrency", "2"])
            self.assertEqual(rc, 3)
            self.assertEqual({c["index"] for c in harness.calls}, {0, 1, 2})
            self.assertEqual([c.closed for c in harness.clients], [1, 1, 1])
            self.assertEqual(signer.closed, 1)
            summary, raw = _parse_summary(out)
            self.assertEqual(summary["total"], 3)
            self.assertEqual(summary["succeeded"], 2)
            self.assertEqual(summary["failed"], 1)
            self.assertEqual(summary["platform"], "android")
            self.assertFalse(summary["async"])
            self.assertEqual(summary["concurrency"], 2)
            uploads = summary["uploads"]
            self.assertEqual([u["video"] for u in uploads], ["ok1.mp4", "bad.mp4", "ok2.mp4"])
            self.assertEqual([u["ok"] for u in uploads], [True, False, True])
            self.assertEqual([u["status_code"] for u in uploads], [0, None, 0])
            self.assertEqual([u["aweme_id"] for u in uploads], ["aweme-0", None, "aweme-2"])
            self.assertEqual([u["error_type"] for u in uploads], [None, "AuthError", None])
            self.assertIsNone(uploads[0]["error_message"])
            self.assertEqual(uploads[1]["platform"], "android")
            error_message = uploads[1]["error_message"]
            self.assertEqual(uploads[1]["error_type"], "AuthError")
            self.assertIsNotNone(error_message)
            self.assertNotIn(TEST_KEY, error_message)
            self.assertNotIn("testpass", error_message)
            self.assertNotIn("127.0.0.1", error_message)
            self.assertNotIn("http://", error_message)
            self.assertIn("invalid signing key", error_message)
            self.assertNotIn(td, raw[0])
            self.assertNotIn(TEST_KEY, out)
            self.assertNotIn(TEST_SESSION, out)
            self.assertNotIn("testpass", out)
            self.assertNotIn("127.0.0.1", out)
            self.assertIn("Authentication failed", out)
            self.assertIn("signing quota:", out)

    def test_batch_error_exit_codes_and_remaining_uploads_complete(self) -> None:
        cases = [
            (
                QuotaExceededError(
                    "monthly quota exceeded", plan="free", limit=2500, remaining=0,
                    reset_at="2027-01-01T00:00:00Z", upgrade_url="https://example.test/upgrade",
                ),
                4,
                "Signing quota exhausted",
            ),
            (AuthError("invalid signing key", http_status=401), 3, "Authentication failed"),
            (RateLimitError("slow down", retry_after=12.5, http_status=429), 5, "retry_after=12.5s"),
            (InvalidRequest("video rejected"), 1, "Upload rejected"),
            (ServerError("upstream 502", http_status=502), 1, "Upload failed"),
            (OSError("connection reset"), 1, "Network/filesystem error"),
            (KeyboardInterrupt(), 130, "Interrupted"),
        ]
        with tempfile.TemporaryDirectory() as td:
            videos = [_write_mp4(td, "fail.mp4"), _write_mp4(td, "ok.mp4")]
            for exc, expected_rc, needle in cases:
                with self.subTest(exc=type(exc).__name__):
                    def behavior(index, path, kwargs, exc=exc):
                        if index == 0:
                            raise exc
                        return {"status_code": 0, "aweme_id": "ok-1"}

                    harness = _SyncHarness(behavior)
                    rc, out, signer = self._run_main(harness, videos, ["--title", "T", "--concurrency", "2"])
                    self.assertEqual(rc, expected_rc)
                    self.assertEqual(len(harness.calls), 2)
                    self.assertEqual([c.closed for c in harness.clients], [1, 1])
                    self.assertEqual(signer.closed, 1)
                    summary, _ = _parse_summary(out)
                    self.assertEqual(summary["total"], 2)
                    self.assertEqual(summary["succeeded"], 1)
                    self.assertEqual(summary["failed"], 1)
                    self.assertEqual(summary["uploads"][0]["error_type"], type(exc).__name__)
                    self.assertFalse(summary["uploads"][0]["ok"])
                    self.assertTrue(summary["uploads"][1]["ok"])
                    self.assertEqual(summary["uploads"][1]["aweme_id"], "ok-1")
                    self.assertIn(needle, out)

    def test_async_partial_failure_returns_failure_code(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            videos = [_write_mp4(td, name) for name in ("ok1.mp4", "bad.mp4", "ok2.mp4")]

            async def behavior(index, path, kwargs):
                await asyncio.sleep(0)
                if index == 1:
                    raise RateLimitError("slow down", retry_after=2.0, http_status=429)
                return {"status_code": 0, "aweme_id": f"async-{index}"}

            harness = _AsyncHarness(behavior)
            rc, out, signer = self._run_main(
                harness, videos, ["--title", "T", "--async", "--concurrency", "2"], use_async=True
            )
            self.assertEqual(rc, 5)
            self.assertEqual({c["index"] for c in harness.calls}, {0, 1, 2})
            self.assertEqual([c.closed for c in harness.clients], [1, 1, 1])
            self.assertEqual(signer.closed, 1)
            summary, _ = _parse_summary(out)
            self.assertTrue(summary["async"])
            self.assertEqual(summary["total"], 3)
            self.assertEqual(summary["succeeded"], 2)
            self.assertEqual(summary["failed"], 1)
            self.assertEqual([u["video"] for u in summary["uploads"]], ["ok1.mp4", "bad.mp4", "ok2.mp4"])
            self.assertEqual([u["ok"] for u in summary["uploads"]], [True, False, True])
            self.assertEqual(summary["uploads"][1]["error_type"], "RateLimitError")
            self.assertIn("Rate limited", out)
            self.assertIn("retry_after=2s", out)

    def test_sync_platform_routing(self) -> None:
        env = {**CLEAN_ENV, "TIKTOKFLOW_API_KEY": TEST_KEY, "TIKTOKFLOW_SESSION": TEST_SESSION}
        with tempfile.TemporaryDirectory() as td:
            good = _write_mp4(td)
            for platform, expected_label in (("android", "AndroidClient"), ("ios", "IOSClient")):
                with self.subTest(platform=platform):
                    record: dict = {}
                    fake_signer = _FakeSyncSigner()
                    with patch.object(self.mod, "RemoteSigner", return_value=fake_signer), \
                            patch.object(self.mod, "AndroidClient", _sync_client_class("AndroidClient", record)), \
                            patch.object(self.mod, "IOSClient", _sync_client_class("IOSClient", record)), \
                            patch.dict(os.environ, env), \
                            self.assertLogs("upload_video_proxy", level="INFO") as logs:
                        rc = self.mod.main([
                            str(good), "--title", "Route", "--platform", platform,
                            "--proxy", "http://127.0.0.1:8080", "--region", "US",
                            "--rate-limit", "3", "--timeout", "30",
                        ])
                    self.assertEqual(rc, 0)
                    self.assertEqual(record["label"], expected_label)
                    self.assertEqual(record["session"], TEST_SESSION)
                    self.assertIs(record["signer"], fake_signer)
                    self.assertEqual(record["path"], str(good))
                    self.assertEqual(record["kwargs"]["title"], "Route")
                    self.assertIs(record["kwargs"]["validate"], True)
                    self.assertEqual(
                        record["opts"],
                        {
                            "proxies": ["http://127.0.0.1:8080"],
                            "proxy_rotate": "round_robin",
                            "timeout": 30.0,
                            "rate_limit": 3.0,
                            "region": "US",
                        },
                    )
                    self.assertEqual(record["client"].closed, 1)
                    self.assertEqual(fake_signer.closed, 1)
                    out = "\n".join(logs.output)
                    self.assertIn(f"({platform}, sync)", out)
                    self.assertIn("Upload finished: status_code=0 aweme_id=42", out)
                    self.assertNotIn(TEST_KEY, out)
                    self.assertNotIn(TEST_SESSION, out)

    def test_async_platform_routing(self) -> None:
        env = {**CLEAN_ENV, "TIKTOKFLOW_API_KEY": TEST_KEY, "TIKTOKFLOW_SESSION": TEST_SESSION}
        with tempfile.TemporaryDirectory() as td:
            good = _write_mp4(td)
            for platform, expected_label in (("android", "AsyncAndroidClient"), ("ios", "AsyncIOSClient")):
                with self.subTest(platform=platform):
                    record: dict = {}
                    fake_signer = _FakeAsyncSigner()
                    with patch.object(self.mod, "AsyncRemoteSigner", return_value=fake_signer), \
                            patch.object(self.mod, "AsyncAndroidClient", _async_client_class("AsyncAndroidClient", record)), \
                            patch.object(self.mod, "AsyncIOSClient", _async_client_class("AsyncIOSClient", record)), \
                            patch.dict(os.environ, env), \
                            self.assertLogs("upload_video_proxy", level="INFO") as logs:
                        rc = self.mod.main([
                            str(good), "--title", "Route", "--platform", platform, "--async",
                            "--proxy", "http://127.0.0.1:8080", "--region", "US",
                            "--rate-limit", "3", "--timeout", "30",
                        ])
                    self.assertEqual(rc, 0)
                    self.assertEqual(record["label"], expected_label)
                    self.assertEqual(record["session"], TEST_SESSION)
                    self.assertIs(record["signer"], fake_signer)
                    self.assertEqual(record["path"], str(good))
                    self.assertEqual(record["kwargs"]["title"], "Route")
                    self.assertIs(record["kwargs"]["validate"], True)
                    self.assertEqual(
                        record["opts"],
                        {
                            "proxies": ["http://127.0.0.1:8080"],
                            "proxy_rotate": "round_robin",
                            "timeout": 30.0,
                            "rate_limit": 3.0,
                            "region": "US",
                        },
                    )
                    self.assertEqual(record["client"].closed, 1)
                    self.assertEqual(fake_signer.closed, 1)
                    out = "\n".join(logs.output)
                    self.assertIn(f"({platform}, async)", out)
                    self.assertIn("Upload finished: status_code=0 aweme_id=42", out)
                    self.assertNotIn(TEST_KEY, out)
                    self.assertNotIn(TEST_SESSION, out)

    def test_backward_compatible_single_upload_sync_and_async(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good = _write_mp4(td, "clip.mp4")
            sync_harness = _SyncHarness()
            rc, out, signer = self._run_main(
                sync_harness, [good], ["--title", "Hello", "--proxy", "http://127.0.0.1:8080"]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(len(sync_harness.calls), 1)
            call = sync_harness.calls[0]
            self.assertEqual(call["path"], str(good))
            self.assertEqual(call["title"], "Hello")
            self.assertEqual(call["kwargs"]["title"], "Hello")
            self.assertIs(call["kwargs"]["validate"], True)
            self.assertEqual(call["client"].proxies, ["http://127.0.0.1:8080"])
            self.assertEqual(call["client"].closed, 1)
            self.assertEqual(signer.closed, 1)
            self.assertIn("Uploading clip.mp4 via _FakeSyncUpload (android, sync)", out)
            self.assertIn("Upload finished: status_code=0 aweme_id=aweme-0", out)
            sync_summary, raw = _parse_summary(out)
            self.assertEqual(sync_summary["total"], 1)
            self.assertEqual(sync_summary["succeeded"], 1)
            self.assertEqual(sync_summary["failed"], 0)
            self.assertEqual(sync_summary["concurrency"], 1)
            self.assertFalse(sync_summary["async"])
            self.assertEqual(sync_summary["uploads"][0]["video"], "clip.mp4")
            self.assertNotIn("127.0.0.1", out)
            self.assertNotIn("127.0.0.1", raw[0])
            async_harness = _AsyncHarness()
            rc, out, signer = self._run_main(
                async_harness, [good], ["--title", "Hello", "--async", "--proxy", "http://127.0.0.1:8080"],
                use_async=True,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(len(async_harness.calls), 1)
            async_call = async_harness.calls[0]
            self.assertEqual(async_call["kwargs"]["title"], "Hello")
            self.assertIs(async_call["kwargs"]["validate"], True)
            self.assertEqual(async_call["client"].proxies, ["http://127.0.0.1:8080"])
            self.assertEqual(async_call["client"].closed, 1)
            self.assertEqual(signer.closed, 1)
            self.assertIn("Uploading clip.mp4 via _FakeAsyncUpload (android, async)", out)
            self.assertIn("Upload finished: status_code=0 aweme_id=aweme-0", out)
            async_summary, raw = _parse_summary(out)
            self.assertEqual(async_summary["total"], 1)
            self.assertEqual(async_summary["succeeded"], 1)
            self.assertEqual(async_summary["failed"], 0)
            self.assertEqual(async_summary["concurrency"], 1)
            self.assertTrue(async_summary["async"])
            self.assertEqual(async_summary["uploads"][0]["video"], "clip.mp4")
            self.assertNotIn("127.0.0.1", out)
            self.assertNotIn("127.0.0.1", raw[0])


if __name__ == "__main__":
    unittest.main()
