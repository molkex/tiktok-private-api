"""Offline tests for examples/bulk_profile_edit.py (public SDK bulk profile editor).

Every test uses fake clients or an in-memory ``JsonAccountStore`` file; no real
network calls, real sessions or secrets are involved.
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import io
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tiktokflow import (
    AuthError,
    InvalidRequest,
    JsonAccountStore,
    QuotaExceededError,
    RateLimitError,
    ServerError,
    SessionBundle,
)

ROOT = Path(__file__).resolve().parents[1]
SESSION_COOKIE_SECRET = "SESSION_SECRET_VALUE_DO_NOT_LOG"
API_KEY_SENTINEL = "test-dummy-key-not-real"


def _load_example(name: str):
    path = ROOT / "examples" / name
    spec = importlib.util.spec_from_file_location("example_" + name.replace(".py", ""), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mod = _load_example("bulk_profile_edit.py")


# ---------------------------------------------------------------------------
# Fake clients (duck-typed like AsyncAndroidClient / AsyncIOSClient)
# ---------------------------------------------------------------------------

class _FakeUserAPI:
    def __init__(self, client: "_FakeClient") -> None:
        self._client = client

    async def set_nickname(self, nickname: str) -> dict[str, Any]:
        return await self._client.world.dispatch(
            {"kind": "set_nickname", "account_id": self._client.account_id, "value": nickname}
        )

    async def set_signature(self, signature: str) -> dict[str, Any]:
        return await self._client.world.dispatch(
            {"kind": "set_signature", "account_id": self._client.account_id, "value": signature}
        )

    async def upload_avatar(self, path: str) -> dict[str, Any]:
        return await self._client.world.dispatch(
            {"kind": "upload_avatar", "account_id": self._client.account_id, "value": path}
        )

    async def profile_self(self) -> dict[str, Any]:
        return await self._client.world.dispatch(
            {"kind": "profile_self", "account_id": self._client.account_id}
        )


class _FakeClient:
    def __init__(self, world: "_FakeWorld", account_id: str) -> None:
        self.world = world
        self.account_id = account_id
        self.user = _FakeUserAPI(self)


class _FakeWorld:
    def __init__(self, identities: dict[str, tuple[str, str]] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.handlers: dict[str, Any] = {}
        self.identities = dict(identities or {})
        self.active = 0
        self.max_active = 0

    async def dispatch(self, call: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(call)
        handler = self.handlers.get(call["kind"])
        if handler is not None:
            result = handler(call)
            if inspect.isawaitable(result):
                return await result
            return result
        if call["kind"] == "profile_self":
            unique_id, uid = self.identities.get(
                call["account_id"], (call["account_id"], "uid-" + call["account_id"])
            )
            return {"user": {"unique_id": unique_id, "uid": uid, "status_code": 0}}
        if call["kind"] == "upload_avatar":
            return {"status_code": 0, "user": {"unique_id": "ignored"}}
        return {"status_code": 0}

    def calls_of(self, kind: str, account_id: str | None = None) -> list[dict[str, Any]]:
        return [
            c for c in self.calls
            if c["kind"] == kind and (account_id is None or c["account_id"] == account_id)
        ]

    def write_calls(self) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["kind"] in ("set_nickname", "set_signature", "upload_avatar")]

    def factory(self, account_id: str, _bundle: Any) -> _FakeClient:
        return _FakeClient(self, account_id)


class _FakeFleet:
    def __init__(self, world: _FakeWorld, account_ids: list[str]) -> None:
        self.world = world
        self.clients = {aid: _FakeClient(world, aid) for aid in account_ids}
        self.loaded = False
        self.closed = False

    async def load_all(self) -> list[str]:
        self.loaded = True
        return list(self.clients)

    def get(self, account_id: str) -> Any:
        if account_id not in self.clients:
            raise KeyError(account_id)
        return self.clients[account_id]

    async def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_accounts(path: Path, specs: list[tuple[str, dict[str, str]]]) -> JsonAccountStore:
    store = JsonAccountStore(path)
    for aid, extra_cookies in specs:
        cookies = {"sessionid": f"{SESSION_COOKIE_SECRET}_{aid}", "uid_tt": "uid-" + aid}
        cookies.update(extra_cookies)
        store.save(aid, SessionBundle(cookies=cookies))
    return store


def _write_avatar(directory: Path, name: str = "avatar.png") -> Path:
    path = directory / name
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"fake-avatar-bytes")
    return path.resolve()


def _write_plan(directory: Path, data: Any, name: str = "edits.json") -> Path:
    path = directory / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _no_env() -> Any:
    return patch.dict(
        os.environ,
        {
            "TIKTOKFLOW_API_KEY": "",
            "TIKTOKFLOW_PROXIES": "",
            "TIKTOKFLOW_PROXY": "",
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
# Plan parsing / selector resolution / edit assembly
# ---------------------------------------------------------------------------

class TestPlanParsing(unittest.TestCase):
    def test_parse_plan_accepts_fields_and_resolves_avatar_relative_to_plan_dir(self) -> None:
        base = Path("/tmp/plan-dir-example")
        plan = mod.parse_plan(
            {
                "acc1": {"nickname": "New Name", "signature": "", "avatar": "avatars/a.png"},
                " @bob ": {"signature": "bio"},
            },
            base_dir=base,
        )
        self.assertEqual(
            plan,
            {
                "acc1": {
                    "signature": "",
                    "avatar": str(base / "avatars" / "a.png"),
                    "nickname": "New Name",
                },
                "@bob": {"signature": "bio"},
            },
        )
        self.assertEqual(list(plan["acc1"]), ["nickname", "signature", "avatar"])

    def test_parse_plan_rejects_invalid_shapes(self) -> None:
        bad_plans = [
            [],
            "acc1",
            {"": {"nickname": "x"}},
            {"acc1": {}},
            {"acc1": "nickname"},
            {"acc1": {"unknown": "x"}},
            {"acc1": {"nickname": ""}},
            {"acc1": {"nickname": "   "}},
            {"acc1": {"nickname": 123}},
            {"acc1": {"signature": None}},
            {"acc1": {"avatar": ""}},
        ]
        for raw in bad_plans:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    mod.parse_plan(raw)

    def test_parse_plan_detects_duplicate_selector_after_trim(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            mod.parse_plan({"acc1": {"nickname": "a"}, " acc1 ": {"nickname": "b"}})
        self.assertIn("duplicate", str(ctx.exception))

    def test_load_plan_reads_file_and_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_avatar(root)
            path = _write_plan(root, {"acc1": {"nickname": "N", "avatar": "avatar.png"}})
            plan = mod.load_plan(str(path))
            self.assertEqual(plan["acc1"]["avatar"], str((root / "avatar.png").resolve()))
            stdin_plan = {"acc1": {"nickname": "From Stdin"}}
            with patch.object(sys, "stdin", io.StringIO(json.dumps(stdin_plan))):
                loaded = mod.load_plan("-")
            self.assertEqual(loaded, stdin_plan)

    def test_load_plan_rejects_broken_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "broken.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.load_plan(str(path))


class TestSelectorResolution(unittest.TestCase):
    def _resolve(self, plan: dict[str, dict[str, str]], ids: list[str], bundles: dict[str, Any], **kw: Any):
        return asyncio.run(mod.resolve_selectors(plan, ids, bundles, **kw))

    def test_offline_resolution_by_account_id_username_and_uid(self) -> None:
        bundles = {
            "acc1": SessionBundle(cookies={"uid_tt": "555"}),
            "alice": SessionBundle(cookies={}),
            "acc3": SessionBundle(cookies={"unique_id": "carol"}),
        }
        plan = {
            "@alice": {"nickname": "A"},
            "username:ALICE": {"signature": "would conflict"},
            "uid:555": {"signature": "S"},
            "@carol": {"nickname": "C"},
        }
        with self.assertRaises(ValueError) as ctx:
            self._resolve(plan, ["acc1", "alice", "acc3"], bundles)
        self.assertIn("both target account", str(ctx.exception))
        plan.pop("username:ALICE")
        resolved, unresolved = self._resolve(plan, ["acc1", "alice", "acc3"], bundles)
        self.assertEqual(unresolved, [])
        self.assertEqual(resolved["alice"], {"nickname": "A"})
        self.assertEqual(resolved["acc1"], {"signature": "S"})
        self.assertEqual(resolved["acc3"], {"nickname": "C"})

    def test_ambiguous_selector_raises(self) -> None:
        bundles = {
            "acc1": SessionBundle(cookies={"unique_id": "dup"}),
            "acc2": SessionBundle(cookies={"unique_id": "DUP"}),
        }
        with self.assertRaises(ValueError) as ctx:
            self._resolve({"@dup": {"nickname": "X"}}, ["acc1", "acc2"], bundles)
        self.assertIn("ambiguous", str(ctx.exception))

    def test_unresolved_selectors_are_returned_for_lookup_or_error(self) -> None:
        bundles = {"acc1": SessionBundle(cookies={})}
        resolved, unresolved = self._resolve(
            {"@ghost": {"nickname": "X"}, "missing-id": {"signature": "Y"}},
            ["acc1"],
            bundles,
        )
        self.assertEqual(resolved, {})
        self.assertEqual(unresolved, ["@ghost", "missing-id"])

    def test_read_only_profile_lookup_resolves_username_and_uid(self) -> None:
        bundles = {"acc1": SessionBundle(cookies={}), "acc2": SessionBundle(cookies={})}
        profiles = {
            "acc1": {"unique_id": "alice", "uid": "1001"},
            "acc2": {"unique_id": "bob", "uid": "1002"},
        }
        seen: list[str] = []

        async def lookup(aid: str) -> dict[str, Any]:
            seen.append(aid)
            return profiles[aid]

        resolved, unresolved = self._resolve(
            {"@alice": {"nickname": "A"}, "uid:1002": {"signature": "B"}},
            ["acc1", "acc2"],
            bundles,
            profile_lookup=lookup,
        )
        self.assertEqual(unresolved, [])
        self.assertEqual(resolved, {"acc1": {"nickname": "A"}, "acc2": {"signature": "B"}})
        self.assertEqual(seen, ["acc1", "acc2"])


class TestBuildEdits(unittest.TestCase):
    def test_globals_are_overridden_by_plan_and_order_is_canonical(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            avatar = _write_avatar(Path(td))
            edits = mod.build_edits(
                ["acc1", "acc2", "acc3"],
                {"acc1": {"avatar": str(avatar), "nickname": "Plan Nick"}},
                {"nickname": "Global", "signature": "Global Bio"},
                max_edits=3,
            )
        self.assertEqual(list(edits), ["acc1", "acc2", "acc3"])
        self.assertEqual(
            list(edits["acc1"]),
            ["nickname", "signature", "avatar"],
        )
        self.assertEqual(edits["acc1"]["nickname"], "Plan Nick")
        self.assertEqual(edits["acc1"]["signature"], "Global Bio")
        self.assertEqual(edits["acc2"], {"nickname": "Global", "signature": "Global Bio"})

    def test_accounts_without_changes_are_omitted(self) -> None:
        edits = mod.build_edits(["acc1", "acc2"], {"acc2": {"nickname": "B"}}, {}, max_edits=3)
        self.assertEqual(list(edits), ["acc2"])

    def test_missing_avatar_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / "nope.png")
            with self.assertRaises(ValueError) as ctx:
                mod.build_edits(["acc1"], {"acc1": {"avatar": missing}}, {}, max_edits=3)
            self.assertIn("avatar file not found", str(ctx.exception))

    def test_empty_nickname_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            mod.build_edits(["acc1"], {"acc1": {"nickname": "   "}}, {}, max_edits=3)

    def test_max_edits_cap_is_enforced_not_truncated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            avatar = _write_avatar(Path(td))
            with self.assertRaises(ValueError) as ctx:
                mod.build_edits(
                    ["acc1"],
                    {"acc1": {"avatar": str(avatar)}},
                    {"nickname": "N", "signature": "S"},
                    max_edits=2,
                )
            self.assertIn("max-edits-per-account", str(ctx.exception))


# ---------------------------------------------------------------------------
# Dry-run / CLI validation
# ---------------------------------------------------------------------------

class TestDryRunAndValidation(unittest.TestCase):
    def test_parser_defaults_are_safe(self) -> None:
        args = mod.build_parser().parse_args([])
        self.assertFalse(args.apply)
        self.assertFalse(args.dry_run)
        self.assertEqual(args.rate, 6.0)
        self.assertEqual(args.global_rate, 0.0)
        self.assertEqual(args.jitter, 0.25)
        self.assertEqual(args.concurrency, 2)
        self.assertEqual(args.max_edits_per_account, 3)
        self.assertEqual(args.retries, 2)
        self.assertEqual(args.seed, None)

    def test_dry_run_is_default_offline_and_prints_resolved_plan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {}), ("acc2", {})])
            avatar = _write_avatar(root)
            plan = _write_plan(
                root,
                {
                    "acc1": {"nickname": "New Nick", "signature": "New bio", "avatar": avatar.name},
                    "acc2": {"signature": "Only bio"},
                },
            )
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("offline dry run must not build a fleet")
            ), self.assertLogs("bulk_profile_edit", level="INFO") as logs:
                rc = mod.main(["--accounts", str(accounts), "--plan", str(plan)])
            text = "\n".join(logs.output)
            self.assertEqual(rc, 0)
            self.assertIn("Dry run: no write APIs will be called", text)
            self.assertIn("planned edits=4 across 2 account(s)", text)
            self.assertIn(f"DRY-RUN acc1: nickname='New Nick', signature='New bio', avatar={avatar}", text)
            self.assertIn("DRY-RUN acc2: signature='Only bio'", text)
            self.assertNotIn(SESSION_COOKIE_SECRET, text)

    def test_dry_run_globals_cover_every_account_and_overrides_work(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {}), ("acc2", {})])
            plan = _write_plan(root, {"acc1": {"nickname": "Plan Nick"}})
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("offline dry run must not build a fleet")
            ), self.assertLogs("bulk_profile_edit", level="INFO") as logs:
                rc = mod.main(
                    [
                        "--accounts", str(accounts), "--plan", str(plan),
                        "--nickname", "Team", "--signature", "Bio", "--dry-run",
                    ]
                )
            text = "\n".join(logs.output)
            self.assertEqual(rc, 0)
            self.assertIn("DRY-RUN acc1: nickname='Plan Nick', signature='Bio'", text)
            self.assertIn("DRY-RUN acc2: nickname='Team', signature='Bio'", text)
            self.assertNotIn(SESSION_COOKIE_SECRET, text)

    def test_dry_run_reports_no_changes_for_untouched_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {}), ("acc2", {})])
            plan = _write_plan(root, {"acc1": {"nickname": "Only One"}})
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("offline dry run must not build a fleet")
            ), self.assertLogs("bulk_profile_edit", level="INFO") as logs:
                rc = mod.main(["--accounts", str(accounts), "--plan", str(plan), "--dry-run"])
            text = "\n".join(logs.output)
            self.assertEqual(rc, 0)
            self.assertIn("DRY-RUN acc2: no changes (skipped)", text)

    def test_dry_run_resolves_username_with_read_only_profile_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {})])
            plan = _write_plan(root, {"@alice": {"nickname": "Alice New"}})
            world = _FakeWorld({"acc1": ("alice", "1001")})
            fleet = _FakeFleet(world, ["acc1"])
            with _no_env(), patch.object(mod, "build_fleet", return_value=fleet), self.assertLogs(
                "bulk_profile_edit", level="INFO"
            ) as logs:
                rc = mod.main([
                    "--accounts", str(accounts), "--plan", str(plan),
                    "--api-key", API_KEY_SENTINEL, "--dry-run",
                ])
            text = "\n".join(logs.output)
            self.assertEqual(rc, 0)
            self.assertEqual(world.write_calls(), [], "dry run must make zero write calls")
            self.assertEqual(len(world.calls_of("profile_self")), 1)
            self.assertIn("DRY-RUN acc1: nickname='Alice New'", text)
            self.assertNotIn(API_KEY_SENTINEL, text)
            self.assertNotIn(SESSION_COOKIE_SECRET, text)
            self.assertTrue(fleet.closed)

    def test_unresolved_selector_without_key_fails_offline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {})])
            plan = _write_plan(root, {"@ghost": {"nickname": "X"}})
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("must not build fleet without a key")
            ), self.assertLogs("bulk_profile_edit", level="ERROR") as logs:
                rc = mod.main(["--accounts", str(accounts), "--plan", str(plan), "--dry-run"])
            self.assertEqual(rc, 2)
            self.assertIn("Cannot resolve selector(s) offline: @ghost", "\n".join(logs.output))

    def test_apply_and_dry_run_are_mutually_exclusive(self) -> None:
        with _no_env(), self.assertLogs("bulk_profile_edit", level="ERROR") as logs:
            rc = mod.main(["--apply", "--dry-run", "--nickname", "X"])
        self.assertEqual(rc, 2)
        self.assertIn("mutually exclusive", "\n".join(logs.output))

    def test_invalid_options_return_2(self) -> None:
        base = ["--accounts", "/nonexistent/accounts.json", "--nickname", "X"]
        bad_flags = [
            ["--rate", "-1"],
            ["--global-rate", "-0.5"],
            ["--jitter", "1.5"],
            ["--concurrency", "0"],
            ["--max-edits-per-account", "0"],
            ["--retries", "-1"],
            ["--backoff", "-1"],
            ["--max-backoff", "-1"],
            ["--timeout", "0"],
            ["--rate", "nan"],
        ]
        for flags in bad_flags:
            with self.subTest(flags=flags), _no_env(), self.assertLogs(
                "bulk_profile_edit", level="ERROR"
            ):
                self.assertEqual(mod.main(base + flags), 2)

    def test_missing_or_empty_account_store_returns_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "empty.json"
            empty.write_text("{}", encoding="utf-8")
            for path in (empty, Path(td) / "missing.json"):
                with self.subTest(path=path), _no_env(), self.assertLogs(
                    "bulk_profile_edit", level="ERROR"
                ) as logs:
                    rc = mod.main(["--accounts", str(path), "--nickname", "X"])
                self.assertEqual(rc, 2)
                self.assertIn("No accounts", "\n".join(logs.output))

    def test_no_plan_and_no_globals_returns_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _write_accounts(accounts, [("acc1", {})])
            with _no_env(), self.assertLogs("bulk_profile_edit", level="ERROR") as logs:
                rc = mod.main(["--accounts", str(accounts)])
            self.assertEqual(rc, 2)
            self.assertIn("Nothing to do", "\n".join(logs.output))

    def test_missing_avatar_file_returns_2_before_any_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {})])
            plan = _write_plan(root, {"acc1": {"nickname": "N", "avatar": "missing.png"}})
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("validation must fail before fleet build")
            ), self.assertLogs("bulk_profile_edit", level="ERROR") as logs:
                rc = mod.main(["--accounts", str(accounts), "--plan", str(plan), "--apply", "--api-key", API_KEY_SENTINEL])
            self.assertEqual(rc, 2)
            self.assertIn("avatar file not found", "\n".join(logs.output))

    def test_max_edits_exceeded_returns_2_before_any_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {})])
            avatar = _write_avatar(root)
            plan = _write_plan(root, {"acc1": {"avatar": avatar.name}})
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("validation must fail before fleet build")
            ), self.assertLogs("bulk_profile_edit", level="ERROR") as logs:
                rc = mod.main([
                    "--accounts", str(accounts), "--plan", str(plan),
                    "--nickname", "N", "--signature", "S",
                    "--max-edits-per-account", "2", "--apply", "--api-key", API_KEY_SENTINEL,
                ])
            self.assertEqual(rc, 2)
            self.assertIn("max-edits-per-account", "\n".join(logs.output))

    def test_conflicting_plan_selectors_return_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {})])
            plan = _write_plan(root, {"acc1": {"nickname": "A"}, "@acc1": {"signature": "B"}})
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("must not build fleet")
            ), self.assertLogs("bulk_profile_edit", level="ERROR") as logs:
                rc = mod.main(["--accounts", str(accounts), "--plan", str(plan), "--dry-run"])
            self.assertEqual(rc, 2)
            self.assertIn("both target account", "\n".join(logs.output))

    def test_missing_api_key_on_apply_returns_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {})])
            plan = _write_plan(root, {"acc1": {"nickname": "N"}})
            with _no_env(), patch.object(
                mod, "build_fleet", side_effect=AssertionError("must not build fleet without a key")
            ), self.assertLogs("bulk_profile_edit", level="ERROR") as logs:
                rc = mod.main(["--accounts", str(accounts), "--plan", str(plan), "--apply"])
            self.assertEqual(rc, 2)
            self.assertIn("Missing API key", "\n".join(logs.output))


# ---------------------------------------------------------------------------
# Apply via CLI with fake fleet
# ---------------------------------------------------------------------------

class TestApplyCLI(unittest.TestCase):
    def _run_apply(self, argv: list[str], world: _FakeWorld, ids: list[str]):
        fleet = _FakeFleet(world, ids)
        captured: dict[str, Any] = {}

        def fake_build(store: Any, **kwargs: Any) -> Any:
            captured.update(kwargs)
            return fleet

        with _no_env(), patch.object(mod, "build_fleet", side_effect=fake_build), self.assertLogs(
            "bulk_profile_edit", level="INFO"
        ) as logs:
            rc = mod.main(argv)
        return rc, "\n".join(logs.output), captured, fleet

    def test_apply_dispatches_nickname_signature_avatar_in_canonical_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {}), ("acc2", {})])
            avatar = _write_avatar(root)
            plan = _write_plan(
                root,
                {
                    "acc1": {"avatar": avatar.name, "signature": "New bio", "nickname": "New Nick"},
                    "acc2": {"nickname": "Second Nick"},
                },
            )
            world = _FakeWorld()
            rc, text, captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--plan", str(plan), "--apply",
                    "--api-key", API_KEY_SENTINEL, "--rate", "0", "--jitter", "0",
                    "--concurrency", "1", "--retries", "0", "--backoff", "0",
                ],
                world,
                ["acc1", "acc2"],
            )
            self.assertEqual(rc, 0)
            self.assertTrue(fleet.loaded)
            self.assertTrue(fleet.closed)
            self.assertEqual(
                [(c["account_id"], c["kind"], c["value"]) for c in world.calls],
                [
                    ("acc1", "set_nickname", "New Nick"),
                    ("acc1", "set_signature", "New bio"),
                    ("acc1", "upload_avatar", str(avatar)),
                    ("acc2", "set_nickname", "Second Nick"),
                ],
            )
            self.assertIn("edits planned=4 applied=4 failed=0 skipped=0", text)
            self.assertIn("accounts=2 changed=2 with_errors=0", text)
            self.assertNotIn(SESSION_COOKIE_SECRET, text)
            self.assertNotIn(API_KEY_SENTINEL, text)
            self.assertEqual(captured.get("api_key"), API_KEY_SENTINEL)

    def test_apply_global_edits_plus_username_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {}), ("acc2", {})])
            plan = _write_plan(root, {"@alice": {"signature": "Alice bio"}})
            world = _FakeWorld({"acc1": ("alice", "1001"), "acc2": ("bob", "1002")})
            rc, text, _captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--plan", str(plan), "--apply",
                    "--nickname", "Global Nick", "--api-key", API_KEY_SENTINEL,
                    "--rate", "0", "--jitter", "0", "--concurrency", "1", "--retries", "0",
                ],
                world,
                ["acc1", "acc2"],
            )
            self.assertEqual(rc, 0)
            self.assertTrue(fleet.closed)
            kinds = [(c["account_id"], c["kind"], c.get("value")) for c in world.write_calls()]
            self.assertIn(("acc1", "set_nickname", "Global Nick"), kinds)
            self.assertIn(("acc1", "set_signature", "Alice bio"), kinds)
            self.assertIn(("acc2", "set_nickname", "Global Nick"), kinds)
            self.assertNotIn(("acc2", "set_signature", "Alice bio"), kinds)
            self.assertEqual(len(world.calls_of("profile_self")), 2)
            self.assertIn("edits planned=3 applied=3 failed=0 skipped=0", text)
            self.assertNotIn(SESSION_COOKIE_SECRET, text)
            self.assertNotIn(API_KEY_SENTINEL, text)

    def test_apply_redacts_proxy_credentials_in_logs_and_forwards_proxies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {})])
            plan = _write_plan(root, {"acc1": {"nickname": "N"}})
            world = _FakeWorld()
            proxy_url = "http://alice:hunter2@proxy.example:8080"
            rc, text, captured, _fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--plan", str(plan), "--apply",
                    "--api-key", API_KEY_SENTINEL, "--rate", "0", "--jitter", "0",
                    "--retries", "0", "--proxy", proxy_url,
                ],
                world,
                ["acc1"],
            )
            self.assertEqual(rc, 0)
            self.assertEqual(captured.get("proxies"), [proxy_url])
            self.assertIn("proxies=1 proxy(ies) [http]", text)
            self.assertNotIn("hunter2", text)
            self.assertNotIn("alice:", text)
            self.assertNotIn(proxy_url, text)

    def test_partial_failure_summary_and_error_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {}), ("acc2", {})])
            plan = _write_plan(
                root,
                {
                    "acc1": {"nickname": "N1", "signature": "S1"},
                    "acc2": {"nickname": "N2"},
                },
            )
            world = _FakeWorld()
            leaked = "LEAKED_SESSION_TOKEN_ABC"

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                if call["kind"] == "set_nickname" and call["account_id"] == "acc1":
                    raise InvalidRequest(
                        f"rejected sessionid={leaked}; proxy http://alice:hunter2@proxy.example:8080",
                        code="30001",
                    )
                return {"status_code": 0}

            world.handlers["set_nickname"] = handler
            rc, text, _captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--plan", str(plan), "--apply",
                    "--api-key", API_KEY_SENTINEL, "--rate", "0", "--jitter", "0",
                    "--concurrency", "1", "--retries", "0", "--backoff", "0",
                ],
                world,
                ["acc1", "acc2"],
            )
            self.assertEqual(rc, 1)
            self.assertTrue(fleet.closed)
            self.assertEqual(
                [(c["account_id"], c["kind"]) for c in world.calls],
                [
                    ("acc1", "set_nickname"),
                    ("acc1", "set_signature"),
                    ("acc2", "set_nickname"),
                ],
            )
            self.assertIn("accounts=2 changed=2 with_errors=1", text)
            self.assertIn("edits planned=3 applied=2 failed=1 skipped=0", text)
            self.assertIn("Account acc1 edit nickname failed:", text)
            self.assertNotIn(leaked, text)
            self.assertNotIn("hunter2", text)
            self.assertNotIn("alice:", text)
            self.assertNotIn(SESSION_COOKIE_SECRET, text)
            self.assertIn("***", text)

    def test_rate_limit_is_retried_then_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {})])
            plan = _write_plan(root, {"acc1": {"nickname": "N"}})
            world = _FakeWorld()
            attempts = {"n": 0}

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise RateLimitError("slow down", retry_after=2.5, http_status=429)
                return {"status_code": 0}

            world.handlers["set_nickname"] = handler
            rc, text, _captured, _fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--plan", str(plan), "--apply",
                    "--api-key", API_KEY_SENTINEL, "--rate", "0", "--jitter", "0",
                    "--concurrency", "1", "--retries", "2", "--backoff", "0", "--max-backoff", "0",
                ],
                world,
                ["acc1"],
            )
            self.assertEqual(rc, 0)
            self.assertEqual(len(world.calls_of("set_nickname")), 2)
            self.assertIn("edits planned=1 applied=1 failed=0 skipped=0", text)

    def test_auth_error_aborts_run_with_exit_3_and_redacts_token(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {}), ("acc2", {})])
            plan = _write_plan(root, {"acc1": {"nickname": "N1"}, "acc2": {"nickname": "N2"}})
            world = _FakeWorld()
            leaked = "LEAKED_SESSION_TOKEN_ABC"

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                if call["account_id"] == "acc1":
                    raise AuthError(f"login expired sessionid={leaked}", http_status=401)
                return {"status_code": 0}

            world.handlers["set_nickname"] = handler
            rc, text, _captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--plan", str(plan), "--apply",
                    "--api-key", API_KEY_SENTINEL, "--rate", "0", "--jitter", "0",
                    "--concurrency", "1", "--retries", "0",
                ],
                world,
                ["acc1", "acc2"],
            )
            self.assertEqual(rc, 3)
            self.assertTrue(fleet.closed)
            self.assertIn("Authentication failed; run aborted", text)
            self.assertNotIn(leaked, text)
            self.assertIn("applied=0 failed=1 skipped=1", text)
            self.assertLessEqual(len(world.write_calls()), 1)

    def test_quota_exhausted_aborts_run_with_exit_4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            accounts = root / "accounts.json"
            _write_accounts(accounts, [("acc1", {}), ("acc2", {})])
            plan = _write_plan(root, {"acc1": {"nickname": "N1"}, "acc2": {"nickname": "N2"}})
            world = _FakeWorld()

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                if call["account_id"] == "acc1":
                    raise QuotaExceededError(
                        "monthly quota exceeded",
                        plan="free",
                        limit=2500,
                        remaining=0,
                        reset_at="2027-01-01T00:00:00Z",
                        upgrade_url="https://example.test/upgrade",
                    )
                return {"status_code": 0}

            world.handlers["set_nickname"] = handler
            rc, text, _captured, fleet = self._run_apply(
                [
                    "--accounts", str(accounts), "--plan", str(plan), "--apply",
                    "--api-key", API_KEY_SENTINEL, "--rate", "0", "--jitter", "0",
                    "--concurrency", "1", "--retries", "5",
                ],
                world,
                ["acc1", "acc2"],
            )
            self.assertEqual(rc, 4)
            self.assertTrue(fleet.closed)
            self.assertIn("Signing quota exhausted", text)
            self.assertIn("remaining=0", text)
            self.assertIn("applied=0 failed=1 skipped=1", text)


# ---------------------------------------------------------------------------
# run_edits: pacing, jitter, retries, concurrency, redaction
# ---------------------------------------------------------------------------

def _fleet_for(ids: list[str], world: _FakeWorld | None = None) -> tuple[_FakeWorld, _FakeFleet]:
    world = world or _FakeWorld()
    return world, _FakeFleet(world, ids)


class TestRunEdits(unittest.IsolatedAsyncioTestCase):
    async def test_pacing_uses_clock_and_sleep_between_edits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            avatar = _write_avatar(Path(td))
            world, fleet = _fleet_for(["acc1"])
            state, clock, sleep = _fake_clock_sleep()
            report = await mod.run_edits(
                fleet,
                {"acc1": {"nickname": "N", "signature": "S", "avatar": str(avatar)}},
                rate_per_minute=60.0,
                jitter=0.0,
                concurrency=1,
                clock=clock,
                sleep=sleep,
            )
            self.assertTrue(report.ok)
            self.assertEqual(report.applied, 3)
            self.assertEqual(state["sleeps"], [1.0, 1.0])
            self.assertEqual([c["kind"] for c in world.calls], ["set_nickname", "set_signature", "upload_avatar"])
            self.assertEqual(state["now"], 102.0)

    async def test_pacing_buckets_are_per_account_not_shared(self) -> None:
        world, fleet = _fleet_for(["acc1", "acc2"])
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_edits(
            fleet,
            {
                "acc1": {"nickname": "A1", "signature": "A2"},
                "acc2": {"nickname": "B1", "signature": "B2"},
            },
            rate_per_minute=60.0,
            jitter=0.0,
            concurrency=1,
            clock=clock,
            sleep=sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.applied, 4)
        # 2 accounts x 2 edits, one 1s gap each per-account bucket -> two sleeps, not three.
        self.assertEqual(sorted(state["sleeps"]), [1.0, 1.0])

    async def test_global_rate_spaces_edits_across_accounts(self) -> None:
        world, fleet = _fleet_for(["acc1", "acc2"])
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_edits(
            fleet,
            {"acc1": {"nickname": "A"}, "acc2": {"nickname": "B"}},
            rate_per_minute=0.0,
            global_rate_per_minute=60.0,
            jitter=0.0,
            concurrency=1,
            clock=clock,
            sleep=sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(state["sleeps"], [1.0])
        self.assertEqual(len(world.calls_of("set_nickname")), 2)

    async def test_jitter_is_seeded_and_reproducible(self) -> None:
        async def run(seed: int) -> list[float]:
            world, fleet = _fleet_for(["acc1"])
            state, clock, sleep = _fake_clock_sleep(start=50.0)
            report = await mod.run_edits(
                fleet,
                {"acc1": {"nickname": "N", "signature": "S"}},
                rate_per_minute=60.0,
                jitter=0.5,
                concurrency=1,
                clock=clock,
                sleep=sleep,
                rng=random.Random(seed),
            )
            self.assertTrue(report.ok)
            return state["sleeps"]

        first = await run(42)
        second = await run(42)
        other = await run(7)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 1)
        self.assertGreaterEqual(first[0], 1.0)
        self.assertLessEqual(first[0], 1.5)
        self.assertNotEqual(first, other)

    async def test_jitter_gap_is_deterministic_across_edits(self) -> None:
        async def run(seed: int) -> list[float]:
            world, fleet = _fleet_for(["acc1"])
            state, clock, sleep = _fake_clock_sleep(start=10.0)
            report = await mod.run_edits(
                fleet,
                {"acc1": {"nickname": "N", "signature": "S"}},
                rate_per_minute=60.0,
                jitter=0.5,
                concurrency=1,
                clock=clock,
                sleep=sleep,
                rng=random.Random(seed),
            )
            self.assertEqual(report.applied, 2)
            return state["sleeps"]

        first = await run(3)
        self.assertEqual(first, await run(3))
        self.assertEqual(len(first), 1)
        self.assertGreaterEqual(first[0], 1.0)
        self.assertLessEqual(first[0], 1.5)

    async def test_retry_on_rate_limit_honors_retry_after_then_succeeds(self) -> None:
        world, fleet = _fleet_for(["acc1"])
        attempts = {"n": 0}

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RateLimitError("slow down", retry_after=3.5, http_status=429)
            return {"status_code": 0}

        world.handlers["set_nickname"] = handler
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_edits(
            fleet,
            {"acc1": {"nickname": "N"}},
            rate_per_minute=0.0,
            retries=2,
            backoff_s=1.0,
            max_backoff_s=10.0,
            concurrency=1,
            clock=clock,
            sleep=sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.applied, 1)
        self.assertEqual(attempts["n"], 2)
        self.assertEqual(state["sleeps"], [3.5])
        self.assertEqual(len(world.calls_of("set_nickname")), 2)

    async def test_server_error_retries_with_exponential_backoff(self) -> None:
        world, fleet = _fleet_for(["acc1"])
        attempts = {"n": 0}

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise ServerError("upstream unavailable", http_status=503)
            return {"status_code": 0}

        world.handlers["set_nickname"] = handler
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_edits(
            fleet,
            {"acc1": {"nickname": "N"}},
            rate_per_minute=0.0,
            retries=2,
            backoff_s=1.0,
            max_backoff_s=10.0,
            concurrency=1,
            clock=clock,
            sleep=sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(state["sleeps"], [1.0, 2.0])

    async def test_edit_throttle_3002284_is_treated_as_rate_limit_and_retried(self) -> None:
        world, fleet = _fleet_for(["acc1"])
        attempts = {"n": 0}

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise InvalidRequest("Slow down, you are editing too fast.", code="3002284")
            return {"status_code": 0}

        world.handlers["set_nickname"] = handler
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_edits(
            fleet,
            {"acc1": {"nickname": "N"}},
            rate_per_minute=0.0,
            retries=2,
            backoff_s=2.0,
            max_backoff_s=10.0,
            concurrency=1,
            clock=clock,
            sleep=sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(attempts["n"], 2)
        self.assertEqual(state["sleeps"], [2.0])

    async def test_exhausted_rate_limit_stops_account_but_other_account_continues(self) -> None:
        world, fleet = _fleet_for(["acc1", "acc2"])

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            if call["account_id"] == "acc1" and call["kind"] == "set_nickname":
                raise RateLimitError("slow down", retry_after=None, http_status=429)
            return {"status_code": 0}

        world.handlers["set_nickname"] = handler
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_edits(
            fleet,
            {
                "acc1": {"nickname": "N1", "signature": "S1"},
                "acc2": {"nickname": "N2"},
            },
            rate_per_minute=0.0,
            retries=1,
            backoff_s=0.5,
            max_backoff_s=10.0,
            concurrency=1,
            clock=clock,
            sleep=sleep,
        )
        self.assertFalse(report.ok)
        acc1 = report.results["acc1"]
        acc2 = report.results["acc2"]
        self.assertEqual(acc1.applied, [])
        self.assertEqual([f for f, _ in acc1.failed], ["nickname"])
        self.assertIn("RateLimitError", acc1.failed[0][1])
        self.assertEqual(acc1.skipped, ["signature"])
        self.assertEqual(acc2.applied, ["nickname"])
        self.assertEqual(acc2.failed, [])
        self.assertEqual(len(world.calls_of("set_nickname", "acc1")), 2)
        self.assertEqual(world.calls_of("set_signature", "acc1"), [])
        self.assertEqual(state["sleeps"], [0.5])
        self.assertEqual((report.applied, report.failed, report.skipped), (1, 1, 1))

    async def test_permanent_invalid_request_does_not_stop_other_fields(self) -> None:
        world, fleet = _fleet_for(["acc1"])

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            if call["kind"] == "set_nickname":
                raise InvalidRequest("nickname rejected", code="1234")
            return {"status_code": 0}

        world.handlers["set_nickname"] = handler
        report = await mod.run_edits(
            fleet,
            {"acc1": {"nickname": "Bad", "signature": "Good"}},
            rate_per_minute=0.0,
            retries=2,
            concurrency=1,
        )
        self.assertFalse(report.ok)
        self.assertEqual([f for f, _ in report.results["acc1"].failed], ["nickname"])
        self.assertEqual(report.results["acc1"].applied, ["signature"])
        self.assertEqual(len(world.calls_of("set_nickname")), 1)
        self.assertEqual(report.applied, 1)
        self.assertEqual(report.failed, 1)
        self.assertEqual(report.skipped, 0)

    async def test_auth_error_aborts_all_accounts_and_marks_remaining_skipped(self) -> None:
        world, fleet = _fleet_for(["acc1", "acc2", "acc3"])

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            if call["account_id"] == "acc1":
                raise AuthError("login expired sessionid=LEAKED_TOKEN", http_status=401)
            return {"status_code": 0}

        world.handlers["set_nickname"] = handler
        report = await mod.run_edits(
            fleet,
            {
                "acc1": {"nickname": "N1", "signature": "S1"},
                "acc2": {"nickname": "N2"},
                "acc3": {"nickname": "N3"},
            },
            rate_per_minute=0.0,
            retries=0,
            concurrency=1,
        )
        self.assertIsInstance(report.abort, AuthError)
        self.assertFalse(report.ok)
        self.assertEqual(report.applied, 0)
        self.assertEqual(report.failed, 1)
        self.assertEqual(report.skipped, 3)
        self.assertEqual(report.results["acc1"].skipped, ["signature"])
        self.assertEqual(report.results["acc2"].skipped, ["nickname"])
        self.assertEqual(report.results["acc3"].skipped, ["nickname"])
        self.assertTrue(report.results["acc1"].aborted)
        self.assertNotIn("LEAKED_TOKEN", report.results["acc1"].failed[0][1])
        self.assertIn("***", report.results["acc1"].failed[0][1])
        self.assertEqual([c["account_id"] for c in world.calls], ["acc1"])

    async def test_quota_aborts_all_accounts(self) -> None:
        world, fleet = _fleet_for(["acc1", "acc2"])

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            if call["account_id"] == "acc1":
                raise QuotaExceededError("monthly quota exceeded", plan="free", limit=2500, remaining=0)
            return {"status_code": 0}

        world.handlers["set_nickname"] = handler
        report = await mod.run_edits(
            fleet,
            {"acc1": {"nickname": "N1"}, "acc2": {"nickname": "N2"}},
            rate_per_minute=0.0,
            retries=5,
            concurrency=1,
        )
        self.assertIsInstance(report.abort, QuotaExceededError)
        self.assertEqual(report.failed, 1)
        self.assertEqual(report.skipped, 1)
        self.assertEqual(len(world.calls_of("set_nickname")), 1)

    async def test_nonzero_status_code_envelope_is_a_failure(self) -> None:
        world, fleet = _fleet_for(["acc1"])

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            return {"status_code": 3002284, "status_msg": "Slow down, you are editing too fast."}

        world.handlers["set_nickname"] = handler
        state, clock, sleep = _fake_clock_sleep()
        report = await mod.run_edits(
            fleet,
            {"acc1": {"nickname": "N"}},
            rate_per_minute=0.0,
            retries=1,
            backoff_s=0.25,
            max_backoff_s=1.0,
            concurrency=1,
            clock=clock,
            sleep=sleep,
        )
        self.assertFalse(report.ok)
        self.assertEqual(len(world.calls_of("set_nickname")), 2)
        self.assertEqual(state["sleeps"], [0.25])
        self.assertIn("3002284", report.results["acc1"].failed[0][1])

    async def test_concurrency_limits_in_flight_edits(self) -> None:
        ids = [f"acc{i}" for i in range(1, 7)]
        for limit in (2, 1):
            with self.subTest(limit=limit):
                world, fleet = _fleet_for(ids)

                async def handler(call: dict[str, Any]) -> dict[str, Any]:
                    world.active += 1
                    world.max_active = max(world.max_active, world.active)
                    try:
                        await asyncio.sleep(0.01)
                    finally:
                        world.active -= 1
                    return {"status_code": 0}

                world.handlers["set_nickname"] = handler
                report = await mod.run_edits(
                    fleet,
                    {aid: {"nickname": "N"} for aid in ids},
                    rate_per_minute=0.0,
                    concurrency=limit,
                )
                self.assertTrue(report.ok)
                self.assertEqual(report.applied, len(ids))
                self.assertEqual(world.max_active, limit)
                self.assertEqual(world.active, 0)

    async def test_concurrency_waits_do_not_hold_semaphore_during_backoff(self) -> None:
        world, fleet = _fleet_for(["acc1", "acc2"])
        attempts = {"n": 0}

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            if call["account_id"] == "acc1" and call["kind"] == "set_nickname":
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise RateLimitError("slow down", retry_after=0.2)
            return {"status_code": 0}

        world.handlers["set_nickname"] = handler
        real_sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            real_sleeps.append(delay)
            await asyncio.sleep(0)

        report = await mod.run_edits(
            fleet,
            {"acc1": {"nickname": "N1"}, "acc2": {"nickname": "N2"}},
            rate_per_minute=0.0,
            retries=1,
            backoff_s=0.0,
            max_backoff_s=1.0,
            concurrency=1,
            sleep=fake_sleep,
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.applied, 2)
        # Both accounts progress: acc2 is not blocked behind acc1 retry backoff.
        self.assertEqual([c["account_id"] for c in world.calls_of("set_nickname")], ["acc1", "acc2", "acc1"])
        self.assertEqual(real_sleeps, [0.2])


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
