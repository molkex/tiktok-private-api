"""Offline tests for examples/live_room_likes.py and the live.like API payload.

No real TikTok requests are made: API tests use mock transports, example tests use
fake clients/fleets and fake clocks/sleeps. No real credentials are used.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import inspect
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from tiktokflow import (
    AuthError,
    InvalidRequest,
    JsonAccountStore,
    QuotaExceededError,
    RateLimitError,
    ServerError,
    SessionBundle,
)
from tiktokflow.android import Device
from tiktokflow.api import AsyncLiveAPI, LiveAPI
from tiktokflow.core.telemetry import DomainSelection

ROOT = Path(__file__).resolve().parents[1]
SESSION_COOKIE_SECRET = "SESSION_SECRET_VALUE_DO_NOT_LOG"
API_KEY_SENTINEL = "test-dummy-key-not-real"
ROOM_ID = "7412345678901234567"


def _load_example(name: str):
    path = ROOT / "examples" / name
    spec = importlib.util.spec_from_file_location("example_" + name.replace(".py", ""), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mod = _load_example("live_room_likes.py")


# ---------------------------------------------------------------------------
# Fake live clients (duck-typed like AsyncAndroidClient / AsyncIOSClient)
# ---------------------------------------------------------------------------

class _FakeLiveAPI:
    def __init__(self, client: "_FakeClient") -> None:
        self._client = client

    async def like(self, room_id: str, *, count: int = 1, **kwargs: Any) -> dict[str, Any]:
        call: dict[str, Any] = {
            "kind": "like",
            "account_id": self._client.account_id,
            "room_id": room_id,
            "count": count,
        }
        if kwargs:
            call.update(kwargs)
        return await self._client.world.dispatch(call)


class _FakeClient:
    def __init__(self, world: "_FakeWorld", account_id: str) -> None:
        self.world = world
        self.account_id = account_id
        self.live = _FakeLiveAPI(self)


class _FakeWorld:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.handlers: dict[str, Any] = {}

    async def dispatch(self, call: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(call)
        handler = self.handlers.get("like")
        if handler is not None:
            result = handler(call)
            if inspect.isawaitable(result):
                return await result
            return result
        return {"status_code": 0}

    def likes(self, account_id: str | None = None) -> list[dict[str, Any]]:
        return [
            c for c in self.calls
            if c["kind"] == "like" and (account_id is None or c["account_id"] == account_id)
        ]

    def clients(self, account_ids: list[str]) -> dict[str, _FakeClient]:
        return {aid: _FakeClient(self, aid) for aid in account_ids}


class _FakeFleet:
    def __init__(self, world: _FakeWorld, store: Any) -> None:
        self.world = world
        self.ids = [str(aid) for aid in store.list_ids()]
        self.clients = {aid: _FakeClient(world, aid) for aid in self.ids}
        self.closed = False

    async def load_all(self) -> list[str]:
        return list(self.ids)

    def get(self, account_id: str) -> Any:
        if account_id not in self.clients:
            raise KeyError(account_id)
        return self.clients[account_id]

    async def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_accounts(path: Path, account_ids: list[str]) -> JsonAccountStore:
    store = JsonAccountStore(path)
    for aid in account_ids:
        store.save(
            aid,
            SessionBundle(cookies={"sessionid": f"{SESSION_COOKIE_SECRET}_{aid}"}),
        )
    return store


def _no_env() -> Any:
    return patch.dict(
        os.environ,
        {
            "TIKTOKFLOW_API_KEY": "",
            "TIKTOKFLOW_PROXIES": "",
            "TIKTOKFLOW_PROXY": "",
            "TIKTOKFLOW_SESSION": "",
            "TIKTOKFLOW_SIGNING_SERVER": "",
        },
    )


def _fake_clock_sleep(start: float = 100.0) -> tuple[dict[str, Any], Any, Any]:
    state: dict[str, Any] = {"now": float(start), "sleeps": []}

    def clock() -> float:
        return state["now"]

    async def sleep(delay: float) -> None:
        state["sleeps"].append(round(float(delay), 6))
        state["now"] += float(delay)

    return state, clock, sleep


# ---------------------------------------------------------------------------
# live.like API payload (sync + async)
# ---------------------------------------------------------------------------

class TestLiveLikeAPI(unittest.IsolatedAsyncioTestCase):
    def _sync_transport(self) -> MagicMock:
        transport = MagicMock()
        transport.device = Device()
        transport.device.domain_selection = DomainSelection(
            webcast="https://webcast19-normal-c-alisg.tiktokv.com"
        )
        transport.post = MagicMock(return_value={"status_code": 0})
        return transport

    def _async_transport(self) -> MagicMock:
        transport = MagicMock()
        transport.device = Device()
        transport.device.domain_selection = DomainSelection(
            webcast="https://webcast19-normal-c-alisg.tiktokv.com"
        )
        transport.post = AsyncMock(return_value={"status_code": 0})
        return transport

    def test_sync_like_posts_room_and_count_to_webcast_host(self) -> None:
        transport = self._sync_transport()
        api = LiveAPI(transport)
        result = api.like(ROOM_ID)
        self.assertEqual(result, {"status_code": 0})
        args, kwargs = transport.post.call_args
        self.assertEqual(args[0], "https://webcast19-normal-c-alisg.tiktokv.com/webcast/room/like/")
        self.assertEqual(kwargs["data"], {"room_id": ROOM_ID, "count": 1})
        self.assertNotIn("anchor_id", kwargs["data"])
        self.assertTrue(kwargs["full_sign"])

    def test_sync_like_forwards_optional_count_and_anchor_id(self) -> None:
        transport = self._sync_transport()
        LiveAPI(transport).like(ROOM_ID, count=3, anchor_id="999")
        _args, kwargs = transport.post.call_args
        self.assertEqual(kwargs["data"], {"room_id": ROOM_ID, "count": 3, "anchor_id": "999"})
        self.assertTrue(kwargs["full_sign"])
        transport.post.reset_mock()
        LiveAPI(transport).like(ROOM_ID, count=2, anchor_id="")
        _args, kwargs = transport.post.call_args
        self.assertEqual(kwargs["data"], {"room_id": ROOM_ID, "count": 2})

    async def test_async_like_posts_room_and_count_to_webcast_host(self) -> None:
        transport = self._async_transport()
        api = AsyncLiveAPI(transport)
        result = await api.like(ROOM_ID)
        self.assertEqual(result, {"status_code": 0})
        args, kwargs = transport.post.call_args
        self.assertEqual(args[0], "https://webcast19-normal-c-alisg.tiktokv.com/webcast/room/like/")
        self.assertEqual(kwargs["data"], {"room_id": ROOM_ID, "count": 1})
        self.assertNotIn("anchor_id", kwargs["data"])
        self.assertTrue(kwargs["full_sign"])

    async def test_async_like_forwards_optional_count_and_anchor_id(self) -> None:
        transport = self._async_transport()
        await AsyncLiveAPI(transport).like(ROOM_ID, count=4, anchor_id="999")
        _args, kwargs = transport.post.call_args
        self.assertEqual(kwargs["data"], {"room_id": ROOM_ID, "count": 4, "anchor_id": "999"})
        self.assertTrue(kwargs["full_sign"])
        transport.post.reset_mock()
        await AsyncLiveAPI(transport).like(ROOM_ID, count=4, anchor_id="")
        _args, kwargs = transport.post.call_args
        self.assertEqual(kwargs["data"], {"room_id": ROOM_ID, "count": 4})

    def test_default_webcast_host_when_device_has_no_override(self) -> None:
        transport = MagicMock()
        transport.device = Device()
        transport.device.domain_selection = None
        transport.post = MagicMock(return_value={"status_code": 0})
        LiveAPI(transport).like(ROOM_ID, count=2)
        args, kwargs = transport.post.call_args
        self.assertEqual(args[0], "https://webcast16-normal-c-useast2a.tiktokv.com/webcast/room/like/")
        self.assertEqual(kwargs["data"], {"room_id": ROOM_ID, "count": 2})


# ---------------------------------------------------------------------------
# Session loading
# ---------------------------------------------------------------------------

class TestSessionLoading(unittest.TestCase):
    def _args(self, argv: list[str]) -> Any:
        return mod.build_parser().parse_args(argv)

    def test_accounts_store_sessions_file_and_inline_order_and_labels(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, ["acc1", "acc2"])
            specs_file = root / "sessions.txt"
            specs_file.write_text("# comment\nRAW_FILE_SECRET\n\n", encoding="utf-8")
            with _no_env():
                entries = mod.load_sessions(self._args([
                    "--accounts", str(accounts),
                    "--sessions-file", str(specs_file),
                    "--session", "RAW_INLINE_SECRET",
                    "--session", "sessionid=COOKIE_SECRET_VALUE",
                ]))
            self.assertEqual([label for label, _ in entries], ["acc1", "acc2", "session-1", "session-2", "session-3"])
            self.assertEqual(entries[0][1].cookies["sessionid"], f"{SESSION_COOKIE_SECRET}_acc1")
            self.assertEqual(entries[2][1].cookies["sessionid"], "RAW_FILE_SECRET")
            self.assertEqual(entries[3][1].cookies["sessionid"], "RAW_INLINE_SECRET")
            self.assertEqual(entries[4][1].cookies["sessionid"], "COOKIE_SECRET_VALUE")
            selected = mod.select_sessions(entries, 3)
            self.assertEqual([label for label, _ in selected], ["acc1", "acc2", "session-1"])
            self.assertEqual(mod.select_sessions(entries, 0), entries)

    def test_inline_label_does_not_collide_with_account_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, ["session-1"])
            with _no_env():
                entries = mod.load_sessions(self._args([
                    "--accounts", str(accounts), "--session", "RAW_INLINE_SECRET",
                ]))
            self.assertEqual([label for label, _ in entries], ["session-1", "session-1-2"])

    def test_env_session_is_used_when_no_source_is_given(self) -> None:
        with tempfile.TemporaryDirectory() as td, contextlib.chdir(td), patch.dict(
            os.environ, {"TIKTOKFLOW_SESSION": "RAW_ENV_SECRET", "TIKTOKFLOW_API_KEY": ""}
        ):
            entries = mod.load_sessions(self._args([]))
        self.assertEqual([label for label, _ in entries], ["session-1"])
        self.assertEqual(entries[0][1].cookies["sessionid"], "RAW_ENV_SECRET")

    def test_default_accounts_file_is_used_when_no_source_is_given(self) -> None:
        with tempfile.TemporaryDirectory() as td, contextlib.chdir(td), patch.dict(
            os.environ, {"TIKTOKFLOW_SESSION": "", "TIKTOKFLOW_API_KEY": ""}
        ):
            _write_accounts(Path(td) / "accounts.json", ["acc1"])
            entries = mod.load_sessions(self._args([]))
        self.assertEqual([label for label, _ in entries], ["acc1"])

    def test_broken_sessions_file_raises(self) -> None:
        with _no_env(), tempfile.TemporaryDirectory() as td:
            with self.assertRaises(OSError):
                mod.load_sessions(self._args(["--sessions-file", str(Path(td) / "missing.txt")]))


# ---------------------------------------------------------------------------
# Dry run / CLI validation
# ---------------------------------------------------------------------------

class TestDryRunAndValidation(unittest.TestCase):
    def test_parser_defaults_are_safe(self) -> None:
        args = mod.build_parser().parse_args([])
        self.assertFalse(args.apply)
        self.assertFalse(args.dry_run)
        self.assertEqual(args.likes_per_session, 10)
        self.assertEqual(args.count, 1)
        self.assertEqual(args.pacing, 2.0)
        self.assertEqual(args.jitter, 0.3)
        self.assertEqual(args.duration, 0.0)
        self.assertEqual(args.sessions, 0)
        self.assertEqual(args.retries, 2)
        self.assertEqual(args.backoff, 2.0)
        self.assertEqual(args.max_backoff, 60.0)

    def test_dry_run_is_default_offline_and_prints_plan_without_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1", "acc2", "acc3"])
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("dry run must not build clients")
            ), self.assertLogs("live_room_likes", level="INFO") as logs:
                rc = mod.main([
                    "--accounts", str(accounts), "--room-id", ROOM_ID,
                    "--likes-per-session", "4", "--count", "2",
                    "--pacing", "1.5", "--jitter", "0.25", "--seed", "7",
                ])
            text = "\n".join(logs.output)
            self.assertEqual(rc, 0)
            self.assertIn("Dry run: no clients built and no like requests sent", text)
            self.assertIn(f"Room: room_id={ROOM_ID} anchor_id=(not sent)", text)
            self.assertIn("Sessions: 3 selected from accounts=", text)
            self.assertIn("DRY-RUN acc1: requests=4 count=2 likes_max=8 pacing=1.5s jitter=0.25", text)
            self.assertIn("DRY-RUN acc3: requests=4 count=2 likes_max=8", text)
            self.assertIn("total requests=12 likes_max=24", text)
            self.assertNotIn(SESSION_COOKIE_SECRET, text)

    def test_dry_run_honors_sessions_limit_and_anchor_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1", "acc2", "acc3"])
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("dry run must not build clients")
            ), self.assertLogs("live_room_likes", level="INFO") as logs:
                rc = mod.main([
                    "--accounts", str(accounts), "--room-id", ROOM_ID,
                    "--sessions", "2", "--anchor-id", "999", "--dry-run",
                ])
            text = "\n".join(logs.output)
            self.assertEqual(rc, 0)
            self.assertIn("anchor_id=999", text)
            self.assertIn("Sessions: 2 selected", text)
            self.assertIn("DRY-RUN acc1:", text)
            self.assertIn("DRY-RUN acc2:", text)
            self.assertNotIn("DRY-RUN acc3:", text)
            self.assertIn("total requests=20 likes_max=20", text)

    def test_dry_run_with_inline_sessions_never_logs_values(self) -> None:
        with tempfile.TemporaryDirectory() as td, contextlib.chdir(td), _no_env(), patch.object(
            mod, "build_fleet", side_effect=AssertionError("dry run must not build clients")
        ), self.assertLogs("live_room_likes", level="INFO") as logs:
            rc = mod.main([
                "--room-id", ROOM_ID,
                "--session", "RAW_SESSION_SECRET_ONE",
                "--session", "sessionid=COOKIE_SECRET_VALUE",
                "--dry-run",
            ])
        text = "\n".join(logs.output)
        self.assertEqual(rc, 0)
        self.assertIn("Sessions: 2 selected from inline-sessions=2", text)
        self.assertIn("DRY-RUN session-1:", text)
        self.assertIn("DRY-RUN session-2:", text)
        self.assertNotIn("RAW_SESSION_SECRET_ONE", text)
        self.assertNotIn("COOKIE_SECRET_VALUE", text)

    def test_dry_run_default_accounts_json_in_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as td, contextlib.chdir(td), _no_env(), patch.object(
            mod, "build_fleet", side_effect=AssertionError("dry run must not build clients")
        ), self.assertLogs("live_room_likes", level="INFO") as logs:
            _write_accounts(Path(td) / "accounts.json", ["acc1"])
            rc = mod.main(["--room-id", ROOM_ID, "--dry-run"])
        text = "\n".join(logs.output)
        self.assertEqual(rc, 0)
        self.assertIn("accounts=accounts.json (default)", text)
        self.assertIn("DRY-RUN acc1:", text)

    def test_dry_run_env_session_is_used_and_not_logged(self) -> None:
        with tempfile.TemporaryDirectory() as td, contextlib.chdir(td), patch.dict(
            os.environ,
            {"TIKTOKFLOW_SESSION": "RAW_ENV_SECRET", "TIKTOKFLOW_API_KEY": "", "TIKTOKFLOW_PROXIES": "", "TIKTOKFLOW_PROXY": ""},
        ), patch.object(
            mod, "build_fleet", side_effect=AssertionError("dry run must not build clients")
        ), self.assertLogs("live_room_likes", level="INFO") as logs:
            rc = mod.main(["--room-id", ROOM_ID, "--dry-run"])
        text = "\n".join(logs.output)
        self.assertEqual(rc, 0)
        self.assertIn("inline-sessions=1 (TIKTOKFLOW_SESSION)", text)
        self.assertIn("DRY-RUN session-1:", text)
        self.assertNotIn("RAW_ENV_SECRET", text)

    def test_apply_and_dry_run_are_mutually_exclusive(self) -> None:
        with _no_env(), self.assertLogs("live_room_likes", level="ERROR") as logs:
            rc = mod.main(["--room-id", ROOM_ID, "--apply", "--dry-run"])
        self.assertEqual(rc, 2)
        self.assertIn("mutually exclusive", "\n".join(logs.output))

    def test_missing_room_id_returns_2(self) -> None:
        with _no_env(), self.assertLogs("live_room_likes", level="ERROR") as logs:
            rc = mod.main(["--dry-run"])
        self.assertEqual(rc, 2)
        self.assertIn("--room-id is required", "\n".join(logs.output))

    def test_invalid_options_return_2(self) -> None:
        base = ["--room-id", ROOM_ID, "--dry-run"]
        bad_flags = [
            ["--sessions", "-1"],
            ["--likes-per-session", "0"],
            ["--count", "0"],
            ["--pacing", "-0.1"],
            ["--jitter", "1.5"],
            ["--duration", "-1"],
            ["--retries", "-1"],
            ["--backoff", "-1"],
            ["--max-backoff", "-1"],
            ["--timeout", "0"],
            ["--pacing", "nan"],
        ]
        for flags in bad_flags:
            with self.subTest(flags=flags), _no_env(), self.assertLogs("live_room_likes", level="ERROR"):
                self.assertEqual(mod.main(base + flags), 2)

    def test_no_sessions_returns_2(self) -> None:
        with tempfile.TemporaryDirectory() as td, contextlib.chdir(td), _no_env(), self.assertLogs(
            "live_room_likes", level="ERROR"
        ) as logs:
            rc = mod.main(["--room-id", ROOM_ID, "--accounts", str(Path(td) / "missing.json"), "--dry-run"])
        self.assertEqual(rc, 2)
        self.assertIn("No sessions selected", "\n".join(logs.output))

    def test_broken_sessions_file_returns_2(self) -> None:
        with tempfile.TemporaryDirectory() as td, _no_env(), self.assertLogs(
            "live_room_likes", level="ERROR"
        ) as logs:
            rc = mod.main([
                "--room-id", ROOM_ID, "--sessions-file", str(Path(td) / "missing.txt"), "--dry-run",
            ])
        self.assertEqual(rc, 2)
        self.assertIn("Could not load sessions", "\n".join(logs.output))

    def test_missing_api_key_on_apply_returns_2(self) -> None:
        with tempfile.TemporaryDirectory() as td, _no_env(), patch.object(
            mod, "build_fleet", side_effect=AssertionError("must not build fleet without a key")
        ), self.assertLogs("live_room_likes", level="ERROR") as logs:
            rc = mod.main([
                "--room-id", ROOM_ID, "--session", "RAW_SESSION_SECRET", "--apply",
            ])
        self.assertEqual(rc, 2)
        self.assertIn("Missing API key", "\n".join(logs.output))


# ---------------------------------------------------------------------------
# Apply via CLI with fake fleet
# ---------------------------------------------------------------------------

class TestApplyCLI(unittest.TestCase):
    def _run_apply(self, argv: list[str], world: _FakeWorld):
        fleet_holder: dict[str, _FakeFleet] = {}
        captured: dict[str, Any] = {}

        def fake_build(store: Any, **kwargs: Any) -> _FakeFleet:
            captured.update(kwargs)
            fleet = _FakeFleet(world, store)
            fleet_holder["fleet"] = fleet
            return fleet

        with _no_env(), patch.object(mod, "build_fleet", side_effect=fake_build), self.assertLogs(
            "live_room_likes", level="INFO"
        ) as logs:
            rc = mod.main(argv)
        return rc, "\n".join(logs.output), captured, fleet_holder.get("fleet")

    def test_apply_distributes_requests_across_sessions_with_count(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1", "acc2", "acc3"])
            world = _FakeWorld()
            rc, text, captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--room-id", ROOM_ID, "--apply",
                    "--api-key", API_KEY_SENTINEL, "--likes-per-session", "2",
                    "--count", "3", "--pacing", "0", "--jitter", "0", "--retries", "0",
                ],
                world,
            )
            self.assertEqual(rc, 0)
            self.assertIsNotNone(fleet)
            self.assertTrue(fleet.closed)
            for aid in ("acc1", "acc2", "acc3"):
                calls = world.likes(aid)
                self.assertEqual(len(calls), 2, aid)
                self.assertTrue(all(c["room_id"] == ROOM_ID for c in calls))
                self.assertTrue(all(c["count"] == 3 for c in calls))
                self.assertTrue(all("anchor_id" not in c for c in calls))
            self.assertEqual(len(world.likes()), 6)
            self.assertIn("sessions=3 ok=3 with_errors=0", text)
            self.assertIn("requests planned=6 ok=6 failed=0 skipped=0; likes_acknowledged=18", text)
            self.assertNotIn(SESSION_COOKIE_SECRET, text)
            self.assertNotIn(API_KEY_SENTINEL, text)
            self.assertEqual(captured.get("api_key"), API_KEY_SENTINEL)
            self.assertEqual(captured.get("platform"), "android")

    def test_apply_forwards_anchor_id_only_when_supplied(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1"])
            base = [
                "--accounts", str(accounts), "--room-id", ROOM_ID, "--apply",
                "--api-key", API_KEY_SENTINEL, "--likes-per-session", "1",
                "--pacing", "0", "--jitter", "0", "--retries", "0",
            ]
            world = _FakeWorld()
            rc, _text, _captured, fleet = self._run_apply(base + ["--anchor-id", "999"], world)
            self.assertEqual(rc, 0)
            self.assertTrue(fleet.closed)
            self.assertEqual(world.likes("acc1")[0]["anchor_id"], "999")
            world = _FakeWorld()
            rc, _text, _captured, _fleet = self._run_apply(base, world)
            self.assertEqual(rc, 0)
            self.assertNotIn("anchor_id", world.likes("acc1")[0])

    def test_apply_forwards_proxies_and_redacts_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1"])
            world = _FakeWorld()
            proxy_url = "socks5h://alice:hunter2@proxy.example:1080"
            rc, text, captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--room-id", ROOM_ID, "--apply",
                    "--api-key", API_KEY_SENTINEL, "--likes-per-session", "1",
                    "--pacing", "0", "--jitter", "0", "--retries", "0",
                    "--proxy", proxy_url,
                ],
                world,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(fleet.closed)
            self.assertEqual(captured.get("proxies"), [proxy_url])
            self.assertIn("proxies=1 proxy(ies) [socks5h]", text)
            self.assertNotIn("hunter2", text)
            self.assertNotIn("alice:", text)
            self.assertNotIn(proxy_url, text)

    def test_rate_limit_retried_then_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1"])
            world = _FakeWorld()
            attempts = {"n": 0}

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise RateLimitError("slow down", retry_after=1.0, http_status=429)
                return {"status_code": 0}

            world.handlers["like"] = handler
            rc, text, _captured, _fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--room-id", ROOM_ID, "--apply",
                    "--api-key", API_KEY_SENTINEL, "--likes-per-session", "1",
                    "--count", "2", "--pacing", "0", "--jitter", "0",
                    "--retries", "2", "--backoff", "0", "--max-backoff", "0",
                ],
                world,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(len(world.likes("acc1")), 2)
            self.assertIn("requests planned=1 ok=1 failed=0 skipped=0; likes_acknowledged=2", text)

    def test_auth_error_is_isolated_per_session_and_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1", "acc2"])
            world = _FakeWorld()
            leaked = "LEAKED_SESSION_TOKEN_ABC"

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                if call["account_id"] == "acc1":
                    raise AuthError(f"login expired sessionid={leaked}", http_status=401)
                return {"status_code": 0}

            world.handlers["like"] = handler
            rc, text, _captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--room-id", ROOM_ID, "--apply",
                    "--api-key", API_KEY_SENTINEL, "--likes-per-session", "2",
                    "--pacing", "0", "--jitter", "0", "--retries", "0",
                ],
                world,
            )
            self.assertEqual(rc, 1)
            self.assertTrue(fleet.closed)
            self.assertEqual(len(world.likes("acc1")), 1, "auth failure must stop that session")
            self.assertEqual(len(world.likes("acc2")), 2, "healthy session must continue")
            self.assertIn("sessions=2 ok=1 with_errors=1", text)
            self.assertIn("requests planned=4 ok=2 failed=1 skipped=1", text)
            self.assertIn("Session acc1: stop_reason=auth", text)
            self.assertNotIn(leaked, text)
            self.assertIn("***", text)

    def test_exhausted_server_error_is_isolated_and_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1", "acc2"])
            world = _FakeWorld()
            leaked = "LEAKED_SESSION_TOKEN_ABC"

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                if call["account_id"] == "acc1":
                    raise ServerError(
                        f"upstream failed for sessionid={leaked} proxy http://alice:hunter2@proxy.example:8080",
                        http_status=503,
                    )
                return {"status_code": 0}

            world.handlers["like"] = handler
            rc, text, _captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--room-id", ROOM_ID, "--apply",
                    "--api-key", API_KEY_SENTINEL, "--likes-per-session", "1",
                    "--pacing", "0", "--jitter", "0", "--retries", "2",
                    "--backoff", "0", "--max-backoff", "0",
                ],
                world,
            )
            self.assertEqual(rc, 1)
            self.assertTrue(fleet.closed)
            self.assertEqual(len(world.likes("acc1")), 3)
            self.assertEqual(len(world.likes("acc2")), 1)
            self.assertIn("Session acc1: stop_reason=server_error", text)
            self.assertIn("requests planned=2 ok=1 failed=1 skipped=0", text)
            self.assertNotIn(leaked, text)
            self.assertNotIn("hunter2", text)
            self.assertIn("***", text)

    def test_quota_exhausted_aborts_with_exit_4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1", "acc2"])
            world = _FakeWorld()

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                if call["account_id"] == "acc1":
                    raise QuotaExceededError(
                        "monthly quota exceeded", plan="free", limit=2500, remaining=0,
                        reset_at="2027-01-01T00:00:00Z", upgrade_url="https://example.test/upgrade",
                    )
                return {"status_code": 0}

            world.handlers["like"] = handler
            rc, text, _captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--room-id", ROOM_ID, "--apply",
                    "--api-key", API_KEY_SENTINEL, "--likes-per-session", "1",
                    "--pacing", "0", "--jitter", "0", "--retries", "5",
                ],
                world,
            )
            self.assertEqual(rc, 4)
            self.assertTrue(fleet.closed)
            self.assertIn("Signing quota exhausted; run aborted", text)
            self.assertIn("remaining=0", text)
            self.assertEqual(len(world.likes("acc1")), 1)

    def test_nonzero_status_code_fails_request_without_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, ["acc1"])
            world = _FakeWorld()

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                return {"status_code": 30001, "status_msg": "room is not live"}

            world.handlers["like"] = handler
            rc, text, _captured, _fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--room-id", ROOM_ID, "--apply",
                    "--api-key", API_KEY_SENTINEL, "--likes-per-session", "2",
                    "--pacing", "0", "--jitter", "0", "--retries", "2",
                    "--backoff", "0", "--max-backoff", "0",
                ],
                world,
            )
            self.assertEqual(rc, 1)
            self.assertEqual(len(world.likes("acc1")), 1)
            self.assertIn("stop_reason=error", text)
            self.assertIn("room is not live", text)
            self.assertIn("requests planned=2 ok=0 failed=1 skipped=1", text)


# ---------------------------------------------------------------------------
# run_likes: pacing, jitter, duration, retries, isolation
# ---------------------------------------------------------------------------

class TestRunLikes(unittest.IsolatedAsyncioTestCase):
    async def test_pacing_zero_sends_all_requests_without_sleeping(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1", "acc2"])
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=5, pacing=0.0, jitter=0.0,
            sleep=fake_sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.requests_ok, 10)
        self.assertEqual(report.likes_acknowledged, 10)
        self.assertEqual(sleeps, [])
        self.assertEqual(len(world.likes("acc1")), 5)
        self.assertEqual(len(world.likes("acc2")), 5)

    async def test_pacing_jitter_is_seeded_and_deterministic(self) -> None:
        async def run(seed: int) -> list[float]:
            world = _FakeWorld()
            clients = world.clients(["acc1", "acc2"])
            state, clock, sleep = _fake_clock_sleep(start=10.0)
            report = await mod.run_likes(
                clients, room_id=ROOM_ID, likes_per_session=4, count=2,
                pacing=2.0, jitter=0.5, clock=clock, sleep=sleep,
                rng=random.Random(seed),
            )
            self.assertTrue(report.ok)
            self.assertEqual(report.requests_ok, 8)
            self.assertEqual(report.likes_acknowledged, 16)
            self.assertEqual(len(world.likes("acc1")), 4)
            self.assertEqual(len(world.likes("acc2")), 4)
            return state["sleeps"]

        first = await run(1234)
        second = await run(1234)
        other = await run(99)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 6, "3 gaps per session across 2 sessions")
        for gap in first:
            self.assertGreaterEqual(gap, 2.0)
            self.assertLessEqual(gap, 3.0)
        self.assertNotEqual(first, other)

    async def test_duration_caps_requests_per_session_with_fake_clock(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1"])
        state, clock, sleep = _fake_clock_sleep(start=100.0)
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=10, count=2,
            pacing=2.0, jitter=0.0, duration=5.0, clock=clock, sleep=sleep,
        )
        result = report.results["acc1"]
        self.assertFalse(report.ok)
        self.assertEqual(result.stop_reason, "duration")
        self.assertEqual(result.requests_ok, 3)
        self.assertEqual(result.requests_failed, 0)
        self.assertEqual(result.skipped, 7)
        self.assertEqual(result.likes_acknowledged, 6)
        self.assertEqual(state["sleeps"], [2.0, 2.0])
        self.assertEqual(state["now"], 104.0)
        self.assertEqual(report.requests_ok, 3)
        self.assertEqual(report.skipped, 7)

    async def test_duration_zero_means_unlimited(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1"])
        state, clock, sleep = _fake_clock_sleep(start=0.0)
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=3, pacing=1.0, jitter=0.0,
            duration=0.0, clock=clock, sleep=sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.requests_ok, 3)
        self.assertEqual(state["sleeps"], [1.0, 1.0])

    async def test_retry_on_rate_limit_honors_retry_after_then_succeeds(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1"])
        attempts = {"n": 0}

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RateLimitError("slow down", retry_after=1.5, http_status=429)
            return {"status_code": 0}

        world.handlers["like"] = handler
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=1, pacing=0.0,
            retries=2, backoff_s=0.5, max_backoff_s=10.0, clock=clock, sleep=sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(attempts["n"], 2)
        self.assertEqual(state["sleeps"], [1.5])
        self.assertEqual(report.requests_ok, 1)
        self.assertEqual(report.requests_failed, 0)

    async def test_server_error_retries_with_exponential_backoff(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1"])
        attempts = {"n": 0}

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise ServerError("upstream unavailable", http_status=503)
            return {"status_code": 0}

        world.handlers["like"] = handler
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=1, pacing=0.0,
            retries=2, backoff_s=1.0, max_backoff_s=10.0, clock=clock, sleep=sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(state["sleeps"], [1.0, 2.0])

    async def test_rate_limit_exhaustion_stops_only_that_session(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1", "acc2"])

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            if call["account_id"] == "acc1":
                raise RateLimitError("slow down", http_status=429)
            return {"status_code": 0}

        world.handlers["like"] = handler
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=2, pacing=0.0,
            retries=1, backoff_s=0.5, max_backoff_s=10.0, clock=clock, sleep=sleep,
        )
        self.assertFalse(report.ok)
        self.assertIsNone(report.abort)
        acc1 = report.results["acc1"]
        acc2 = report.results["acc2"]
        self.assertEqual(acc1.stop_reason, "rate_limited")
        self.assertEqual(acc1.requests_failed, 1)
        self.assertEqual(acc1.skipped, 1)
        self.assertIn("RateLimitError", acc1.error or "")
        self.assertTrue(acc2.ok)
        self.assertEqual(acc2.requests_ok, 2)
        self.assertEqual(len(world.likes("acc1")), 2)
        self.assertEqual(len(world.likes("acc2")), 2)
        self.assertEqual(state["sleeps"], [0.5])
        self.assertEqual((report.requests_ok, report.requests_failed, report.skipped), (2, 1, 1))

    async def test_auth_error_stops_only_that_session(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1", "acc2"])
        leaked = "LEAKED_SESSION_TOKEN_ABC"

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            if call["account_id"] == "acc1":
                raise AuthError(f"login expired sessionid={leaked}", http_status=401)
            return {"status_code": 0}

        world.handlers["like"] = handler
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=2, pacing=0.0, retries=0,
        )
        self.assertFalse(report.ok)
        self.assertIsNone(report.abort)
        acc1 = report.results["acc1"]
        self.assertEqual(acc1.stop_reason, "auth")
        self.assertEqual(acc1.requests_failed, 1)
        self.assertEqual(acc1.skipped, 1)
        self.assertNotIn(leaked, acc1.error or "")
        self.assertIn("***", acc1.error or "")
        self.assertEqual(report.results["acc2"].requests_ok, 2)
        self.assertEqual(len(world.likes("acc1")), 1)

    async def test_quota_exhausted_aborts_all_sessions(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1", "acc2"])

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            if call["account_id"] == "acc1":
                raise QuotaExceededError("monthly quota exceeded", plan="free", limit=2500, remaining=0)
            return {"status_code": 0}

        world.handlers["like"] = handler
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=2, pacing=0.0, retries=5,
        )
        self.assertIsInstance(report.abort, QuotaExceededError)
        self.assertFalse(report.ok)
        acc1 = report.results["acc1"]
        acc2 = report.results["acc2"]
        self.assertEqual(acc1.stop_reason, "quota")
        self.assertEqual(acc1.requests_failed, 1)
        self.assertEqual(acc1.skipped, 1)
        self.assertEqual(acc2.requests_ok, 0)
        self.assertEqual(acc2.skipped, 2)
        self.assertEqual(len(world.likes("acc1")), 1)
        self.assertEqual(world.likes("acc2"), [])

    async def test_nonzero_status_envelope_fails_without_retry(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1"])

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            return {"status_code": 30001, "status_msg": "room is not live"}

        world.handlers["like"] = handler
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=2, pacing=0.0,
            retries=2, backoff_s=1.0, clock=clock, sleep=sleep,
        )
        acc1 = report.results["acc1"]
        self.assertFalse(report.ok)
        self.assertEqual(acc1.stop_reason, "error")
        self.assertEqual(acc1.requests_failed, 1)
        self.assertEqual(acc1.skipped, 1)
        self.assertIn("room is not live", acc1.error or "")
        self.assertEqual(len(world.likes("acc1")), 1)
        self.assertEqual(state["sleeps"], [])

    async def test_sessions_run_concurrently_but_paced_independently(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1", "acc2"])
        active = {"now": 0, "max": 0}
        real_sleep = asyncio.sleep

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            try:
                await real_sleep(0.01)
            finally:
                active["now"] -= 1
            return {"status_code": 0}

        world.handlers["like"] = handler
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=1, pacing=0.0,
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.requests_ok, 2)
        self.assertEqual(active["max"], 2, "sessions should overlap instead of running serially")
        self.assertEqual(active["now"], 0)

    async def test_duration_stops_retry_backoff_that_would_pass_deadline(self) -> None:
        world = _FakeWorld()
        clients = world.clients(["acc1"])

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            raise RateLimitError("slow down", retry_after=20.0, http_status=429)

        world.handlers["like"] = handler
        state, clock, sleep = _fake_clock_sleep(start=0.0)
        report = await mod.run_likes(
            clients, room_id=ROOM_ID, likes_per_session=3, pacing=0.0,
            duration=5.0, retries=3, backoff_s=1.0, max_backoff_s=60.0,
            clock=clock, sleep=sleep,
        )
        acc1 = report.results["acc1"]
        self.assertFalse(report.ok)
        self.assertEqual(acc1.stop_reason, "duration")
        self.assertEqual(acc1.requests_failed, 1)
        self.assertEqual(acc1.skipped, 2)
        self.assertEqual(state["sleeps"], [], "backoff past the deadline must not sleep/send")
        self.assertEqual(len(world.likes("acc1")), 1)


class TestRedaction(unittest.TestCase):
    def test_proxy_credentials_are_masked(self) -> None:
        self.assertEqual(
            mod.redact("http://alice:hunter2@proxy.example:8080/path"),
            "http://***@proxy.example:8080/path",
        )
        self.assertEqual(
            mod.redact("socks5h://user:pass@host:1080"),
            "socks5h://***@host:1080",
        )

    def test_cookie_session_and_bearer_values_are_masked(self) -> None:
        for raw, secret in (
            ("sessionid=abc123; sid_tt=def456", "abc123"),
            ("sid_tt=def456", "def456"),
            ("msToken=ms-secret-value", "ms-secret-value"),
            ("Authorization: Bearer secret-token-xyz", "secret-token-xyz"),
            ("api_key=sk-live-secret", "sk-live-secret"),
        ):
            with self.subTest(raw=raw):
                redacted = mod.redact(raw)
                self.assertNotIn(secret, redacted)
                self.assertIn("***", redacted)

    def test_safe_error_is_single_line_and_length_capped(self) -> None:
        exc = InvalidRequest("bad sessionid=SECRET123\nsecond line " + "x" * 500, code="77")
        text = mod._safe_error(exc)
        self.assertNotIn("SECRET123", text)
        self.assertNotIn("\n", text)
        self.assertLessEqual(len(text), mod._MAX_ERROR_LEN + 40)
        self.assertIn("code=77", text)


if __name__ == "__main__":
    unittest.main()
