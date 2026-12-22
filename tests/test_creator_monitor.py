"""Offline tests for examples/creator_monitor.py.

No real network: RemoteSigner is replaced by an in-memory fake signer, WebClient by
an in-memory fake web client, webhook deliveries are intercepted or run through an
httpx.MockTransport, and JSON/JSONL/state files live in a temporary directory.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from tiktokflow import QuotaExceededError

ROOT = Path(__file__).resolve().parents[1]
FIXED_NOW = "2026-01-02T03:04:05Z"
URL_SECRET = "https://hooks.example.test/tiktok?token=HOOKSECRET"
HEADER_SECRET = "Bearer HEADERSECRET"
CLEAN_ENV = {
    "TIKTOKFLOW_API_KEY": "",
    "TIKTOKFLOW_SIGNING_SERVER": "",
    "TIKTOKFLOW_PROXY": "",
    "TIKTOKFLOW_PROXIES": "",
    "TIKTOKFLOW_SESSION": "",
}


def _load_example():
    path = ROOT / "examples" / "creator_monitor.py"
    spec = importlib.util.spec_from_file_location("example_creator_monitor", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _post(aweme_id, *, ct=None, desc=None, author="alice", uid="42"):
    item = {
        "aweme_id": str(aweme_id),
        "desc": desc if desc is not None else f"post {aweme_id}",
        "author": {"uid": str(uid), "unique_id": author},
        "statistics": {"play_count": 10, "digg_count": 2},
    }
    if ct is not None:
        item["create_time"] = ct
    return item


def _page(posts, *, has_more=0, max_cursor=0):
    return {"aweme_list": list(posts), "has_more": has_more, "max_cursor": max_cursor, "cost": 2}


class FakeSigner:
    """Duck-typed RemoteSigner.creator_posts."""

    def __init__(self, pages=None, errors=None):
        self.pages = dict(pages or {})
        self.errors = dict(errors or {})
        self.calls = []
        self.closed = False

    def creator_posts(self, sec_user_id, max_cursor=0, count=20):
        self.calls.append((sec_user_id, max_cursor, count))
        if sec_user_id in self.errors:
            raise self.errors[sec_user_id]
        if "*" in self.errors:
            raise self.errors["*"]
        page = self.pages.get((sec_user_id, max_cursor))
        if page is None:
            return _page([])
        if callable(page):
            return page(sec_user_id, max_cursor, count)
        return page

    def close(self):
        self.closed = True


class OldSignerWithoutCreatorPosts:
    """Simulates an installed SDK build predating RemoteSigner.creator_posts."""

    def close(self):
        pass


class FakeWebClient:
    """Duck-typed WebClient.user_profile / user_posts."""

    def __init__(self, posts=None, profiles=None, post_errors=None, profile_errors=None):
        self.posts = dict(posts or {})
        self.profiles = dict(profiles or {})
        self.post_errors = dict(post_errors or {})
        self.profile_errors = dict(profile_errors or {})
        self.post_calls = []
        self.profile_calls = []
        self.closed = False

    def user_profile(self, handle):
        self.profile_calls.append(handle)
        if handle in self.profile_errors:
            raise self.profile_errors[handle]
        return self.profiles.get(handle)

    def user_posts(self, handle):
        self.post_calls.append(handle)
        if handle in self.post_errors:
            raise self.post_errors[handle]
        return self.posts.get(handle)

    def close(self):
        self.closed = True


class MonitorTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_example()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.state_path = self.tmp / "state.json"
        self.jsonl_path = self.tmp / "new_posts.jsonl"

    def make_monitor(self, *specs, signer=None, web=None, targets=None, state_path=None, **kwargs):
        if targets is None:
            targets = [self.mod.parse_creator_spec(spec) for spec in specs]
        options = {
            "state_path": self.state_path if state_path is None else state_path,
            "signer": signer,
            "web_client": web,
            "now": lambda: FIXED_NOW,
        }
        options.update(kwargs)
        return self.mod.CreatorMonitor(targets, **options)

    def run_main(self, argv, *, signer=None, web=None, env=None, patch_backends=True):
        merged_env = {**CLEAN_ENV, **(env or {})}
        with patch.dict(os.environ, merged_env):
            if patch_backends:
                with patch.object(self.mod, "build_backends", return_value=(signer, web)) as mocked:
                    code = self.mod.main(argv)
                    self.last_build_backends = mocked
                    return code
            return self.mod.main(argv)


# ---------------------------------------------------------------------------
# Creator spec parsing and state persistence
# ---------------------------------------------------------------------------

class TestCreatorSpecsAndState(MonitorTestBase):
    def test_parse_creator_specs(self) -> None:
        parse = self.mod.parse_creator_spec
        target = parse("@Alice")
        self.assertEqual((target.handle, target.sec_user_id), ("alice", ""))
        self.assertEqual((target.key, target.display), ("alice", "@alice"))
        target = parse("bob")
        self.assertEqual((target.handle, target.sec_user_id, target.key), ("bob", "", "bob"))

        target = parse("MS4wLjABAAAA==")
        self.assertEqual((target.handle, target.sec_user_id), ("", "MS4wLjABAAAA=="))
        self.assertEqual((target.key, target.display), ("MS4wLjABAAAA==", "MS4wLjABAAAA=="))

        target = parse("alice=MS4wLjABAAAA==")
        self.assertEqual((target.handle, target.sec_user_id), ("alice", "MS4wLjABAAAA=="))
        self.assertEqual((target.key, target.display), ("alice", "@alice"))

        target = parse("@alice:MS4wLjABAAAA==")
        self.assertEqual((target.handle, target.sec_user_id), ("alice", "MS4wLjABAAAA=="))
        target = parse("sec:MS4wLjABAAAA==")
        self.assertEqual((target.handle, target.sec_user_id), ("", "MS4wLjABAAAA=="))
        target = parse("sec_user_id = MS4wXYZ")
        self.assertEqual((target.handle, target.sec_user_id), ("", "MS4wXYZ"))
        target = parse("sec-uid:MS4wXYZ")
        self.assertEqual((target.handle, target.sec_user_id), ("", "MS4wXYZ"))

    def test_parse_rejects_invalid_specs(self) -> None:
        for spec in (
            "",
            "   ",
            "@",
            "bad handle",
            "bad/handle",
            "alice=",
            "=MS4wX",
            "alice=MS4w bad",
            "a" * 65,
            "sec:",
            "sec:   ",
            "bad handle=MS4wX",
            "handle=bad sec",
        ):
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError):
                    self.mod.parse_creator_spec(spec)

    def test_collect_targets_from_files_dedupes_and_upgrades(self) -> None:
        creators_file = self.tmp / "creators.txt"
        creators_file.write_text("# comment\n\n@alice\nbob=MS4wBob\ncarol=MS4wCarol\n", encoding="utf-8")
        targets = self.mod.collect_targets(
            ["@Alice", "alice=MS4wAlice", "bob=MS4wBob"],
            [str(creators_file)],
        )
        self.assertEqual([target.key for target in targets], ["alice", "bob", "carol"])
        self.assertEqual(targets[0].sec_user_id, "MS4wAlice")
        self.assertEqual(targets[1].sec_user_id, "MS4wBob")
        self.assertEqual(targets[2].sec_user_id, "MS4wCarol")

        with self.assertRaises(ValueError) as ctx:
            self.mod.collect_targets(["alice=MS4wOne", "alice=MS4wTwo"])
        self.assertIn("conflicting sec_user_id", str(ctx.exception))

        with self.assertRaises(self.mod.ConfigError):
            self.mod.collect_targets([], [str(self.tmp / "missing.txt")])

        with patch.object(sys, "stdin", io.StringIO("# inline\n@alice\n\n")):
            self.assertEqual(self.mod.read_creator_file("-"), ["@alice"])

    def test_state_missing_and_atomic_roundtrip(self) -> None:
        self.assertEqual(self.mod.load_state(self.state_path), {"version": 1, "creators": {}})
        state = {
            "version": 1,
            "creators": {
                "alice": {
                    "seen": ["102", "101"],
                    "handle": "alice",
                    "sec_user_id": "MS4wAlice",
                    "last_checked_at": FIXED_NOW,
                    "last_error": None,
                    "last_source": "signer",
                }
            },
            "updated_at": FIXED_NOW,
        }
        nested = self.tmp / "nested" / "state" / "state.json"
        self.mod.save_state(nested, state)
        self.assertTrue(nested.exists())
        self.assertEqual(sorted(path.name for path in nested.parent.iterdir()), ["state.json"])
        self.assertTrue(nested.read_text(encoding="utf-8").endswith("\n"))
        self.assertEqual(self.mod.load_state(nested), state)

        with self.assertRaises(self.mod.StateError):
            self.mod.save_state(self.tmp, state)  # target is an existing directory

    def test_state_load_rejects_corrupt_files_and_dedupes_seen(self) -> None:
        cases = {
            "invalid json": "{",
            "root list": "[]",
            "bad version": '{"version": 2, "creators": {}}',
            "creators list": '{"version": 1, "creators": []}',
            "entry not object": '{"version": 1, "creators": {"a": []}}',
            "seen not list": '{"version": 1, "creators": {"a": {"seen": "1"}}}',
            "seen non-string": '{"version": 1, "creators": {"a": {"seen": [1]}}}',
            "bad field type": '{"version": 1, "creators": {"a": {"last_error": 5}}}',
        }
        for label, raw in cases.items():
            with self.subTest(label=label):
                path = self.tmp / f"bad-{label.replace(' ', '-')}.json"
                path.write_text(raw, encoding="utf-8")
                with self.assertRaises(self.mod.StateError):
                    self.mod.load_state(path)

        path = self.tmp / "good.json"
        path.write_text(
            json.dumps({
                "version": 1,
                "updated_at": "yesterday",
                "creators": {"a": {"seen": ["1", "1", "2"], "extra": True}},
            }),
            encoding="utf-8",
        )
        state = self.mod.load_state(path)
        self.assertEqual(state["updated_at"], "yesterday")
        self.assertEqual(state["creators"]["a"]["seen"], ["1", "2"])
        self.assertIsNone(state["creators"]["a"]["last_error"])


# ---------------------------------------------------------------------------
# Event normalization
# ---------------------------------------------------------------------------

class TestEventNormalization(MonitorTestBase):
    def test_normalize_post_fields(self) -> None:
        target = self.mod.parse_creator_spec("alice=MS4wAlice")
        event = self.mod.normalize_post(
            {
                "aweme_id": 7300000000000000123,
                "desc": "hello world",
                "create_time": "1700000000",
                "author": {"uid": 42, "unique_id": "alice"},
                "statistics": {
                    "play_count": "15",
                    "digg_count": 3.0,
                    "comment_count": True,
                    "share_count": "n/a",
                    "collect_count": None,
                },
            },
            target=target,
            source="signer",
            detected_at=FIXED_NOW,
            sec_user_id="MS4wCached",
        )
        assert event is not None
        self.assertEqual(event["event"], "new_post")
        self.assertEqual(event["creator"], "@alice")
        self.assertEqual(event["handle"], "alice")
        self.assertEqual(event["sec_user_id"], "MS4wAlice")
        self.assertEqual(event["aweme_id"], "7300000000000000123")
        self.assertEqual(event["url"], "https://www.tiktok.com/@alice/video/7300000000000000123")
        self.assertEqual(event["desc"], "hello world")
        self.assertEqual(event["create_time"], 1700000000)
        self.assertEqual(event["detected_at"], FIXED_NOW)
        self.assertEqual(event["source"], "signer")
        self.assertEqual(event["author"], {"uid": "42", "unique_id": "alice"})
        self.assertEqual(event["statistics"], {"play_count": 15, "digg_count": 3})
        self.assertEqual(json.loads(json.dumps(event)), event)

        # A handle-only target accepts a cached/resolved sec_user_id and a post
        # missing create_time/statistics without inventing values.
        handle_only = self.mod.parse_creator_spec("@bob")
        event = self.mod.normalize_post(
            {"id": 77, "desc": None, "author": {"unique_id": "bob", "secUid": "MS4wBob"}},
            target=handle_only,
            source="web",
            detected_at=FIXED_NOW,
            sec_user_id="MS4wBobCached",
        )
        assert event is not None
        self.assertEqual(event["sec_user_id"], "MS4wBobCached")
        self.assertEqual(event["create_time"], None)
        self.assertEqual(event["desc"], "")
        self.assertNotIn("statistics", event)
        self.assertEqual(event["url"], "https://www.tiktok.com/@bob/video/77")

        sec_only = self.mod.parse_creator_spec("MS4wOnly")
        event = self.mod.normalize_post(
            {"aweme_id": "88", "author": {"unique_id": "dave"}},
            target=sec_only,
            source="web",
            detected_at=FIXED_NOW,
        )
        assert event is not None
        self.assertEqual(event["creator"], "MS4wOnly")
        self.assertEqual(event["handle"], "dave")
        self.assertEqual(event["url"], "https://www.tiktok.com/@dave/video/88")

    def test_normalize_post_rejects_invalid_posts(self) -> None:
        target = self.mod.parse_creator_spec("alice")
        for bad in (None, [], "x", {}, {"aweme_id": ""}, {"aweme_id": "abc"}, {"aweme_id": True}, {"id": None}):
            with self.subTest(post=bad):
                self.assertIsNone(
                    self.mod.normalize_post(bad, target=target, source="signer", detected_at=FIXED_NOW)
                )


# ---------------------------------------------------------------------------
# RemoteSigner.creator_posts flow
# ---------------------------------------------------------------------------

class TestSignerMonitoring(MonitorTestBase):
    def test_paginates_detects_persists_and_emits_chronologically(self) -> None:
        signer = FakeSigner({
            ("MS4wSec", 0): _page([_post(103, ct=300, desc="three"), _post(102, ct=200)], has_more=1, max_cursor=500),
            ("MS4wSec", 500): _page([_post(101, ct=100, desc="one")]),
        })
        web = FakeWebClient()
        monitor = self.make_monitor(
            "alice=MS4wSec", signer=signer, web=web, count=2, max_pages=2, jsonl=str(self.jsonl_path)
        )
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            rc = monitor.run_once()
        self.assertEqual(rc, 0)
        self.assertEqual(signer.calls, [("MS4wSec", 0, 2), ("MS4wSec", 500, 2)])
        self.assertEqual(web.profile_calls, [])
        self.assertEqual(web.post_calls, [])

        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["101", "102", "103"])
        first = lines[0]
        self.assertEqual(first["event"], "new_post")
        self.assertEqual(first["creator"], "@alice")
        self.assertEqual(first["handle"], "alice")
        self.assertEqual(first["sec_user_id"], "MS4wSec")
        self.assertEqual(first["desc"], "one")
        self.assertEqual(first["create_time"], 100)
        self.assertEqual(first["detected_at"], FIXED_NOW)
        self.assertEqual(first["source"], "signer")
        self.assertEqual(first["author"], {"uid": "42", "unique_id": "alice"})
        self.assertEqual(first["statistics"], {"play_count": 10, "digg_count": 2})
        self.assertEqual(first["url"], "https://www.tiktok.com/@alice/video/101")

        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        entry = state["creators"]["alice"]
        self.assertEqual(entry["seen"], ["101", "102", "103"])
        self.assertEqual(entry["handle"], "alice")
        self.assertEqual(entry["sec_user_id"], "MS4wSec")
        self.assertEqual(entry["last_checked_at"], FIXED_NOW)
        self.assertEqual(entry["last_source"], "signer")
        self.assertIsNone(entry["last_error"])
        self.assertEqual(state["updated_at"], FIXED_NOW)
        log_text = "\n".join(captured.output)
        for aweme_id in ("101", "102", "103"):
            self.assertIn(f"new post {aweme_id}", log_text)
        self.assertIn("new_posts=3 errors=0", log_text)

        # Next poll: one newer post appears; only that post is emitted and appended.
        signer2 = FakeSigner({
            ("MS4wSec", 0): _page([_post(104, ct=400), _post(103, ct=300), _post(102, ct=200)], has_more=1, max_cursor=500),
            ("MS4wSec", 500): _page([_post(101, ct=100)]),
        })
        monitor2 = self.make_monitor(
            "alice=MS4wSec", signer=signer2, web=FakeWebClient(), count=2, max_pages=2, jsonl=str(self.jsonl_path)
        )
        with self.assertLogs("creator_monitor", level="INFO") as captured2:
            rc = monitor2.run_once()
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["101", "102", "103", "104"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], ["101", "102", "103", "104"])
        self.assertIn("new post 104", "\n".join(captured2.output))

        # Third poll with nothing new: no additional JSONL lines.
        monitor3 = self.make_monitor(
            "alice=MS4wSec", signer=FakeSigner({("MS4wSec", 0): _page([_post(104, ct=400)])}),
            web=FakeWebClient(), jsonl=str(self.jsonl_path)
        )
        self.assertEqual(monitor3.run_once(), 0)
        self.assertEqual(len(self.jsonl_path.read_text(encoding="utf-8").splitlines()), 4)

    def test_pagination_stops_on_stall_or_max_pages(self) -> None:
        stalled = FakeSigner({("S", 0): _page([_post(1)], has_more=1, max_cursor=0)})
        with self.assertLogs("creator_monitor", level="WARNING") as captured:
            posts = self.mod.fetch_signer_posts(stalled, "S", max_pages=5)
        self.assertEqual([post["aweme_id"] for post in posts], ["1"])
        self.assertEqual(len(stalled.calls), 1)
        self.assertIn("pagination stalled", "\n".join(captured.output))

        stalled_next = FakeSigner({
            ("S", 0): _page([_post(2)], has_more=1, max_cursor=50),
            ("S", 50): _page([_post(1)], has_more=1, max_cursor=50),
        })
        with self.assertLogs("creator_monitor", level="WARNING"):
            posts = self.mod.fetch_signer_posts(stalled_next, "S", max_pages=9)
        self.assertEqual([post["aweme_id"] for post in posts], ["2", "1"])
        self.assertEqual(stalled_next.calls, [("S", 0, 20), ("S", 50, 20)])

        limited = FakeSigner({
            ("S", 0): _page([_post(2)], has_more=1, max_cursor=50),
            ("S", 50): _page([_post(1)], has_more=0),
        })
        posts = self.mod.fetch_signer_posts(limited, "S", max_pages=1)
        self.assertEqual([post["aweme_id"] for post in posts], ["2"])
        self.assertEqual(limited.calls, [("S", 0, 20)])

        bad_shape = FakeSigner({("S", 0): [1, 2, 3]})
        with self.assertRaises(self.mod.MonitorError):
            self.mod.fetch_signer_posts(bad_shape, "S")

    def test_dedupes_posts_and_skips_invalid_entries(self) -> None:
        signer = FakeSigner({
            ("MS4wS", 0): _page([
                _post(200, ct=20),
                _post(200, ct=20),
                {"desc": "no id"},
                "not-a-dict",
                _post(199, ct=10),
                _post("bad-id"),
            ])
        })
        monitor = self.make_monitor(
            "alice=MS4wS", signer=signer, web=FakeWebClient(), jsonl=str(self.jsonl_path)
        )
        self.assertEqual(monitor.run_once(), 0)
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["199", "200"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], ["199", "200"])

    def test_empty_timeline_is_success_and_records_state(self) -> None:
        signer = FakeSigner()
        monitor = self.make_monitor(
            "alice=MS4wS", signer=signer, web=FakeWebClient(), jsonl=str(self.jsonl_path)
        )
        self.assertEqual(monitor.run_once(), 0)
        self.assertFalse(self.jsonl_path.exists())
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], [])
        self.assertEqual(state["creators"]["alice"]["last_source"], "signer")
        self.assertEqual(state["creators"]["alice"]["last_checked_at"], FIXED_NOW)

    def test_fetch_error_is_isolated_and_retried(self) -> None:
        signer = FakeSigner(
            {("MS4wAlice", 0): _page([_post(11, ct=11, author="alice")])},
            errors={"MS4wBob": RuntimeError("upstream unavailable")},
        )
        monitor = self.make_monitor(
            "bob=MS4wBob", "alice=MS4wAlice", signer=signer, web=FakeWebClient(), jsonl=str(self.jsonl_path)
        )
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            rc = monitor.run_once()
        self.assertEqual(rc, 1)
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["11"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], ["11"])
        self.assertIsNone(state["creators"]["alice"]["last_error"])
        self.assertEqual(state["creators"]["bob"]["seen"], [])
        self.assertIn("upstream unavailable", state["creators"]["bob"]["last_error"])
        self.assertEqual(state["creators"]["bob"]["last_checked_at"], FIXED_NOW)
        log_text = "\n".join(captured.output)
        self.assertIn("fetch failed: upstream unavailable", log_text)
        self.assertIn("errors=1", log_text)

        signer2 = FakeSigner({
            ("MS4wAlice", 0): _page([_post(11, ct=11, author="alice")]),
            ("MS4wBob", 0): _page([_post(22, ct=22, author="bob")]),
        })
        monitor2 = self.make_monitor(
            "bob=MS4wBob", "alice=MS4wAlice", signer=signer2, web=FakeWebClient(), jsonl=str(self.jsonl_path)
        )
        self.assertEqual(monitor2.run_once(), 0)
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["11", "22"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["bob"]["seen"], ["22"])
        self.assertIsNone(state["creators"]["bob"]["last_error"])

    def test_quota_error_is_recorded_without_crashing(self) -> None:
        signer = FakeSigner(errors={"*": QuotaExceededError("plan required for creator_posts")})
        monitor = self.make_monitor("alice=MS4wS", signer=signer, web=FakeWebClient(), jsonl=str(self.jsonl_path))
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            rc = monitor.run_once()
        self.assertEqual(rc, 1)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIn("plan required", state["creators"]["alice"]["last_error"])
        self.assertEqual(state["creators"]["alice"]["seen"], [])
        self.assertIn("plan required", "\n".join(captured.output))

    def test_real_remote_signer_creator_posts_contract(self) -> None:
        """Exercise the example against the real RemoteSigner.creator_posts method."""
        from tiktokflow.transport import RemoteSigner

        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                200,
                json=_page([_post(900, ct=90), _post(899, ct=89)], has_more=0),
                headers={
                    "X-Plan": "starter",
                    "X-Quota-Limit": "1000",
                    "X-Quota-Remaining": "990",
                    "X-Quota-Reset": "2026-02-01T00:00:00Z",
                },
            )

        signer = RemoteSigner("https://sign.example.test", "sk_test_placeholder", timeout=2.0)
        client_headers = dict(signer._client.headers)
        signer._client.close()
        signer._client = httpx.Client(transport=httpx.MockTransport(handler), headers=client_headers)
        try:
            monitor = self.make_monitor(
                "alice=MS4wAlice", signer=signer, web=FakeWebClient(), count=7, jsonl=str(self.jsonl_path)
            )
            self.assertEqual(monitor.run_once(), 0)
            self.assertEqual(len(requests), 1)
            request = requests[0]
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.host, "sign.example.test")
            self.assertEqual(request.url.path, "/v1/data/creator_posts")
            self.assertEqual(
                dict(request.url.params),
                {"sec_user_id": "MS4wAlice", "max_cursor": "0", "count": "7"},
            )
            self.assertEqual(request.headers["x-api-key"], "sk_test_placeholder")
            self.assertIsNotNone(signer.last_quota)
            self.assertEqual(signer.last_quota.plan, "starter")
            self.assertEqual(signer.last_quota.remaining, 990)
        finally:
            signer.close()
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["899", "900"])
        self.assertTrue(all(event["source"] == "signer" for event in lines))

    def test_error_text_redacts_urls_in_logs_and_state(self) -> None:
        secret_error = RuntimeError("proxy http://user:pass@proxy.example:8080/path?token=SECRET failed")
        signer = FakeSigner(errors={"MS4wS": secret_error})
        monitor = self.make_monitor("alice=MS4wS", signer=signer, web=FakeWebClient())
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 1)
        raw_state = self.state_path.read_text(encoding="utf-8")
        log_text = "\n".join(captured.output)
        for text in (raw_state, log_text):
            self.assertNotIn("user:pass", text)
            self.assertNotIn("SECRET", text)
            self.assertNotIn("/path", text)
            self.assertIn("http://proxy.example:8080", text)


# ---------------------------------------------------------------------------
# WebClient fallback and handle resolution
# ---------------------------------------------------------------------------

class TestWebFallback(MonitorTestBase):
    def test_auto_without_api_key_uses_web_client(self) -> None:
        web = FakeWebClient(posts={"alice": {"aweme_list": [
            _post(201, ct=20, author="alice"),
            _post(200, ct=10, author="alice"),
        ], "_source": "creator_embed", "_partial": True}})
        monitor = self.make_monitor("@Alice", signer=None, web=web, jsonl=str(self.jsonl_path))
        self.assertEqual(monitor.run_once(), 0)
        self.assertEqual(web.post_calls, ["alice"])
        self.assertEqual(web.profile_calls, [])
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["200", "201"])
        self.assertTrue(all(event["source"] == "web" for event in lines))
        self.assertEqual(lines[0]["creator"], "@alice")
        self.assertEqual(lines[0]["url"], "https://www.tiktok.com/@alice/video/200")
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        entry = state["creators"]["alice"]
        self.assertEqual(entry["seen"], ["200", "201"])
        self.assertEqual(entry["last_source"], "web")
        self.assertNotIn("sec_user_id", {k: v for k, v in entry.items() if v})

    def test_explicit_web_backend_ignores_signer(self) -> None:
        signer = FakeSigner({("MS4wS", 0): _page([_post(1)])})
        web = FakeWebClient(posts={"alice": {"aweme_list": [_post(9, ct=9, author="alice")]}})
        monitor = self.make_monitor("alice=MS4wS", signer=signer, web=web, backend="web")
        self.assertEqual(monitor.run_once(), 0)
        self.assertEqual(signer.calls, [])
        self.assertEqual(web.post_calls, ["alice"])
        self.assertEqual(web.profile_calls, [])

    def test_web_failure_and_empty_page(self) -> None:
        web = FakeWebClient(
            posts={"bob": {"aweme_list": []}},
            post_errors={"alice": RuntimeError("web down")},
        )
        monitor = self.make_monitor("@alice", "@bob", signer=None, web=web)
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            rc = monitor.run_once()
        self.assertEqual(rc, 1)
        self.assertEqual(web.post_calls, ["alice", "bob"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIn("web down", state["creators"]["alice"]["last_error"])
        self.assertEqual(state["creators"]["alice"]["seen"], [])
        self.assertIsNone(state["creators"]["bob"]["last_error"])
        self.assertEqual(state["creators"]["bob"]["last_source"], "web")
        self.assertIn("fetch failed: web down", "\n".join(captured.output))

        none_web = FakeWebClient(posts={"alice": None})
        monitor = self.make_monitor("@alice", signer=None, web=none_web)
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 1)
        self.assertIn("returned no data", "\n".join(captured.output))

    def test_handle_resolved_via_profile_then_cached(self) -> None:
        signer = FakeSigner({
            ("MS4wAlice", 0): _page([_post(501, ct=50), _post(500, ct=40)]),
        })
        web = FakeWebClient(profiles={"alice": {"user": {"sec_uid": "MS4wAlice"}}})
        monitor = self.make_monitor("@Alice", signer=signer, web=web, backend="auto", jsonl=str(self.jsonl_path))
        self.assertEqual(monitor.run_once(), 0)
        self.assertEqual(signer.calls, [("MS4wAlice", 0, 20)])
        self.assertEqual(web.profile_calls, ["alice"])
        self.assertEqual(web.post_calls, [])
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["500", "501"])
        self.assertTrue(all(event["source"] == "signer" for event in lines))
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["sec_user_id"], "MS4wAlice")
        self.assertEqual(state["creators"]["alice"]["seen"], ["500", "501"])

        # Second run reuses the cached sec_user_id: no profile lookup, no web posts.
        signer2 = FakeSigner({
            ("MS4wAlice", 0): _page([_post(502, ct=60), _post(501, ct=50)]),
        })
        web2 = FakeWebClient(profiles={"alice": None})
        monitor2 = self.make_monitor("@Alice", signer=signer2, web=web2, backend="auto", jsonl=str(self.jsonl_path))
        self.assertEqual(monitor2.run_once(), 0)
        self.assertEqual(signer2.calls, [("MS4wAlice", 0, 20)])
        self.assertEqual(web2.profile_calls, [])
        self.assertEqual(web2.post_calls, [])
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["500", "501", "502"])

    def test_explicit_signer_resolves_handle_with_profile(self) -> None:
        signer = FakeSigner({("MS4wAlice", 0): _page([_post(601, ct=60)])})
        web = FakeWebClient(profiles={"alice": {"user": {"sec_uid": "MS4wAlice"}}})
        monitor = self.make_monitor("@alice", signer=signer, web=web, backend="signer", jsonl=str(self.jsonl_path))
        self.assertEqual(monitor.run_once(), 0)
        self.assertEqual(signer.calls, [("MS4wAlice", 0, 20)])
        self.assertEqual(web.profile_calls, ["alice"])
        self.assertEqual(web.post_calls, [])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["sec_user_id"], "MS4wAlice")

    def test_handle_resolution_failure_falls_back_to_web_in_auto(self) -> None:
        signer = FakeSigner({("MS4wAlice", 0): _page([_post(1)])})
        web = FakeWebClient(
            posts={"alice": {"aweme_list": [_post(701, ct=70, author="alice")]}},
            profiles={"alice": None},
        )
        monitor = self.make_monitor("@alice", signer=signer, web=web, backend="auto", jsonl=str(self.jsonl_path))
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 0)
        self.assertEqual(signer.calls, [])
        self.assertEqual(web.profile_calls, ["alice"])
        self.assertEqual(web.post_calls, ["alice"])
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(event["aweme_id"], event["source"]) for event in lines], [("701", "web")])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["last_source"], "web")
        self.assertIsNone(state["creators"]["alice"].get("sec_user_id"))
        self.assertIn("WebClient fallback", "\n".join(captured.output))

    def test_profile_lookup_exception_is_sanitized_and_falls_back(self) -> None:
        signer = FakeSigner({("MS4wAlice", 0): _page([_post(1)])})
        secret_error = httpx.ConnectError("failed http://user:pass@proxy.example:8080/?token=SECRET")
        web = FakeWebClient(
            posts={"alice": {"aweme_list": [_post(702, ct=70, author="alice")]}},
            profile_errors={"alice": secret_error},
        )
        monitor = self.make_monitor("@alice", signer=signer, web=web, backend="auto")
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 0)
        log_text = "\n".join(captured.output)
        self.assertIn("ConnectError", log_text)
        self.assertNotIn("SECRET", log_text)
        self.assertNotIn("user:pass", log_text)
        self.assertEqual(web.post_calls, ["alice"])
        self.assertEqual(signer.calls, [])

    def test_explicit_signer_resolution_failure_does_not_fall_back(self) -> None:
        signer = FakeSigner({("MS4wAlice", 0): _page([_post(1)])})
        web = FakeWebClient(
            posts={"alice": {"aweme_list": [_post(703, ct=70, author="alice")]}},
            profiles={"alice": None},
        )
        monitor = self.make_monitor("@alice", signer=signer, web=web, backend="signer", jsonl=str(self.jsonl_path))
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 1)
        self.assertEqual(signer.calls, [])
        self.assertEqual(web.profile_calls, ["alice"])
        self.assertEqual(web.post_calls, [])
        self.assertFalse(self.jsonl_path.exists())
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIn("could not resolve sec_user_id", state["creators"]["alice"]["last_error"])
        self.assertIn("could not resolve sec_user_id", "\n".join(captured.output))

    def test_old_signer_without_creator_posts_uses_web_for_handles(self) -> None:
        web = FakeWebClient(posts={"alice": {"aweme_list": [_post(801, ct=80, author="alice")]}})
        monitor = self.make_monitor("alice=MS4wAlice", signer=OldSignerWithoutCreatorPosts(), web=web, backend="auto")
        self.assertEqual(monitor.run_once(), 0)
        self.assertEqual(web.post_calls, ["alice"])
        self.assertEqual(web.profile_calls, [])

    def test_unusable_backend_combinations_raise_config_error(self) -> None:
        web = FakeWebClient()
        signer = FakeSigner()
        with self.assertRaises(self.mod.ConfigError):
            self.make_monitor("MS4wOnly", signer=None, web=web, backend="auto")
        with self.assertRaises(self.mod.ConfigError) as ctx:
            self.make_monitor("MS4wOnly", signer=OldSignerWithoutCreatorPosts(), web=web, backend="auto")
        self.assertIn("creator_posts is unavailable", str(ctx.exception))
        with self.assertRaises(self.mod.ConfigError):
            self.make_monitor("alice=MS4wA", signer=None, web=web, backend="signer")
        with self.assertRaises(self.mod.ConfigError) as ctx:
            self.make_monitor("alice=MS4wA", signer=OldSignerWithoutCreatorPosts(), web=web, backend="signer")
        self.assertIn("creator_posts", str(ctx.exception))
        with self.assertRaises(self.mod.ConfigError):
            self.make_monitor("MS4wOnly", signer=signer, web=web, backend="web")
        # A handle+sec_user_id target is still usable in web mode via its handle.
        monitor = self.make_monitor("alice=MS4wA", signer=signer, web=web, backend="web")
        self.assertEqual(monitor.backend, "web")
        with self.assertRaises(self.mod.ConfigError):
            self.make_monitor("alice", signer=signer, web=web, count=51)
        with self.assertRaises(self.mod.ConfigError):
            self.make_monitor("alice", signer=signer, web=web, max_pages=0)
        with self.assertRaises(self.mod.ConfigError):
            self.make_monitor("alice", signer=signer, web=web, webhook="ftp://example.test/hook")
        with self.assertRaises(self.mod.ConfigError):
            self.make_monitor()


# ---------------------------------------------------------------------------
# Webhook and JSONL delivery
# ---------------------------------------------------------------------------

class TestDelivery(MonitorTestBase):
    def test_webhook_posts_each_event_and_hides_secrets(self) -> None:
        signer = FakeSigner({("MS4wS", 0): _page([_post(2, ct=20), _post(1, ct=10)])})
        calls = []

        def fake_post(url, payload, *, headers=None, timeout=None, transport=None):
            calls.append((url, payload, dict(headers or {}), timeout))
            return 200

        monitor = self.make_monitor(
            "alice=MS4wS",
            signer=signer,
            web=FakeWebClient(),
            jsonl=str(self.jsonl_path),
            webhook=URL_SECRET,
            webhook_headers={"Authorization": HEADER_SECRET, "X-Custom": "yes"},
            webhook_timeout=3.5,
        )
        with patch.object(self.mod, "_post_webhook", side_effect=fake_post), self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual([call[1]["aweme_id"] for call in calls], ["1", "2"])
        jsonl_events = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        for (url, payload, headers, timeout), jsonl_event in zip(calls, jsonl_events):
            self.assertEqual(url, URL_SECRET)
            self.assertEqual(payload, jsonl_event)
            self.assertEqual(headers, {"Authorization": HEADER_SECRET, "X-Custom": "yes"})
            self.assertEqual(timeout, 3.5)
            self.assertEqual(payload["event"], "new_post")
        log_text = "\n".join(captured.output)
        self.assertNotIn("HOOKSECRET", log_text)
        self.assertNotIn("HEADERSECRET", log_text)
        self.assertIn("new_posts=2", log_text)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], ["1", "2"])

    def test_post_webhook_http_contract_via_mock_transport(self) -> None:
        seen_requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append(request)
            return httpx.Response(204)

        status = self.mod._post_webhook(
            URL_SECRET,
            {"event": "new_post", "aweme_id": "1"},
            headers={"Authorization": HEADER_SECRET, "X-Trace": "t1"},
            timeout=2.5,
            transport=httpx.MockTransport(handler),
        )
        self.assertEqual(status, 204)
        self.assertEqual(len(seen_requests), 1)
        request = seen_requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.scheme, "https")
        self.assertEqual(request.url.host, "hooks.example.test")
        self.assertEqual(request.url.path, "/tiktok")
        self.assertTrue(request.headers["content-type"].startswith("application/json"))
        self.assertEqual(request.headers["authorization"], HEADER_SECRET)
        self.assertEqual(request.headers["x-trace"], "t1")
        self.assertIn("creator-monitor", request.headers["user-agent"])
        self.assertEqual(json.loads(request.content), {"event": "new_post", "aweme_id": "1"})

        for status_code in (302, 500):
            with self.subTest(status_code=status_code):
                transport = httpx.MockTransport(lambda request, code=status_code: httpx.Response(code))
                with self.assertRaises(self.mod.WebhookError) as ctx:
                    self.mod._post_webhook(URL_SECRET, {"a": 1}, headers={"Authorization": HEADER_SECRET}, transport=transport)
                message = str(ctx.exception)
                self.assertIn(f"HTTP {status_code}", message)
                self.assertNotIn("HOOKSECRET", message)
                self.assertNotIn("HEADERSECRET", message)

        def failing(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("failed http://user:pass@proxy.example:8080/?token=LEAK")

        with self.assertRaises(self.mod.WebhookError) as ctx:
            self.mod._post_webhook(URL_SECRET, {"a": 1}, transport=httpx.MockTransport(failing))
        message = str(ctx.exception)
        self.assertIn("ConnectError", message)
        for secret in ("LEAK", "user:pass", "HOOKSECRET", "proxy.example"):
            self.assertNotIn(secret, message)

    def test_webhook_url_and_header_validation(self) -> None:
        headers = self.mod.parse_webhook_headers(["Authorization: Bearer abc", "X-Test: a:b", "X-Empty:"])
        self.assertEqual(headers, {"Authorization": "Bearer abc", "X-Test": "a:b", "X-Empty": ""})
        self.assertEqual(self.mod.parse_webhook_headers(None), {})
        for raw in (["NoColon"], ["Bad Name: x"], ["X-Test: line\nbreak"], ["Bad\rName: x"], [": value"]):
            with self.subTest(headers=raw):
                with self.assertRaises(self.mod.ConfigError):
                    self.mod.parse_webhook_headers(raw)
        for url in ("", "ftp://example.test/hook", "https://", "/relative", "not-a-url"):
            with self.subTest(url=url):
                with self.assertRaises(self.mod.ConfigError):
                    self.mod.validate_webhook_url(url)
        for url in ("http://127.0.0.1:9/hook", "https://hooks.example.test/x?token=1"):
            with self.subTest(url=url):
                self.assertEqual(self.mod.validate_webhook_url(url), url)

    def test_webhook_failure_keeps_post_unseen_and_retries(self) -> None:
        signer = FakeSigner({("MS4wS", 0): _page([_post(1, ct=1)])})
        monitoring_kwargs = dict(
            jsonl=str(self.jsonl_path),
            webhook="https://hooks.example.test/hook",
        )
        monitor = self.make_monitor("alice=MS4wS", signer=signer, web=FakeWebClient(), **monitoring_kwargs)

        def fail(*args, **kwargs):
            raise self.mod.WebhookError("webhook returned HTTP 500")

        with patch.object(self.mod, "_post_webhook", side_effect=fail), self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 1)
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["1"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], [])
        self.assertEqual(state["creators"]["alice"]["last_checked_at"], FIXED_NOW)
        self.assertIsNone(state["creators"]["alice"]["last_error"])
        log_text = "\n".join(captured.output)
        self.assertIn("webhook delivery failed for 1", log_text)
        self.assertIn("HTTP 500", log_text)
        self.assertNotIn("hooks.example.test", log_text)

        retry_calls = []

        def succeed(url, payload, **kwargs):
            retry_calls.append((url, payload))
            return 204

        monitor2 = self.make_monitor(
            "alice=MS4wS",
            signer=FakeSigner({("MS4wS", 0): _page([_post(1, ct=1)])}),
            web=FakeWebClient(),
            **monitoring_kwargs,
        )
        with patch.object(self.mod, "_post_webhook", side_effect=succeed):
            self.assertEqual(monitor2.run_once(), 0)
        self.assertEqual([payload["aweme_id"] for _, payload in retry_calls], ["1"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], ["1"])
        # At-least-once: the JSONL line was already appended before the failed webhook.
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["1", "1"])

        # Once seen, the post is not delivered again.
        monitor3 = self.make_monitor(
            "alice=MS4wS",
            signer=FakeSigner({("MS4wS", 0): _page([_post(1, ct=1)])}),
            web=FakeWebClient(),
            **monitoring_kwargs,
        )
        with patch.object(self.mod, "_post_webhook", side_effect=AssertionError("must not be called")):
            self.assertEqual(monitor3.run_once(), 0)
        self.assertEqual(len(self.jsonl_path.read_text(encoding="utf-8").splitlines()), 2)

    def test_partial_webhook_failure_marks_only_delivered(self) -> None:
        signer = FakeSigner({("MS4wS", 0): _page([_post(2, ct=2), _post(1, ct=1)])})
        monitor = self.make_monitor(
            "alice=MS4wS", signer=signer, web=FakeWebClient(), jsonl=str(self.jsonl_path),
            webhook="https://hooks.example.test/hook",
        )
        delivered = []

        def flaky(url, payload, **kwargs):
            if payload["aweme_id"] == "2":
                raise self.mod.WebhookError("webhook returned HTTP 502")
            delivered.append(payload["aweme_id"])
            return 204

        with patch.object(self.mod, "_post_webhook", side_effect=flaky), self.assertLogs("creator_monitor", level="ERROR"):
            self.assertEqual(monitor.run_once(), 1)
        self.assertEqual(delivered, ["1"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], ["1"])
        lines = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in lines], ["1", "2"])

        retry = []
        monitor2 = self.make_monitor(
            "alice=MS4wS", signer=FakeSigner({("MS4wS", 0): _page([_post(2, ct=2), _post(1, ct=1)])}),
            web=FakeWebClient(), jsonl=str(self.jsonl_path), webhook="https://hooks.example.test/hook",
        )
        with patch.object(self.mod, "_post_webhook", side_effect=lambda url, payload, **kw: (retry.append(payload["aweme_id"]), 204)[1]):
            self.assertEqual(monitor2.run_once(), 0)
        self.assertEqual(retry, ["2"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], ["1", "2"])

    def test_jsonl_to_stdout_dash(self) -> None:
        signer = FakeSigner({("MS4wS", 0): _page([_post(1, ct=1)])})
        monitor = self.make_monitor("alice=MS4wS", signer=signer, web=FakeWebClient(), jsonl="-")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(monitor.run_once(), 0)
        lines = stdout.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        event = json.loads(lines[0])
        self.assertEqual(event["aweme_id"], "1")
        self.assertEqual(event["event"], "new_post")
        self.assertFalse(self.jsonl_path.exists())

    def test_jsonl_write_failure_skips_webhook_and_seen(self) -> None:
        signer = FakeSigner({("MS4wS", 0): _page([_post(1, ct=1)])})
        monitor = self.make_monitor(
            "alice=MS4wS", signer=signer, web=FakeWebClient(), jsonl=str(self.tmp),
            webhook="https://hooks.example.test/hook",
        )
        with patch.object(self.mod, "_post_webhook", side_effect=AssertionError("must not be called")), self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 1)
        log_text = "\n".join(captured.output)
        self.assertIn("JSONL write failed", log_text)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], [])
        self.assertIsNone(state["creators"]["alice"]["last_error"])

    def test_no_sinks_logs_new_posts_and_marks_seen(self) -> None:
        signer = FakeSigner({("MS4wS", 0): _page([_post(77, ct=7)])})
        monitor = self.make_monitor("alice=MS4wS", signer=signer, web=FakeWebClient())
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 0)
        log_text = "\n".join(captured.output)
        self.assertIn("new post 77", log_text)
        self.assertIn("new_posts=1 errors=0", log_text)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], ["77"])

    def test_state_save_failure_returns_one(self) -> None:
        blocker = self.tmp / "blocked"
        blocker.write_text("not a directory", encoding="utf-8")
        signer = FakeSigner({("MS4wS", 0): _page([_post(1, ct=1)])})
        monitor = self.make_monitor(
            "alice=MS4wS", signer=signer, web=FakeWebClient(),
            state_path=blocker / "state.json",
        )
        with self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 1)
        self.assertIn("cannot write state file", "\n".join(captured.output))


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------

class TestDryRun(MonitorTestBase):
    def test_dry_run_detects_without_writes(self) -> None:
        signer = FakeSigner({("MS4wS", 0): _page([_post(2, ct=2), _post(1, ct=1)])})
        monitor = self.make_monitor(
            "alice=MS4wS", signer=signer, web=FakeWebClient(), dry_run=True,
            jsonl=str(self.jsonl_path), webhook="https://hooks.example.test/hook",
        )
        with patch.object(self.mod, "_post_webhook", side_effect=AssertionError("webhook called during dry-run")), self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 0)
        self.assertEqual(len(signer.calls), 1)
        self.assertFalse(self.state_path.exists())
        self.assertFalse(self.jsonl_path.exists())
        log_text = "\n".join(captured.output)
        self.assertIn("new post 1 (dry-run)", log_text)
        self.assertIn("dry-run: would emit", log_text)
        would_emit = [line for line in captured.output if "dry-run: would emit" in line]
        self.assertEqual(len(would_emit), 2)
        self.assertIn('"aweme_id":"1"', would_emit[0])
        self.assertIn('"aweme_id":"2"', would_emit[1])
        self.assertIn("new_posts=2 errors=0 (dry-run)", log_text)

    def test_dry_run_keeps_existing_state_and_jsonl_unchanged(self) -> None:
        self.state_path.write_text(
            json.dumps({"version": 1, "creators": {"alice": {"seen": ["1"], "handle": "alice"}}}),
            encoding="utf-8",
        )
        self.jsonl_path.write_text("previous line\n", encoding="utf-8")
        state_before = self.state_path.read_bytes()
        jsonl_before = self.jsonl_path.read_bytes()
        signer = FakeSigner({("MS4wS", 0): _page([_post(1), _post(2, ct=2), _post(3, ct=3)])})
        monitor = self.make_monitor(
            "alice=MS4wS", signer=signer, web=FakeWebClient(), dry_run=True,
            jsonl=str(self.jsonl_path), webhook="https://hooks.example.test/hook",
        )
        with patch.object(self.mod, "_post_webhook", side_effect=AssertionError("webhook called during dry-run")), self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 0)
        self.assertEqual(self.state_path.read_bytes(), state_before)
        self.assertEqual(self.jsonl_path.read_bytes(), jsonl_before)
        would_emit = [line for line in captured.output if "dry-run: would emit" in line]
        self.assertEqual(len(would_emit), 2)
        self.assertIn('"aweme_id":"2"', would_emit[0])
        self.assertIn('"aweme_id":"3"', would_emit[1])
        self.assertEqual(monitor.state["creators"]["alice"]["seen"], ["1"])

    def test_dry_run_fetch_error_returns_one_without_writes(self) -> None:
        web = FakeWebClient(posts={"alice": None})
        monitor = self.make_monitor(
            "@alice", signer=None, web=web, dry_run=True,
            jsonl=str(self.jsonl_path), webhook="https://hooks.example.test/hook",
        )
        with patch.object(self.mod, "_post_webhook", side_effect=AssertionError("webhook called during dry-run")), self.assertLogs("creator_monitor", level="INFO") as captured:
            self.assertEqual(monitor.run_once(), 1)
        self.assertFalse(self.state_path.exists())
        self.assertFalse(self.jsonl_path.exists())
        self.assertIn("fetch failed", "\n".join(captured.output))


# ---------------------------------------------------------------------------
# CLI, backend construction and loop behaviour
# ---------------------------------------------------------------------------

class TestCLIAndLoop(MonitorTestBase):
    def test_build_backends_uses_env_defaults_and_flags(self) -> None:
        created = {}

        class DummySigner:
            def __init__(self, server, key):
                created["signer"] = (server, key)

        class DummyWeb:
            def __init__(self, **kwargs):
                created["web"] = kwargs

        with patch.object(self.mod, "RemoteSigner", DummySigner), patch.object(self.mod, "WebClient", DummyWeb):
            with patch.dict(os.environ, {**CLEAN_ENV, "TIKTOKFLOW_API_KEY": "sk_env", "TIKTOKFLOW_SIGNING_SERVER": "https://sign.env.test"}):
                signer, web = self.mod.build_backends(SimpleNamespace(backend="auto", api_key="", signing_server="", proxy=""))
                self.assertIsInstance(signer, DummySigner)
                self.assertIsInstance(web, DummyWeb)
                self.assertEqual(created["signer"], ("https://sign.env.test", "sk_env"))
                self.assertEqual(created["web"], {"proxy": None, "auto_geo": False})

                created.clear()
                signer, web = self.mod.build_backends(SimpleNamespace(
                    backend="signer", api_key="sk_flag", signing_server="https://sign.flag.test", proxy="http://127.0.0.1:18080"
                ))
                self.assertIsInstance(signer, DummySigner)
                self.assertEqual(created["signer"], ("https://sign.flag.test", "sk_flag"))
                self.assertEqual(created["web"], {"proxy": "http://127.0.0.1:18080", "auto_geo": False})

                created.clear()
                signer, web = self.mod.build_backends(SimpleNamespace(backend="web", api_key="sk_ignored", signing_server="", proxy=""))
                self.assertIsNone(signer)
                self.assertIsInstance(web, DummyWeb)
                self.assertNotIn("signer", created)

                created.clear()
                signer, web = self.mod.build_backends(SimpleNamespace(backend="auto", api_key="sk_flag", signing_server="", proxy=""))
                self.assertEqual(created["signer"], ("https://sign.env.test", "sk_flag"))

            with patch.dict(os.environ, {**CLEAN_ENV, "TIKTOKFLOW_SIGNING_SERVER": ""}):
                created.clear()
                signer, web = self.mod.build_backends(SimpleNamespace(backend="auto", api_key="", signing_server="", proxy=""))
                self.assertIsNone(signer)
                self.assertIsInstance(web, DummyWeb)
                with self.assertRaises(self.mod.ConfigError):
                    self.mod.build_backends(SimpleNamespace(backend="signer", api_key="", signing_server="", proxy=""))
                signer, web = self.mod.build_backends(SimpleNamespace(backend="auto", api_key="sk_flag", signing_server="", proxy=""))
                self.assertEqual(created["signer"], (self.mod.DEFAULT_SIGNING_SERVER, "sk_flag"))

    def test_main_once_end_to_end(self) -> None:
        signer = FakeSigner({
            ("MS4wAlice", 0): _page([_post(11, ct=11, author="alice")]),
            ("MS4wBob", 0): _page([_post(22, ct=22, author="bob")]),
        })
        web = FakeWebClient(profiles={"alice": {"user": {"sec_uid": "MS4wAlice"}}})
        calls = []

        def fake_post(url, payload, **kwargs):
            calls.append((url, payload, kwargs))
            return 204

        argv = [
            "--once",
            "--state", str(self.state_path),
            "--jsonl", str(self.jsonl_path),
            "--webhook", URL_SECRET,
            "--webhook-header", f"Authorization: {HEADER_SECRET}",
            "--count", "5",
            "--pages", "2",
            "@alice",
            "bob=MS4wBob",
        ]
        with patch.object(self.mod, "_post_webhook", side_effect=fake_post), self.assertLogs("creator_monitor", level="INFO") as captured:
            rc = self.run_main(argv, signer=signer, web=web)
        self.assertEqual(rc, 0)
        self.assertEqual(signer.calls, [("MS4wAlice", 0, 5), ("MS4wBob", 0, 5)])
        self.assertEqual(web.profile_calls, ["alice"])
        self.assertEqual(web.post_calls, [])
        self.assertEqual([payload["aweme_id"] for _, payload, _ in calls], ["11", "22"])
        for _, _, kwargs in calls:
            self.assertEqual(kwargs["headers"], {"Authorization": HEADER_SECRET})
            self.assertEqual(kwargs["timeout"], 10.0)
        jsonl_events = [json.loads(line) for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["aweme_id"] for event in jsonl_events], ["11", "22"])
        self.assertEqual([event["source"] for event in jsonl_events], ["signer", "signer"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["creators"]["alice"]["seen"], ["11"])
        self.assertEqual(state["creators"]["bob"]["seen"], ["22"])
        log_text = "\n".join(captured.output)
        self.assertIn("new_posts=2 errors=0", log_text)
        self.assertNotIn("HOOKSECRET", log_text)
        self.assertNotIn("HEADERSECRET", log_text)
        # The CLI path must not leak headers/URL into the state file either.
        raw_state = self.state_path.read_text(encoding="utf-8")
        self.assertNotIn("HOOKSECRET", raw_state)
        self.assertNotIn("HEADERSECRET", raw_state)

        # Second --once run: state is reused (including cached sec_user_id), nothing new.
        signer2 = FakeSigner({
            ("MS4wAlice", 0): _page([_post(11, ct=11, author="alice")]),
            ("MS4wBob", 0): _page([_post(22, ct=22, author="bob")]),
        })
        web2 = FakeWebClient()
        with patch.object(self.mod, "_post_webhook", side_effect=AssertionError("no new posts expected")), self.assertLogs("creator_monitor", level="INFO") as captured2:
            rc = self.run_main(argv, signer=signer2, web=web2)
        self.assertEqual(rc, 0)
        self.assertEqual(web2.profile_calls, [])
        self.assertEqual(len(calls), 2)
        self.assertIn("new_posts=0", "\n".join(captured2.output))

    def test_main_creators_file_and_jsonl_stdout(self) -> None:
        creators_file = self.tmp / "creators.txt"
        creators_file.write_text("# monitored\n\n@alice\n", encoding="utf-8")
        signer = FakeSigner({("MS4wAlice", 0): _page([_post(42, ct=42, author="alice")])})
        web = FakeWebClient(profiles={"alice": {"user": {"sec_uid": "MS4wAlice"}}})
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = self.run_main(
                ["--once", "--state", str(self.state_path), "--jsonl", "-", "--creators-file", str(creators_file)],
                signer=signer, web=web,
            )
        self.assertEqual(rc, 0)
        lines = stdout.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        event = json.loads(lines[0])
        self.assertEqual((event["aweme_id"], event["creator"], event["source"]), ("42", "@alice", "signer"))
        self.assertTrue(self.state_path.exists())

    def test_main_dry_run_cli_writes_nothing(self) -> None:
        signer = FakeSigner({("MS4wAlice", 0): _page([_post(5, ct=5)])})
        with patch.object(self.mod, "_post_webhook", side_effect=AssertionError("webhook called in dry-run")), self.assertLogs("creator_monitor", level="INFO") as captured:
            rc = self.run_main(
                [
                    "--once", "--dry-run",
                    "--state", str(self.state_path),
                    "--jsonl", str(self.jsonl_path),
                    "--webhook", "https://hooks.example.test/hook",
                    "alice=MS4wAlice",
                ],
                signer=signer, web=FakeWebClient(),
            )
        self.assertEqual(rc, 0)
        self.assertFalse(self.state_path.exists())
        self.assertFalse(self.jsonl_path.exists())
        log_text = "\n".join(captured.output)
        self.assertIn("dry-run: would emit", log_text)
        self.assertIn("new_posts=1 errors=0 (dry-run)", log_text)

    def test_main_loop_interrupt_returns_130_and_closes_resources(self) -> None:
        signer = FakeSigner({("MS4wAlice", 0): _page([_post(1, ct=1)])})
        web = FakeWebClient(profiles={"alice": {"user": {"sec_uid": "MS4wAlice"}}})
        with patch.dict(os.environ, CLEAN_ENV), patch.object(self.mod, "build_backends", return_value=(signer, web)), patch("time.sleep", side_effect=KeyboardInterrupt), self.assertLogs("creator_monitor", level="INFO") as captured:
            rc = self.mod.main(["--state", str(self.state_path), "@alice"])
        self.assertEqual(rc, 130)
        self.assertEqual(len(signer.calls), 1)
        self.assertTrue(signer.closed)
        self.assertTrue(web.closed)
        self.assertIn("interrupted", "\n".join(captured.output))
        self.assertTrue(self.state_path.exists())

    def test_monitor_run_sleeps_between_polls(self) -> None:
        signer = FakeSigner({("MS4wS", 0): _page([_post(1, ct=1)])})
        monitor = self.make_monitor("alice=MS4wS", signer=signer, web=FakeWebClient())
        sleeps = []

        def fake_sleep(interval):
            sleeps.append(interval)
            if len(sleeps) == 2:
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            monitor.run(interval=1.5, sleep=fake_sleep)
        self.assertEqual(sleeps, [1.5, 1.5])
        self.assertEqual(len(signer.calls), 2)

    def test_main_usage_and_config_errors(self) -> None:
        with patch.dict(os.environ, CLEAN_ENV), redirect_stderr(io.StringIO()):
            for argv in (
                ["--once"],
                ["--count", "0", "@alice"],
                ["--count", "51", "@alice"],
                ["--pages", "0", "@alice"],
                ["--interval", "0", "@alice"],
                ["--webhook-timeout", "0", "@alice"],
                ["--webhook", "ftp://example.test/hook", "@alice"],
            ):
                with self.subTest(argv=argv):
                    with self.assertRaises(SystemExit) as ctx:
                        self.mod.main(argv)
                    self.assertEqual(ctx.exception.code, 2)

        with patch.object(self.mod, "build_backends", side_effect=AssertionError("must not build backends")):
            with self.assertLogs("creator_monitor", level="ERROR") as captured:
                rc = self.run_main(["--once", "bad handle!"], patch_backends=False)
            self.assertEqual(rc, 2)
            self.assertIn("invalid TikTok handle", "\n".join(captured.output))
            with self.assertLogs("creator_monitor", level="ERROR") as captured:
                rc = self.run_main(["--once", "--webhook-header", "NoColon", "@alice"], patch_backends=False)
            self.assertEqual(rc, 2)
            self.assertIn("webhook-header", "\n".join(captured.output))
            with self.assertLogs("creator_monitor", level="ERROR") as captured:
                rc = self.run_main(["--once", "--creators-file", str(self.tmp / "missing.txt"), "@alice"], patch_backends=False)
            self.assertEqual(rc, 2)
            self.assertIn("cannot read creators file", "\n".join(captured.output))

        self.state_path.write_text("{not json", encoding="utf-8")
        signer = FakeSigner()
        web = FakeWebClient()
        with self.assertLogs("creator_monitor", level="ERROR") as captured:
            rc = self.run_main(["--once", "--state", str(self.state_path), "@alice"], signer=signer, web=web)
        self.assertEqual(rc, 2)
        self.assertIn("not valid JSON", "\n".join(captured.output))
        self.assertEqual(signer.calls, [])
        self.assertEqual(web.post_calls, [])

        with patch.object(self.mod, "RemoteSigner", side_effect=AssertionError("must not construct signer")), patch.object(self.mod, "WebClient", side_effect=AssertionError("must not construct web")), self.assertLogs("creator_monitor", level="ERROR") as captured:
            rc = self.run_main(["--once", "--backend", "signer", "alice=MS4wA"], env={}, patch_backends=False)
        self.assertEqual(rc, 2)
        self.assertIn("requires --api-key", "\n".join(captured.output))

        fake_web = FakeWebClient()
        with patch.object(self.mod, "WebClient", return_value=fake_web), patch.dict(os.environ, CLEAN_ENV), self.assertLogs("creator_monitor", level="ERROR") as captured:
            rc = self.mod.main(["--once", "--state", str(self.tmp / "s2.json"), "MS4wBareSec"])
        self.assertEqual(rc, 2)
        self.assertIn("no backend available", "\n".join(captured.output))
        self.assertEqual(fake_web.post_calls, [])

    def test_close_closes_resources_and_tolerates_errors(self) -> None:
        signer = FakeSigner()
        web = FakeWebClient()
        monitor = self.make_monitor("alice=MS4wS", signer=signer, web=web)
        monitor.close()
        self.assertTrue(signer.closed)
        self.assertTrue(web.closed)

        class BadCloser:
            def close(self):
                raise RuntimeError("close failed")

        monitor2 = self.make_monitor("alice=MS4wS", signer=BadCloser(), web=BadCloser())
        monitor2.close()  # must not raise


if __name__ == "__main__":
    unittest.main()
