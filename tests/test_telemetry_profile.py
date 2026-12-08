"""Unit tests for rich per-device telemetry, MSSDK state, and SessionRecord."""
from __future__ import annotations

import asyncio
import unittest

from tiktokflow.android import Device
from tiktokflow.core import (
    HardwareProfile,
    MSSDKState,
    NetworkProfile,
    SessionRecord,
    SystemProfile,
    audit_device,
)
from tiktokflow.ios import AsyncIOSClient, IOSDevice, IOSTransport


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
            self.assertEqual(dev.mssdk.version, "v05.03.01-ov-android")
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


if __name__ == "__main__":
    unittest.main()
