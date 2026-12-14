"""Unit tests for device parity, telemetry, MSSDK, enrollment, and async transport forwarding."""
from __future__ import annotations

import asyncio
import inspect
import json
import subprocess
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from tiktokflow.android import AndroidClient, Device
from tiktokflow.android.device import DEVICE_MODELS
from tiktokflow.api.enrollment import EnrollmentReport
from tiktokflow.api.mssdk import AsyncMSSDKAPI, MSSDKAPI, _device_snapshot, _mssdk_params
from tiktokflow.core.hardware import detect_connected_ios
from tiktokflow.core.telemetry import MSSDKState, SessionRecord
from tiktokflow.ios import AsyncIOSClient, IOSClient, IOSDevice
from tiktokflow.ios.register import (
    _build_ios_register_headers,
    _build_ios_register_payload,
    _build_ios_register_query,
    _prepare_request,
)
from tiktokflow.profiles.android import ANDROID_HARDWARE_SPECS
from tiktokflow.profiles.ios import build_ios_telemetry
from tiktokflow.transport import AsyncMobileTransport, RemoteSigner
from tiktokflow.ios import AsyncIOSTransport


class TestDeviceAndProfileParity(unittest.TestCase):
    def test_android_cdid_and_clientudid_are_uuid4(self) -> None:
        dev = Device(region="US")
        self.assertEqual(len(dev.openudid), 16)
        self.assertEqual(uuid.UUID(dev.cdid).version, 4)
        self.assertEqual(uuid.UUID(dev.clientudid).version, 4)
        self.assertEqual(dev.cdid, str(uuid.UUID(dev.cdid)))
        self.assertEqual(dev.clientudid, str(uuid.UUID(dev.clientudid)))

    def test_all_android_device_models_have_distinct_hardware_specs(self) -> None:
        self.assertEqual(len(DEVICE_MODELS), 20)
        for model in DEVICE_MODELS:
            self.assertIn(model, ANDROID_HARDWARE_SPECS, f"Missing spec for {model}")
            dev = Device(device_type=model, region="US")
            self.assertEqual(
                dev.hardware_info.hw_model,
                ANDROID_HARDWARE_SPECS[model]["hw_model"],
                f"Wrong hw_model fallback for {model}",
            )
            self.assertEqual(dev.hardware_info.dpi, ANDROID_HARDWARE_SPECS[model]["dpi"])

    def test_android_ua_cronet_and_passport_sdk_match_build(self) -> None:
        dev48 = Device(app_version="48.0.4", region="US")
        self.assertIn("Cronet/TTNetVersion:0a4e76a8 2026-11-10;", dev48.user_agent)
        self.assertEqual(dev48.headers()["passport-sdk-version"], "6031790")

        dev47 = Device(app_version="47.4.3", region="US")
        self.assertIn("Cronet/TTNetVersion:eeeffe19 2026-08-31;", dev47.user_agent)

        dev46 = Device(app_version="46.7.3", region="US")
        self.assertIn("Cronet/TTNetVersion:b0471a77 2026-08-19;", dev46.user_agent)

    def test_ios_os_api_derived_from_os_version_and_set_hardware(self) -> None:
        dev = IOSDevice(device_type="iPhone15,2", os_version="17.6", region="US")
        self.assertEqual(dev.os_api, "17")
        self.assertEqual(dev.common_params()["os_api"], "17")
        self.assertEqual(dev.system_info.os_api, "17")

        dev.set_hardware(device_type="iPhone16,1", os_version="16.7.10")
        self.assertEqual(dev.os_api, "16")
        self.assertEqual(dev.system_info.os_api, "16")
        self.assertEqual(dev.hardware_info.hw_model, "D83AP")

        _, sys_prof, _, mssdk, _ = build_ios_telemetry("iPhone14,5", "17.5.1", app_version="46.7.3")
        self.assertEqual(sys_prof.os_api, "17")
        self.assertEqual(mssdk.version, "v05.02.09-alpha.6-ov-iOS")

        proc = subprocess.CompletedProcess(
            args=["ideviceinfo"],
            returncode=0,
            stdout="ProductType: iPhone15,2\nProductVersion: 17.5.1\nBuildVersion: 21F90\n",
            stderr="",
        )
        with patch("tiktokflow.core.hardware.shutil.which", return_value="/usr/local/bin/ideviceinfo"), \
                patch("tiktokflow.core.hardware.subprocess.run", return_value=proc):
            hw = detect_connected_ios()
        self.assertIsNotNone(hw)
        assert hw is not None
        self.assertEqual(hw.os_api, "17")

    def test_ios_common_params_include_build_cronet_and_ttnet(self) -> None:
        dev48 = IOSDevice(app_version="48.0.0", region="US")
        p48 = dev48.common_params()
        self.assertEqual(p48["cronet_version"], "0a4e76a8_2026-11-10")
        self.assertEqual(p48["ttnet_version"], "4.2.243.30-tiktok")

        dev46 = IOSDevice(app_version="46.7.3", region="US")
        p46 = dev46.common_params()
        self.assertEqual(p46["cronet_version"], "3a9f3ddf_2026-06-25")
        self.assertEqual(p46["ttnet_version"], "4.2.243.24-tiktok")

    def test_ios_register_uses_region_defaults_not_pl_orange(self) -> None:
        dev = IOSDevice(region="US")
        dev.carrier = ""
        dev.mcc_mnc = ""
        dev.timezone_name = ""
        dev.timezone_offset = ""
        payload = _build_ios_register_payload(dev)
        query = _build_ios_register_query(dev)
        hdrs = _build_ios_register_headers(dev, b"enc", {"X-Argus": "a"})

        self.assertEqual(payload["header"]["carrier"], "T-Mobile")
        self.assertEqual(payload["header"]["mcc_mnc"], "310260")
        self.assertEqual(payload["header"]["tz_name"], "America/New_York")
        self.assertEqual(query["mcc_mnc"], "310260")
        self.assertIn("mccmnc=310260;", hdrs["x-tt-app-init-region"])
        self.assertNotEqual(payload["header"]["mcc_mnc"], "26003")

        signer = MagicMock()
        signer.ttencrypt.return_value = b"enc"
        signer.sign.return_value = ({"X-Argus": "a"}, 1700000000)
        _prepare_request(dev, signer)
        self.assertEqual(signer.sign.call_args.kwargs["mode"], "register")
        self.assertIsNotNone(signer.sign.call_args.kwargs["mssdk"])
        self.assertIsNotNone(signer.sign.call_args.kwargs["record"])
        self.assertEqual(dev.record.sign_count, 1)

    def test_mssdk_state_supports_lanusk_and_report_string(self) -> None:
        st = MSSDKState(lanusk="lan_1", report_string="rep_1")
        d = st.to_dict()
        self.assertEqual(d["lanusk"], "lan_1")
        self.assertEqual(d["report_string"], "rep_1")
        self.assertEqual(MSSDKState.from_dict(d).report_string, "rep_1")


