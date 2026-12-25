"""Unit tests for rich per-device telemetry, MSSDK state, and SessionRecord."""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import MagicMock

from tiktokflow.android import AndroidClient, Device
from tiktokflow.api import AsyncMSSDKAPI, MSSDKAPI
from tiktokflow.core import (
    DomainSelection,
    HardwareProfile,
    MSSDKState,
    NetworkProfile,
    SessionRecord,
    SystemProfile,
    audit_device,
)
from tiktokflow.ios import AsyncIOSClient, IOSClient, IOSDevice, IOSTransport
from tiktokflow.profiles import get_android_build, get_ios_build
from tiktokflow.transport import RemoteSigner


class _DummySigner:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def sign(self, **kwargs):
        self.calls.append(kwargs)
        return {"X-Gorgon": "8404", "X-Argus": "ec01"}, 1700000000


class TestTelemetryProfile(unittest.TestCase):
    def test_ios_device_auto_populates_full_telemetry_and_defaults_48_0_0(self) -> None:
        for model, hw_code, chipset, logical_w in (
            ("iPhone15,2", "D73AP", "Apple A16 Bionic", 393),
            ("iPhone16,1", "D83AP", "Apple A17 Pro", 393),
            ("iPhone9,4", "D111AP", "Apple A10 Fusion", 414),
        ):
            dev = IOSDevice(device_type=model, region="UA", store_idc="alisg")
            self.assertEqual(dev.app_version, "48.0.0")
            self.assertEqual(dev.build_number, "480032")
            self.assertEqual(dev.manifest_version_code, "480032")

            self.assertIsInstance(dev.hardware_info, HardwareProfile)
            self.assertIsInstance(dev.system_info, SystemProfile)
            self.assertIsInstance(dev.network_info, NetworkProfile)
            self.assertIsInstance(dev.mssdk, MSSDKState)
            self.assertIsInstance(dev.record, SessionRecord)

            self.assertEqual(dev.hardware_info.hw_model, hw_code)
            self.assertEqual(dev.hardware_info.chipset, chipset)
            self.assertEqual(dev.hardware_info.cpu_abi, "arm64e")
            self.assertEqual(dev.hardware_info.logical_width, logical_w)
            self.assertGreater(dev.hardware_info.ram_total, dev.hardware_info.ram_available)
            self.assertGreater(dev.hardware_info.storage_total, dev.hardware_info.storage_available)
            self.assertGreater(dev.hardware_info.battery_capacity, 0)

            self.assertEqual(dev.system_info.os_name, "iOS")
            self.assertEqual(dev.system_info.coreml, 1)
            self.assertIn("metal", dev.system_info.supported_features)
            self.assertGreater(dev.system_info.last_install_time, 0)
            self.assertIn("last_install_time", dev.common_params())

            self.assertEqual(dev.network_info.interface, "en0")
            self.assertEqual(dev.network_info.carrier_region, "UA")
            self.assertTrue(dev.network_info.mcc_mnc)

            self.assertEqual(dev.mssdk.version, "v05.03.03-alpha.1-ov-iOS")
            self.assertEqual(audit_device(dev), [])

    def test_android_device_auto_populates_telemetry_without_ios_leaks(self) -> None:
        for model, hw_code in (("SM-S928B", "e3q"), ("Pixel 9", "tokay")):
            dev = Device(device_type=model, region="US")
            self.assertIsInstance(dev.hardware_info, HardwareProfile)
            self.assertIsInstance(dev.system_info, SystemProfile)
            self.assertIsInstance(dev.network_info, NetworkProfile)
            self.assertIsInstance(dev.mssdk, MSSDKState)
            self.assertIsInstance(dev.record, SessionRecord)

            self.assertEqual(dev.hardware_info.hw_model, hw_code)
            self.assertEqual(dev.hardware_info.cpu_abi, "arm64-v8a")
            self.assertEqual(dev.system_info.os_name, "Android")
            self.assertEqual(dev.system_info.coreml, 0)
            self.assertEqual(dev.network_info.interface, "wlan0")
            self.assertEqual(dev.app_version, "48.0.4")
            self.assertEqual(dev.version_code, "480004")
            self.assertEqual(dev.manifest_version_code, "2024800040")
            self.assertEqual(dev.mssdk.version, "v05.03.04-alpha.2-ov-android")
            self.assertIsInstance(dev.domain_selection, DomainSelection)
            self.assertTrue(dev.domain_selection.mssdk)
            self.assertEqual(audit_device(dev), [])

    def test_roundtrip_serialization_and_legacy_flat_dict_hydration(self) -> None:
        ios_dev = IOSDevice(device_type="iPhone15,2", region="PL")
        ios_dev.record.bump_sign(3)
        ios_dev.record.bump_action()
        ios_dev.record.bump_report(True)
        ios_dev.mssdk.token = "tok_test"

        restored_ios = IOSDevice.from_dict(ios_dev.to_dict())
        self.assertIsInstance(restored_ios.hardware_info, HardwareProfile)
        self.assertIsInstance(restored_ios.system_info, SystemProfile)
        self.assertIsInstance(restored_ios.network_info, NetworkProfile)
        self.assertIsInstance(restored_ios.mssdk, MSSDKState)
        self.assertIsInstance(restored_ios.record, SessionRecord)
        self.assertEqual(restored_ios.hardware_info.hw_model, "D73AP")
        self.assertEqual(restored_ios.mssdk.token, "tok_test")
        self.assertEqual(restored_ios.record.sign_count, 3)
        self.assertEqual(restored_ios.record.action_incremental, 1)
        self.assertEqual(restored_ios.record.report_success_count, 1)

        # Legacy flat dicts without telemetry fields still hydrate cleanly
        legacy_ios = IOSDevice.from_dict({
            "device_id": "1234567890123456789",
            "install_id": "9876543210987654321",
            "device_type": "iPhone14,5",
            "region": "DE",
        })
        self.assertEqual(legacy_ios.hardware_info.hw_model, "D17AP")
        self.assertEqual(legacy_ios.network_info.carrier_region, "DE")

        and_dev = Device(device_type="Pixel 9", region="DE")
        restored_and = Device.from_dict(and_dev.to_dict())
        self.assertEqual(restored_and.hardware_info.hw_model, "tokay")
        legacy_and = Device.from_dict({
            "device_id": "1234567890123456789",
            "install_id": "9876543210987654321",
            "device_type": "Pixel 4",
            "region": "US",
        })
        self.assertEqual(legacy_and.hardware_info.hw_model, "flame")

    def test_transport_sign_increments_session_record(self) -> None:
        dev = IOSDevice(device_type="iPhone15,2", region="UA", store_idc="alisg")
        dev.mssdk.f16_token = "CustomF16Token1234567890"
        self.assertEqual(dev.record.sign_count, 0)
        signer = _DummySigner()
        transport = IOSTransport(dev, signer=signer)
        transport._sign_and_guard(query_string="aid=1233", body=None, path="/aweme/v1/feed/")
        transport._sign_and_guard(query_string="aid=1233", body=b"x=1", path="/aweme/v1/commit/")
        self.assertEqual(dev.record.sign_count, 2)
        transport.close()

        async def _check_async() -> None:
            async_client = AsyncIOSClient(dev, signer=signer)
            await async_client.transport._sign_and_guard(
                query_string="aid=1233", body=None, path="/aweme/v1/feed/",
            )
            await async_client.close()

        asyncio.run(_check_async())
        self.assertEqual(dev.record.sign_count, 3)
        self.assertEqual([c["sign_count"] for c in signer.calls], [0, 1, 2])
        for c in signer.calls:
            self.assertEqual(c["mssdk"]["version"], "v05.03.03-alpha.1-ov-iOS")
            self.assertEqual(c["mssdk"]["f16_token"], "CustomF16Token1234567890")
            self.assertEqual(c["hw_model"], "D73AP")
            self.assertIn("signCount", c["record"])
            self.assertIn("appLaunchTime", c["record"])

    def test_build_metadata_and_domain_selection_roundtrip(self) -> None:
        and_latest = get_android_build("47.4.3")
        and_prev = get_android_build("46.7.3")
        ios_latest = get_ios_build("48.0.0")

        self.assertEqual(and_latest.cronet_version, "eeeffe19_2026-08-31")
        self.assertEqual(and_latest.ttnet_version, "4.2.243.64-tiktok")
        self.assertEqual(and_latest.mssdk_version, "v05.03.02-alpha.6-ov-android")
        self.assertEqual(and_prev.version_code, "460703")
        self.assertEqual(ios_latest.cronet_version, "0a4e76a8_2026-11-10")
        self.assertEqual(ios_latest.ttnet_version, "4.2.243.30-tiktok")
        self.assertEqual(ios_latest.mssdk_version, "v05.03.03-alpha.1-ov-iOS")

        dom = DomainSelection.for_idc("alisg")
        self.assertEqual(dom.mssdk, "https://mssdk16-normal-alisg.tiktokv.com")

        dom_eu = DomainSelection.for_idc("eu-ttp")
        self.assertEqual(dom_eu.mssdk, "https://mssdk16-normal-no1a.tiktokv.eu")
        ios_de_eu = IOSDevice(region="DE", store_idc="eu-ttp")
        self.assertEqual(ios_de_eu.domain_selection.mssdk, "https://mssdk16-normal-no1a.tiktokv.eu")

        dev_and_46 = Device(app_version="46.7.3", store_idc="maliva")
        self.assertEqual(dev_and_46.version_code, "460703")
        self.assertEqual(dev_and_46.manifest_version_code, "2024607030")
        self.assertEqual(dev_and_46.mssdk.version, "v05.02.09-alpha.6-ov-android")
        restored = Device.from_dict(dev_and_46.to_dict())
        self.assertEqual(restored.domain_selection.mssdk, "https://mssdk16-normal-useast1a.tiktokv.com")

    def test_remote_signer_forwards_record_and_hw_model(self) -> None:
        signer = RemoteSigner("https://sign.example.com", "sk_test")
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {"headers": {"X-Argus": "ok"}, "ts": 1700000000}
        signer._client = MagicMock()
        signer._client.post.return_value = fake_resp

        rec = SessionRecord(sign_count=4, report_count=1, setting_count=2)
        hdrs, ts = signer.sign(
            query_string="aid=1233",
            mssdk={"version": "v05.03.03-alpha.1-ov-iOS"},
            record=rec.to_sign_dict(),
            hw_model="D84AP",
            sign_count=4,
        )
        self.assertEqual(hdrs["X-Argus"], "ok")
        self.assertEqual(ts, 1700000000)
        sent_json = signer._client.post.call_args.kwargs["json"]
        self.assertEqual(sent_json["hw_model"], "D84AP")
        self.assertEqual(sent_json["record"]["signCount"], 4)
        self.assertEqual(sent_json["record"]["settingCount"], 2)

    def test_mssdk_dc_and_cold_start_order(self) -> None:
        """dctoken/dc_at land on the device state; bootstrap keeps app order."""
        dev = Device(app_version="47.0.0", device_type="Pixel 4", region="US", store_idc="maliva")
        seen: list[str] = []

        class _T:
            def __init__(self, device) -> None:
                self.device = device

            def post(self, path: str, **kw):
                seen.append(path)
                if path.endswith("/dc/get_dctoken"):
                    return {"status_code": 0, "data": {"dctoken": "DCTOK"}}
                if path.endswith("/dc_at"):
                    return {"status_code": 0, "data": {"dc_at": "DCAT"}}
                return {"status_code": 0}

            def get(self, path: str, **kw):
                return {"status_code": 0}

        api = MSSDKAPI(_T(dev))
        api.get_dctoken()
        api.dc_at()
        self.assertEqual(dev.mssdk.dctoken, "DCTOK")
        self.assertEqual(dev.mssdk.dc_at, "DCAT")
        self.assertTrue(seen[0].endswith("/dc/get_dctoken"))
        self.assertTrue(seen[1].endswith("/dc_at"))

        seen.clear()
        api.bootstrap(include_dc=True)
        tail = [p.rsplit("/", 1)[-1] for p in seen]
        self.assertEqual(
            tail,
            ["get_seed", "task", "report", "get_token", "report", "get_dctoken", "dc_at"],
        )

    def test_mssdk_lifecycle_sync_and_async(self) -> None:
        # iOS still exposes the MSSDKAPI attribute, but hosted MSSDK lifecycle
        # calls run on Android (iOS uses /service/2/dsign/ instead).
        ios_wiring = IOSClient(IOSDevice(device_type="iPhone16,2", region="US"), signer=_DummySigner())
        self.assertIsInstance(ios_wiring.mssdk, MSSDKAPI)
        ios_wiring.close()

        dev = Device(app_version="47.0.0", device_type="Pixel 4", region="US", store_idc="maliva")
        client = AndroidClient(dev, signer=_DummySigner())
        self.assertIsInstance(client.mssdk, MSSDKAPI)

        calls: list[tuple[str, str]] = []

        class _MockTransport:
            def __init__(self, device) -> None:
                self.device = device

            def post(self, path: str, **kw):
                calls.append(("POST", path))
                if path.endswith("/ms/get_seed"):
                    return {"status_code": 0, "data": {"dynamic_seed": "seed_abc", "dynamic_version": 6}}
                if path.endswith("/sdi/get_token"):
                    return {"status_code": 0, "data": {"token": "AF_NEW_TOKEN_123"}}
                if path.endswith("/ri/report"):
                    return {"status_code": 0, "ms_token": "ms_tok_xyz"}
                return {"status_code": 0}

            def get(self, path: str, **kw):
                calls.append(("GET", path))
                return {"status_code": 0, "cert": "ok"}

        api = MSSDKAPI(_MockTransport(dev))
        boot = api.bootstrap(include_did_cert=True)
        api.common_setting()

        self.assertEqual(dev.mssdk.dynamic_seed, "seed_abc")
        self.assertEqual(dev.mssdk.dynamic_version, 6)
        self.assertEqual(dev.mssdk.token, "AF_NEW_TOKEN_123")
        self.assertEqual(dev.mssdk.f16_token, "AF_NEW_TOKEN_123")
        self.assertEqual(dev.msToken, "ms_tok_xyz")
        self.assertEqual(dev.record.setting_count, 3)
        self.assertEqual(dev.record.report_count, 1)
        self.assertEqual(dev.record.report_success_count, 1)
        self.assertEqual(dev.record.action_incremental, 1)
        self.assertIn("did_cert", boot)
        self.assertTrue(any(p.startswith("https://mssdk16-normal-useast1a.tiktokv.com/ms/get_seed") for _, p in calls))
        client.close()

        # Verify AndroidClient also wires MSSDKAPI
        and_dev = Device(region="US")
        and_client = AndroidClient(and_dev, signer=_DummySigner())
        self.assertIsInstance(and_client.mssdk, MSSDKAPI)
        and_client.close()

        class _AsyncMockTransport:
            def __init__(self, device) -> None:
                self.device = device

            async def post(self, path: str, **kw):
                if path.endswith("/ms/get_seed"):
                    return {"status_code": 0, "dynamic_seed": "async_seed", "dynamic_version": 7}
                if path.endswith("/sdi/get_token"):
                    return {"status_code": 0, "token": "AF_ASYNC_TOK"}
                return {"status_code": 0}

            async def get(self, path: str, **kw):
                return {"status_code": 0}

        async def _check_async_mssdk() -> None:
            a_dev = Device(app_version="47.0.0", device_type="Pixel 4", region="UA", store_idc="alisg")
            a_client = AsyncIOSClient(IOSDevice(device_type="iPhone15,2", region="UA", store_idc="alisg"), signer=_DummySigner())
            self.assertIsInstance(a_client.mssdk, AsyncMSSDKAPI)
            await a_client.close()
            a_api = AsyncMSSDKAPI(_AsyncMockTransport(a_dev))
            await a_api.bootstrap(include_did_cert=True)
            self.assertEqual(a_dev.mssdk.dynamic_seed, "async_seed")
            self.assertEqual(a_dev.mssdk.token, "AF_ASYNC_TOK")
            self.assertEqual(a_dev.record.setting_count, 2)
            self.assertEqual(a_dev.record.report_success_count, 1)
            self.assertEqual(a_dev.record.action_incremental, 1)

        asyncio.run(_check_async_mssdk())


if __name__ == "__main__":
    unittest.main()
