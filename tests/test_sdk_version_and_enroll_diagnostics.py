"""Offline tests for X-SDK-Version header and iOS enrollment / MSSDK error diagnostics."""
from __future__ import annotations

import asyncio
import base64
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

import tiktokflow
from tiktokflow.api.enrollment import AsyncEnrollment, _format_step_error
from tiktokflow.android.device import Device
from tiktokflow.api.mssdk import (
    IOS_MSSDK_SKIP_STATUS,
    MSSDKAPI,
    _device_snapshot,
)
from tiktokflow.errors import AuthError, InvalidRequest
from tiktokflow.ios.async_client import AsyncIOSClient
from tiktokflow.ios.async_transport import AsyncIOSTransport
from tiktokflow.ios.client import IOSClient
from tiktokflow.ios.device import IOSDevice
from tiktokflow.transport.async_base import AsyncMobileTransport
from tiktokflow.transport.base import _raw_http_error
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner

SIGN_URL = "https://sign.example.com"


class TestSDKVersionHeader(unittest.TestCase):
    def test_remote_signer_sends_x_sdk_version_and_preserves_headers(self) -> None:
        seen_headers: list[httpx.Headers] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append(request.headers)
            if request.url.path == "/v1/auth/check":
                return httpx.Response(200, json={"ok": True})
            if request.url.path == "/v1/mssdk/build":
                return httpx.Response(200, json={"body_b64": base64.b64encode(b"ok").decode()})
            return httpx.Response(200, json={"headers": {"X-Argus": "a"}, "ts": 1700000000})

        signer = RemoteSigner(SIGN_URL, "sk_test_123")
        signer._client = httpx.Client(
            transport=httpx.MockTransport(_handler),
            headers=signer._client.headers,
        )
        try:
            signer.check_auth()
            signer.build_mssdk(endpoint="get_seed", device={"device_platform": "iphone"})
            signer.sign(query_string="aid=1233")
        finally:
            signer.close()

        self.assertEqual(len(seen_headers), 3)
        for hdrs in seen_headers:
            self.assertEqual(hdrs.get("x-sdk-version"), tiktokflow.__version__)
            self.assertEqual(hdrs.get("content-type"), "application/json")
            self.assertEqual(hdrs.get("x-api-key"), "sk_test_123")

    def test_remote_signer_without_api_key_still_sends_x_sdk_version(self) -> None:
        signer = RemoteSigner(SIGN_URL)
        try:
            self.assertEqual(signer._client.headers.get("X-SDK-Version"), tiktokflow.__version__)
            self.assertEqual(signer._client.headers.get("Content-Type"), "application/json")
            self.assertNotIn("x-api-key", {k.lower() for k in signer._client.headers.keys()})
        finally:
            signer.close()

    def test_x_sdk_version_does_not_leak_to_tiktok_upstream_request(self) -> None:
        seen_upstream_headers: dict[str, str] = {}

        def _sign_handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers.get("x-sdk-version"), tiktokflow.__version__)
            return httpx.Response(200, json={"headers": {"X-Argus": "sig"}, "ts": 1700000000})

        signer = RemoteSigner(SIGN_URL, "sk_test_123")
        signer._client = httpx.Client(
            transport=httpx.MockTransport(_sign_handler),
            headers=signer._client.headers,
        )

        dev = IOSDevice(region="US", store_idc="useast2a")
        client = IOSClient(dev, signer=signer)
        fake_resp = SimpleNamespace(
            status_code=200,
            content=b'{"status_code":0}',
            headers={"content-type": "application/json"},
            url="https://api16-normal-c-useast2a.tiktokv.com/aweme/v1/feed/",
        )
        fake_session = MagicMock()

        def _fake_request(method, url, headers=None, content=None, timeout=None):
            seen_upstream_headers.update({k.lower(): v for k, v in (headers or {}).items()})
            return fake_resp

        fake_session.request.side_effect = _fake_request
        try:
            with patch.object(client.transport, "_get_cffi_session", return_value=fake_session):
                client.transport.get("/aweme/v1/feed/")
        finally:
            client.close()
            signer.close()

        self.assertNotIn("x-sdk-version", seen_upstream_headers)
        self.assertEqual(seen_upstream_headers.get("x-argus"), "sig")


