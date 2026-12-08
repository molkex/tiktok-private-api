"""Tests for Adaptive Magic core, profiles, WebClient, factory, and fingerprint auditor."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from tiktokflow import (
    CapabilityMatrix,
    ExecutionMode,
    GeoProbeResult,
    HardwareInfo,
    InvalidRequest,
    PlatformKind,
    SessionBundle,
    TikTokAPI,
    WebClient,
    audit_device,
)
from tiktokflow.android.device import Device
from tiktokflow.core.region import live_utc_offset_seconds, resolve_region
from tiktokflow.ios.client import IOSClient
from tiktokflow.ios.device import IOSDevice
from tiktokflow.profiles.ios import DEFAULT_RANDOM_IPHONE_MODELS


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
        self.assertEqual(client.device.language, "uk")
        self.assertEqual(client.transport.base_url, "https://api16-normal-c-alisg.tiktokv.com")

    def test_ios_fingerprint_audit_zero_leaks(self):
        for reg in ("US", "UA", "DE", "PL", "GB"):
            for build in ("47.1.0", "47.9.0", "48.0.0"):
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
                self.assertEqual(client.transport.base_url, "https://api16-normal-c-alisg.tiktokv.com")

    def test_web_client_three_variants_headers_and_audit(self):
        for variant in ("desktop", "mobile_ios", "mobile_android"):
            wc = TikTokAPI(platform="web", web_variant=variant, region="UA", strict_audit=True)
            self.assertEqual(wc.audit(), [])
            hdrs = wc.headers()
            self.assertIn("uk", hdrs["Accept-Language"].lower())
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

    def test_live_utc_offset_dst_awareness(self):
        winter = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
        summer = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(live_utc_offset_seconds("America/New_York", now=winter), "-18000")
        self.assertEqual(live_utc_offset_seconds("America/New_York", now=summer), "-14400")
        self.assertEqual(live_utc_offset_seconds("Europe/Kyiv", now=winter), "7200")
        self.assertEqual(live_utc_offset_seconds("Europe/Kyiv", now=summer), "10800")

    def test_resolve_region_any_country_with_custom_tz(self):
        vn = resolve_region("vn")
        self.assertEqual(vn.code, "VN")
        self.assertEqual(vn.tz_name, "Asia/Ho_Chi_Minh")
        self.assertEqual(vn.tz_offset, "25200")

        unknown = resolve_region("xx", tz_name="Asia/Dubai")
        self.assertEqual(unknown.code, "XX")
        self.assertEqual(unknown.tz_name, "Asia/Dubai")
        self.assertEqual(unknown.tz_offset, "14400")

    def test_runtime_harvest_cookies_switches_idc_region_and_merges_raw_cookies(self):
        class FakeHeaders:
            def items(self):
                return [
                    ("Set-Cookie", "store-idc=alisg; Path=/\nstore-country-code=ua; Path=/\nmsToken=fresh_tok; Path=/"),
                ]

        ios_client = TikTokAPI(
            "sk_test",
            platform="ios",
            session="sessionid=old_sid; msToken=stale_tok; store-country-code=us; store-idc=useast2a",
        )
        ios_client.transport._harvest_cookies(FakeHeaders())
        self.assertEqual(ios_client.device.region, "UA")
        self.assertEqual(ios_client.device.store_idc, "alisg")
        self.assertEqual(ios_client.transport.base_url, "https://api16-normal-c-alisg.tiktokv.com")
        self.assertIn("msToken=fresh_tok", ios_client.device.cookie_string())
        self.assertNotIn("msToken=stale_tok", ios_client.device.cookie_string())

        android_client = TikTokAPI(
            "sk_test",
            platform="android",
            session="sessionid=old_sid; msToken=stale_tok; store-country-code=us; store-idc=useast2a",
        )
        android_client.transport._harvest_cookies(FakeHeaders())
        self.assertEqual(android_client.device.region, "UA")
        self.assertEqual(android_client.device.store_idc, "alisg")
        self.assertEqual(android_client.transport.base_url, "https://api16-normal-c-alisg.tiktokv.com")
        self.assertIn("msToken=fresh_tok", android_client.device.cookie_string())

    def test_auto_geo_adapts_fresh_device_and_blocks_proxy_mismatch_under_strict_audit(self):
        nl_prof = resolve_region("NL", tz_name="Europe/Amsterdam")
        nl_probe = GeoProbeResult(
            ip="185.1.2.3",
            country_code="NL",
            tz_name="Europe/Amsterdam",
            tz_offset=nl_prof.tz_offset,
            region_profile=nl_prof,
        )
        with patch("tiktokflow.core.geo.detect_geo_from_proxy", return_value=nl_probe):
            ios_fresh = TikTokAPI("sk_test", platform="ios", auto_geo=True, strict_audit=True)
            self.assertEqual(ios_fresh.device.region, "NL")
            self.assertEqual(ios_fresh.device.timezone_name, "Europe/Amsterdam")
            self.assertEqual(ios_fresh.geo_probe.ip, "185.1.2.3")

            web_fresh = TikTokAPI(platform="web", auto_geo=True, strict_audit=True)
            self.assertEqual(web_fresh.region, "NL")
            self.assertIn("nl", web_fresh.headers()["Accept-Language"].lower())

        us_prof = resolve_region("US", tz_name="America/New_York")
        us_probe = GeoProbeResult(
            ip="1.2.3.4",
            country_code="US",
            tz_name="America/New_York",
            tz_offset=us_prof.tz_offset,
            region_profile=us_prof,
        )
        ua_session = {
            "device_id": "7715287549640263188",
            "install_id": "7715288732475377429",
            "cookies": {"sessionid": "abc", "store-country-code": "ua", "store-idc": "alisg"},
        }
        with patch("tiktokflow.core.geo.detect_geo_from_proxy", return_value=us_probe):
            with self.assertRaises(InvalidRequest) as ctx:
                TikTokAPI("sk_test", platform="ios", session=ua_session, auto_geo=True, strict_audit=True)
            self.assertIn("proxy_geo_mismatch", str(ctx.exception))

            with self.assertRaises(InvalidRequest) as wctx:
                TikTokAPI(platform="web", session=ua_session, auto_geo=True, strict_audit=True)
            self.assertIn("proxy_geo_mismatch", str(wctx.exception))

    def test_session_bundle_iphone8_and_iphone7plus_auto_hardware(self):
        iphone8_session = {
            "device_id": "7715287549640263188",
            "install_id": "7715288732475377429",
            "device_type": "iPhone10,1",
            "os_version": "16.7.10",
            "cookies": {"sessionid": "abc", "store-country-code": "ua", "store-idc": "alisg"},
        }
        c8 = TikTokAPI("sk_test", platform="ios", session=iphone8_session, strict_audit=True)
        self.assertEqual(c8.device.device_type, "iPhone10,1")
        self.assertEqual(c8.device.os_version, "16.7.10")
        self.assertEqual(c8.device.resolution, "750x1334")
        self.assertEqual(c8.device.dpi, 326)
        self.assertEqual(c8.device.common_params()["screen_width"], "750")
        self.assertIn("iOS 16.7.10", c8.device.user_agent)

        iphone7p_session = {
            "device_id": "7715287549640263188",
            "install_id": "7715288732475377429",
            "device_type": "iPhone9,4",
            "os_version": "15.8.3",
            "cookies": {"sessionid": "abc", "store-country-code": "ua", "store-idc": "alisg"},
        }
        c7p = TikTokAPI("sk_test", platform="ios", session=iphone7p_session, strict_audit=True)
        self.assertEqual(c7p.device.resolution, "1080x1920")
        self.assertEqual(c7p.device.dpi, 401)
        self.assertEqual(c7p.device.common_params()["screen_width"], "1080")

    def test_auto_device_pulls_connected_usb_hardware_and_respects_session_priority(self):
        usb_iphone8 = HardwareInfo(
            platform="ios",
            device_type="iPhone10,1",
            device_brand="Apple",
            os_version="16.7.10",
            os_api="16",
            build_id="20H350",
            resolution="750x1334",
            dpi=326,
        )
        with patch("tiktokflow.core.hardware.detect_connected_device", return_value=usb_iphone8):
            fresh = TikTokAPI("sk_test", platform="ios", auto_device=True, strict_audit=True)
            self.assertEqual(fresh.device.device_type, "iPhone10,1")
            self.assertEqual(fresh.device.os_version, "16.7.10")
            self.assertEqual(fresh.device.resolution, "750x1334")
            self.assertEqual(fresh.device.dpi, 326)
            self.assertEqual(fresh.detected_hardware, usb_iphone8)

            # Session with explicit device_type overrides USB hardware
            explicit_session = {
                "device_id": "7715287549640263188",
                "install_id": "7715288732475377429",
                "device_type": "iPhone15,2",
                "os_version": "18.1",
                "cookies": {"sessionid": "abc", "store-country-code": "ua", "store-idc": "alisg"},
            }
            override = TikTokAPI("sk_test", platform="ios", session=explicit_session, auto_device=True, strict_audit=True)
            self.assertEqual(override.device.device_type, "iPhone15,2")
            self.assertEqual(override.device.resolution, "1179x2556")
            self.assertIsNone(override.detected_hardware)

    def test_tiktokapi_explicit_device_model_and_random_override(self):
        c_ios = TikTokAPI(
            "sk_test",
            platform="ios",
            device_model="iPhone10,1",
            os_version="16.7.10",
            strict_audit=True,
        )
        self.assertEqual(c_ios.device.device_type, "iPhone10,1")
        self.assertEqual(c_ios.device.resolution, "750x1334")
        self.assertEqual(c_ios.device.dpi, 326)
        self.assertEqual(c_ios.device.os_version, "16.7.10")

        iphone8_session = {
            "device_id": "7715287549640263188",
            "install_id": "7715288732475377429",
            "device_type": "iPhone10,1",
            "os_version": "16.7.10",
            "cookies": {"sessionid": "abc", "store-country-code": "ua", "store-idc": "alisg"},
        }
        c_rand = TikTokAPI(
            "sk_test",
            platform="ios",
            session=iphone8_session,
            device_model="random",
            strict_audit=True,
        )
        self.assertIn(c_rand.device.device_type, DEFAULT_RANDOM_IPHONE_MODELS)
        self.assertNotEqual(c_rand.device.device_type, "iPhone10,1")

        c_and = TikTokAPI(
            "sk_test",
            platform="android",
            device_model="Pixel 9 Pro",
            os_version="15",
            strict_audit=True,
        )
        self.assertEqual(c_and.device.device_type, "Pixel 9 Pro")
        self.assertEqual(c_and.device.device_brand, "google")
        self.assertEqual(c_and.device.os_version, "15")

    def test_region_language_locale_timezone_and_random_os_overrides(self):
        c_ios = TikTokAPI(
            "sk_test",
            platform="ios",
            region="US",
            language="ru",
            os_version="random",
            strict_audit=True,
        )
        self.assertEqual(c_ios.device.region, "US")
        self.assertEqual(c_ios.device.language, "ru")
        self.assertEqual(c_ios.device.locale, "ru-US")
        self.assertIn("; ru_US) Cronet", c_ios.device.user_agent)
        self.assertEqual(audit_device(c_ios.device, base_url=c_ios.transport.base_url), [])

        c_and = TikTokAPI(
            "sk_test",
            platform="android",
            region="US",
            language="ru",
            timezone="America/Los_Angeles",
            os_version="random",
            strict_audit=True,
        )
        self.assertEqual(c_and.device.region, "US")
        self.assertEqual(c_and.device.language, "ru")
        self.assertEqual(c_and.device.locale, "ru-US")
        self.assertEqual(c_and.device.common_params()["locale"], "ru-US")
        self.assertEqual(c_and.device.timezone_name, "America/Los_Angeles")
        self.assertIsInstance(c_and.device.timezone_offset, int)
        self.assertEqual(
            str(c_and.device.timezone_offset),
            live_utc_offset_seconds("America/Los_Angeles"),
        )
        self.assertEqual(audit_device(c_and.device, base_url=c_and.transport.base_url), [])

        c_web = TikTokAPI(
            platform="web",
            region="US",
            language="ru",
            locale="ru-RU",
            timezone="America/Chicago",
            user_agent="CustomDesktopUA/1.0",
            strict_audit=True,
        )
        self.assertEqual(c_web.region, "US")
        self.assertEqual(c_web.region_profile.language, "ru")
        self.assertEqual(c_web.region_profile.tz_name, "America/Chicago")
        hdrs = c_web.headers()
        self.assertEqual(hdrs["User-Agent"], "CustomDesktopUA/1.0")
        self.assertTrue(hdrs["Accept-Language"].startswith("ru-RU,ru;q=0.9"))
        self.assertEqual(c_web.audit(), [])

    def test_custom_user_agent_audit_and_session_region_override(self):
        with self.assertRaises(InvalidRequest) as ctx:
            TikTokAPI(
                "sk_test",
                platform="ios",
                user_agent="Mozilla/5.0 (Linux; Android 14)",
                strict_audit=True,
            )
        self.assertIn("ios_android_leak", str(ctx.exception))

        weird_ios = TikTokAPI(
            "sk_test",
            platform="ios",
            region="US",
            user_agent="CustomApp/1.0 (iPhone; iOS 18.1)",
            strict_audit=True,
        )
        issues = audit_device(weird_ios.device, base_url=weird_ios.transport.base_url)
        self.assertEqual([i.code for i in issues], ["custom_ua_format"])
        self.assertEqual(issues[0].severity, "warning")

        ua_session = {
            "device_id": "7715287549640263188",
            "install_id": "7715288732475377429",
            "_raw_cookies": "sessionid=abc; store-country-code=ua; store-idc=alisg",
        }
        overridden = TikTokAPI(
            "sk_test",
            platform="ios",
            session=ua_session,
            region="US",
            language="ru",
            strict_audit=True,
        )
        self.assertEqual(overridden.device.region, "US")
        self.assertEqual(overridden.device.store_country_code, "US")
        self.assertEqual(overridden.device.language, "ru")
        self.assertEqual(overridden.device.locale, "ru-US")
        self.assertIn("store-country-code=us", overridden.device.cookie_string())
        self.assertNotIn("store-country-code=ua", overridden.device.cookie_string())
        self.assertEqual(audit_device(overridden.device, base_url=overridden.transport.base_url), [])

    def test_ios_48_0_0_parity_with_iphone_export(self):
        exported = {
            "platform": "ios",
            "device_id": "7716241106833147394",
            "install_id": "7716242125883213570",
            "cdid": "03CC079A-D7E5-4F27-9B83-BE5B7276EED8",
            "openudid": "d317ede5a2482db10d0839f2ce5887ed8d429e7e",
            "idfv": "E573DAF9-719C-41DE-95A8-C20CE34AC2C1",
            "device_type": "iPhone9,4",
            "os_version": "15.8.8",
            "resolution": "1242*2208",
            "dpi": 401,
            "app_version": "48.0.0",
            "build_number": "480032",
            "region": "PL",
            "language": "pl",
            "locale": "pl-PL",
            "tz_name": "Europe/Warsaw",
            "carrier_region": "PL",
            "mcc_mnc": "26003",
            "store_idc": "maliva",
            "cookies": {"store-country-code": "pl", "store-idc": "maliva"},
        }
        client = TikTokAPI("sk_test", platform="ios", session=exported, strict_audit=True)
        dev = client.device
        params = dev.common_params()
        hdrs = dev.headers()

        self.assertEqual(dev.app_version, "48.0.0")
        self.assertEqual(dev.build_number, "480032")
        self.assertEqual(dev.manifest_version_code, "480032")
        self.assertEqual(params["os_api"], "18")
        self.assertEqual(params["screen_width"], "1242")
        self.assertEqual(params["carrier_region"], "PL")
        self.assertEqual(params["mcc_mnc"], "26003")
        self.assertEqual(params["idfv"], "E573DAF9-719C-41DE-95A8-C20CE34AC2C1")
        self.assertEqual(params["cdid"], "03CC079A-D7E5-4F27-9B83-BE5B7276EED8")
        self.assertEqual(len(params["openudid"]), 40)
        self.assertEqual(hdrs["x-tt-store-region-src"], "did")
        self.assertEqual(hdrs["x-vc-bdturing-sdk-version"], "2.4.4")

        # Fresh IOSDevice defaults match real iOS UUID/40-hex formats
        fresh = TikTokAPI("sk_test", platform="ios", build="48.0.0", strict_audit=True)
        self.assertEqual(fresh.device.build_number, "480032")
        self.assertEqual(fresh.device.manifest_version_code, "480032")
        self.assertEqual(len(fresh.device.openudid), 40)
        self.assertEqual(len(fresh.device.cdid), 36)
        self.assertEqual(fresh.device.cdid, fresh.device.cdid.upper())
        self.assertEqual(len(fresh.device.idfv), 36)
        self.assertEqual(fresh.device.idfv, fresh.device.idfv.upper())

    def test_no_silent_region_or_idc_defaults_and_header_dedup(self):
        from tiktokflow.android.transport import _merge_headers

        # Blank IOSDevice must not silently fake US / alisg
        blank = IOSDevice()
        self.assertEqual(blank.region, "")
        self.assertEqual(blank.store_country_code, "")
        self.assertNotIn("store-country-code=", blank.cookie_string())
        self.assertNotIn("store-idc=", blank.cookie_string())
        self.assertNotIn("x-tt-store-region", blank.headers())
        self.assertNotIn("rpc-persist-pns-region-1", blank.headers())

        # IOSDevice(region="PL") must sync store_country_code="PL" and maliva (not US / alisg)
        pl = IOSDevice(region="PL")
        self.assertEqual(pl.store_country_code, "PL")
        self.assertIn("store-country-code=pl", pl.cookie_string())
        self.assertIn("store-idc=maliva", pl.cookie_string())
        self.assertNotIn("alisg", pl.cookie_string())

        # Case-insensitive header merge prevents duplicate HTTP/2 headers on writes
        merged = _merge_headers(
            {"content-type": "application/x-www-form-urlencoded", "X-SS-REQ-TICKET": "1"},
            {"x-ss-req-ticket": "2"},
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        lower_keys = [k.lower() for k in merged.keys()]
        self.assertEqual(len(lower_keys), len(set(lower_keys)))
        self.assertEqual(merged["Content-Type"], "application/x-www-form-urlencoded")
        self.assertEqual(merged["x-ss-req-ticket"], "2")

        # Audit catches Android manifest_version_code leaked onto iOS
        leaked = IOSDevice(region="PL", manifest_version_code="2024607030")
        codes = [i.code for i in audit_device(leaked)]
        self.assertIn("ios_android_manifest_leak", codes)

    def test_proxy_auto_binds_geo_carrier_idc_and_domain_selection(self):
        from tiktokflow.core.geo import GeoProbeResult, match_carrier_from_isp
        from tiktokflow.core.region import resolve_domain_selection

        ua_prof = resolve_region("UA", tz_name="Europe/Kyiv")
        carrier, mcc_mnc = match_carrier_from_isp("UA", 'PrJSC "VF UKRAINE" AS15895', ua_prof)
        self.assertEqual(carrier, "Vodafone UA")
        self.assertEqual(mcc_mnc, "25501")

        fake_probe = GeoProbeResult(
            ip="89.209.156.161",
            country_code="UA",
            tz_name="Europe/Kyiv",
            tz_offset=ua_prof.tz_offset,
            region_profile=ua_prof,
            isp='PrJSC "VF UKRAINE"',
            asn="AS15895",
            carrier=carrier,
            mcc_mnc=mcc_mnc,
        )
        with patch("tiktokflow.core.geo.detect_geo_from_proxy", return_value=fake_probe) as m_probe:
            c = TikTokAPI(
                "sk_test",
                platform="ios",
                build="48.0.0",
                proxy="http://127.0.0.1:18888",
                strict_audit=True,
            )
            m_probe.assert_called_once()
            self.assertEqual(c.device.region, "UA")
            self.assertEqual(c.device.store_country_code, "UA")
            self.assertEqual(c.device.store_idc, "alisg")
            self.assertEqual(c.device.language, "uk")
            self.assertEqual(c.device.locale, "uk-UA")
            self.assertEqual(c.device.carrier_region, "UA")
            self.assertEqual(c.device.carrier, "Vodafone UA")
            self.assertEqual(c.device.mcc_mnc, "25501")
            self.assertEqual(c.transport.base_url, "https://api16-normal-c-alisg.tiktokv.com")

        domains = resolve_domain_selection("alisg")
        self.assertIn("alisg", domains["normal"])
        self.assertIn("alisg", domains["applog"])
        self.assertIn("alisg", domains["mssdk"])

        # Blank client without proxy/region/session warns missing_region instead of faking US
        blank_c = TikTokAPI("sk_test", platform="ios")
        self.assertEqual(blank_c.device.region, "")
        self.assertIn("missing_region", [i.code for i in audit_device(blank_c.device)])

    def test_parallel_upload_photo_preserves_order_and_async_ios_client(self):
        import asyncio
        import json
        import tempfile
        import time
        from pathlib import Path
        from types import SimpleNamespace
        from tiktokflow.android.upload import UploadAPI
        from tiktokflow.ios import AsyncIOSClient

        # 1. Parallel upload_photo preserves input order even with staggered latencies
        with tempfile.TemporaryDirectory() as td:
            files = []
            for idx in range(4):
                p = Path(td) / f"img_{idx}.jpg"
                p.write_bytes(f"img-{idx}".encode())
                files.append(str(p))

            posted = {}

            class _FakeTransport:
                device = IOSDevice(region="UA", app_version="48.0.0", build_number="480032")
                base_url = "https://api16-normal-c-alisg.tiktokv.com"

                def get(self, path, **kw):
                    return {"photo_upload_config": {"authorization2": {"space_name": "test"}}}

                def post(self, path, **kw):
                    posted["path"] = path
                    posted["data"] = kw.get("data")
                    posted["write"] = kw.get("write")
                    return {"status_code": 0}

            api = UploadAPI(_FakeTransport())

            def _fake_vod(data, auth2, **kw):
                idx = int(data.decode().split("-")[1])
                time.sleep(0.03 * (3 - idx))  # reverse completion order
                return f"tos-uri-{idx}", {"ImageWidth": 1080, "ImageHeight": 1920}

            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                res = api.upload_photo(files, title="test", max_workers=4)

            self.assertEqual(res["status_code"], 0)
            self.assertTrue(posted["write"])
            ipc = json.loads(posted["data"]["image_post_content"])
            self.assertEqual([img["uri"] for img in ipc["images"]], [f"tos-uri-{i}" for i in range(4)])

        # 2. AsyncIOSClient hydrates from SessionBundle, deduplicates headers, and signs asynchronously
        class _FakeAsyncSigner:
            async def sign(self, **kw):
                self.last_kw = kw
                return {"X-Gorgon": "g1", "x-ss-req-ticket": "999"}, 1700000000

        class _FakeAsyncSession:
            def __init__(self):
                self.calls = []

            async def request(self, method, url, headers=None, content=None, timeout=None):
                self.calls.append((method, url, headers))
                return SimpleNamespace(
                    status_code=200,
                    content=b'{"status_code":0,"aweme_list":[{"aweme_id":"1"}]}',
                    headers={"content-type": "application/json"},
                )

            async def close(self):
                pass

        async def _run_async():
            signer = _FakeAsyncSigner()
            fake_sess = _FakeAsyncSession()
            session = {
                "platform": "ios",
                "device_id": "7716540429004539410",
                "install_id": "7716541037158450952",
                "app_version": "48.0.0",
                "build_number": "480032",
                "region": "UA",
                "store_idc": "alisg",
                "cookies": {"store-country-code": "ua", "store-idc": "alisg"},
            }
            async with AsyncIOSClient.from_session(session, signer=signer) as client:
                client.transport._cffi_sessions[None] = fake_sess
                r1, r2 = await asyncio.gather(
                    client.feed.for_you(count=3),
                    client.feed.for_you(count=3),
                )
                self.assertEqual(r1["status_code"], 0)
                self.assertEqual(r2["status_code"], 0)
                self.assertEqual(len(fake_sess.calls), 2)
                self.assertEqual(signer.last_kw["device_platform"], "iphone")
                hdrs = fake_sess.calls[0][2]
                lower_keys = [k.lower() for k in hdrs.keys()]
                self.assertEqual(len(lower_keys), len(set(lower_keys)))

        asyncio.run(_run_async())


if __name__ == "__main__":
    unittest.main()
