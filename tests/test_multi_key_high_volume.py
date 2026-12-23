"""Offline tests for examples/multi_key_high_volume.py and docs/HIGH_VOLUME_GUIDE.md.

No real network and no real credentials: CLI tests use --dry-run (synthetic transport)
or stop at config validation; scheduler tests use fake executors and FakeClock;
wiring tests construct real SDK clients/devices without performing requests.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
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

CLEAN_ENV = {
    "TIKTOKFLOW_API_KEY": "",
    "TIKTOKFLOW_API_KEYS": "",
    "TIKTOKFLOW_PROXY": "",
    "TIKTOKFLOW_PROXIES": "",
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


class FakeClock:
    """Deterministic clock for limiter/backoff tests (sleep advances time, no wall wait)."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(float(seconds), 6))
        self.t += max(0.0, float(seconds))
        await asyncio.sleep(0)


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_example("multi_key_high_volume.py")

    def _run_main(self, argv: list[str], *, env: dict[str, str] | None = None):
        out = io.StringIO()
        with patch.dict(os.environ, {**CLEAN_ENV, **(env or {})}, clear=False):
            with self.assertLogs("multi_key_high_volume", level="DEBUG") as captured:
                with contextlib.redirect_stdout(out):
                    rc = self.mod.main(argv)
        text = out.getvalue()
        summary = json.loads(text) if text.strip() else None
        logs = "\n".join(captured.output)
        return rc, summary, text, logs

    def _make_runner(
        self,
        *,
        execute,
        targets=("target-1",),
        keys: int = 1,
        concurrency: int = 1,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        max_backoff: float = 30.0,
        duration: float = 0.0,
        clock: FakeClock | None = None,
        source=None,
        workload: str = "profile",
        units: int = 1,
        quota_getter=None,
        limiter=None,
        proxies=None,
        use_proxy_pool: bool = False,
        dry_run: bool = False,
    ):
        clock = clock if clock is not None else FakeClock()
        limiter = limiter if limiter is not None else self.mod.RpmLimiter(
            global_rpm=60000, key_rpm=60000, keys=keys, clock=clock, burst_seconds=1.0,
        )
        key_states = [
            self.mod.KeyState(index=i, label=f"key#{i + 1}", secret=f"test-secret-{i}")
            for i in range(keys)
        ]
        source = source if source is not None else self.mod.TaskSource(
            list(targets), workload=workload, units=units, cycle=False, synthetic=False,
        )
        runner = self.mod.HighVolumeRunner(
            source=source,
            execute=execute,
            keys=key_states,
            limiter=limiter,
            clock=clock,
            proxies=proxies or self.mod.ProxyPool([]),
            use_proxy_pool=use_proxy_pool,
            concurrency=concurrency,
            duration=duration,
            max_retries=max_retries,
            backoff_base=backoff_base,
            max_backoff=max_backoff,
            quota_getter=quota_getter,
            mode="managed",
            workload=workload,
            dry_run=dry_run,
        )
        return runner, clock, key_states


