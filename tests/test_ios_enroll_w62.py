"""Offline tests for iOS enroll semantics when MSSDK builder is Android-only (W62-B)."""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from tiktokflow.android.device import Device
from tiktokflow.api.enrollment import AsyncEnrollment, Enrollment, EnrollmentReport
from tiktokflow.api.mssdk import (
    IOS_MSSDK_SKIP_STATUS,
    AsyncMSSDKAPI,
    MSSDKAPI,
)
from tiktokflow.errors import InvalidRequest
from tiktokflow.ios import AsyncIOSClient, IOSClient, IOSDevice


def _ios_device(**overrides) -> IOSDevice:
    defaults = dict(
        region="DE",
        store_idc="maliva",
        session_id="sess-w62",
        token="xtt-1",
        ts_sign="ts.1.sig",
        device_id="7700112233445566001",
        install_id="7700112233445566002",
        app_version="48.2.0",
        os_version="16.7.16",
        device_type="iPhone10,1",
    )
    defaults.update(overrides)
    dev = IOSDevice(**defaults)
    dev._registered = True
    return dev


class TestIOSEnrollSemantics(unittest.TestCase):
    def test_dsign_ok_makes_ready_without_mssdk_http(self) -> None:
        dev = _ios_device()
        signer = MagicMock()
        signer.build_mssdk.return_value = {"body_b64": "ENC"}
        client = IOSClient(dev, signer=signer)

        def _dsign(d, **_kw):
            d.device_token = "dt-live"
            d.dtoken_sign = "ts.1.dsig-live"
            return {"ok": True, "status": "ok"}

        fake_session = MagicMock()
        fake_session.request.side_effect = AssertionError("MSSDK HTTP must not run on iOS")
        try:
            with patch("tiktokflow.ios.dsign.refresh_device_guard", side_effect=_dsign), \
                    patch.object(client.transport, "_get_cffi_session", return_value=fake_session):
                report = client.enroll(include_dc=True, include_dsign=True)
        finally:
            client.close()

        self.assertTrue(report.ready)
        self.assertTrue(report.attested)
        self.assertEqual(report.platform, "ios")
        self.assertFalse(report.mssdk_supported)
        self.assertEqual(report.steps["dsign"], "ok")
        for step in ("get_seed", "dyn_task", "dyn_report", "get_token", "ri_report", "get_dctoken", "dc_at"):
            self.assertEqual(report.steps[step], IOS_MSSDK_SKIP_STATUS)
        self.assertIn("mssdk", report.diagnostics)
        fake_session.request.assert_not_called()
        signer.build_mssdk.assert_not_called()

    def test_dsign_failed_leaves_not_ready_and_records_diagnostic(self) -> None:
        dev = _ios_device(ts_sign="")
        signer = MagicMock()
        client = IOSClient(dev, signer=signer)
        try:
            with patch(
                "tiktokflow.ios.dsign.refresh_device_guard",
                return_value={"ok": False, "status": "failed", "error": "rejected"},
            ):
                report = client.enroll(include_dc=False, include_dsign=True)
        finally:
            client.close()

        self.assertFalse(report.ready)
        self.assertFalse(report.attested)
        self.assertEqual(report.steps["dsign"], "failed")
        self.assertEqual(report.steps["get_seed"], IOS_MSSDK_SKIP_STATUS)
        self.assertFalse(report.dtoken_sign_ok)

    def test_enrollment_report_ios_ready_semantics(self) -> None:
        guard_only = EnrollmentReport(platform="ios", dtoken_sign_ok=True, ts_sign_ok=False)
        self.assertTrue(guard_only.ready)
        self.assertFalse(guard_only.attested)

        full = EnrollmentReport(platform="ios", dtoken_sign_ok=True, ts_sign_ok=True)
        self.assertTrue(full.ready)
        self.assertTrue(full.attested)

        empty = EnrollmentReport(platform="ios")
        self.assertFalse(empty.ready)
        self.assertFalse(empty.attested)
        payload = full.to_dict()
        self.assertEqual(payload["platform"], "ios")
        self.assertIn("mssdk_supported", payload)

    def test_enrollment_records_status_code_diagnostic(self) -> None:
        transport = SimpleNamespace(device=Device(app_version="47.0.0", device_type="Pixel 4", region="US"))
        mssdk = MagicMock()
        mssdk.get_seed.return_value = {"status_code": 9, "error_code": 9}
        mssdk.dyn_task.return_value = {"status_code": 0}
        mssdk.dyn_report.return_value = {"status_code": 0}
        mssdk.get_token.return_value = {"status_code": 0}
        mssdk.ri_report.return_value = {"status_code": 0}
        report = Enrollment(transport, mssdk).run(include_dc=False)
        self.assertFalse(report.ready)
        self.assertEqual(report.steps["get_seed"], "failed")
        self.assertEqual(report.diagnostics["get_seed"], "status_code=9")

    def test_ios_mssdk_async_build_endpoints_reject_before_http(self) -> None:
        signer = MagicMock()
        transport = MagicMock()
        transport.device = _ios_device()
        transport.signer = signer
        api = AsyncMSSDKAPI(transport)
        for method_name in ("get_seed", "get_token", "ri_report", "dyn_task", "dyn_report"):
            with self.subTest(method=method_name):
                with self.assertRaises(InvalidRequest):
                    asyncio.run(getattr(api, method_name)())
        transport.post.assert_not_called()
        signer.build_mssdk.assert_not_called()


class TestAsyncIOSEnrollSemantics(unittest.IsolatedAsyncioTestCase):
    async def test_async_dsign_ok_makes_ready_without_mssdk_http(self) -> None:
        dev = _ios_device()
        signer = MagicMock()
        signer.build_mssdk = AsyncMock(return_value={"body_b64": "ENC"})
        client = AsyncIOSClient(dev, signer=signer)

        async def _dsign(d, **_kw):
            d.device_token = "dt-live-a"
            d.dtoken_sign = "ts.1.dsig-live-a"
            return {"ok": True, "status": "ok"}

        fake_session = MagicMock()
        fake_session.request = AsyncMock(side_effect=AssertionError("MSSDK HTTP must not run on iOS"))
        fake_session.close = AsyncMock()
        try:
            with patch("tiktokflow.ios.dsign.refresh_device_guard_async", side_effect=_dsign), \
                    patch.object(client.transport, "_get_session", return_value=fake_session):
                report = await client.enroll(include_dc=True, include_dsign=True)
        finally:
            await client.close()

        self.assertTrue(report.ready)
        self.assertTrue(report.attested)
        self.assertEqual(report.platform, "ios")
        self.assertEqual(report.steps["dsign"], "ok")
        self.assertEqual(report.steps["get_seed"], IOS_MSSDK_SKIP_STATUS)
        fake_session.request.assert_not_awaited()
        signer.build_mssdk.assert_not_awaited()

    async def test_async_enrollment_skips_mssdk_and_reports_ready_from_guard(self) -> None:
        dev = _ios_device()
        dev.device_token = "dt"
        dev.dtoken_sign = "ds"
        mssdk = MagicMock()
        transport = MagicMock()
        transport.device = dev
        report = await AsyncEnrollment(transport, mssdk).run(include_dc=True)
        self.assertTrue(report.ready)
        self.assertEqual(report.platform, "ios")
        self.assertEqual(report.steps["get_seed"], IOS_MSSDK_SKIP_STATUS)
        mssdk.get_seed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