class TestAsyncSDKVersionHeader(unittest.IsolatedAsyncioTestCase):
    async def test_async_remote_signer_sends_x_sdk_version_and_preserves_headers(self) -> None:
        seen_headers: list[httpx.Headers] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append(request.headers)
            if request.url.path == "/v1/auth/check":
                return httpx.Response(200, json={"ok": True})
            if request.url.path == "/v1/mssdk/build":
                return httpx.Response(200, json={"body_b64": base64.b64encode(b"ok").decode()})
            return httpx.Response(200, json={"headers": {"X-Argus": "a"}, "ts": 1700000000})

        signer = AsyncRemoteSigner(SIGN_URL, "sk_async_123")
        signer._client = httpx.AsyncClient(
            transport=httpx.MockTransport(_handler),
            headers=signer._client.headers,
        )
        try:
            await signer.check_auth()
            await signer.build_mssdk(endpoint="get_seed", device={"device_platform": "iphone"})
            await signer.sign(query_string="aid=1233")
        finally:
            await signer.aclose()

        self.assertEqual(len(seen_headers), 3)
        for hdrs in seen_headers:
            self.assertEqual(hdrs.get("x-sdk-version"), tiktokflow.__version__)
            self.assertEqual(hdrs.get("content-type"), "application/json")
            self.assertEqual(hdrs.get("x-api-key"), "sk_async_123")


