"""Unit tests for ``tiktokflow doctor``: quota/latency and free docs-based route status."""
from __future__ import annotations

import io
import json
import time
import unittest
from unittest.mock import MagicMock, patch

import httpx

from tiktokflow import AuthError, QuotaExceededError, QuotaStatus
from tiktokflow.cli import main as cli_main
from tiktokflow.cli import run_doctor
from tiktokflow.transport.signer import RemoteSigner

SIGN_URL = "https://sign.example.com"
FULL_KEY = "sk_live_secret_value_123456"
UPGRADE_URL = "https://t.me/tiktok_private_api_bot?start=upgrade"


class _FakeResponse:
    def __init__(self, status_code=200, *, json_data=None, json_error=None, text=""):
        self.status_code = status_code
        self._json_data = json_data
        self._json_error = json_error
        self.text = text

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._json_data


class _FakeHTTPClient:
    def __init__(self, routes):
        self.routes = routes
        self.urls: list[str] = []

    def get(self, url):
        self.urls.append(url)
        item = self.routes.get(url)
        if isinstance(item, Exception):
            raise item
        if item is None:
            return _FakeResponse(404, json_data={"detail": "not found"})
        return item


class _FakeSigner:
    def __init__(self, *, auth_data=None, last_quota=None, auth_error=None, docs=None, delay=0.0):
        self.auth_data = auth_data
        self.last_quota = last_quota
        self.auth_error = auth_error
        self.delay = delay
        self.http = _FakeHTTPClient(docs or {})
        self._client = self.http

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def check_auth(self):
        if self.delay:
            time.sleep(self.delay)
        if self.auth_error is not None:
            raise self.auth_error
        return self.auth_data


def _openapi_response(paths):
    return _FakeResponse(200, json_data={"openapi": "3.1.0", "paths": {p: {} for p in paths}})


def _pricing_payload(**costs):
    payload = {
        "currency": "USD",
        "upgrade_url": UPGRADE_URL,
        "social_write_cost": 5,
        "creator_posts_cost": 2,
        "plans": [],
    }
    payload.update(costs)
    return payload


def _docs_with_all_routes():
    return {
        f"{SIGN_URL}/openapi.json": _openapi_response([
            "/v1/sign",
            "/v1/auth/check",
            "/pricing",
            "/v1/data/creator_posts",
            "/v1/data/user_profile",
            "/v1/data/comments",
            "/v1/data/extra_route",
            "/v1/data/beta",
        ]),
        f"{SIGN_URL}/pricing": _FakeResponse(
            200,
            json_data=_pricing_payload(
                creator_posts_cost=2,
                user_profile_cost=1,
                comments_cost=2,
                extra_route_cost=4,
            ),
        ),
    }


def _ok_auth():
    return {
        "ok": True,
        "plan": "starter",
        "limit": 100000,
        "remaining": 98765,
        "reset_at": 1798761600,
    }


def _run_doctor_cli(signer, *extra_args, api_key=FULL_KEY, server=SIGN_URL, expect_signer=True):
    out, err = io.StringIO(), io.StringIO()
    argv: list[str] = []
    if api_key:
        argv += ["--api-key", api_key]
    if server:
        argv += ["--signing-server", server]
    argv += ["doctor", *extra_args]
    signer_patch = (
        patch("tiktokflow.cli.RemoteSigner", return_value=signer)
        if expect_signer
        else patch("tiktokflow.cli.RemoteSigner", side_effect=AssertionError("RemoteSigner must not be created"))
    )
    with signer_patch as signer_mock, \
            patch("tiktokflow.cli.TikTokAPI", side_effect=AssertionError("TikTokAPI must not be created")), \
            patch.dict("os.environ", {"TIKTOKFLOW_API_KEY": "", "TIKTOKFLOW_SIGNING_SERVER": ""}, clear=False), \
            patch("sys.stdout", out), patch("sys.stderr", err):
        rc = cli_main(argv)
    return rc, out.getvalue(), err.getvalue(), signer_mock


