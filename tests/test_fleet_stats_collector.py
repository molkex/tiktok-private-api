"""Offline tests for tiktokflow.fleet_stats and examples/fleet_stats_collector.py.

Every fleet test uses fake clients via AsyncAccountFleet(client_factory=...) or an
in-memory token bucket check; no real network is touched. The CLI test patches
build_fleet with a fake-client fleet.
"""
from __future__ import annotations

import asyncio
import csv
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tiktokflow import (
    AsyncAccountFleet,
    JsonAccountStore,
    MemoryAccountStore,
    QuotaExceededError,
    RateLimitError,
    ServerError,
    SessionBundle,
)
from tiktokflow.errors import InvalidRequest
from tiktokflow.fleet_stats import (
    CSV_COLUMNS,
    FleetStatsCollector,
    NoHealthyAccountsError,
    build_fleet,
    describe_proxies,
    normalize_profile,
    normalize_proxies,
    normalize_transcript,
    normalize_video,
    parse_creator_target,
)

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Fake mobile clients (duck-typed like AsyncAndroidClient / AsyncIOSClient)
# ---------------------------------------------------------------------------

def _profile_payload(name: str) -> dict[str, Any]:
    return {
        "user": {
            "uid": "uid-" + name,
            "unique_id": name,
            "nickname": name.title(),
            "sec_uid": "sec-" + name,
            "signature": "sig",
            "verified": True,
            "private_account": False,
        },
        "stats": {
            "follower_count": 100,
            "following_count": 5,
            "aweme_count": 7,
            "total_favorited": 900,
        },
    }


def _video_payload(aweme_id: str) -> dict[str, Any]:
    return {
        "aweme_detail": {
            "aweme_id": aweme_id,
            "desc": "video " + aweme_id,
            "create_time": 1700000000,
            "author": {"uid": "12", "unique_id": "alice"},
            "video": {"duration": 12000, "width": 720, "height": 1280},
            "statistics": {
                "play_count": 10,
                "digg_count": 2,
                "comment_count": 1,
                "share_count": 0,
                "collect_count": 1,
            },
        }
    }


def _transcript_payload(aweme_id: str) -> dict[str, Any]:
    return {
        "aweme_id": aweme_id,
        "language": "eng-US",
        "format": "webvtt",
        "cues": [{"start": "00:00:00.000", "end": "00:00:02.000", "text": "hello world"}],
        "text": "hello world",
        "tracks": [{"lang": "eng-US", "url": "https://cdn.example.test/en.vtt"}],
    }


class _FakeUserAPI:
    def __init__(self, client: "_FakeClient") -> None:
        self._client = client

    async def profile_other(
        self, *, user_id: str = "", sec_user_id: str = "", username: str = "", web_fallback: bool = True
    ) -> dict[str, Any]:
        call = {
            "kind": "profile",
            "account_id": self._client.account_id,
            "user_id": user_id,
            "sec_user_id": sec_user_id,
            "username": username,
            "web_fallback": web_fallback,
        }
        self._client.world.calls.append(call)
        handler = self._client.world.handlers.get("profile")
        if handler is not None:
            return await handler(call)
        name = username or user_id or sec_user_id or "unknown"
        return _profile_payload(name)


class _FakeVideoAPI:
    def __init__(self, client: "_FakeClient") -> None:
        self._client = client

    async def detail(self, aweme_id: str, *, web_fallback: bool = True) -> dict[str, Any]:
        call = {
            "kind": "video_detail",
            "account_id": self._client.account_id,
            "aweme_id": aweme_id,
            "web_fallback": web_fallback,
        }
        self._client.world.calls.append(call)
        handler = self._client.world.handlers.get("video_detail")
        if handler is not None:
            return await handler(call)
        return _video_payload(aweme_id)

    async def transcript(self, aweme_id: str, *, lang: str = "") -> dict[str, Any]:
        call = {
            "kind": "transcript",
            "account_id": self._client.account_id,
            "aweme_id": aweme_id,
            "lang": lang,
        }
        self._client.world.calls.append(call)
        handler = self._client.world.handlers.get("transcript")
        if handler is not None:
            return await handler(call)
        return _transcript_payload(aweme_id)


class _FakeClient:
    def __init__(self, world: "_FakeWorld", account_id: str) -> None:
        self.world = world
        self.account_id = account_id
        self.user = _FakeUserAPI(self)
        self.video = _FakeVideoAPI(self)


class _FakeWorld:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.handlers: dict[str, Any] = {}

    def factory(self, account_id: str, bundle: Any) -> _FakeClient:
        return _FakeClient(self, account_id)

    def calls_of(self, kind: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["kind"] == kind]


def _store_with_accounts(n: int = 2, path: Path | None = None) -> Any:
    store: Any = JsonAccountStore(path) if path is not None else MemoryAccountStore()
    for idx in range(1, n + 1):
        store.save(
            f"acc{idx}",
            SessionBundle(
                device_id=f"730000000000000000{idx}",
                install_id=f"730000000000000010{idx}",
                cookies={"sessionid": f"sess-{idx}"},
                region="US",
                platform="android",
            ),
        )
    return store


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