class TestMSSDKAndEnrollmentFixes(unittest.TestCase):
    def test_device_snapshot_and_mssdk_params_platform_branch(self) -> None:
        and_dev = Device(device_type="Pixel 9 Pro", region="DE", store_idc="maliva")
        and_snap = _device_snapshot(and_dev)
        self.assertEqual(and_snap["hw_model"], "caiman")
        self.assertEqual(and_snap["tz_name"], and_dev.timezone_name)
        self.assertEqual(and_snap["tz_offset"], and_dev.timezone_offset)
        self.assertEqual(and_snap["build_id"], and_dev.system_info.build_id)
        self.assertEqual(and_snap["local_ip"], and_dev.network_info.local_ip)
        self.assertEqual(and_snap["device_platform"], "android")

        and_params = _mssdk_params(and_dev)
        self.assertEqual(and_params["platform"], "android")
        self.assertEqual(and_params["device_platform"], "android")
        self.assertEqual(and_params["sdk_ver_code"], "84083744")

        ios_dev = IOSDevice(device_type="iPhone15,2", region="UA", store_idc="alisg")
        ios_snap = _device_snapshot(ios_dev)
        self.assertEqual(ios_snap["hw_model"], "D73AP")
        self.assertEqual(ios_snap["tz_name"], "Europe/Kyiv")
        self.assertEqual(ios_snap["device_platform"], "iphone")

        ios_params = _mssdk_params(ios_dev)
        self.assertEqual(ios_params["platform"], "ios")
        self.assertEqual(ios_params["device_platform"], "iphone")
        self.assertEqual(ios_params["lc_id"], "466012054")
        self.assertEqual(ios_params["sdk_ver"], "v05.03.03-alpha.1-ov-iOS")
        self.assertEqual(ios_params["version_code"], "480032")

    def test_dc_endpoints_decode_raw_json_responses_sync_and_async(self) -> None:
        dev = IOSDevice(device_type="iPhone16,1", region="US")

        class _RawTransport:
            def __init__(self, d):
                self.device = d

            def post(self, url, **kw):
                if url.endswith("/dc/get_dctoken"):
                    return SimpleNamespace(
                        status_code=200,
                        content=json.dumps({"status_code": 0, "data": {"dctoken": "DC_SYNC_1"}}).encode(),
                    )
                return SimpleNamespace(
                    status_code=200,
                    content=json.dumps({"status_code": 0, "data": {"dc_at": "DCAT_SYNC_1"}}).encode(),
                )

        api = MSSDKAPI(_RawTransport(dev))
        r1 = api.get_dctoken()
        r2 = api.dc_at()
        self.assertEqual(r1["status_code"], 0)
        self.assertEqual(r2["status_code"], 0)
        self.assertEqual(dev.mssdk.dctoken, "DC_SYNC_1")
        self.assertEqual(dev.mssdk.dc_at, "DCAT_SYNC_1")

        dev_a = IOSDevice(device_type="iPhone16,1", region="US")

        class _AsyncRawTransport:
            def __init__(self, d):
                self.device = d

            async def post(self, url, **kw):
                if url.endswith("/dc/get_dctoken"):
                    return SimpleNamespace(
                        status_code=200,
                        content=json.dumps({"status_code": 0, "data": {"dctoken": "DC_ASYNC_1"}}).encode(),
                    )
                return SimpleNamespace(
                    status_code=200,
                    content=json.dumps({"status_code": 0, "data": {"dc_at": "DCAT_ASYNC_1"}}).encode(),
                )

        async def _run():
            a_api = AsyncMSSDKAPI(_AsyncRawTransport(dev_a))
            await a_api.get_dctoken()
            await a_api.dc_at()

        asyncio.run(_run())
        self.assertEqual(dev_a.mssdk.dctoken, "DC_ASYNC_1")
        self.assertEqual(dev_a.mssdk.dc_at, "DCAT_ASYNC_1")

    def test_android_and_ios_enroll_trigger_register_and_forward_proxy(self) -> None:
        signer = MagicMock()
        signer.sign.return_value = ({"X-Argus": "a"}, 1700000000)

        and_dev = Device(region="KZ", device_type="Pixel 9")
        and_client = AndroidClient(and_dev, signer=signer, proxy="http://10.0.0.1:8080")
        fake_rep = EnrollmentReport(device_id="7711", seed_ok=True, token_ok=True, ri_report_ok=True)
        with patch("tiktokflow.android.register.register_device") as reg_mock, \
                patch("tiktokflow.api.enrollment.Enrollment.run", return_value=fake_rep):
            def _reg_side(device=None, **kw):
                device._registered = True
                device.device_token = "dt_and"
                return device
            reg_mock.side_effect = _reg_side
            rep = and_client.enroll(include_dc=False)
        self.assertTrue(rep.ready)
        reg_mock.assert_called_once()
        self.assertIs(reg_mock.call_args.kwargs["device"], and_dev)
        self.assertEqual(reg_mock.call_args.kwargs["proxy"], "http://10.0.0.1:8080")
        self.assertEqual(reg_mock.call_args.kwargs["proxies"], ["http://10.0.0.1:8080"])
        and_client.close()

        ios_dev = IOSDevice(region="UA")
        ios_client = IOSClient(ios_dev, signer=signer, proxies=["http://10.0.0.2:8080"])
        with patch("tiktokflow.ios.register.register_device") as reg_ios, \
                patch("tiktokflow.api.enrollment.Enrollment.run", return_value=fake_rep):
            def _ios_side(d, **kw):
                d._registered = True
                d.device_token = "dt_ios"
                return d
            reg_ios.side_effect = _ios_side
            rep2 = ios_client.enroll(include_dc=False)
        self.assertTrue(rep2.ready)
        reg_ios.assert_called_once()
        self.assertEqual(reg_ios.call_args.kwargs["proxy"], "http://10.0.0.2:8080")
        self.assertEqual(reg_ios.call_args.kwargs["proxies"], ["http://10.0.0.2:8080"])
        ios_client.close()

    def test_async_ios_client_parity_methods_and_enroll(self) -> None:
        signer = MagicMock()
        signer.sign = AsyncMock(return_value=({"X-Argus": "a"}, 1700000000))
        dev = IOSDevice(region="UA")

        async def _run():
            client = AsyncIOSClient(dev, signer=signer, proxy="http://10.0.0.3:8080")
            for name in ("enroll", "login_email", "login_sms", "register_sms", "send_sms_code", "setup_totp", "confirm_totp", "write_sticky", "set_username"):
                self.assertTrue(hasattr(client, name), f"Missing AsyncIOSClient.{name}")
            fake_rep = EnrollmentReport(device_id="7722", seed_ok=True, token_ok=True, ri_report_ok=True)
            with patch("tiktokflow.ios.register.register_device_async", new_callable=AsyncMock) as reg_async, \
                    patch("tiktokflow.api.enrollment.AsyncEnrollment.run", new_callable=AsyncMock, return_value=fake_rep):
                rep = await client.enroll(include_dc=False)
            self.assertTrue(rep.ready)
            reg_async.assert_awaited_once()
            self.assertEqual(reg_async.call_args.kwargs["proxy"], "http://10.0.0.3:8080")
            await client.close()

        asyncio.run(_run())