class TestDoctorManagedReadStatus(unittest.TestCase):
    def test_doctor_reports_plan_quota_latency_and_advertised_routes_without_paid_calls(self) -> None:
        signer = _FakeSigner(
            auth_data=_ok_auth(),
            last_quota=QuotaStatus(
                plan="starter", limit=100000, remaining=98765, reset_at="1798761600",
            ),
            docs=_docs_with_all_routes(),
            delay=0.015,
        )
        rc, raw, err, signer_mock = _run_doctor_cli(signer, "--skip-live")
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertNotIn(FULL_KEY, raw)
        res = json.loads(raw)
        self.assertTrue(res["ok"])
        self.assertEqual(res["plan"], "starter")
        self.assertEqual(res["remaining"], 98765)
        self.assertEqual(res["limit"], 100000)
        self.assertEqual(res["reset_at"], 1798761600)
        self.assertIsInstance(res["auth_latency_ms"], float)
        self.assertGreaterEqual(res["auth_latency_ms"], 10.0)
        self.assertEqual(res["checks"]["auth"]["plan"], "starter")
        self.assertEqual(res["checks"]["auth"]["remaining"], 98765)
        self.assertEqual(res["checks"]["auth"]["limit"], 100000)
        self.assertTrue(res["checks"]["feed"]["skipped"])
        self.assertTrue(res["checks"]["profile"]["skipped"])
        self.assertEqual(signer_mock.call_args.args[0], SIGN_URL)
        self.assertEqual(signer_mock.call_args.args[1], FULL_KEY)

        routes = {entry["route"]: entry for entry in res["data_routes"]}
        self.assertEqual(
            [entry["route"] for entry in res["data_routes"]][:3],
            ["/v1/data/creator_posts", "/v1/data/user_profile", "/v1/data/comments"],
        )
        expected = {
            "/v1/data/creator_posts": (2, True, True, ["openapi", "pricing"]),
            "/v1/data/user_profile": (1, True, True, ["openapi", "pricing"]),
            "/v1/data/comments": (2, True, True, ["openapi", "pricing"]),
            "/v1/data/extra_route": (4, True, True, ["openapi", "pricing"]),
            "/v1/data/beta": (None, True, False, ["openapi"]),
        }
        for route, (cost, in_openapi, in_pricing, source) in expected.items():
            entry = routes[route]
            self.assertEqual(entry["status"], "advertised")
            self.assertIs(entry["advertised"], True)
            self.assertEqual(entry["cost"], cost)
            self.assertIs(entry["openapi"], in_openapi)
            self.assertIs(entry["pricing"], in_pricing)
            self.assertEqual(entry["source"], source)
            self.assertIs(entry["probed"], False)
        self.assertNotIn("/v1/sign", routes)
        self.assertNotIn("/pricing", routes)
        self.assertTrue(res["data_docs"]["openapi"]["ok"])
        self.assertTrue(res["data_docs"]["pricing"]["ok"])
        self.assertIs(res["data_docs"]["paid_routes_called"], False)
        self.assertEqual(res["hints"], [])
        # Only free docs endpoints were requested; no paid /v1/data/* route was touched.
        self.assertEqual(
            signer.http.urls,
            [f"{SIGN_URL}/openapi.json", f"{SIGN_URL}/pricing"],
        )
        self.assertFalse(any("/v1/data/" in url for url in signer.http.urls))

    def test_doctor_marks_missing_and_pricing_only_routes_and_strips_trailing_slash(self) -> None:
        signer = _FakeSigner(
            auth_data={
                "ok": True,
                "plan": "pro",
                "limit": None,
                "remaining": 500,
                "reset_at": "",
            },
            last_quota=QuotaStatus(plan="pro", limit=None, remaining=500, reset_at=""),
            docs={
                f"{SIGN_URL}/openapi.json": _openapi_response([
                    "/v1/auth/check", "/pricing", "/v1/data/creator_posts",
                ]),
                f"{SIGN_URL}/pricing": _FakeResponse(
                    200, json_data=_pricing_payload(creator_posts_cost=2, user_profile_cost=1),
                ),
            },
        )
        rc, raw, err, _ = _run_doctor_cli(signer, "--skip-live", server=f"{SIGN_URL}/")
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        res = json.loads(raw)
        self.assertEqual((res["plan"], res["limit"], res["remaining"], res["reset_at"]), ("pro", None, 500, ""))
        routes = {entry["route"]: entry for entry in res["data_routes"]}
        self.assertEqual(
            list(routes),
            ["/v1/data/creator_posts", "/v1/data/user_profile", "/v1/data/comments"],
        )
        self.assertEqual(routes["/v1/data/creator_posts"]["status"], "advertised")
        self.assertEqual(routes["/v1/data/creator_posts"]["source"], ["openapi", "pricing"])
        self.assertEqual(routes["/v1/data/creator_posts"]["cost"], 2)
        self.assertEqual(routes["/v1/data/user_profile"]["status"], "advertised")
        self.assertIs(routes["/v1/data/user_profile"]["openapi"], False)
        self.assertIs(routes["/v1/data/user_profile"]["pricing"], True)
        self.assertEqual(routes["/v1/data/user_profile"]["source"], ["pricing"])
        self.assertEqual(routes["/v1/data/user_profile"]["cost"], 1)
        self.assertEqual(routes["/v1/data/comments"]["status"], "missing")
        self.assertIs(routes["/v1/data/comments"]["advertised"], False)
        self.assertIs(routes["/v1/data/comments"]["openapi"], False)
        self.assertIs(routes["/v1/data/comments"]["pricing"], False)
        self.assertEqual(routes["/v1/data/comments"]["source"], [])
        self.assertIsNone(routes["/v1/data/comments"]["cost"])
        self.assertIs(routes["/v1/data/comments"]["probed"], False)
        self.assertEqual(res["hints"], [])
        self.assertEqual(
            signer.http.urls,
            [f"{SIGN_URL}/openapi.json", f"{SIGN_URL}/pricing"],
        )

    def test_doctor_docs_unavailable_marks_routes_unknown_gracefully(self) -> None:
        signer = _FakeSigner(
            auth_data=_ok_auth(),
            docs={
                f"{SIGN_URL}/openapi.json": _FakeResponse(503, text="down"),
                f"{SIGN_URL}/pricing": _FakeResponse(500, text="error"),
            },
        )
        rc, raw, err, _ = _run_doctor_cli(signer, "--skip-live")
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        res = json.loads(raw)
        self.assertTrue(res["ok"])
        self.assertEqual(res["plan"], "starter")
        self.assertEqual(res["remaining"], 98765)
        self.assertIsInstance(res["auth_latency_ms"], float)
        self.assertEqual(
            [entry["route"] for entry in res["data_routes"]],
            ["/v1/data/creator_posts", "/v1/data/user_profile", "/v1/data/comments"],
        )
        for entry in res["data_routes"]:
            self.assertEqual(entry["status"], "unknown")
            self.assertIsNone(entry["advertised"])
            self.assertIsNone(entry["openapi"])
            self.assertIsNone(entry["pricing"])
            self.assertIsNone(entry["cost"])
            self.assertEqual(entry["source"], [])
            self.assertIs(entry["probed"], False)
        self.assertFalse(res["data_docs"]["openapi"]["ok"])
        self.assertEqual(res["data_docs"]["openapi"]["http_status"], 503)
        self.assertIn("HTTP 503", res["data_docs"]["openapi"]["error"])
        self.assertFalse(res["data_docs"]["pricing"]["ok"])
        self.assertEqual(res["data_docs"]["pricing"]["http_status"], 500)
        self.assertIs(res["data_docs"]["paid_routes_called"], False)
        self.assertTrue(any("Could not read /openapi.json or /pricing" in h for h in res["hints"]))
        self.assertEqual(
            signer.http.urls,
            [f"{SIGN_URL}/openapi.json", f"{SIGN_URL}/pricing"],
        )

    def test_doctor_openapi_failures_with_pricing_fallback_never_claim_missing(self) -> None:
        openapi_variants = [
            _FakeResponse(404, text="not found"),
            _FakeResponse(200, text="not json"),
            _FakeResponse(200, json_data={"openapi": "3.1.0"}),
            _FakeResponse(200, json_data=[1, 2]),
            ConnectionError("openapi unreachable"),
        ]
        for openapi_response in openapi_variants:
            with self.subTest(response=repr(openapi_response)):
                signer = _FakeSigner(
                    auth_data=_ok_auth(),
                    docs={
                        f"{SIGN_URL}/openapi.json": openapi_response,
                        f"{SIGN_URL}/pricing": _FakeResponse(
                            200, json_data=_pricing_payload(creator_posts_cost=2),
                        ),
                    },
                )
                rc, raw, err, _ = _run_doctor_cli(signer, "--skip-live")
                self.assertEqual(rc, 0)
                self.assertEqual(err, "")
                res = json.loads(raw)
                routes = {entry["route"]: entry for entry in res["data_routes"]}
                # Pricing advertises creator_posts even though OpenAPI is unavailable.
                self.assertEqual(routes["/v1/data/creator_posts"]["status"], "advertised")
                self.assertIsNone(routes["/v1/data/creator_posts"]["openapi"])
                self.assertIs(routes["/v1/data/creator_posts"]["pricing"], True)
                self.assertEqual(routes["/v1/data/creator_posts"]["source"], ["pricing"])
                self.assertEqual(routes["/v1/data/creator_posts"]["cost"], 2)
                # Without OpenAPI we cannot prove user_profile/comments are missing.
                for route in ("/v1/data/user_profile", "/v1/data/comments"):
                    self.assertEqual(routes[route]["status"], "unknown")
                    self.assertIsNone(routes[route]["advertised"])
                    self.assertIsNone(routes[route]["openapi"])
                    self.assertIs(routes[route]["pricing"], False)
                    self.assertIs(routes[route]["probed"], False)
                self.assertFalse(res["data_docs"]["openapi"]["ok"])
                self.assertTrue(res["data_docs"]["openapi"]["error"])
                self.assertTrue(res["data_docs"]["pricing"]["ok"])
                self.assertTrue(any("/pricing only" in h for h in res["hints"]))
                self.assertFalse(any("/v1/data/" in url for url in signer.http.urls))

    def test_doctor_pricing_failure_keeps_openapi_routes_advertised_without_costs(self) -> None:
        for pricing_response in (
            _FakeResponse(503, text="down"),
            _FakeResponse(200, text="not json"),
            _FakeResponse(200, json_data={}),
            TimeoutError("pricing timeout"),
        ):
            with self.subTest(response=repr(pricing_response)):
                signer = _FakeSigner(
                    auth_data=_ok_auth(),
                    docs={
                        f"{SIGN_URL}/openapi.json": _openapi_response([
                            "/v1/data/creator_posts", "/v1/data/user_profile",
                        ]),
                        f"{SIGN_URL}/pricing": pricing_response,
                    },
                )
                rc, raw, err, _ = _run_doctor_cli(signer, "--skip-live")
                self.assertEqual(rc, 0)
                self.assertEqual(err, "")
                res = json.loads(raw)
                routes = {entry["route"]: entry for entry in res["data_routes"]}
                for route in ("/v1/data/creator_posts", "/v1/data/user_profile"):
                    self.assertEqual(routes[route]["status"], "advertised")
                    self.assertIs(routes[route]["openapi"], True)
                    self.assertIsNone(routes[route]["pricing"])
                    self.assertIsNone(routes[route]["cost"])
                    self.assertEqual(routes[route]["source"], ["openapi"])
                self.assertEqual(routes["/v1/data/comments"]["status"], "missing")
                self.assertIs(routes["/v1/data/comments"]["openapi"], False)
                self.assertIsNone(routes["/v1/data/comments"]["pricing"])
                self.assertFalse(res["data_docs"]["pricing"]["ok"])
                self.assertTrue(res["data_docs"]["openapi"]["ok"])
                self.assertTrue(any("Could not read /pricing" in h for h in res["hints"]))

    def test_doctor_auth_402_failure_still_reports_docs_and_exceeded_details(self) -> None:
        signer = _FakeSigner(
            auth_error=QuotaExceededError(
                "signing server: monthly quota exceeded",
                plan="free", limit=2500, remaining=0, reset_at="1798761600",
                upgrade_url=UPGRADE_URL, code="quota_exceeded", http_status=402,
            ),
            docs=_docs_with_all_routes(),
        )
        rc, raw, err, _ = _run_doctor_cli(signer)
        self.assertEqual(rc, 2)
        self.assertEqual(err, "")
        self.assertNotIn(FULL_KEY, raw)
        res = json.loads(raw)
        self.assertFalse(res["ok"])
        self.assertEqual(res["checks"]["auth"]["error"], "QuotaExceededError")
        self.assertEqual(res["checks"]["auth"]["plan"], "free")
        self.assertEqual(res["checks"]["auth"]["remaining"], 0)
        self.assertIn("/upgrade", res["hints"][0])
        self.assertEqual((res["plan"], res["limit"], res["remaining"], res["reset_at"]), ("free", 2500, 0, "1798761600"))
        self.assertIsInstance(res["auth_latency_ms"], float)
        self.assertGreaterEqual(res["auth_latency_ms"], 0.0)
        routes = {entry["route"]: entry for entry in res["data_routes"]}
        self.assertEqual(routes["/v1/data/creator_posts"]["status"], "advertised")
        self.assertEqual(routes["/v1/data/user_profile"]["status"], "advertised")
        self.assertEqual(routes["/v1/data/comments"]["status"], "advertised")
        self.assertIs(res["data_docs"]["paid_routes_called"], False)
        self.assertFalse(any("/v1/data/" in url for url in signer.http.urls))

    def test_doctor_auth_and_docs_failure_is_graceful_and_hides_key(self) -> None:
        signer = _FakeSigner(
            auth_error=AuthError("signing server: invalid or revoked API key", http_status=401),
            docs={
                f"{SIGN_URL}/openapi.json": _FakeResponse(503, text="down"),
                f"{SIGN_URL}/pricing": _FakeResponse(503, text="down"),
            },
        )
        rc, raw, err, _ = _run_doctor_cli(signer)
        self.assertEqual(rc, 2)
        self.assertEqual(err, "")
        self.assertNotIn(FULL_KEY, raw)
        res = json.loads(raw)
        self.assertFalse(res["ok"])
        self.assertEqual(res["checks"]["auth"]["error"], "AuthError")
        self.assertIn("invalid or revoked", res["checks"]["auth"]["message"])
        self.assertIn("API key is invalid or revoked", res["hints"][0])
        self.assertEqual((res["plan"], res["limit"], res["remaining"]), ("", None, None))
        self.assertIsInstance(res["auth_latency_ms"], float)
        for entry in res["data_routes"]:
            self.assertEqual(entry["status"], "unknown")
            self.assertIs(entry["probed"], False)
        self.assertFalse(res["data_docs"]["openapi"]["ok"])
        self.assertFalse(res["data_docs"]["pricing"]["ok"])
        self.assertTrue(any("Could not read /openapi.json or /pricing" in h for h in res["hints"]))
        self.assertFalse(any("/v1/data/" in url for url in signer.http.urls))

        runtime_signer = _FakeSigner(
            auth_error=RuntimeError("network down"),
            docs=_docs_with_all_routes(),
        )
        rc2, raw2, err2, _ = _run_doctor_cli(runtime_signer)
        self.assertEqual(rc2, 1)
        self.assertEqual(err2, "")
        res2 = json.loads(raw2)
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["checks"]["auth"]["error"], "RuntimeError")
        self.assertIn("Could not reach signing server", res2["hints"][0])
        self.assertIsInstance(res2["auth_latency_ms"], float)
        routes2 = {entry["route"]: entry for entry in res2["data_routes"]}
        self.assertEqual(routes2["/v1/data/comments"]["status"], "advertised")
        self.assertFalse(any("/v1/data/" in url for url in runtime_signer.http.urls))

    def test_doctor_missing_key_reports_defaults_without_network(self) -> None:
        rc, raw, err, _ = _run_doctor_cli(None, api_key="", expect_signer=False)
        self.assertEqual(rc, 2)
        self.assertEqual(err, "")
        res = json.loads(raw)
        self.assertFalse(res["ok"])
        self.assertIn("@tiktok_private_api_bot", res["hints"][0])
        self.assertEqual(res["plan"], "")
        self.assertIsNone(res["limit"])
        self.assertIsNone(res["remaining"])
        self.assertEqual(res["reset_at"], "")
        self.assertIsNone(res["auth_latency_ms"])
        self.assertEqual(
            [entry["route"] for entry in res["data_routes"]],
            ["/v1/data/creator_posts", "/v1/data/user_profile", "/v1/data/comments"],
        )
        for entry in res["data_routes"]:
            self.assertEqual(entry["status"], "unknown")
            self.assertIsNone(entry["advertised"])
            self.assertIs(entry["probed"], False)
        self.assertFalse(res["data_docs"]["openapi"]["ok"])
        self.assertIs(res["data_docs"]["paid_routes_called"], False)

    def test_doctor_live_checks_still_never_call_paid_signer_routes(self) -> None:
        signer = _FakeSigner(auth_data=_ok_auth(), docs=_docs_with_all_routes())
        client = MagicMock()
        client.__enter__.return_value = client
        client.__exit__.return_value = None
        client.feed.for_you.return_value = {"aweme_list": [{"aweme_id": "1"}]}
        client.user.profile_other.return_value = {"user": {"uid": "107955", "unique_id": "tiktok"}}
        out, err = io.StringIO(), io.StringIO()
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer), \
                patch("tiktokflow.cli.TikTokAPI", return_value=client), \
                patch.dict("os.environ", {"TIKTOKFLOW_API_KEY": "", "TIKTOKFLOW_SIGNING_SERVER": ""}, clear=False), \
                patch("sys.stdout", out), patch("sys.stderr", err):
            rc = cli_main(["--api-key", FULL_KEY, "--signing-server", SIGN_URL, "doctor"])
        self.assertEqual(rc, 0)
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn(FULL_KEY, out.getvalue())
        res = json.loads(out.getvalue())
        self.assertTrue(res["ok"])
        self.assertEqual(res["checks"]["feed"]["count"], 1)
        self.assertEqual(res["checks"]["profile"]["unique_id"], "tiktok")
        routes = {entry["route"]: entry for entry in res["data_routes"]}
        self.assertEqual(routes["/v1/data/creator_posts"]["status"], "advertised")
        self.assertEqual(
            signer.http.urls,
            [f"{SIGN_URL}/openapi.json", f"{SIGN_URL}/pricing"],
        )
        self.assertFalse(any("/v1/data/" in url for url in signer.http.urls))

    def test_run_doctor_direct_returns_new_fields(self) -> None:
        signer = _FakeSigner(
            auth_data=_ok_auth(),
            last_quota=QuotaStatus(plan="starter", limit=100000, remaining=98765, reset_at="1798761600"),
            docs=_docs_with_all_routes(),
        )
        with patch("tiktokflow.cli.RemoteSigner", return_value=signer), \
                patch("sys.stdout", io.StringIO()):
            res = run_doctor(api_key=FULL_KEY, signing_server=SIGN_URL, skip_live=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["plan"], "starter")
        self.assertEqual(res["remaining"], 98765)
        self.assertIsInstance(res["auth_latency_ms"], float)
        self.assertEqual(len(res["data_routes"]), 5)
        self.assertEqual(res["_exit_code"], 0)

    def test_doctor_through_real_remote_signer_and_mock_transport(self) -> None:
        signer = RemoteSigner(SIGN_URL, FULL_KEY)
        signer._client.close()
        seen_paths: list[str] = []
        seen_keys: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(request.url.path)
            seen_keys.append(request.headers.get("X-API-Key", ""))
            if request.url.path == "/openapi.json":
                return httpx.Response(200, json={
                    "openapi": "3.1.0",
                    "paths": {
                        "/v1/auth/check": {},
                        "/v1/data/creator_posts": {},
                        "/v1/data/user_profile": {},
                        "/v1/data/comments": {},
                    },
                })
            if request.url.path == "/pricing":
                return httpx.Response(200, json=_pricing_payload(
                    creator_posts_cost=2, user_profile_cost=1, comments_cost=2,
                ))
            if request.url.path == "/v1/auth/check":
                return httpx.Response(
                    200,
                    json=_ok_auth(),
                    headers={
                        "X-Plan": "starter",
                        "X-Quota-Limit": "100000",
                        "X-Quota-Remaining": "98765",
                        "X-Quota-Reset": "1798761600",
                    },
                )
            raise AssertionError(f"unexpected request path: {request.url.path}")

        signer._client = httpx.Client(
            transport=httpx.MockTransport(handler),
            headers={"X-API-Key": FULL_KEY},
        )
        with patch.dict("os.environ", {"TIKTOKFLOW_API_KEY": "", "TIKTOKFLOW_SIGNING_SERVER": ""}, clear=False):
            rc, raw, err, _ = _run_doctor_cli(signer, "--skip-live")
            # The signer was closed by run_doctor's context manager.
            self.assertTrue(signer._client.is_closed)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertNotIn(FULL_KEY, raw)
        res = json.loads(raw)
        self.assertTrue(res["ok"])
        self.assertEqual((res["plan"], res["limit"], res["remaining"], res["reset_at"]), ("starter", 100000, 98765, 1798761600))
        self.assertIsInstance(res["auth_latency_ms"], float)
        self.assertGreaterEqual(res["auth_latency_ms"], 0.0)
        routes = {entry["route"]: entry for entry in res["data_routes"]}
        for route, cost in (
            ("/v1/data/creator_posts", 2),
            ("/v1/data/user_profile", 1),
            ("/v1/data/comments", 2),
        ):
            self.assertEqual(routes[route]["status"], "advertised")
            self.assertEqual(routes[route]["cost"], cost)
            self.assertTrue(routes[route]["openapi"])
            self.assertTrue(routes[route]["pricing"])
        self.assertEqual(seen_paths, ["/openapi.json", "/pricing", "/v1/auth/check"])
        self.assertEqual(seen_keys, [FULL_KEY, FULL_KEY, FULL_KEY])
        self.assertNotIn("/v1/data/creator_posts", seen_paths)
        self.assertNotIn("/v1/data/user_profile", seen_paths)
        self.assertNotIn("/v1/data/comments", seen_paths)


if __name__ == "__main__":
    unittest.main()