class TestPureHelpers(unittest.TestCase):
    def test_parse_creator_target_variants(self) -> None:
        self.assertEqual(parse_creator_target("@demo"), {"username": "demo"})
        self.assertEqual(parse_creator_target("demo"), {"username": "demo"})
        self.assertEqual(parse_creator_target("username:demo"), {"username": "demo"})
        self.assertEqual(parse_creator_target("handle:@demo"), {"username": "demo"})
        self.assertEqual(parse_creator_target("user_id:123"), {"user_id": "123"})
        self.assertEqual(parse_creator_target("uid:456"), {"user_id": "456"})
        self.assertEqual(parse_creator_target("789"), {"user_id": "789"})
        self.assertEqual(parse_creator_target("sec:MS4wABC"), {"sec_user_id": "MS4wABC"})
        self.assertEqual(parse_creator_target("sec_user_id:MS4wXYZ"), {"sec_user_id": "MS4wXYZ"})
        self.assertEqual(parse_creator_target({"username": "@x"}), {"username": "x"})
        for bad in ("", "   ", "# comment", "@", "user_id:", "username:", "a b"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_creator_target(bad)

    def test_normalize_profile_mobile_and_web_shapes(self) -> None:
        mobile = normalize_profile({
            "user": {
                "uid": 123,
                "unique_id": "demo",
                "nickname": "Demo",
                "sec_uid": "MS4w",
                "signature": "hi",
                "verified": True,
                "private_account": False,
            },
            "stats": {
                "follower_count": 100,
                "following_count": 5,
                "aweme_count": 7,
                "total_favorited": 900,
            },
        })
        self.assertEqual(mobile["uid"], "123")
        self.assertEqual(mobile["unique_id"], "demo")
        self.assertEqual(mobile["sec_user_id"], "MS4w")
        self.assertEqual(mobile["follower_count"], 100)
        self.assertEqual(mobile["following_count"], 5)
        self.assertEqual(mobile["video_count"], 7)
        self.assertEqual(mobile["heart_count"], 900)
        self.assertIs(mobile["verified"], True)
        self.assertIs(mobile["private_account"], False)
        self.assertEqual(mobile["source"], "mobile_api")

        web = normalize_profile({
            "_source": "web_scraping",
            "userInfo": {
                "user": {"id": "7", "uniqueId": "demo", "nickname": "Demo", "secUid": "MS4w"},
                "stats": {
                    "followerCount": 55,
                    "followingCount": 4,
                    "videoCount": 9,
                    "heartCount": 77,
                },
            },
        })
        self.assertEqual(web["uid"], "7")
        self.assertEqual(web["unique_id"], "demo")
        self.assertEqual(web["sec_user_id"], "MS4w")
        self.assertEqual(web["follower_count"], 55)
        self.assertEqual(web["following_count"], 4)
        self.assertEqual(web["video_count"], 9)
        self.assertEqual(web["heart_count"], 77)
        self.assertEqual(web["source"], "web_scraping")

        self.assertEqual(normalize_profile({})["uid"], "")
        self.assertIsNone(normalize_profile({})["follower_count"])

    def test_normalize_video_mobile_and_web_shapes(self) -> None:
        mobile = normalize_video({
            "aweme_detail": {
                "aweme_id": "7001",
                "desc": "hello",
                "create_time": 1700000000,
                "author": {"uid": "12", "unique_id": "alice"},
                "video": {"duration": 12000, "width": 720, "height": 1280},
                "statistics": {
                    "play_count": 100,
                    "digg_count": 10,
                    "comment_count": 3,
                    "share_count": 2,
                    "collect_count": 1,
                },
            }
        })
        self.assertEqual(mobile["aweme_id"], "7001")
        self.assertEqual(mobile["desc"], "hello")
        self.assertEqual(mobile["create_time"], 1700000000)
        self.assertEqual(mobile["author_uid"], "12")
        self.assertEqual(mobile["author_unique_id"], "alice")
        self.assertEqual(mobile["duration_ms"], 12000)
        self.assertEqual((mobile["width"], mobile["height"]), (720, 1280))
        self.assertEqual(mobile["play_count"], 100)
        self.assertEqual(mobile["digg_count"], 10)
        self.assertEqual(mobile["comment_count"], 3)
        self.assertEqual(mobile["share_count"], 2)
        self.assertEqual(mobile["collect_count"], 1)
        self.assertEqual(mobile["source"], "mobile_api")

        web = normalize_video({
            "_source": "web_api",
            "aweme_detail": {
                "id": "7002",
                "desc": "web",
                "createTime": 1700,
                "author": {"id": "5", "uniqueId": "bob"},
                "video": {"duration": 5000, "width": 1080, "height": 1920},
                "stats": {"playCount": 9, "diggCount": 2, "commentCount": 1, "shareCount": 0, "collectCount": 4},
            },
        })
        self.assertEqual(web["aweme_id"], "7002")
        self.assertEqual(web["create_time"], 1700)
        self.assertEqual(web["author_unique_id"], "bob")
        self.assertEqual(web["play_count"], 9)
        self.assertEqual(web["collect_count"], 4)
        self.assertEqual(web["source"], "web_api")
        self.assertEqual(normalize_video({})["aweme_id"], "")

    def test_normalize_transcript(self) -> None:
        tr = normalize_transcript({
            "aweme_id": "7001",
            "language": "eng-US",
            "format": "webvtt",
            "cues": [{"start": "0", "end": "1", "text": "Hi"}],
            "text": "Hi",
            "tracks": [{}, {}],
        })
        self.assertEqual(tr["aweme_id"], "7001")
        self.assertEqual(tr["language"], "eng-US")
        self.assertEqual(tr["cue_count"], 1)
        self.assertEqual(tr["track_count"], 2)
        self.assertEqual(tr["text"], "Hi")
        empty = normalize_transcript({"aweme_id": "1", "cues": [], "text": ""})
        self.assertEqual(empty["cue_count"], 0)
        self.assertEqual(empty["text"], "")

    def test_proxy_normalization_and_credential_free_description(self) -> None:
        proxies = normalize_proxies([
            " http://user:supersecret@proxy.example:8080 ",
            "socks5://user:supersecret@proxy.example:1080",
            "http://user:supersecret@proxy.example:8080",
            "",
            "# comment",
        ])
        self.assertEqual(len(proxies), 2)
        self.assertEqual(proxies[0], "http://user:supersecret@proxy.example:8080")
        desc = describe_proxies(proxies)
        self.assertEqual(desc, "2 proxy(ies) [http, socks5]")
        self.assertNotIn("supersecret", desc)
        self.assertNotIn("proxy.example", desc)
        for bad in ("ftp://user:supersecret@proxy.example:21", "not-a-url", "http://"):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                normalize_proxies([bad])
            self.assertNotIn("supersecret", str(caught.exception))


# ---------------------------------------------------------------------------
# Collector behavior over AsyncAccountFleet
# ---------------------------------------------------------------------------

class TestFleetStatsCollector(unittest.IsolatedAsyncioTestCase):
    async def test_collects_profiles_videos_transcripts_across_json_store_pool(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts_path = Path(td) / "accounts.json"
            store = _store_with_accounts(2, path=accounts_path)
            world = _FakeWorld()
            fleet = AsyncAccountFleet(store, client_factory=world.factory, cooldown=0.05, ban_threshold=5)
            jsonl = Path(td) / "out" / "stats.jsonl"
            csv_path = Path(td) / "out" / "stats.csv"
            try:
                loaded = await fleet.load_all()
                self.assertEqual(loaded, ["acc1", "acc2"])
                collector = FleetStatsCollector(fleet, jsonl_path=jsonl, csv_path=csv_path)
                try:
                    records = await collector.collect(
                        creators=["@demo", "user_id:42", "sec:MS4wSEC"],
                        videos=["7001", "7002"],
                    )
                finally:
                    collector.close()
                status = fleet.status()
            finally:
                await fleet.close()

            self.assertEqual(len(records), 7)
            self.assertEqual(
                [r["record_type"] for r in records],
                ["profile", "profile", "profile", "video", "transcript", "video", "transcript"],
            )
            self.assertTrue(all(r["ok"] for r in records))
            # Round-robin across the two accounts (sequential collection).
            self.assertEqual(
                [r["account_id"] for r in records],
                ["acc1", "acc2", "acc1", "acc2", "acc1", "acc2", "acc1"],
            )
            # Correct endpoints, keyword arguments and client round-robin.
            profiles = world.calls_of("profile")
            self.assertEqual([p["account_id"] for p in profiles], ["acc1", "acc2", "acc1"])
            self.assertEqual(profiles[0]["username"], "demo")
            self.assertEqual(profiles[1]["user_id"], "42")
            self.assertEqual(profiles[2]["sec_user_id"], "MS4wSEC")
            self.assertTrue(all(p["web_fallback"] is True for p in profiles))
            self.assertEqual(
                [(d["aweme_id"], d["account_id"]) for d in world.calls_of("video_detail")],
                [("7001", "acc2"), ("7002", "acc2")],
            )
            self.assertEqual(
                [(t["aweme_id"], t["account_id"], t["lang"]) for t in world.calls_of("transcript")],
                [("7001", "acc1", ""), ("7002", "acc1", "")],
            )

            # Normalized data on records.
            self.assertEqual(records[0]["data"]["unique_id"], "demo")
            self.assertEqual(records[0]["data"]["follower_count"], 100)
            self.assertEqual(records[3]["data"]["aweme_id"], "7001")
            self.assertEqual(records[3]["data"]["play_count"], 10)
            self.assertEqual(records[4]["data"]["text"], "hello world")
            self.assertEqual(records[4]["data"]["cue_count"], 1)
            self.assertIn("raw", records[0])

            # JSONL: one object per record, freshly flushed.
            lines = jsonl.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 7)
            parsed = [json.loads(line) for line in lines]
            self.assertEqual([p["record_type"] for p in parsed], [r["record_type"] for r in records])
            self.assertIn("raw", parsed[4])
            self.assertEqual(parsed[4]["raw"]["text"], "hello world")

            # CSV: header + flat rows, atomic write left no temp files behind.
            self.assertEqual(sorted(p.name for p in (Path(td) / "out").iterdir()), ["stats.csv", "stats.jsonl"])
            with csv_path.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 7)
            header = rows[0].keys()
            for column in ("record_type", "ok", "account_id", "unique_id", "aweme_id", "play_count", "transcript_text", "target_kind", "target_value", "error_type"):
                self.assertIn(column, header)
            self.assertEqual(rows[0]["record_type"], "profile")
            self.assertEqual(rows[0]["ok"], "true")
            self.assertEqual(rows[0]["unique_id"], "demo")
            self.assertEqual(rows[0]["follower_count"], "100")
            self.assertEqual(rows[0]["target_value"], "@demo")
            self.assertEqual(rows[3]["record_type"], "video")
            self.assertEqual(rows[3]["play_count"], "10")
            self.assertEqual(rows[4]["record_type"], "transcript")
            self.assertEqual(rows[4]["transcript_text"], "hello world")
            self.assertEqual(rows[4]["cue_count"], "1")
            self.assertEqual(rows[4]["account_id"], "acc1")
            self.assertEqual(len(rows[0]), len(CSV_COLUMNS))

            self.assertEqual(status["acc1"]["total_successes"], 4)
            self.assertEqual(status["acc2"]["total_successes"], 3)
            self.assertEqual(sum(h["total_requests"] for h in status.values()), 7)

    async def test_include_raw_false_and_selective_collection_methods(self) -> None:
        store = _store_with_accounts(1)
        world = _FakeWorld()
        fleet = AsyncAccountFleet(store, client_factory=world.factory)
        try:
            await fleet.load_all()
            collector = FleetStatsCollector(fleet, include_raw=False, transcript_lang="eng-US")
            records = await collector.collect(
                creators=["@demo"],
                videos=["7001"],
                include_profiles=False,
                include_transcripts=False,
            )
            self.assertEqual([r["record_type"] for r in records], ["video"])
            self.assertNotIn("raw", records[0])
            pair = await collector.collect_video("7002")
            self.assertEqual([r["record_type"] for r in pair], ["video", "transcript"])
            self.assertEqual(len(collector.records), 3)
            self.assertEqual(world.calls_of("transcript")[-1]["lang"], "eng-US")
            self.assertEqual(len(await collector.collect()), 0)
        finally:
            await fleet.close()

    async def test_per_account_pacing_derives_min_interval_from_rate_limit(self) -> None:
        store = _store_with_accounts(1)
        world = _FakeWorld()
        fleet = AsyncAccountFleet(store, client_factory=world.factory)
        try:
            await fleet.load_all()
            clock_state = {"t": 0.0}
            sleeps: list[float] = []

            async def fake_sleep(delay: float) -> None:
                sleeps.append(round(delay, 6))
                clock_state["t"] += delay

            collector = FleetStatsCollector(
                fleet,
                rate_limit=2.0,
                clock=lambda: clock_state["t"],
                sleep=fake_sleep,
                max_attempts=1,
            )
            try:
                self.assertEqual(collector.min_interval_s, 0.5)
                records = await collector.collect(
                    creators=["@a", "@b", "@c"], include_videos=False, include_transcripts=False
                )
            finally:
                collector.close()
            self.assertTrue(all(r["ok"] for r in records))
            # Slots at t=0, 0.5, 1.0 for the single account: two 0.5s waits.
            self.assertEqual(sleeps, [0.5, 0.5])
            self.assertEqual(clock_state["t"], 1.0)
            self.assertEqual([c["account_id"] for c in world.calls], ["acc1", "acc1", "acc1"])
            # Explicit min_interval_s overrides the rate_limit-derived spacing.
            override = FleetStatsCollector(fleet, rate_limit=2.0, min_interval_s=0.25)
            self.assertEqual(override.min_interval_s, 0.25)
        finally:
            await fleet.close()

    async def test_build_fleet_wires_proxy_rotation_and_per_client_rate_limiter(self) -> None:
        store = _store_with_accounts(2)
        proxies = ["http://127.0.0.1:18080", "socks5://127.0.0.1:11080"]
        fleet = build_fleet(
            store,
            platform="android",
            api_key="sk_test_placeholder",
            signing_server="https://sign.example.test",
            proxies=proxies,
            proxy_rotate="random",
            rate_limit=2.5,
            timeout=12.0,
            cooldown=45.0,
            ban_threshold=4,
        )
        signers: list[Any] = []
        try:
            loaded = await fleet.load_all()
            self.assertEqual(loaded, ["acc1", "acc2"])
            first = fleet.get("acc1")
            second = fleet.get("acc2")
            signers = [getattr(c, "_signer", None) for c in (first, second)]
            for client in (first, second):
                transport = client.transport
                self.assertEqual(transport._proxy_list, proxies)
                self.assertEqual(transport._proxy_rotate, "random")
                self.assertIsNotNone(transport.rate_limiter)
                self.assertEqual(transport.rate_limiter.rate, 2.5)
                self.assertEqual(transport._timeout, 12.0)
            # Every account gets its own limiter bucket (per-account, not global).
            self.assertIsNot(first.transport.rate_limiter, second.transport.rate_limiter)
            self.assertEqual(fleet.cooldown, 45.0)
            self.assertEqual(fleet.ban_threshold, 4)
        finally:
            await fleet.close()
            for signer in signers:
                if signer is not None and hasattr(signer, "aclose"):
                    await signer.aclose()

    async def test_build_fleet_config_validation(self) -> None:
        store = _store_with_accounts(1)
        with self.assertRaises(ValueError):
            build_fleet(store, platform="android")  # no api key and no custom factory/signer
        with self.assertRaises(ValueError):
            build_fleet(store, api_key="sk_test_placeholder", proxies=["ftp://user:secret@host:21"])
        with self.assertRaises(ValueError):
            build_fleet(store, api_key="sk_test_placeholder", proxy_rotate="sequential")
        with self.assertRaises(ValueError):
            build_fleet(store, api_key="sk_test_placeholder", rate_limit=0)
        # A custom client_factory does not need an API key.
        fleet = build_fleet(store, platform="android", client_factory=_FakeWorld().factory)
        await fleet.close()

    async def test_rate_limit_rotates_to_healthy_account_and_marks_cooldown(self) -> None:
        store = _store_with_accounts(2)
        world = _FakeWorld()

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            if call["username"] == "limited" and call["account_id"] == "acc1":
                raise RateLimitError("slow down", retry_after=30.0)
            return _profile_payload(call["username"])

        world.handlers["profile"] = handler
        fleet = AsyncAccountFleet(store, client_factory=world.factory, cooldown=30.0, ban_threshold=5)
        try:
            await fleet.load_all()
            collector = FleetStatsCollector(fleet, max_attempts=3)
            record = await collector.collect_profile(username="limited")
            self.assertTrue(record["ok"])
            self.assertEqual(record["account_id"], "acc2")
            self.assertEqual(record["attempts"], 2)
            self.assertEqual(record["data"]["unique_id"], "limited")
            status = fleet.status()
            self.assertEqual(status["acc1"]["rate_limit_hits"], 1)
            self.assertTrue(status["acc1"]["cooling_down"])
            self.assertEqual(status["acc1"]["total_successes"], 0)
            self.assertEqual(status["acc2"]["total_successes"], 1)
            self.assertEqual([c["account_id"] for c in world.calls], ["acc1", "acc2"])
            # account_id is the one that answered; the cooled account is skipped afterwards.
            next_record = await collector.collect_profile(username="next")
            self.assertTrue(next_record["ok"])
            self.assertEqual(next_record["account_id"], "acc2")
            self.assertEqual([c["account_id"] for c in world.calls], ["acc1", "acc2", "acc2"])
        finally:
            await fleet.close()

    async def test_server_errors_retry_then_return_error_record(self) -> None:
        store = _store_with_accounts(2)
        world = _FakeWorld()

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            raise ServerError("upstream unavailable", http_status=503)

        world.handlers["profile"] = handler
        fleet = AsyncAccountFleet(store, client_factory=world.factory, cooldown=1.0, ban_threshold=5)
        try:
            await fleet.load_all()
            collector = FleetStatsCollector(fleet, max_attempts=2, retry_backoff_s=0.0)
            record = await collector.collect_profile(username="flaky")
            self.assertFalse(record["ok"])
            self.assertIsNone(record["data"])
            self.assertEqual(record["attempts"], 2)
            self.assertEqual(record["error"]["type"], "ServerError")
            self.assertEqual(record["error"]["message"], "upstream unavailable")
            self.assertEqual(record["error"]["http_status"], 503)
            self.assertEqual([c["account_id"] for c in world.calls], ["acc1", "acc2"])
            status = fleet.status()
            self.assertEqual(status["acc1"]["error_count"], 1)
            self.assertEqual(status["acc2"]["error_count"], 1)
            self.assertFalse(status["acc1"]["banned"])
        finally:
            await fleet.close()

    async def test_target_level_errors_do_not_poison_account_health(self) -> None:
        store = _store_with_accounts(1)
        world = _FakeWorld()

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            raise InvalidRequest("private or unknown creator")

        world.handlers["profile"] = handler
        fleet = AsyncAccountFleet(store, client_factory=world.factory, ban_threshold=2)
        try:
            await fleet.load_all()
            collector = FleetStatsCollector(fleet, max_attempts=3)
            for _ in range(3):
                record = await collector.collect_profile(username="bad")
                self.assertFalse(record["ok"])
                self.assertEqual(record["attempts"], 1)
                self.assertEqual(record["error"]["type"], "InvalidRequest")
                self.assertIsNone(record["data"])
            status = fleet.status()["acc1"]
            self.assertEqual(status["total_successes"], 3)
            self.assertEqual(status["error_count"], 0)
            self.assertEqual(status["total_requests"], 3)
            self.assertFalse(status["banned"])
        finally:
            await fleet.close()

    async def test_empty_responses_become_errors_except_empty_transcript(self) -> None:
        store = _store_with_accounts(1)
        world = _FakeWorld()

        async def profile_handler(call: dict[str, Any]) -> dict[str, Any]:
            return {}

        async def detail_handler(call: dict[str, Any]) -> dict[str, Any]:
            return {"status_code": 0}

        async def transcript_handler(call: dict[str, Any]) -> dict[str, Any]:
            return {"aweme_id": call["aweme_id"], "language": "", "format": "", "cues": [], "text": "", "tracks": []}

        world.handlers["profile"] = profile_handler
        world.handlers["video_detail"] = detail_handler
        world.handlers["transcript"] = transcript_handler
        fleet = AsyncAccountFleet(store, client_factory=world.factory)
        try:
            await fleet.load_all()
            collector = FleetStatsCollector(fleet, max_attempts=2)
            profile_record = await collector.collect_profile(username="missing")
            self.assertFalse(profile_record["ok"])
            self.assertEqual(profile_record["error"]["type"], "EmptyResponse")
            self.assertEqual(profile_record["attempts"], 1)
            detail_record = await collector.collect_video_detail("404")
            self.assertFalse(detail_record["ok"])
            self.assertEqual(detail_record["error"]["type"], "EmptyResponse")
            self.assertEqual(detail_record["attempts"], 1)
            transcript_record = await collector.collect_video_transcript("404")
            self.assertTrue(transcript_record["ok"])
            self.assertEqual(transcript_record["data"]["cue_count"], 0)
            self.assertEqual(transcript_record["data"]["text"], "")
            self.assertEqual(transcript_record["data"]["aweme_id"], "404")
            self.assertEqual(fleet.status()["acc1"]["error_count"], 0)
        finally:
            await fleet.close()

    async def test_quota_exhausted_aborts_and_flushes_partial_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = _store_with_accounts(1)
            world = _FakeWorld()

            async def handler(call: dict[str, Any]) -> dict[str, Any]:
                if call["username"] == "quota":
                    raise QuotaExceededError(
                        "monthly quota exceeded",
                        plan="free",
                        limit=2500,
                        remaining=0,
                        reset_at="2027-01-01T00:00:00Z",
                        upgrade_url="https://example.test/upgrade",
                    )
                return _profile_payload(call["username"])

            world.handlers["profile"] = handler
            fleet = AsyncAccountFleet(store, client_factory=world.factory)
            jsonl = Path(td) / "stats.jsonl"
            csv_path = Path(td) / "stats.csv"
            collector = FleetStatsCollector(fleet, jsonl_path=jsonl, csv_path=csv_path, max_attempts=3)
            try:
                await fleet.load_all()
                with self.assertRaises(QuotaExceededError):
                    try:
                        await collector.collect(
                            creators=["@ok", "@quota", "@after"],
                            include_videos=False,
                            include_transcripts=False,
                        )
                    finally:
                        collector.close()
                status = fleet.status()["acc1"]
            finally:
                await fleet.close()
            self.assertEqual(len(collector.records), 1)
            self.assertTrue(collector.records[0]["ok"])
            self.assertEqual(collector.records[0]["target"]["username"], "ok")
            self.assertEqual(len(jsonl.read_text(encoding="utf-8").splitlines()), 1)
            with csv_path.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["unique_id"], "ok")
            self.assertEqual(status["rate_limit_hits"], 1)
            self.assertTrue(status["cooling_down"])

    async def test_all_accounts_banned_raises_no_healthy_accounts(self) -> None:
        store = _store_with_accounts(1)
        world = _FakeWorld()

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            raise ServerError("down", http_status=503)

        world.handlers["profile"] = handler
        fleet = AsyncAccountFleet(store, client_factory=world.factory, ban_threshold=1, cooldown=0.0)
        try:
            await fleet.load_all()
            collector = FleetStatsCollector(fleet, max_attempts=1, retry_backoff_s=0.0)
            first = await collector.collect_profile(username="a")
            self.assertFalse(first["ok"])
            self.assertTrue(fleet.status()["acc1"]["banned"])
            with self.assertRaises(NoHealthyAccountsError):
                await collector.collect_profile(username="b")
            self.assertEqual(len(collector.records), 1)
        finally:
            await fleet.close()

    async def test_concurrency_runs_multiple_workers_against_distinct_accounts(self) -> None:
        store = _store_with_accounts(2)
        world = _FakeWorld()
        active = 0
        max_active = 0

        async def handler(call: dict[str, Any]) -> dict[str, Any]:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            try:
                await asyncio.sleep(0.02)
            finally:
                active -= 1
            return _profile_payload(call["username"])

        world.handlers["profile"] = handler
        fleet = AsyncAccountFleet(store, client_factory=world.factory)
        try:
            await fleet.load_all()
            collector = FleetStatsCollector(fleet, concurrency=2)
            records = await collector.collect(
                creators=["@a", "@b", "@c", "@d"], include_videos=False, include_transcripts=False
            )
            self.assertEqual(len(records), 4)
            self.assertTrue(all(r["ok"] for r in records))
            self.assertEqual(max_active, 2)
            self.assertEqual(sorted(r["account_id"] for r in records), ["acc1", "acc1", "acc2", "acc2"])
        finally:
            await fleet.close()