class TestSignerAndTransportForwarding(unittest.TestCase):
    def test_remote_signer_methods_are_sync_not_shadowed(self) -> None:
        self.assertFalse(inspect.iscoroutinefunction(RemoteSigner.ttencrypt))
        self.assertFalse(inspect.iscoroutinefunction(RemoteSigner.build_mssdk))
        self.assertFalse(inspect.iscoroutinefunction(RemoteSigner.parse_mssdk))

    def test_async_transports_forward_skip_app_id_mode_and_argus_proto(self) -> None:
        signer = MagicMock()
        signer.sign = AsyncMock(return_value=({"X-Argus": "a"}, 1700000000))

        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.content = b'{"status_code": 0}'
        fake_resp.headers = {"content-type": "application/json"}

        and_dev = Device(region="US")
        ios_dev = IOSDevice(region="US")

        async def _run():
            http_client = MagicMock()
            http_client.request = AsyncMock(return_value=fake_resp)
            http_client.aclose = AsyncMock()
            at = AsyncMobileTransport(and_dev, signer=signer, client=http_client)
            await at.request(
                "POST",
                "/passport/email/login/",
                data={"email": "x"},
                skip_app_id=True,
                sign_mode="login",
                argus_proto={"id29": 18},
            )
            kw1 = signer.sign.call_args.kwargs
            self.assertTrue(kw1["skip_app_id"])
            self.assertEqual(kw1["mode"], "login")
            self.assertEqual(kw1["argus_proto"], {"id29": 18})
            await at.close()

            cffi_sess = MagicMock()
            cffi_sess.request = AsyncMock(return_value=fake_resp)
            cffi_sess.close = AsyncMock()
            it = AsyncIOSTransport(ios_dev, signer=signer)
            it._cffi_sessions[None] = cffi_sess
            await it.request(
                "POST",
                "/passport/email/login/",
                data={"email": "x"},
                skip_app_id=True,
                sign_mode="register",
                argus_proto={"id21": 738},
            )
            kw2 = signer.sign.call_args.kwargs
            self.assertTrue(kw2["skip_app_id"])
            self.assertEqual(kw2["mode"], "register")
            self.assertEqual(kw2["argus_proto"], {"id21": 738})
            await it.close()

        asyncio.run(_run())

    def test_session_record_tracks_last_sign_time(self) -> None:
        rec = SessionRecord()
        self.assertNotIn("lastSignTime", rec.to_sign_dict())
        rec.bump_sign()
        d = rec.to_sign_dict()
        self.assertEqual(d["signCount"], 1)
        self.assertGreater(d["lastSignTime"], 0)


if __name__ == "__main__":
    unittest.main()
