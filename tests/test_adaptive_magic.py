"""Tests for Adaptive Magic core, profiles, WebClient, factory, and fingerprint auditor."""
from __future__ import annotations

import json
import unittest

from tiktokflow import (
    CapabilityMatrix,
    ExecutionMode,
    InvalidRequest,
    PlatformKind,
    SessionBundle,
    TikTokAPI,
    WebClient,
    audit_device,
)
from tiktokflow.android.device import Device
from tiktokflow.ios.client import IOSClient
from tiktokflow.ios.device import IOSDevice


class TestAdaptiveMagic(unittest.TestCase):
    def test_tiktokapi_factory_creates_correct_platform_devices(self):
        android_client = TikTokAPI("sk_test", platform="android")
        self.assertIsInstance(android_client.device, Device)

        ios_client = TikTokAPI("sk_test", platform="ios")
        self.assertIsInstance(ios_client, IOSClient)
        self.assertIsInstance(ios_client.device, IOSDevice)

        web_desktop = TikTokAPI(platform="web")
        self.assertIsInstance(web_desktop, WebClient)
        self.assertEqual(web_desktop.profile.variant, "desktop")

        web_ios = TikTokAPI(platform="web_ios")
        self.assertIsInstance(web_ios, WebClient)
        self.assertEqual(web_ios.profile.variant, "mobile_ios")

        web_android = TikTokAPI(platform="web_android")
        self.assertIsInstance(web_android, WebClient)
        self.assertEqual(web_android.profile.variant, "mobile_android")

    def test_session_bundle_auto_adapts_ua_alisg_without_manual_region(self):
        sample = {
            "device_id": "7715287549640263188",
            "install_id": "7715288732475377429",
            "cookies": {
                "sessionid": "76371cd21248d2647ecc326a58ca8f90",
                "sid_tt": "76371cd21248d2647ecc326a58ca8f90",
                "uid_tt": "1b074a0349399de280e21943f8a13818",
                "store-idc": "alisg",
                "store-country-code": "ua",
                "tt-target-idc": "alisg",
                "msToken": "tok123",
            },
        }
        client = TikTokAPI("sk_test", platform="ios", session=sample, strict_audit=True)
        self.assertEqual(client.device.region, "UA")
        self.assertEqual(client.device.store_country_code, "UA")
        self.assertEqual(client.device.store_idc, "alisg")
        self.assertEqual(client.device.timezone_name, "Europe/Kyiv")
        self.assertEqual(client.device.timezone_offset, "7200")
        self.assertEqual(client.device.language, "ru")
        self.assertEqual(client.transport.base_url, "https://api32-core-alisg.tiktokv.com")

    def test_ios_fingerprint_audit_zero_leaks(self):
        for reg in ("US", "UA", "DE", "PL", "GB"):
            for build in ("47.1.0", "47.9.0"):
                bundle = SessionBundle(
                    device_id="7715287549640263188",
                    install_id="7715288732475377429",
                    region=reg,
                    store_idc="alisg" if reg == "UA" else "maliva",
                    cookies={"sessionid": "abc", "store-country-code": reg.lower()},
                )
                client = TikTokAPI("sk_test", platform="ios", session=bundle, build=build, strict_audit=True)
                issues = audit_device(client.device, base_url=client.transport.base_url)
                self.assertEqual(issues, [], f"Unexpected audit issues for iOS {reg}/{build}: {issues}")
                self.assertIn(f"TikTok {build}", client.device.user_agent)

    def test_android_fingerprint_audit_zero_leaks(self):
        for reg in ("US", "UA", "DE"):
            idc = "alisg" if reg == "UA" else "useast2a"
            bundle = SessionBundle(
                device_id="7715287549640263188",
                install_id="7715288732475377429",
                region=reg,
                store_idc=idc,
                cookies={"sessionid": "abc", "store-country-code": reg.lower(), "store-idc": idc},
            )
            client = TikTokAPI("sk_test", platform="android", session=bundle, strict_audit=True)
            issues = audit_device(client.device, base_url=client.transport.base_url)
            self.assertEqual(issues, [], f"Unexpected audit issues for Android {reg}: {issues}")
            if reg != "US":
                self.assertNotIn("6252001", client.device.headers()["rpc-persist-pns-region-1"])
            if idc == "alisg":
                self.assertEqual(client.transport.base_url, "https://api32-core-alisg.tiktokv.com")

    def test_web_client_three_variants_headers_and_audit(self):
        for variant in ("desktop", "mobile_ios", "mobile_android"):
            wc = TikTokAPI(platform="web", web_variant=variant, region="UA", strict_audit=True)
            self.assertEqual(wc.audit(), [])
            hdrs = wc.headers()
            self.assertIn("ru", hdrs["Accept-Language"].lower())
            if variant == "mobile_ios":
                self.assertNotIn("sec-ch-ua", hdrs)
                self.assertIn("iPhone", hdrs["User-Agent"])
            elif variant == "mobile_android":
                self.assertEqual(hdrs["sec-ch-ua-mobile"], "?1")
                self.assertIn("Android", hdrs["User-Agent"])
            else:
                self.assertEqual(hdrs["sec-ch-ua-mobile"], "?0")

    def test_capability_matrix_all_platforms(self):
        self.assertEqual(CapabilityMatrix.get(PlatformKind.ANDROID, "feed"), ExecutionMode.PURE_HTTP)
        self.assertEqual(CapabilityMatrix.get(PlatformKind.ANDROID, "follow"), ExecutionMode.DEVICE_BRIDGE)
        self.assertEqual(CapabilityMatrix.get(PlatformKind.IOS, "publish_photo"), ExecutionMode.PURE_HTTP)
        self.assertEqual(CapabilityMatrix.get(PlatformKind.IOS, "register_device"), ExecutionMode.DEVICE_BRIDGE)
        self.assertEqual(CapabilityMatrix.get(PlatformKind.WEB_DESKTOP, "comment"), ExecutionMode.BROWSER_RUNTIME)
        self.assertEqual(CapabilityMatrix.get(PlatformKind.WEB_IOS, "publish_video"), ExecutionMode.UNSUPPORTED)
        summary = CapabilityMatrix.summary()
        self.assertEqual(len(summary), 5)

    def test_strict_audit_catches_injected_leak(self):
        leaky = IOSDevice(region="UA", store_country_code="UA", store_idc="alisg")
        leaky.timezone_name = "America/New_York"
        leaky.timezone_offset = "-14400"
        with self.assertRaises(InvalidRequest) as ctx:
            TikTokAPI("sk_test", platform="ios", device=leaky, strict_audit=True)
        self.assertIn("us_timezone_leak", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