class TestPlanSizing(_Base):
    def test_plan_table_matches_pricing(self) -> None:
        plans = self.mod.PLANS
        self.assertEqual(
            {name: (p.price_usd, p.monthly_units, p.rate_per_second, p.burst, p.rpm) for name, p in plans.items()},
            {
                "free": (0.0, 2500, 2.0, 20, 120),
                "starter": (19.0, 100000, 10.0, 100, 600),
                "pro": (49.0, 500000, 30.0, 300, 1800),
                "scale": (149.0, 2500000, 100.0, 1000, 6000),
                "payg": (10.0, None, 15.0, 150, 900),
            },
        )
        self.assertEqual(plans["payg"].credits_per_pack, 25000)
        self.assertEqual(
            self.mod.ENDPOINT_UNITS,
            {"sign": 1, "user_profile": 1, "video_detail": 1, "transcript": 1, "creator_posts": 2, "comments": 2},
        )
        self.assertEqual(self.mod.WORKLOAD_UNITS, {"profile": 1, "comments": 2, "creator-posts": 2, "video": 1, "transcript": 1})

    def test_50k_per_day_scale_one_unit_fits(self) -> None:
        s = self.mod.plan_sizing(requests_per_day=50000, plan="scale", units_per_request=1, keys=1)
        self.assertEqual(s["requests_per_month"], 1_500_000.0)
        self.assertEqual(s["monthly_units"], 1_500_000.0)
        self.assertAlmostEqual(s["avg_rps"], 50000 / 86400, places=6)
        self.assertAlmostEqual(s["avg_rpm"], 50000 / 86400 * 60, places=6)
        self.assertEqual(s["keys_by_quota"], 1)
        self.assertEqual(s["keys_by_rate"], 1)
        self.assertEqual(s["keys_by_rpm"], 1)
        self.assertEqual(s["keys_required"], 1)
        self.assertTrue(s["fits_single_key"])
        self.assertTrue(s["keys_provided_sufficient"])
        self.assertEqual(s["estimated_monthly_cost_usd"], 149.0)
        self.assertIsNone(s["packs_required"])

    def test_50k_per_day_scale_two_units_needs_two_keys(self) -> None:
        one = self.mod.plan_sizing(requests_per_day=50000, plan="scale", units_per_request=2, keys=1)
        self.assertEqual(one["monthly_units"], 3_000_000.0)
        self.assertEqual(one["keys_by_quota"], 2)
        self.assertEqual(one["keys_required"], 2)
        self.assertFalse(one["fits_single_key"])
        self.assertFalse(one["keys_provided_sufficient"])
        self.assertEqual(one["estimated_monthly_cost_usd"], 298.0)
        two = self.mod.plan_sizing(requests_per_day=50000, plan="scale", units_per_request=2, keys=2)
        self.assertEqual(two["keys_required"], 2)
        self.assertTrue(two["keys_provided_sufficient"])

    def test_peak_window_and_plan_key_counts(self) -> None:
        # 50k over 10 minutes = 83.33 req/s = 5,000 RPM peak.
        ten_min = {name: self.mod.plan_sizing(requests_per_day=50000, plan=name, active_hours=1 / 6) for name in self.mod.PLANS}
        self.assertAlmostEqual(ten_min["scale"]["peak_rps"], 50000 / 600, places=6)
        self.assertAlmostEqual(ten_min["scale"]["peak_rpm"], 5000.0, places=6)
        self.assertEqual(ten_min["scale"]["keys_required"], 1)
        self.assertEqual(ten_min["scale"]["estimated_monthly_cost_usd"], 149.0)
        self.assertEqual(ten_min["starter"]["keys_by_rate"], 9)
        self.assertEqual(ten_min["starter"]["keys_by_rpm"], 9)
        self.assertEqual(ten_min["starter"]["keys_by_quota"], 15)
        self.assertEqual(ten_min["starter"]["keys_required"], 15)
        self.assertEqual(ten_min["starter"]["estimated_monthly_cost_usd"], 285.0)
        self.assertEqual(ten_min["pro"]["keys_by_rate"], 3)
        self.assertEqual(ten_min["pro"]["keys_by_rpm"], 3)
        self.assertEqual(ten_min["pro"]["keys_by_quota"], 3)
        self.assertEqual(ten_min["pro"]["keys_required"], 3)
        self.assertEqual(ten_min["pro"]["estimated_monthly_cost_usd"], 147.0)
        self.assertEqual(ten_min["free"]["keys_by_rate"], 42)
        self.assertEqual(ten_min["free"]["keys_by_rpm"], 42)
        self.assertEqual(ten_min["free"]["keys_by_quota"], 600)
        self.assertEqual(ten_min["free"]["keys_required"], 600)
        self.assertEqual(ten_min["free"]["estimated_monthly_cost_usd"], 0.0)

        one_hour = self.mod.plan_sizing(requests_per_day=50000, plan="scale", active_hours=1)
        self.assertAlmostEqual(one_hour["peak_rps"], 50000 / 3600, places=6)
        self.assertAlmostEqual(one_hour["peak_rpm"], 50000 / 3600 * 60, places=6)
        self.assertEqual(one_hour["keys_required"], 1)

    def test_payg_packs_and_burst_math(self) -> None:
        payg = self.mod.plan_sizing(requests_per_day=50000, plan="payg", units_per_request=1, keys=1)
        self.assertEqual(payg["packs_required"], 60)
        self.assertEqual(payg["estimated_monthly_cost_usd"], 600.0)
        self.assertEqual(payg["keys_by_quota"], 0)
        self.assertEqual(payg["keys_required"], 1)
        payg_peak = self.mod.plan_sizing(requests_per_day=50000, plan="payg", active_hours=1 / 6)
        self.assertEqual(payg_peak["keys_by_rate"], 6)
        self.assertEqual(payg_peak["keys_by_rpm"], 6)
        self.assertEqual(payg_peak["keys_required"], 6)
        self.assertEqual(payg_peak["packs_required"], 60)
        burst = self.mod.plan_sizing(requests_per_day=50000, plan="scale", active_hours=1 / 60)
        self.assertEqual(burst["keys_by_burst"], 1)
        self.assertEqual(burst["keys_required"], 9)  # rate: 833.3 rps / 100 rps per key = 8.33 -> 9

    def test_sizing_validation(self) -> None:
        for kwargs in (
            {"requests_per_day": -1},
            {"requests_per_day": 50000, "plan": "nope"},
            {"requests_per_day": 50000, "units_per_request": 0},
            {"requests_per_day": 50000, "keys": 0},
            {"requests_per_day": 50000, "active_hours": 0},
            {"requests_per_day": 50000, "active_hours": 25},
            {"requests_per_day": 50000, "peak_factor": 0.5},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.mod.plan_sizing(**kwargs)


class TestLimiterAndPools(_Base):
    def test_rpm_limiter_global_and_per_key_token_buckets(self) -> None:
        async def run():
            clock = FakeClock()
            # 120 RPM = 2 req/s; burst_seconds=1 => capacity 2.
            limiter = self.mod.RpmLimiter(global_rpm=120, key_rpm=120, keys=1, clock=clock, burst_seconds=1.0)
            waits = [await limiter.acquire(0) for _ in range(3)]
            self.assertEqual(waits[:2], [0.0, 0.0])
            self.assertGreater(waits[2], 0.0)
            self.assertAlmostEqual(clock.t, 0.5, delta=0.05)
            self.assertEqual(len(clock.sleeps), 1)

            # Per-key caps: 2 keys each 2/s, global 240 RPM => 4 initial tokens.
            clock2 = FakeClock()
            limiter2 = self.mod.RpmLimiter(global_rpm=240, key_rpm=120, keys=2, clock=clock2, burst_seconds=1.0)
            a = [await limiter2.acquire(0) for _ in range(2)]
            b = [await limiter2.acquire(1) for _ in range(2)]
            self.assertEqual(a + b, [0.0, 0.0, 0.0, 0.0])
            self.assertGreater(await limiter2.acquire(0), 0.0)
            self.assertGreaterEqual(clock2.t, 0.5)

            # Global cap binds before per-key: 600 RPM per key, 120 RPM global, 2 keys.
            clock3 = FakeClock()
            limiter3 = self.mod.RpmLimiter(global_rpm=120, key_rpm=600, keys=2, clock=clock3, burst_seconds=1.0)
            first = [await limiter3.acquire(0), await limiter3.acquire(1)]
            self.assertEqual(first, [0.0, 0.0])
            third = await limiter3.acquire(0)
            self.assertGreater(third, 0.0)
            self.assertAlmostEqual(clock3.t, 0.5, delta=0.05)

        asyncio.run(run())
        with self.assertRaises(ValueError):
            self.mod.RpmLimiter(global_rpm=0, key_rpm=10, keys=1)
        with self.assertRaises(ValueError):
            self.mod.RpmLimiter(global_rpm=10, key_rpm=10, keys=0)
        with self.assertRaises(ValueError):
            self.mod.RpmLimiter(global_rpm=10, key_rpm=10, keys=1, burst_seconds=0)

    def test_key_pool_round_robin_retire_and_cooldown(self) -> None:
        keys = [self.mod.KeyState(i, f"key#{i + 1}", f"secret-{i}") for i in range(3)]
        pool = self.mod.KeyPool(keys)
        self.assertEqual([pool.pick(0.0, 1).index for _ in range(4)], [0, 1, 2, 0])
        keys[1].exhausted_reason = "quota"
        self.assertEqual([pool.pick(0.0, 1).index for _ in range(4)], [2, 0, 2, 0])
        keys[0].cooldown_until = 5.0
        self.assertEqual(pool.pick(0.0, 1).index, 2)
        self.assertAlmostEqual(pool.cooldown_wait(0.0), 5.0)
        self.assertAlmostEqual(pool.cooldown_wait(4.0), 1.0)
        self.assertIsNone(pool.cooldown_wait(6.0))
        self.assertEqual(pool.pick(6.0, 1).index, 0)
        self.assertFalse(pool.all_exhausted())
        self.assertEqual(pool.exhaustion_reason(), "quota_exhausted")
        # Known remaining below cost retires the key proactively.
        keys[2].quota = QuotaStatus(plan="free", limit=10, remaining=1, reset_at="")
        keys[0].exhausted_reason = "auth"
        self.assertIsNone(pool.pick(6.0, 2))
        self.assertTrue(keys[2].exhausted_reason)
        self.assertTrue(pool.all_exhausted())
        self.assertEqual(pool.exhaustion_reason(), "quota_exhausted")
        self.assertEqual(keys[0].secret, "secret-0")
        self.assertNotIn("secret-0", repr(keys[0]))

    def test_proxy_pool_rotation_and_redaction(self) -> None:
        proxies = ["http://user:supersecret@127.0.0.1:18080", "socks5://user:supersecret@127.0.0.1:11080"]
        pool = self.mod.ProxyPool(proxies, mode="round_robin")
        picked = [pool.next()[0] for _ in range(4)]
        self.assertEqual(picked, [0, 1, 0, 1])
        self.assertEqual(pool.hits, {0: 2, 1: 2})
        self.assertEqual(pool.label(0), "proxy#1(http)")
        self.assertEqual(pool.label(1), "proxy#2(socks5)")
        info = pool.summary(mode="synthetic")
        blob = json.dumps(info)
        self.assertNotIn("supersecret", blob)
        self.assertNotIn("127.0.0.1", blob)
        self.assertEqual(info["count"], 2)
        self.assertEqual(info["schemes"], ["http", "socks5"])
        self.assertEqual([h["hits"] for h in info["hits"]], [2, 2])

        rnd = self.mod.ProxyPool(proxies, mode="random", seed=7)
        picks = [rnd.next()[0] for _ in range(30)]
        self.assertTrue(set(picks) <= {0, 1})
        self.assertEqual(sum(rnd.hits.values()), 30)
        empty = self.mod.ProxyPool([])
        self.assertEqual(empty.next(), (None, None))
        self.assertEqual(empty.summary()["count"], 0)
        self.assertEqual(self.mod.rotate_proxy_list(["a", "b", "c"], 1), ["b", "c", "a"])
        self.assertEqual(self.mod.rotate_proxy_list([], 2), [])
        with self.assertRaises(ValueError):
            self.mod.ProxyPool([], mode="bogus")

    def test_load_keys_and_proxies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            kf = Path(td) / "keys.txt"
            kf.write_text("# comment\n  sk_test_one  \n\nsk_test_two\nsk_test_one\n", encoding="utf-8")
            self.assertEqual(self.mod.load_keys(str(kf), env={}), ["sk_test_one", "sk_test_two"])
            empty = Path(td) / "empty.txt"
            empty.write_text("# only comments\n", encoding="utf-8")
            with self.assertRaises(ValueError) as caught:
                self.mod.load_keys(str(empty), env={}, allow_synthetic=True)
            self.assertIn("--keys-file", str(caught.exception))
            with self.assertRaises(ValueError) as caught2:
                self.mod.load_keys(env={})
            self.assertIn("TIKTOKFLOW_API_KEYS", str(caught2.exception))
            self.assertEqual(
                self.mod.load_keys(env={"TIKTOKFLOW_API_KEYS": "a,b\nc"}), ["a", "b", "c"],
            )
            self.assertEqual(self.mod.load_keys(env={"TIKTOKFLOW_API_KEY": "solo"}), ["solo"])
            synthetic = self.mod.load_keys(env={}, allow_synthetic=True, synthetic_count=3)
            self.assertEqual(synthetic, ["synthetic-key-1", "synthetic-key-2", "synthetic-key-3"])
            self.assertTrue(all(k.startswith("synthetic-key-") for k in synthetic))

            pf = Path(td) / "proxies.txt"
            pf.write_text("# pool\nhttp://127.0.0.1:18080\n\nsocks5://user:pass@127.0.0.1:11080\n", encoding="utf-8")
            loaded = self.mod.load_proxies(str(pf), env={})
            self.assertEqual(len(loaded), 2)
            self.assertEqual(self.mod.load_proxies(env={}, allow_synthetic=True), list(self.mod.SYNTHETIC_PROXIES))
            self.assertEqual(self.mod.load_proxies(env={}), [])
            bad = Path(td) / "bad.txt"
            bad.write_text("ftp://user:topsecret@127.0.0.1:21\n", encoding="utf-8")
            with self.assertRaises(ValueError) as caught3:
                self.mod.load_proxies(str(bad), env={})
            self.assertNotIn("topsecret", str(caught3.exception))
            self.assertNotIn("127.0.0.1", str(caught3.exception))
            with self.assertRaises(ValueError):
                self.mod.load_proxies(str(empty), env={})
        self.assertEqual(self.mod.load_targets(["@a", " b "], ""), ["@a", "b"])


class TestScheduler(_Base):
    def test_429_retry_after_backoff_then_success(self) -> None:
        calls = {"n": 0}

        async def execute(task, key, proxy_index):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RateLimitError("slow down", retry_after=2.0, http_status=429)
            return self.mod.AttemptResult(ok=True, cost=1)

        async def run():
            runner, clock, keys = self._make_runner(execute=execute, targets=["t1"], max_retries=2)
            summary = await runner.run()
            return runner, clock, keys, summary

        runner, clock, keys, summary = asyncio.run(run())
        self.assertEqual(summary["exit_code"], 0)
        self.assertEqual(summary["stop_reason"], "completed")
        self.assertEqual(summary["requests"]["succeeded"], 1)
        self.assertEqual(summary["events"]["rate_limit_hits"], 1)
        self.assertEqual(summary["events"]["retries"], 1)
        self.assertEqual(clock.sleeps, [2.0])
        self.assertEqual(keys[0].requests, 2)
        self.assertEqual(keys[0].successes, 1)
        self.assertEqual(keys[0].rate_limited, 1)
        self.assertEqual(keys[0].units_spent, 1)

    def test_exponential_backoff_without_retry_after(self) -> None:
        calls = {"n": 0}

        async def execute(task, key, proxy_index):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise RateLimitError("slow down", retry_after=None, http_status=429)
            return self.mod.AttemptResult(ok=True, cost=1)

        async def run():
            runner, clock, keys = self._make_runner(execute=execute, targets=["t1"], max_retries=2, backoff_base=1.0, max_backoff=10.0)
            return runner, clock, keys, await runner.run()

        runner, clock, keys, summary = asyncio.run(run())
        self.assertEqual(summary["exit_code"], 0)
        self.assertEqual(clock.sleeps, [1.0, 2.0])
        self.assertEqual(summary["events"]["rate_limit_hits"], 2)
        self.assertEqual(summary["events"]["retries"], 2)
        self.assertEqual(summary["requests"]["attempts"], 3)

    def test_retry_budget_exhausted_counts_task_failure(self) -> None:
        async def execute(task, key, proxy_index):
            raise RateLimitError("always limited", retry_after=None, http_status=429)

        async def run():
            runner, clock, keys = self._make_runner(execute=execute, targets=["t1"], max_retries=1)
            return runner, clock, keys, await runner.run()

        runner, clock, keys, summary = asyncio.run(run())
        self.assertEqual(summary["exit_code"], 1)
        self.assertEqual(summary["requests"]["failed"], 1)
        self.assertEqual(summary["events"]["rate_limit_hits"], 2)
        self.assertEqual(summary["events"]["retries"], 1)
        self.assertEqual(clock.sleeps, [1.0])
        self.assertEqual(summary["requests"]["unprocessed"], 0)

    def test_402_fails_over_to_next_key(self) -> None:
        async def execute(task, key, proxy_index):
            if key.index == 0:
                raise QuotaExceededError(
                    "monthly quota exceeded", plan="scale", limit=2500, remaining=0,
                    reset_at="2027-01-01T00:00:00Z", upgrade_url="https://example.test/upgrade",
                )
            return self.mod.AttemptResult(ok=True, cost=1)

        async def run():
            runner, clock, keys = self._make_runner(execute=execute, targets=["t1"], keys=2, max_retries=0)
            return runner, clock, keys, await runner.run()

        runner, clock, keys, summary = asyncio.run(run())
        self.assertEqual(summary["exit_code"], 0)
        self.assertEqual(summary["requests"]["succeeded"], 1)
        self.assertEqual(summary["events"]["quota_hits"], 1)
        self.assertEqual(summary["events"]["retries"], 0)
        self.assertEqual(keys[0].exhausted_reason, "quota")
        self.assertEqual(keys[0].quota.remaining, 0)
        self.assertEqual(keys[0].quota.plan, "scale")
        self.assertEqual(keys[1].successes, 1)
        self.assertEqual(summary["keys"][0]["exhausted_reason"], "quota")
        self.assertNotIn("upgrade", json.dumps(summary))

    def test_all_keys_402_graceful_stop(self) -> None:
        async def execute(task, key, proxy_index):
            raise QuotaExceededError("quota", plan="free", limit=2500, remaining=0, reset_at="2027-01-01T00:00:00Z")

        async def run():
            runner, clock, keys = self._make_runner(execute=execute, targets=["t1", "t2"], keys=2)
            return runner, clock, keys, await runner.run()

        runner, clock, keys, summary = asyncio.run(run())
        self.assertEqual(summary["exit_code"], 4)
        self.assertEqual(summary["stop_reason"], "quota_exhausted")
        self.assertEqual(summary["requests"]["succeeded"], 0)
        self.assertEqual(summary["requests"]["failed"], 0)
        self.assertEqual(summary["requests"]["unprocessed"], 2)
        self.assertEqual(summary["requests"]["attempts"], 2)
        self.assertEqual(summary["events"]["quota_hits"], 2)
        self.assertTrue(all(k.exhausted_reason == "quota" for k in keys))

    def test_proactive_quota_retirement_and_low_quota_warning(self) -> None:
        calls = {"n": 0}

        async def execute(task, key, proxy_index):
            calls["n"] += 1
            remaining = max(0, 5 - calls["n"])
            return self.mod.AttemptResult(
                ok=True, cost=1, quota=QuotaStatus(plan="free", limit=5, remaining=remaining, reset_at="2027-01-01T00:00:00Z"),
            )

        async def run():
            runner, clock, keys = self._make_runner(execute=execute, targets=[f"t{i}" for i in range(6)])
            return runner, clock, keys, await runner.run()

        with self.assertLogs("multi_key_high_volume", level="WARNING") as logs:
            runner, clock, keys, summary = asyncio.run(run())
        self.assertEqual(summary["exit_code"], 4)
        self.assertEqual(summary["stop_reason"], "quota_exhausted")
        self.assertEqual(summary["requests"]["succeeded"], 5)
        self.assertEqual(summary["requests"]["unprocessed"], 1)
        self.assertEqual(summary["events"]["quota_hits"], 0)  # retired from headers, no 402 needed
        self.assertEqual(keys[0].exhausted_reason, "quota")
        self.assertEqual(keys[0].quota.remaining, 0)
        self.assertTrue(keys[0].low_quota_warned)
        warnings = [line for line in logs.output if "Quota low" in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn("remaining=1/5", warnings[0])

    def test_auth_marks_key_invalid_and_rotates_or_stops(self) -> None:
        async def execute(task, key, proxy_index):
            if key.index == 0:
                raise AuthError("invalid signing key", http_status=401)
            return self.mod.AttemptResult(ok=True, cost=1)

        async def run_ok():
            runner, clock, keys = self._make_runner(execute=execute, targets=["t1"], keys=2)
            return runner, clock, keys, await runner.run()

        runner, clock, keys, summary = asyncio.run(run_ok())
        self.assertEqual(summary["exit_code"], 0)
        self.assertEqual(summary["events"]["auth_errors"], 1)
        self.assertEqual(keys[0].exhausted_reason, "auth")
        self.assertEqual(keys[1].successes, 1)

        async def always_auth(task, key, proxy_index):
            raise AuthError("invalid signing key", http_status=401)

        async def run_bad():
            runner, clock, keys = self._make_runner(execute=always_auth, targets=["t1", "t2"], keys=2)
            return await runner.run()

        bad = asyncio.run(run_bad())
        self.assertEqual(bad["exit_code"], 3)
        self.assertEqual(bad["stop_reason"], "auth_exhausted")
        self.assertEqual(bad["requests"]["unprocessed"], 2)
        self.assertEqual(bad["events"]["auth_errors"], 2)

    def test_server_error_backoff_and_invalid_task_failure(self) -> None:
        calls = {"n": 0}

        async def transient(task, key, proxy_index):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ServerError("upstream 502", http_status=502)
            return self.mod.AttemptResult(ok=True, cost=1)

        async def run():
            runner, clock, keys = self._make_runner(execute=transient, targets=["t1"], max_retries=1)
            return runner, clock, keys, await runner.run()

        runner, clock, keys, summary = asyncio.run(run())
        self.assertEqual(summary["exit_code"], 0)
        self.assertEqual(summary["events"]["server_errors"], 1)
        self.assertEqual(summary["events"]["retries"], 1)
        self.assertEqual(clock.sleeps, [1.0])

        async def invalid(task, key, proxy_index):
            raise InvalidRequest("bad target")

        async def run_invalid():
            runner, clock, keys = self._make_runner(execute=invalid, targets=["t1"], max_retries=3)
            return runner, clock, keys, await runner.run()

        runner, clock, keys, summary = asyncio.run(run_invalid())
        self.assertEqual(summary["exit_code"], 1)
        self.assertEqual(summary["requests"]["failed"], 1)
        self.assertEqual(summary["events"]["invalid_errors"], 1)
        self.assertEqual(summary["events"]["retries"], 0)
        self.assertEqual(clock.sleeps, [])

    def test_concurrency_and_key_rotation(self) -> None:
        used: list[int] = []
        active = {"now": 0, "peak": 0}

        async def execute(task, key, proxy_index):
            used.append(key.index)
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
            await asyncio.sleep(0)
            active["now"] -= 1
            return self.mod.AttemptResult(ok=True, cost=1)

        async def run():
            runner, clock, keys = self._make_runner(
                execute=execute, targets=[f"t{i}" for i in range(6)], keys=2, concurrency=3,
            )
            return runner, clock, keys, await runner.run()

        runner, clock, keys, summary = asyncio.run(run())
        self.assertEqual(summary["requests"]["succeeded"], 6)
        self.assertEqual(set(used), {0, 1})
        self.assertEqual(summary["keys"][0]["successes"] + summary["keys"][1]["successes"], 6)
        self.assertGreaterEqual(active["peak"], 2)
        self.assertLessEqual(active["peak"], 3)

    def test_synthetic_proxy_pool_rotation_in_runner(self) -> None:
        seen: list[int | None] = []
        proxies = self.mod.ProxyPool(["http://a.invalid:1", "http://b.invalid:2", "socks5://c.invalid:3"], mode="round_robin")

        async def execute(task, key, proxy_index):
            seen.append(proxy_index)
            return self.mod.AttemptResult(ok=True, cost=1)

        async def run():
            runner, clock, keys = self._make_runner(
                execute=execute, targets=[f"t{i}" for i in range(6)], keys=1,
                proxies=proxies, use_proxy_pool=True, dry_run=True,
            )
            return await runner.run()

        summary = asyncio.run(run())
        self.assertEqual(seen, [0, 1, 2, 0, 1, 2])
        self.assertEqual([h["slot"] for h in summary["proxies"]["hits"]], ["proxy#1", "proxy#2", "proxy#3"])
        self.assertEqual([h["hits"] for h in summary["proxies"]["hits"]], [2, 2, 2])


class TestManagedAndDirectExecutors(_Base):
    def test_managed_executor_maps_workloads_and_uses_response_cost(self) -> None:
        calls: list[tuple[str, object]] = []

        class FakeSigner:
            def __init__(self, fail: bool = False):
                self.last_quota = QuotaStatus(plan="scale", limit=2500000, remaining=2499998, reset_at="")
                self.fail = fail

            async def user_profile(self, username="", sec_user_id="", **kw):
                calls.append(("user_profile", username))
                return {"user": {"unique_id": username}, "cost": 1}

            async def comments(self, aweme_id, cursor=0, count=20, **kw):
                calls.append(("comments", aweme_id))
                return {"comments": [], "cursor": 0, "has_more": False, "cost": 2}

            async def creator_posts(self, sec_user_id, max_cursor=0, count=20):
                calls.append(("creator_posts", sec_user_id))
                if self.fail:
                    raise QuotaExceededError("quota", plan="scale", limit=2500000, remaining=0)
                return {"aweme_list": [], "has_more": False, "max_cursor": 0, "cost": 2}

            async def video_detail(self, aweme_id):
                calls.append(("video_detail", aweme_id))
                return {"aweme_id": aweme_id, "cost": 1}

            async def transcript(self, aweme_id, lang=""):
                calls.append(("transcript", (aweme_id, lang)))
                return {"aweme_id": aweme_id, "cues": [], "cost": 1}

        async def run():
            signers = [FakeSigner(), FakeSigner()]
            key = self.mod.KeyState(0, "key#1", "secret")
            task = self.mod.Task(0, "@tiktok", "profile", 1)
            prof = await self.mod.make_managed_executor(signers, "profile")(task, key, None)
            self.assertTrue(prof.ok)
            self.assertEqual(prof.cost, 1)
            self.assertIs(prof.quota, signers[0].last_quota)
            task_c = self.mod.Task(1, "123456789", "comments", 2)
            com = await self.mod.make_managed_executor(signers, "comments")(task_c, key, None)
            self.assertEqual((com.ok, com.cost), (True, 2))
            vd = await self.mod.make_managed_executor(signers, "video")(self.mod.Task(2, "7665075736742530317", "video", 1), key, None)
            self.assertEqual((vd.ok, vd.cost), (True, 1))
            tr = await self.mod.make_managed_executor(signers, "transcript")(self.mod.Task(3, "7722257662485875999", "transcript", 1), key, None)
            self.assertEqual((tr.ok, tr.cost), (True, 1))
            # 402 from the first key fails over to the second and charges 2 units.
            signers[0].fail = True
            runner, clock, keys = self._make_runner(
                execute=self.mod.make_managed_executor(signers, "creator-posts"),
                targets=["MS4wLjABAAAA"], keys=2, workload="creator-posts", units=2,
                quota_getter=lambda k: signers[k.index].last_quota,
            )
            summary = await runner.run()
            return calls, summary, signers

        calls, summary, signers = asyncio.run(run())
        self.assertIn(("user_profile", "@tiktok"), calls)
        self.assertIn(("comments", "123456789"), calls)
        self.assertIn(("video_detail", "7665075736742530317"), calls)
        self.assertIn(("transcript", ("7722257662485875999", "")), calls)
        self.assertIn(("creator_posts", "MS4wLjABAAAA"), calls)
        self.assertEqual(summary["exit_code"], 0)
        self.assertEqual(summary["requests"]["succeeded"], 1)
        self.assertEqual(summary["requests"]["units_spent"], 2)
        self.assertEqual(summary["events"]["quota_hits"], 1)
        self.assertEqual(summary["keys"][0]["exhausted_reason"], "quota")
        self.assertEqual(summary["keys"][1]["units_spent"], 2)

    def test_direct_executor_dispatches_all_workloads(self) -> None:
        calls: list[tuple[str, str]] = []

        class FakePart:
            def __init__(self, name: str):
                self._name = name

            async def profile_other(self, username="", **kw):
                calls.append(("profile", username))
                return {"user": {}}

            async def list(self, aweme_id, **kw):
                calls.append(("comments", aweme_id))
                return {"comments": []}

            async def detail(self, aweme_id, **kw):
                calls.append(("video", aweme_id))
                return {"aweme_detail": {}}

            async def transcript(self, aweme_id, **kw):
                calls.append(("transcript", aweme_id))
                return {"cues": []}

        class FakeClient:
            def __init__(self):
                self.user = FakePart("user")
                self.comment = FakePart("comment")
                self.video = FakePart("video")

        async def run():
            clients = [FakeClient()]
            key = self.mod.KeyState(0, "key#1", "secret")
            for workload, target in (("profile", "@a"), ("comments", "123"), ("video", "456"), ("transcript", "789")):
                task = self.mod.Task(0, target, workload, 1)
                res = await self.mod.make_direct_executor(clients, workload)(task, key, None)
                self.assertTrue(res.ok)
                self.assertEqual(res.cost, 1)
            with self.assertRaises(InvalidRequest):
                await self.mod.make_direct_executor(clients, "creator-posts")(self.mod.Task(0, "x", "creator-posts", 1), key, None)

        asyncio.run(run())
        self.assertEqual(
            calls,
            [("profile", "a"), ("comments", "123"), ("video", "456"), ("transcript", "789")],
        )

    def test_build_direct_client_wires_platform_proxies_and_signer(self) -> None:
        proxies = ["http://127.0.0.1:18080", "socks5://127.0.0.1:11080"]

        async def run():
            for platform, expected in (("android", "AsyncAndroidClient"), ("ios", "AsyncIOSClient")):
                signer, client = self.mod.build_direct_client(
                    platform=platform, key="sk_test_placeholder", signing_server="https://sign.example.invalid",
                    proxies=proxies, proxy_rotate="random", timeout=5.0, region="DE",
                )
                self.assertEqual(type(client).__name__, expected)
                self.assertEqual(list(client.transport._proxy_list), proxies)
                self.assertEqual(client.transport._proxy_rotate, "random")
                self.assertIs(getattr(client.transport, "_remote_signer", None), signer)
                self.assertEqual(client.device.region, "DE")
                await client.close()
                await signer.aclose()

        asyncio.run(run())


class TestCliDryRun(_Base):
    def test_dry_run_defaults_no_credentials_or_network(self) -> None:
        rc, summary, text, logs = self._run_main(
            ["--dry-run", "--duration", "0.3", "--rpm", "6000", "--concurrency", "4", "--synthetic-latency-ms", "0"],
        )
        self.assertEqual(rc, 0)
        assert summary is not None
        self.assertTrue(summary["dry_run"])
        self.assertEqual(summary["mode"], "managed")
        self.assertEqual(summary["workload"], "profile")
        self.assertEqual(summary["stop_reason"], "duration")
        self.assertEqual(summary["plan"], "scale")
        self.assertEqual(len(summary["keys"]), 2)
        self.assertEqual([k["label"] for k in summary["keys"]], ["key#1", "key#2"])
        self.assertEqual(summary["proxies"]["count"], 2)
        self.assertEqual(summary["proxies"]["mode"], "synthetic")
        self.assertEqual(summary["plan_sizing"]["monthly_units"], 1_500_000.0)
        self.assertEqual(summary["rpm"]["global"], 6000.0)
        self.assertEqual(summary["rpm"]["per_key"], 6000.0)
        self.assertGreater(summary["requests"]["succeeded"], 10)
        self.assertEqual(summary["requests"]["failed"], 0)
        self.assertEqual(summary["requests"]["attempts"], summary["requests"]["succeeded"] + summary["events"]["retries"])
        for key in summary["keys"]:
            self.assertGreater(key["requests"], 0)
            self.assertNotIn("secret", json.dumps(key))
        for proxy in summary["proxies"]["hits"]:
            self.assertRegex(proxy["slot"], r"^proxy#\d+$")
            self.assertIn(proxy["scheme"], ("http", "socks5"))
            self.assertGreater(proxy["hits"], 0)
        self.assertIn("synthetic", logs.lower())
        self.assertNotIn("sk_live", text + logs)

    def test_dry_run_429_backoff_retries_without_failing_tasks(self) -> None:
        # Single key + single worker keeps the 429 pattern deterministic: the 5th,
        # 10th, ... attempt on the key is rate-limited, and the retry (next attempt)
        # succeeds, so no task can exhaust its retry budget due to scheduling races.
        rc, summary, _, logs = self._run_main([
            "--dry-run", "--duration", "0.6", "--rpm", "6000", "--concurrency", "1",
            "--synthetic-keys", "1", "--max-retries", "3",
            "--synthetic-429-every", "5", "--synthetic-latency-ms", "0", "--synthetic-quota", "100000",
        ])
        self.assertEqual(rc, 0)
        assert summary is not None
        self.assertGreater(summary["events"]["rate_limit_hits"], 0)
        self.assertEqual(summary["events"]["retries"], summary["events"]["rate_limit_hits"])
        self.assertEqual(summary["events"]["server_errors"], 0)
        self.assertEqual(summary["requests"]["failed"], 0)
        self.assertGreater(summary["requests"]["succeeded"], 0)
        self.assertIn("rate_limit_hits=", logs)

    def test_dry_run_graceful_exhaustion_exit_4(self) -> None:
        rc, summary, out, logs = self._run_main([
            "--dry-run", "--duration", "2", "--rpm", "12000", "--concurrency", "2",
            "--synthetic-quota", "3", "--synthetic-429-every", "0", "--synthetic-latency-ms", "0",
        ])
        self.assertEqual(rc, 4)
        assert summary is not None
        self.assertEqual(summary["exit_code"], 4)
        self.assertEqual(summary["stop_reason"], "quota_exhausted")
        self.assertEqual(summary["requests"]["succeeded"], 6)
        self.assertEqual(summary["requests"]["attempts"], 6)
        self.assertEqual(summary["requests"]["units_spent"], 6)
        self.assertEqual(summary["events"]["quota_hits"], 0)
        for key in summary["keys"]:
            self.assertEqual(key["exhausted_reason"], "quota")
            self.assertEqual(key["remaining"], 0)
            self.assertEqual(key["successes"], 3)
        self.assertIn("stop=quota_exhausted exit=4", logs)
        self.assertGreater(len(out.strip()), 10)

    def test_dry_run_two_unit_workload_exhausts_on_cost_boundary(self) -> None:
        rc, summary, _, _ = self._run_main([
            "--dry-run", "--mode", "managed", "--workload", "comments", "--duration", "2",
            "--rpm", "12000", "--concurrency", "2", "--synthetic-quota", "5",
            "--synthetic-429-every", "0", "--synthetic-latency-ms", "0",
        ])
        self.assertEqual(rc, 4)
        assert summary is not None
        self.assertEqual(summary["workload"], "comments")
        self.assertEqual(summary["plan_sizing"]["units_per_request"], 2.0)
        self.assertEqual(summary["plan_sizing"]["monthly_units"], 3_000_000.0)
        self.assertEqual(summary["plan_sizing"]["keys_required"], 2)
        self.assertEqual(summary["requests"]["succeeded"], 4)
        self.assertEqual(summary["requests"]["units_spent"], 8)
        for key in summary["keys"]:
            self.assertEqual(key["remaining"], 1)
            self.assertEqual(key["exhausted_reason"], "quota")

    def test_dry_run_with_custom_keys_and_proxies_never_leaks_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            keys = Path(td) / "keys.txt"
            keys.write_text("# pool\nsk_test_alpha_secret\nsk_test_beta_secret\n", encoding="utf-8")
            proxies = Path(td) / "proxies.txt"
            proxies.write_text(
                "http://user:proxypass1@127.0.0.1:18080\nsocks5://user:proxypass2@127.0.0.1:11080\nhttps://user:proxypass3@127.0.0.1:18443\n",
                encoding="utf-8",
            )
            rc, summary, text, logs = self._run_main([
                "--dry-run", "--duration", "0.35", "--rpm", "12000", "--concurrency", "3",
                "--keys-file", str(keys), "--proxies-file", str(proxies),
                "--synthetic-429-every", "0", "--synthetic-latency-ms", "0", "--synthetic-quota", "100000",
            ])
        self.assertEqual(rc, 0)
        assert summary is not None
        self.assertEqual([k["label"] for k in summary["keys"]], ["key#1", "key#2"])
        self.assertEqual(summary["proxies"]["count"], 3)
        self.assertEqual(summary["proxies"]["schemes"], ["http", "https", "socks5"])
        self.assertEqual(sum(h["hits"] for h in summary["proxies"]["hits"]), summary["requests"]["attempts"])
        self.assertTrue(all(h["hits"] > 0 for h in summary["proxies"]["hits"]))
        blob = text + "\n" + logs
        for secret in ("sk_test_alpha_secret", "sk_test_beta_secret", "proxypass1", "proxypass2", "proxypass3", "127.0.0.1", "user:proxypass"):
            self.assertNotIn(secret, blob)
        for key in summary["keys"]:
            self.assertGreater(key["requests"], 0)

    def test_dry_run_direct_mode_and_ios_workload(self) -> None:
        rc, summary, _, _ = self._run_main([
            "--dry-run", "--mode", "direct", "--platform", "ios", "--workload", "transcript",
            "--duration", "0.25", "--rpm", "6000", "--concurrency", "2",
            "--synthetic-quota", "50", "--synthetic-429-every", "0", "--synthetic-latency-ms", "0",
        ])
        self.assertEqual(rc, 4)  # 50 units per key: ~50 x 1-unit transcript tasks then exhausted
        assert summary is not None
        self.assertEqual(summary["mode"], "direct")
        self.assertEqual(summary["workload"], "transcript")
        self.assertEqual(summary["platform"], "synthetic")
        self.assertEqual(summary["requests"]["succeeded"], 100)
        self.assertEqual(summary["requests"]["units_spent"], 100)

    def test_dry_run_managed_video_and_transcript_workloads(self) -> None:
        for workload in ("video", "transcript"):
            with self.subTest(workload=workload):
                rc, summary, _, _ = self._run_main([
                    "--dry-run", "--mode", "managed", "--workload", workload, "--duration", "0.25",
                    "--rpm", "12000", "--concurrency", "2", "--synthetic-quota", "5",
                    "--synthetic-429-every", "0", "--synthetic-latency-ms", "0",
                ])
                self.assertEqual(rc, 4)  # 2 keys x 5 units at 1 unit/task, then exhausted
                assert summary is not None
                self.assertEqual(summary["mode"], "managed")
                self.assertEqual(summary["workload"], workload)
                self.assertEqual(summary["requests"]["succeeded"], 10)
                self.assertEqual(summary["requests"]["units_spent"], 10)
                self.assertEqual(summary["events"]["quota_hits"], 0)
                self.assertTrue(all(k["exhausted_reason"] == "quota" for k in summary["keys"]))

    def test_config_validation_returns_usage_2(self) -> None:
        cases = [
            (["--dry-run", "--duration", "0"], "--dry-run requires --duration > 0"),
            (["--dry-run", "--duration", "0.1", "--concurrency", "0"], "--concurrency"),
            (["--dry-run", "--duration", "0.1", "--concurrency", "65"], "--concurrency"),
            (["--dry-run", "--duration", "0.1", "--workload", "creator-posts", "--mode", "direct"], "not available in --mode direct"),
            (["--dry-run", "--duration", "0.1", "--rpm", "-5"], "--rpm"),
            (["--dry-run", "--duration", "0.1", "--backoff-base", "5", "--max-backoff", "1"], "--max-backoff"),
            (["--dry-run", "--duration", "0.1", "--synthetic-429-every", "-1"], "--synthetic-429-every"),
            (["--dry-run", "--duration", "0.1", "--synthetic-quota", "-1"], "--synthetic-quota"),
        ]
        for argv, needle in cases:
            with self.subTest(argv=argv), self.assertLogs("multi_key_high_volume", level="ERROR") as logs:
                rc = self.mod.main(argv)
            self.assertEqual(rc, 2)
            self.assertIn(needle, "\n".join(logs.output))

    def test_config_error_paths_never_network(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good = Path(td) / "keys.txt"
            good.write_text("sk_test_placeholder\n", encoding="utf-8")
            bad_proxy = Path(td) / "bad_proxy.txt"
            bad_proxy.write_text("ftp://user:topsecret@127.0.0.1:21\n", encoding="utf-8")
            # Missing keys for a real run.
            rc, _, _, logs = self._run_main(["--targets", "tiktok", "--duration", "0.1"])
            self.assertEqual(rc, 2)
            self.assertIn("no API keys", logs)
            # Missing targets for a real run.
            rc, _, _, logs = self._run_main(["--keys-file", str(good), "--duration", "0.1"])
            self.assertEqual(rc, 2)
            self.assertIn("No targets", logs)
            # Bad proxy is rejected before any client is built; credentials stay out of logs.
            rc, _, _, logs = self._run_main([
                "--dry-run", "--duration", "0.1", "--proxies-file", str(bad_proxy),
            ])
            self.assertEqual(rc, 2)
            self.assertIn("Configuration error", logs)
            self.assertNotIn("topsecret", logs)
            self.assertNotIn("127.0.0.1", logs)
            # Empty keys file is a config error, not a silent fallback.
            empty = Path(td) / "empty_keys.txt"
            empty.write_text("# none\n", encoding="utf-8")
            rc, _, _, logs = self._run_main([
                "--dry-run", "--duration", "0.1", "--keys-file", str(empty),
            ])
            self.assertEqual(rc, 2)
            self.assertIn("--keys-file contains no API keys", logs)

    def test_dry_run_with_real_looking_env_keys_does_not_emit_them(self) -> None:
        env = {"TIKTOKFLOW_API_KEYS": "sk_test_env_alpha,sk_test_env_beta", "TIKTOKFLOW_PROXY": "http://127.0.0.1:18080"}
        rc, summary, text, logs = self._run_main([
            "--dry-run", "--duration", "0.2", "--rpm", "6000", "--concurrency", "2",
            "--synthetic-429-every", "0", "--synthetic-latency-ms", "0", "--synthetic-quota", "1000",
        ], env=env)
        self.assertEqual(rc, 0)
        assert summary is not None
        self.assertEqual(summary["proxies"]["count"], 1)
        blob = text + "\n" + logs
        self.assertNotIn("sk_test_env_alpha", blob)
        self.assertNotIn("sk_test_env_beta", blob)
        self.assertNotIn("127.0.0.1", blob)

    def test_managed_mode_with_proxies_warns_they_are_unused_but_real_run_requires_targets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            keys = Path(td) / "keys.txt"
            keys.write_text("sk_test_placeholder\n", encoding="utf-8")
            proxies = Path(td) / "proxies.txt"
            proxies.write_text("http://127.0.0.1:18080\n", encoding="utf-8")
            # Missing targets short-circuits before any network call.
            rc, _, _, logs = self._run_main([
                "--mode", "managed", "--keys-file", str(keys), "--proxies-file", str(proxies),
                "--duration", "0.1",
            ])
            self.assertEqual(rc, 2)
            self.assertIn("No targets", logs)


class TestHighVolumeGuideDocs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.guide_path = ROOT / "docs" / "HIGH_VOLUME_GUIDE.md"
        cls.example_path = ROOT / "examples" / "multi_key_high_volume.py"

    def test_guide_exists_and_covers_sizing_math(self) -> None:
        self.assertTrue(self.guide_path.is_file(), "docs/HIGH_VOLUME_GUIDE.md is missing")
        text = self.guide_path.read_text(encoding="utf-8")
        for token in (
            "50,000", "1.5M", "2.5M", "100 req/s", "burst 1,000", "6,000 RPM",
            "2,500", "0.58", "34.7", "83.3", "1,000", "user_profile", "creator_posts",
            "comments", "video_detail", "transcript", "X-Quota", "402", "429",
            "Retry-After", "--dry-run", "--keys-file", "--proxies-file", "--rpm",
            "--concurrency", "--duration", "socks5", "managed", "direct",
            "Sizing", "Rotation", "Failure", "Safety", "Monitoring",
        ):
            with self.subTest(token=token):
                self.assertIn(token, text)
        self.assertRegex(text, r"(?i)safety|terms of service|toS")
        self.assertRegex(text, r"(?i)terms")

    def test_docs_and_example_contain_no_real_looking_tokens(self) -> None:
        secret_re = re.compile(r"sk_live_[A-Za-z0-9]{12,}")
        for path in (self.guide_path, self.example_path):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertIsNone(secret_re.search(text))
                self.assertNotRegex(text, r"sk-[A-Za-z0-9]{20,}")
        # Example never hardcodes a key assignment.
        example = self.example_path.read_text(encoding="utf-8")
        self.assertNotRegex(example, r"api_key\s*=\s*['\"]sk_[A-Za-z0-9]{10,}")
        self.assertIn("--keys-file", example)
        self.assertIn("never logged", example)

    def test_guide_commands_reference_real_flags(self) -> None:
        guide = self.guide_path.read_text(encoding="utf-8")
        example = self.example_path.read_text(encoding="utf-8")
        for flag in ("--dry-run", "--duration", "--rpm", "--concurrency", "--keys-file", "--proxies-file", "--targets-file", "--mode", "--workload"):
            with self.subTest(flag=flag):
                self.assertIn(flag, guide)
                self.assertIn(flag, example)
        self.assertIn("examples/multi_key_high_volume.py", guide)
        self.assertIn("python examples/multi_key_high_volume.py --dry-run", guide)


if __name__ == "__main__":
    unittest.main()
