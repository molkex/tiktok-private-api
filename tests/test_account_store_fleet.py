"""Unit tests for AccountStore backends, AsyncAccountFleet, unified from_session, and async parity additions."""
from __future__ import annotations

import ast
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import tiktokflow
from tiktokflow import (
    AccountStore,
    AsyncAccountFleet,
    AsyncWebClient,
    JsonAccountStore,
    MemoryAccountStore,
    PostgresAccountStore,
    RedisAccountStore,
    SessionBundle,
)
from tiktokflow.android.async_client import AsyncAndroidClient
from tiktokflow.android.client import AndroidClient
from tiktokflow.android.device import Device
from tiktokflow.api.async_endpoints import AsyncSearchAPI, AsyncVideoAPI
from tiktokflow.errors import RateLimitError, ServerError
from tiktokflow.ios.async_client import AsyncIOSClient
from tiktokflow.ios.client import IOSClient


class _FakeSigner:
    def sign(self, **kw):
        return {"X-Gorgon": "g1", "x-ss-req-ticket": "1"}, 1700000000

    async def async_sign(self, **kw):
        return {"X-Gorgon": "g1", "x-ss-req-ticket": "1"}, 1700000000


class _FakeSyncRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    def set(self, k: str, v: str) -> bool:
        self.kv[k] = v
        return True

    def get(self, k: str) -> str | None:
        return self.kv.get(k)

    def delete(self, k: str) -> int:
        return 1 if self.kv.pop(k, None) is not None else 0

    def scan_iter(self, match: str = "*"):
        prefix = match.rstrip("*")
        for k in list(self.kv.keys()):
            if k.startswith(prefix):
                yield k.encode("utf-8")


class _FakeAsyncRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    async def set(self, k: str, v: str) -> bool:
        self.kv[k] = v
        return True

    async def get(self, k: str) -> str | None:
        return self.kv.get(k)

    async def delete(self, k: str) -> int:
        return 1 if self.kv.pop(k, None) is not None else 0

    async def keys(self, pattern: str = "*") -> list[bytes]:
        prefix = pattern.rstrip("*")
        return [k.encode("utf-8") for k in self.kv if k.startswith(prefix)]


class _FakeAsyncPgPool:
    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, float]] = {}

    def acquire(self):
        pool = self

        class _Ctx:
            async def __aenter__(self):
                return pool

            async def __aexit__(self, *args):
                return False

        return _Ctx()

    async def execute(self, sql: str, *args) -> None:
        if sql.startswith("CREATE TABLE"):
            return
        if sql.startswith("INSERT INTO"):
            aid, payload, ts = args
            self.rows[aid] = (payload, ts)

    async def fetchrow(self, sql: str, *args):
        if sql.startswith("SELECT payload"):
            rec = self.rows.get(args[0])
            return {"payload": rec[0]} if rec else None
        if sql.startswith("DELETE FROM"):
            rec = self.rows.pop(args[0], None)
            return {"account_id": args[0]} if rec else None
        return None

    async def fetch(self, sql: str, *args):
        return [{"account_id": k} for k in sorted(self.rows)]