# ---------------------------------------------------------------------------
# examples/fleet_stats_collector.py CLI
# ---------------------------------------------------------------------------

def _load_example(name: str):
    path = ROOT / "examples" / name
    spec = importlib.util.spec_from_file_location("example_" + name.replace(".py", ""), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class TestCollectorExampleCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_example("fleet_stats_collector.py")

    def test_add_account_accepts_raw_sessionid_and_cookie_header(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            with self.assertLogs("fleet_stats_collector", level="INFO") as logs:
                rc = self.mod.main([
                    "--accounts", str(accounts),
                    "--add-account", "acc1=raw_session_abc",
                    "--add-account", "acc2=sessionid=cookie_sid; sid_tt=tt_sid",
                ])
            self.assertEqual(rc, 0)
            store = JsonAccountStore(accounts)
            self.assertEqual(store.list_ids(), ["acc1", "acc2"])
            self.assertEqual(store.load("acc1").cookies["sessionid"], "raw_session_abc")
            self.assertEqual(store.load("acc2").cookies["sessionid"], "cookie_sid")
            self.assertEqual(store.load("acc2").cookies["sid_tt"], "tt_sid")
            text = "\n".join(logs.output)
            self.assertIn("Saved 2 account session(s)", text)
            self.assertNotIn("raw_session_abc", text)
            self.assertNotIn("cookie_sid", text)
            # Malformed spec fails cleanly without echoing the value.
            with self.assertLogs("fleet_stats_collector", level="ERROR") as err_logs:
                rc_bad = self.mod.main(["--accounts", str(accounts), "--add-account", "acc3"])
            self.assertEqual(rc_bad, 2)
            self.assertNotIn("placeholder_value", "\n".join(err_logs.output))

    def test_dry_run_validates_config_without_network_or_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _store_with_accounts(2, path=accounts)
            creators = Path(td) / "creators.txt"
            creators.write_text("# comment\n@demo\nuser_id:42\n\nsec:MS4wSEC\n", encoding="utf-8")
            videos = Path(td) / "videos.txt"
            videos.write_text("# comment\n7001\n7002\n7001\n", encoding="utf-8")
            jsonl = Path(td) / "stats.jsonl"
            csv_path = Path(td) / "stats.csv"
            with self.assertLogs("fleet_stats_collector", level="INFO") as logs:
                rc = self.mod.main([
                    "--accounts", str(accounts),
                    "--creators-file", str(creators),
                    "--videos-file", str(videos),
                    "--jsonl", str(jsonl),
                    "--csv", str(csv_path),
                    "--proxy", "http://user:supersecret@127.0.0.1:8080",
                    "--proxy", "socks5://user:supersecret@127.0.0.1:1080",
                    "--proxy-rotate", "random",
                    "--rate-limit", "1.5",
                    "--concurrency", "2",
                    "--dry-run",
                ])
            self.assertEqual(rc, 0)
            self.assertFalse(jsonl.exists())
            self.assertFalse(csv_path.exists())
            output = "\n".join(logs.output)
            self.assertIn("Dry run", output)
            self.assertIn("Accounts: 2", output)
            self.assertIn("3 creator(s), 2 video(s)", output)
            self.assertIn("2 proxy(ies) [http, socks5]", output)
            self.assertIn("1.5 req/s/account", output)
            self.assertIn("concurrency=2", output)
            self.assertNotIn("supersecret", output)
            self.assertNotIn("127.0.0.1", output)
            # No targets -> usage error.
            with self.assertLogs("fleet_stats_collector", level="ERROR") as err:
                self.assertEqual(self.mod.main(["--accounts", str(accounts), "--dry-run"]), 2)
            self.assertIn("No targets", "\n".join(err.output))
            # Invalid proxy scheme -> usage error, secret not echoed.
            with self.assertLogs("fleet_stats_collector", level="ERROR") as err:
                rc_bad_proxy = self.mod.main([
                    "--accounts", str(accounts), "--creator", "@demo",
                    "--proxy", "ftp://user:supersecret@127.0.0.1:21", "--dry-run",
                ])
            self.assertEqual(rc_bad_proxy, 2)
            self.assertNotIn("supersecret", "\n".join(err.output))
            # Invalid creator target -> usage error.
            with self.assertLogs("fleet_stats_collector", level="ERROR") as err:
                self.assertEqual(self.mod.main(["--accounts", str(accounts), "--creator", "@", "--dry-run"]), 2)
            self.assertIn("Invalid creator target", "\n".join(err.output))
            # Missing API key -> usage error before any fleet/network work.
            with patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": ""}), \
                    self.assertLogs("fleet_stats_collector", level="ERROR") as err:
                rc_no_key = self.mod.main([
                    "--accounts", str(accounts), "--creator", "@demo",
                    "--jsonl", str(jsonl), "--csv", str(csv_path),
                ])
            self.assertEqual(rc_no_key, 2)
            self.assertIn("Missing API key", "\n".join(err.output))
            self.assertFalse(jsonl.exists())

    def test_executes_collection_with_fake_client_fleet(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _store_with_accounts(2, path=accounts)
            world = _FakeWorld()
            captured: dict[str, Any] = {}
            fleet_holder: dict[str, Any] = {}

            def fake_build_fleet(store_path: Any, **kwargs: Any) -> AsyncAccountFleet:
                captured["store_path"] = store_path
                captured.update(kwargs)
                fleet = AsyncAccountFleet(
                    JsonAccountStore(store_path),
                    client_factory=world.factory,
                    cooldown=kwargs.get("cooldown", 60.0),
                    ban_threshold=kwargs.get("ban_threshold", 5),
                )
                fleet_holder["fleet"] = fleet
                return fleet

            jsonl = Path(td) / "out" / "stats.jsonl"
            csv_path = Path(td) / "out" / "stats.csv"
            env = {"TIKTOKFLOW_API_KEY": "sk_test_placeholder", "TIKTOKFLOW_SIGNING_SERVER": "https://sign.example.test"}
            with patch.object(self.mod, "build_fleet", side_effect=fake_build_fleet), \
                    patch.dict(os.environ, env), \
                    self.assertLogs("fleet_stats_collector", level="INFO") as logs:
                rc = self.mod.main([
                    "--accounts", str(accounts),
                    "--creator", "@demo",
                    "--video", "7001",
                    "--jsonl", str(jsonl),
                    "--csv", str(csv_path),
                    "--rate-limit", "0",
                    "--proxy", "http://user:proxysecret@127.0.0.1:8080",
                    "--proxy-rotate", "round_robin",
                    "--max-attempts", "2",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(captured["store_path"], accounts)
            self.assertEqual(captured["platform"], "android")
            self.assertEqual(captured["api_key"], "sk_test_placeholder")
            self.assertEqual(captured["signing_server"], "https://sign.example.test")
            self.assertEqual(captured["proxies"], ["http://user:proxysecret@127.0.0.1:8080"])
            self.assertEqual(captured["proxy_rotate"], "round_robin")
            self.assertIsNone(captured["rate_limit"])  # 0 disables per-account limit
            self.assertEqual(captured["cooldown"], 60.0)
            self.assertEqual(captured["ban_threshold"], 5)
            self.assertEqual(captured["timeout"], 30.0)
            # Fleet was closed after the run and all three record types were written.
            self.assertEqual(len(fleet_holder["fleet"]), 0)
            lines = jsonl.read_text(encoding="utf-8").splitlines()
            self.assertEqual([json.loads(line)["record_type"] for line in lines], ["profile", "video", "transcript"])
            with csv_path.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(row["ok"] == "true" for row in rows))
            output = "\n".join(logs.output)
            self.assertIn("Collected 3 record(s): 3 ok, 0 failed", output)
            self.assertIn("profile=1/1, video=1/1, transcript=1/1", output)
            self.assertNotIn("sk_test_placeholder", output)
            self.assertNotIn("proxysecret", output)
            self.assertNotIn("127.0.0.1", output)

    def test_no_csv_flag_skips_csv_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accounts = Path(td) / "accounts.json"
            _store_with_accounts(1, path=accounts)
            world = _FakeWorld()
            jsonl = Path(td) / "stats.jsonl"
            csv_path = Path(td) / "stats.csv"

            def fake_build_fleet(store_path: Any, **kwargs: Any) -> AsyncAccountFleet:
                return AsyncAccountFleet(JsonAccountStore(store_path), client_factory=world.factory)

            with patch.object(self.mod, "build_fleet", side_effect=fake_build_fleet), \
                    patch.dict(os.environ, {"TIKTOKFLOW_API_KEY": "sk_test_placeholder"}), \
                    self.assertLogs("fleet_stats_collector", level="INFO"):
                rc = self.mod.main([
                    "--accounts", str(accounts),
                    "--creator", "@demo",
                    "--jsonl", str(jsonl),
                    "--csv", str(csv_path),
                    "--no-csv",
                ])
            self.assertEqual(rc, 0)
            self.assertTrue(jsonl.exists())
            self.assertFalse(csv_path.exists())
            self.assertEqual(len(jsonl.read_text(encoding="utf-8").splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