class TestIOSEnrollmentErrorDiagnostics(unittest.TestCase):
    def test_raw_http_error_extracts_status_host_path_code_log_id_without_query(self) -> None:
        url = (
            "https://mssdk16-normal-useast1a.tiktokv.com/ms/get_seed"
            "?device_id=SECRET_DID&openudid=SECRET_OPENUDID"
        )
        resp = SimpleNamespace(
            status_code=403,
            content=b'{"message":"region blocked","tt_block":2022}',
            headers={"x-tt-logid": "202612240001ABC"},
            url=url,
        )
        exc = _raw_http_error(resp, url)
        self.assertIsInstance(exc, AuthError)
        self.assertEqual(exc.http_status, 403)
        self.assertEqual(exc.code, "2022")
        self.assertEqual(exc.log_id, "202612240001ABC")
        self.assertIn("HTTP 403", exc.message)
        self.assertIn("mssdk16-normal-useast1a.tiktokv.com/ms/get_seed", exc.message)
        self.assertIn("region blocked", exc.message)
        self.assertNotIn("SECRET_DID", exc.message)
        self.assertNotIn("SECRET_OPENUDID", exc.message)

    def test_raw_http_error_handles_html_and_plain_text(self) -> None:
        html_resp = SimpleNamespace(
            status_code=403,
            content=b"<!DOCTYPE html><html><body>Forbidden</body></html>",
            headers={},
            url="https://mssdk16-normal-useast1a.tiktokv.com/sdi/get_token?did=123",
        )
        exc = _raw_http_error(html_resp)
        self.assertIn("html error page", exc.message)
        self.assertNotIn("<!DOCTYPE", exc.message)
        self.assertNotIn("did=123", exc.message)

    def test_format_step_error_variants(self) -> None:
        auth_exc = AuthError(
            "HTTP 403 from mssdk16-normal-useast1a.tiktokv.com/ms/get_seed: blocked",
            http_status=403,
            code="2022",
            log_id="LOG1",
        )
        self.assertEqual(
            _format_step_error(auth_exc),
            "error:AuthError[403,code=2022,log_id=LOG1]: HTTP 403 from mssdk16-normal-useast1a.tiktokv.com/ms/get_seed: blocked",
        )
        self.assertEqual(_format_step_error(RuntimeError("network down")), "error:RuntimeError: network down")
        self.assertEqual(_format_step_error(AuthError("")), "error:AuthError")

    def test_ios_client_enroll_skips_mssdk_and_ready_tracks_dsign_guard(self) -> None:
        signer = MagicMock()
        signer.build_mssdk.return_value = {"body_b64": base64.b64encode(b"ENC").decode()}
        signer.sign.return_value = ({"X-Argus": "a"}, 1700000000)

        dev = IOSDevice(
            region="DE",
            store_idc="maliva",
            session_id="sess123",
            device_id="7700112233445566778",
            install_id="7700112233445566779",
        )
        dev.device_token = "dt_ok"
        dev.dtoken_sign = "ds_ok"
        dev.ts_sign = "ts_ok"

        client = IOSClient(dev, signer=signer)
        fake_session = MagicMock()
        fake_session.request.side_effect = AssertionError("iOS enroll must not call mssdk HTTP")
        try:
            with patch.object(client.transport, "_get_cffi_session", return_value=fake_session):
                report = client.enroll(include_dc=True, include_dsign=True)
        finally:
            client.close()

        self.assertTrue(report.ready)
        self.assertTrue(report.attested)
        self.assertEqual(report.platform, "ios")
        self.assertFalse(report.mssdk_supported)
        self.assertIn("mssdk", report.diagnostics)
        self.assertEqual(report.steps["dsign"], "skipped")
        for step_name in (
            "get_seed",
            "dyn_task",
            "dyn_report",
            "get_token",
            "ri_report",
            "get_dctoken",
            "dc_at",
        ):
            self.assertEqual(report.steps[step_name], IOS_MSSDK_SKIP_STATUS)
        fake_session.request.assert_not_called()
        signer.build_mssdk.assert_not_called()

        # Missing device guard -> not ready and clear diagnostic, still no HTTP.
        dev2 = IOSDevice(
            region="DE",
            store_idc="maliva",
            device_id="7700112233445566888",
            install_id="7700112233445566889",
        )
        dev2._registered = True  # avoid device_register; exercise MSSDK skip only
        client2 = IOSClient(dev2, signer=signer)
        fake2 = MagicMock()
        fake2.request.side_effect = AssertionError("iOS enroll must not call mssdk HTTP")
        try:
            with patch.object(client2.transport, "_get_cffi_session", return_value=fake2):
                report2 = client2.enroll(include_dc=False, include_dsign=False)
        finally:
            client2.close()
        self.assertFalse(report2.ready)
        self.assertFalse(report2.attested)
        self.assertEqual(report2.steps["get_seed"], IOS_MSSDK_SKIP_STATUS)
        self.assertFalse(report2.dtoken_sign_ok)
        fake2.request.assert_not_called()

    def test_mssdk_api_rejects_ios_build_based_endpoints_without_http(self) -> None:
        signer = MagicMock()
        signer.build_mssdk.return_value = {"body_b64": base64.b64encode(b"ENC").decode()}
        transport = MagicMock()
        transport.device = IOSDevice(region="DE", store_idc="maliva")
        transport.signer = signer
        api = MSSDKAPI(transport)
        for method_name in ("get_seed", "get_token", "ri_report", "dyn_task", "dyn_report"):
            with self.subTest(method=method_name):
                with self.assertRaises(InvalidRequest) as ctx:
                    getattr(api, method_name)()
                self.assertIn("iOS MSSDK request bodies are not supported", str(ctx.exception))
        transport.post.assert_not_called()
        signer.build_mssdk.assert_not_called()

    def test_android_client_enroll_preserves_mssdk_403_context_when_signer_ok(self) -> None:
        signer = MagicMock()
        signer.build_mssdk.return_value = {"body_b64": base64.b64encode(b"ENC").decode()}
        signer.sign.return_value = ({"X-Argus": "a"}, 1700000000)

        dev = Device(
            app_version="47.0.0",
            device_type="Pixel 4",
            region="DE",
            device_id="7700112233445566778",
            install_id="7700112233445566779",
        )
        dev.device_token = "dt_ok"
        dev.dtoken_sign = "ds_ok"

        client = IOSClient(dev, signer=signer)  # IOSClient accepts duck-typed device
        fake_session = MagicMock()

        def _fake_request(method, url, headers=None, content=None, timeout=None):
            return SimpleNamespace(
                status_code=403,
                content=b'{"message":"blocked","tt_block":2022}',
                headers={"x-tt-logid": "LOG_403", "content-type": "application/json"},
                url=url,
            )

        fake_session.request.side_effect = _fake_request
        try:
            with patch.object(client.transport, "_get_cffi_session", return_value=fake_session):
                report = client.enroll(include_dc=True, include_dsign=False)
        finally:
            client.close()

        self.assertFalse(report.ready)
        self.assertEqual(report.platform, "android")
        self.assertTrue(report.mssdk_supported)
        for step_name, expected_path in (
            ("get_seed", "/ms/get_seed"),
            ("dyn_task", "/ms/dyn/task"),
            ("dyn_report", "/ms/dyn/report"),
            ("get_token", "/sdi/get_token"),
            ("ri_report", "/ri/report"),
            ("get_dctoken", "/dc/get_dctoken"),
            ("dc_at", "/dc_at"),
        ):
            val = report.steps[step_name]
            self.assertTrue(val.startswith("error:AuthError[403,code=2022,log_id=LOG_403]:"), val)
            self.assertIn(f"mssdk16-normal-useast1a.tiktokv.com{expected_path}", val)
            self.assertNotIn("7700112233445566778", val)

    def test_async_ios_client_and_async_mobile_transport_preserve_raw_403_context(self) -> None:
        signer = MagicMock()
        signer.build_mssdk = AsyncMock(return_value={"body_b64": base64.b64encode(b"ENC").decode()})
        signer.sign = AsyncMock(return_value=({"X-Argus": "a"}, 1700000000))

        dev = IOSDevice(
            region="PL",
            store_idc="maliva",
            session_id="sess_async",
            device_id="7700112233445566880",
            install_id="7700112233445566881",
        )
        dev.device_token = "dt_ok"
        dev.dtoken_sign = "ds_ok"

        async def _run() -> None:
            client = AsyncIOSClient(dev, signer=signer)
            fake_session = MagicMock()
            fake_session.request = AsyncMock(
                side_effect=lambda method, url, headers=None, content=None, timeout=None: SimpleNamespace(
                    status_code=403,
                    content=b'{"message":"forbidden"}',
                    headers={"content-type": "application/json"},
                    url=url,
                )
            )
            fake_session.close = AsyncMock()
            try:
                with patch.object(client.transport, "_get_session", return_value=fake_session):
                    report = await client.enroll(include_dc=False, include_dsign=True)
            finally:
                await client.close()

            # iOS MSSDK is skipped (Android-only builder); guard present -> ready.
            self.assertTrue(report.ready)
            self.assertEqual(report.platform, "ios")
            self.assertEqual(report.steps["get_seed"], IOS_MSSDK_SKIP_STATUS)
            fake_session.request.assert_not_awaited()

            # Verify AsyncIOSTransport direct raw=True call raises rich AuthError.
            at_ios = AsyncIOSTransport(dev, signer=signer)
            try:
                with patch.object(at_ios, "_get_session", return_value=fake_session):
                    with self.assertRaises(AuthError) as ctx:
                        await at_ios.post(
                            "https://mssdk16-normal-useast1a.tiktokv.com/ms/get_seed",
                            content=b"ENC",
                            raw=True,
                        )
            finally:
                await at_ios.close()
            self.assertEqual(ctx.exception.http_status, 403)
            self.assertIn("mssdk16-normal-useast1a.tiktokv.com/ms/get_seed", ctx.exception.message)

            # Verify AsyncMobileTransport direct raw=True call raises rich AuthError.
            http_client = MagicMock()
            http_client.request = AsyncMock(
                return_value=httpx.Response(
                    401,
                    json={"message": "bad token"},
                    request=httpx.Request(
                        "POST",
                        "https://mssdk16-normal-useast2a.tiktokv.com/sdi/get_token?did=SECRET",
                    ),
                )
            )
            http_client.aclose = AsyncMock()
            android_dev = Device(
                app_version="48.0.4",
                device_type="Pixel 4",
                region="DE",
                device_id="7700112233445566990",
                install_id="7700112233445566991",
            )
            at_mob = AsyncMobileTransport(android_dev, signer=signer, client=http_client)
            try:
                with self.assertRaises(AuthError) as ctx2:
                    await at_mob.post(
                        "https://mssdk16-normal-useast2a.tiktokv.com/sdi/get_token",
                        content=b"ENC",
                        raw=True,
                    )
            finally:
                await at_mob.close()
            self.assertEqual(ctx2.exception.http_status, 401)
            self.assertIn("mssdk16-normal-useast2a.tiktokv.com/sdi/get_token", ctx2.exception.message)
            self.assertIn("bad token", ctx2.exception.message)
            self.assertNotIn("SECRET", ctx2.exception.message)

        asyncio.run(_run())

    def test_ios_device_snapshot_defaults_are_platform_aware(self) -> None:
        bare_ios = SimpleNamespace(
            device_platform="iphone",
            device_id="1",
            install_id="2",
            channel="",
            app_version="",
            manifest_version_code="",
            build_number="",
        )
        snap = _device_snapshot(bare_ios)
        self.assertEqual(snap["channel"], "App Store")
        self.assertEqual(snap["app_version"], "48.0.0")
        self.assertEqual(snap["manifest_version_code"], "480032")

    def test_mssdk_logs_warning_when_signer_build_or_parse_fails(self) -> None:
        dev = Device(app_version="48.0.4", device_type="Pixel 4", region="US")
        signer = MagicMock()
        signer.build_mssdk.side_effect = AuthError("signing server: invalid API key", http_status=401)
        signer.parse_mssdk.side_effect = AuthError("signing server: parse failed", http_status=403)
        transport = MagicMock()
        transport.device = dev
        transport.signer = signer
        transport.post.return_value = SimpleNamespace(status_code=200, content=b"\x01\x02")

        api = MSSDKAPI(transport)
        with self.assertLogs("tiktokflow.api.mssdk", level="WARNING") as cm:
            api.get_seed()
        joined = "\n".join(cm.output)
        self.assertIn("build_mssdk failed for get_seed", joined)
        self.assertIn("parse_mssdk failed for get_seed", joined)

    def test_async_enrollment_preserves_step_error_details(self) -> None:
        transport = MagicMock()
        transport.device = Device(app_version="47.0.0", device_type="Pixel 4", region="US")
        mssdk = MagicMock()
        mssdk.get_seed = AsyncMock(side_effect=AuthError("HTTP 403 from mssdk/get_seed", http_status=403))
        mssdk.dyn_task = AsyncMock(return_value={"status_code": 0})
        mssdk.dyn_report = AsyncMock(return_value={"status_code": 0})
        mssdk.get_token = AsyncMock(return_value={"status_code": 0})
        mssdk.ri_report = AsyncMock(return_value={"status_code": 0})

        report = asyncio.run(AsyncEnrollment(transport, mssdk).run(include_dc=False))
        self.assertFalse(report.ready)
        self.assertEqual(report.steps["get_seed"], "error:AuthError[403]: HTTP 403 from mssdk/get_seed")


if __name__ == "__main__":
    unittest.main()