class TestAccountStores(unittest.TestCase):
    def _sample_bundle(self, idx: int = 1) -> SessionBundle:
        return SessionBundle(
            device_id=f"730000000000000000{idx}",
            install_id=f"730000000000000010{idx}",
            cookies={"sessionid": f"sess-{idx}", "sid_tt": f"sid-{idx}"},
            region="US",
            store_idc="useast2a",
            platform="android",
        )

    def test_memory_and_json_stores(self) -> None:
        mem = MemoryAccountStore()
        self.assertIsInstance(mem, AccountStore)
        b1 = self._sample_bundle(1)
        mem.save("acc1", b1)
        self.assertEqual(mem.list_ids(), ["acc1"])
        loaded = mem.load("acc1")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.cookies["sessionid"], "sess-1")
        loaded.cookies["sessionid"] = "mutated"
        self.assertEqual(mem.load("acc1").cookies["sessionid"], "sess-1")
        self.assertTrue(mem.delete("acc1"))
        self.assertFalse(mem.delete("acc1"))
        self.assertIsNone(mem.load("acc1"))

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "nested" / "accounts.json"
            js = JsonAccountStore(path)
            self.assertIsInstance(js, AccountStore)
            self.assertEqual(js.list_ids(), [])
            js.save("a1", b1)
            js.save("a2", self._sample_bundle(2))
            reloaded = JsonAccountStore(path)
            self.assertEqual(reloaded.list_ids(), ["a1", "a2"])
            self.assertEqual(reloaded.load("a2").device_id, "7300000000000000002")
            self.assertTrue(reloaded.delete("a1"))
            self.assertEqual(reloaded.list_ids(), ["a2"])

    def test_sync_redis_and_sqlite_postgres_stores(self) -> None:
        redis = RedisAccountStore(_FakeSyncRedis(), prefix="tt:acct:")
        self.assertIsInstance(redis, AccountStore)
        redis.save("u1", self._sample_bundle(1))
        self.assertEqual(redis.list_ids(), ["u1"])
        self.assertEqual(redis.load("u1").cookies["sessionid"], "sess-1")
        self.assertTrue(redis.delete("u1"))
        self.assertIsNone(redis.load("u1"))

        with self.assertRaises(ValueError):
            PostgresAccountStore(None, table="bad; DROP TABLE x")

        conn = sqlite3.connect(":memory:")
        try:
            pg = PostgresAccountStore(conn, table="tt_accounts")
            self.assertIsInstance(pg, AccountStore)
            pg.save("u1", self._sample_bundle(1))
            pg.save("u1", self._sample_bundle(2))
            self.assertEqual(pg.list_ids(), ["u1"])
            self.assertEqual(pg.load("u1").cookies["sessionid"], "sess-2")
            self.assertTrue(pg.delete("u1"))
            self.assertFalse(pg.delete("u1"))
            self.assertIsNone(pg.load("u1"))
        finally:
            conn.close()

    def test_core_fleet_has_zero_os_imports_and_top_exports(self) -> None:
        fleet_path = Path(__file__).resolve().parents[1] / "tiktokflow" / "core" / "fleet.py"
        tree = ast.parse(fleet_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn("android", alias.name)
                    self.assertNotIn("ios", alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                self.assertNotIn("android", mod)
                self.assertNotIn("ios", mod)

        self.assertIs(tiktokflow.AsyncWebClient, AsyncWebClient)
        for name in (
            "AsyncWebClient",
            "AccountStore",
            "MemoryAccountStore",
            "JsonAccountStore",
            "RedisAccountStore",
            "PostgresAccountStore",
            "AsyncAccountFleet",
        ):
            self.assertIn(name, tiktokflow.__all__)


class TestAsyncStoresFleetAndFromSession(unittest.IsolatedAsyncioTestCase):
    async def test_async_redis_and_postgres_pool_stores(self) -> None:
        aredis = RedisAccountStore(_FakeAsyncRedis())
        b1 = SessionBundle(device_id="d1", cookies={"sessionid": "s1"}, region="US")
        await aredis.save("a1", b1)
        self.assertEqual(await aredis.list_ids(), ["a1"])
        loaded = await aredis.load("a1")
        self.assertEqual(loaded.cookies["sessionid"], "s1")
        self.assertTrue(await aredis.delete("a1"))

        apg = PostgresAccountStore(_FakeAsyncPgPool())
        await apg.save("p1", b1)
        self.assertEqual(await apg.list_ids(), ["p1"])
        self.assertEqual((await apg.load("p1")).device_id, "d1")
        self.assertTrue(await apg.delete("p1"))
        self.assertIsNone(await apg.load("p1"))

    async def test_async_account_fleet_rotation_health_and_save_all(self) -> None:
        store = MemoryAccountStore()
        store.save("acc1", SessionBundle(device_id="1001", cookies={"sessionid": "s1"}, region="US"))
        store.save("acc2", SessionBundle(device_id="1002", cookies={"sessionid": "s2"}, region="GB"))

        signer = _FakeSigner()
        async with AsyncAccountFleet(
            store,
            platform="ios",
            signer=signer,
            cooldown=30.0,
            ban_threshold=2,
        ) as fleet:
            ids = await fleet.load_all()
            self.assertEqual(ids, ["acc1", "acc2"])
            self.assertEqual(len(fleet), 2)

            seen = []
            async with fleet.acquire() as (aid, client):
                self.assertIsInstance(client, AsyncIOSClient)
                seen.append(aid)
                client.device.import_cookies("msToken=fresh_tok")
            async with fleet.acquire() as (aid, _client):
                seen.append(aid)
            self.assertEqual(seen, ["acc1", "acc2"])

            await fleet.mark_exception("acc1", RateLimitError("slow down", retry_after=10.0))
            aid_next, _ = await fleet.checkout()
            self.assertEqual(aid_next, "acc2")
            await fleet.release(aid_next, success=True)

            await fleet.mark_error("acc1")  # consecutive_errors=2 -> banned
            self.assertTrue(fleet.status()["acc1"]["banned"])
            self.assertEqual(fleet.healthy_ids(), ["acc2"])

            await fleet.unban("acc1")
            self.assertEqual(fleet.healthy_ids(), ["acc1", "acc2"])

            saved = await fleet.save_all()
            self.assertEqual(saved, ["acc1", "acc2"])
            self.assertEqual(store.load("acc1").cookies.get("msToken"), "fresh_tok")

    async def test_unified_from_session_across_all_four_clients(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            json_path = Path(td) / "sess.json"
            json_path.write_text(
                '{"device_id":"777","install_id":"888","cookies":{"sessionid":"file-sid"},"region":"DE"}',
                encoding="utf-8",
            )
            bundle = SessionBundle(device_id="555", install_id="666", cookies={"sessionid": "b-sid"}, region="US")
            as_dict = {"device_id": "333", "install_id": "444", "cookies": {"sessionid": "dict-sid"}, "region": "GB"}

            sources = [
                (bundle, "b-sid"),
                (as_dict, "dict-sid"),
                (json_path, "file-sid"),
                ("raw_session_token_abc", "raw_session_token_abc"),
            ]
            for src, expected_sid in sources:
                for cls in (AndroidClient, AsyncAndroidClient, IOSClient, AsyncIOSClient):
                    with self.subTest(cls=cls.__name__, expected_sid=expected_sid):
                        client = cls.from_session(
                            src,
                            api_key="sk_test",
                            proxy="http://127.0.0.1:8888",
                        )
                        try:
                            self.assertEqual(client.device.session_id, expected_sid)
                            self.assertEqual(getattr(client.transport, "_proxy_list", []), ["http://127.0.0.1:8888"])
                        finally:
                            if hasattr(client, "close"):
                                res = client.close()
                                if hasattr(res, "__await__"):
                                    await res

            # Legacy AndroidClient.from_session positional compatibility
            legacy_dev = Device(region="US")
            legacy = AndroidClient.from_session(
                "legacy-sid",
                {"sid_tt": "sid-tt-1"},
                device=legacy_dev,
                user_id="4242",
                signer=_FakeSigner(),
            )
            try:
                self.assertEqual(legacy.device.session_id, "legacy-sid")
                self.assertEqual(legacy.device.user_id, "4242")
                self.assertIn("sid_tt=sid-tt-1", legacy.device.cookie_string())
            finally:
                legacy.close()

    async def test_async_iter_public_posts_and_search_web_fallbacks(self) -> None:
        class _FakeTransport:
            def __init__(self) -> None:
                self.device = SimpleNamespace(is_authenticated=True)

            async def get(self, path: str, **kw):
                params = kw.get("params") or {}
                if path == "/aweme/v1/aweme/post/":
                    cur = params.get("max_cursor", 0)
                    if cur == 0:
                        return {"aweme_list": [{"aweme_id": "1"}, {"aweme_id": "2"}], "max_cursor": 100, "has_more": 1}
                    return {"aweme_list": [{"aweme_id": "3"}], "max_cursor": 50, "has_more": 0}
                raise ServerError("upstream 500")

        t = _FakeTransport()
        vapi = AsyncVideoAPI(t)
        ids = [item["aweme_id"] async for item in vapi.iter_public_posts(sec_user_id="MS4w", count=2)]
        self.assertEqual(ids, ["1", "2", "3"])

        sapi = AsyncSearchAPI(t)
        with patch("tiktokflow.web.scraper._get_json", return_value={"item_list": [{"id": "v1"}]}):
            v_res = await sapi.videos("cats", web_fallback=True)
        self.assertEqual(v_res["_source"], "web_api")
        self.assertEqual(v_res["item_list"][0]["id"], "v1")

        fake_html = (
            '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">'
            '{"__DEFAULT_SCOPE__":{"webapp.challenge-detail":{"challengeInfo":'
            '{"challenge":{"id":"99","title":"cats","desc":"meow"},'
            '"stats":{"videoCount":10,"viewCount":1000}}}}}</script>'
        )
        with patch("tiktokflow.web.scraper._get_page", return_value=fake_html):
            h_res = await sapi.hashtags("#cats", web_fallback=True)
        self.assertEqual(h_res["_source"], "web_scraping")
        self.assertEqual(h_res["challenge_list"][0]["challenge_info"]["cid"], "99")


if __name__ == "__main__":
    unittest.main()
