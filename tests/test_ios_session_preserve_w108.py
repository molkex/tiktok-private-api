"""Tests for W108-B: preserving original iOS device/build/IDC fields on session import."""
from __future__ import annotations

import base64
import plistlib
import unittest
from unittest.mock import MagicMock

from tiktokflow.core.audit import audit_device
from tiktokflow.core.fleet import prepare_session_client_args
from tiktokflow.core.session import SessionBundle
from tiktokflow.core.session_exchange import ACCOUNT_EXPORT_FORMAT
from tiktokflow.ios import AsyncIOSClient, IOSClient, IOSDevice
from tiktokflow.ios.async_transport import AsyncIOSTransport
from tiktokflow.ios.transport import IOSTransport
from tiktokflow.profiles.ios import IOS_BUILDS

EXPECTED_USEASTRED_BASE = "https://api16-normal-useastred.tiktokv.eu"
_DID = "7412345678901234567"
_IID = "7498765432109876543"


def _encode_gg(value: object) -> str:
    return base64.b64encode(plistlib.dumps([value], fmt=plistlib.FMT_BINARY)).decode("ascii")


def _flat_export_482(
    *,
    store_idc_cookie: str = "US-EastRed",
    build_number: str | int | None = "482020",
    include_top_level_build: bool = True,
    user_agent: str = "",
) -> dict:
    extra = {
        "device_id": _DID,
        "iid": _IID,
        "app_version": "48.2.0",
        "version_code": "48.2.0",
        "os_version": "15.8.8",
        "device_type": "iPhone10,1",
        "language": "de",
        "locale": "de-DE",
        "sys_region": "DE",
        "op_region": "DE",
        "residence": "DE",
        "current_region": "DE",
        "account_region": "de",
        "tz_name": "Europe/Berlin",
        "tz_offset": "3600",
        "carrier_region": "DE",
        "mcc_mnc": "26201",
    }
    if build_number is not None:
        extra["build_number"] = build_number

    doc: dict = {
        "platform": "ios",
        "device_id": _DID,
        "install_id": _IID,
        "openudid": "0123456789abcdef0123456789abcdef01234567",
        "cdid": "11111111-2222-3333-4444-555555555555",
        "idfv": "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
        "region": "DE",
        "language": "de",
        "locale": "de-DE",
        "tz_name": "Europe/Berlin",
        "cookies": {
            "sessionid": "synth-sid-w108",
            "sid_tt": "synth-sidtt-w108",
            "store-idc": store_idc_cookie,
            "store-country-code": "de",
            "install_id": _IID,
        },
        "extra_info": extra,
    }
    if include_top_level_build:
        doc["app_version"] = "48.2.0"
        doc["os_version"] = "15.8.8"
        doc["device_type"] = "iPhone10,1"
        if build_number is not None:
            doc["build_number"] = build_number
    if user_agent:
        doc["user_agent"] = user_agent
    return doc


def _gg_export_482(*, store_idc_cookie: str = "US-EastRed", build_number: str = "482020") -> dict:
    import json

    extra_info = {
        "device_id": _DID,
        "iid": _IID,
        "cdid": "11111111-2222-3333-4444-555555555555",
        "openudid": "0123456789abcdef0123456789abcdef01234567",
        "idfv": "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
        "device_type": "iPhone10,1",
        "os_version": "15.8.8",
        "os_api": "18",
        "version_code": "48.2.0",
        "app_version": "48.2.0",
        "build_number": build_number,
        "channel": "App Store",
        "language": "de",
        "app_language": "de",
        "locale": "de-DE",
        "content_language": "de",
        "tz_name": "Europe/Berlin",
        "tz_offset": "3600",
        "sys_region": "DE",
        "op_region": "DE",
        "residence": "DE",
        "current_region": "DE",
        "carrier_region": "DE",
        "mcc_mnc": "26201",
        "account_region": "de",
    }
    cookie_header = (
        f"sessionid=synth-sid-gg; sid_tt=synth-sidtt-gg; install_id={_IID}; "
        f"store-idc={store_idc_cookie}; store-country-code=de"
    )
    values = {
        "safemode_cache_device_id": _encode_gg(_DID),
        "safemode_cache_install_id": _encode_gg(_IID),
        "safemode_cache_region": _encode_gg("DE"),
        "kTTInstallAppLaunguage": _encode_gg("de"),
        "kTTInstallAppVersion": _encode_gg("48.2.0"),
        "kTTInstallServiceChannel": _encode_gg("App Store"),
        "extra_info": _encode_gg(json.dumps(extra_info, separators=(",", ":"))),
    }
    return {
        "user_id": 123456789,
        "userID": "123456789",
        "region": "DE",
        "idfv": "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
        "identity": {"device_id": _DID, "iid": _IID, "cdid": "11111111-2222-3333-4444-555555555555"},
        "export": {
            "ok": True,
            "exported_at": 1700000000,
            "format": ACCOUNT_EXPORT_FORMAT,
            "defaults": {"count": len(values), "values": values, "bundle_id": "com.zhiliaoapp.musically"},
            "session": {
                "cookies": [
                    {"domain": ".tiktok.com", "secure": True, "httpOnly": True, "value": "synth-sid-gg", "path": "/", "name": "sessionid", "expires": 0},
                    {"domain": ".tiktokv.com", "secure": True, "httpOnly": False, "value": store_idc_cookie, "path": "/", "name": "store-idc", "expires": 0},
                    {"domain": ".tiktokv.com", "secure": True, "httpOnly": False, "value": "de", "path": "/", "name": "store-country-code", "expires": 0},
                ],
                "cookie_header": cookie_header,
                "count": 3,
                "ok": True,
                "key_cookies": {"sessionid": "synth-sid-gg", "store-idc": store_idc_cookie, "install_id": _IID},
            },
            "bytedance": {"deviceID": _DID, "installID": _IID},
            "keychain": [],
        },
    }


class TestIOSSessionPreserveW108(unittest.TestCase):
    def _assert_preserved_482(
        self,
        dev: IOSDevice,
        base_url: str,
        *,
        expected_build: str = "482020",
        expected_idc: str = "us-eastred",
    ) -> None:
        self.assertEqual(dev.device_id, _DID)
        self.assertEqual(dev.install_id, _IID)
        self.assertEqual(dev.iid, _IID)
        self.assertEqual(dev.app_version, "48.2.0")
        self.assertEqual(dev.version_code, "48.2.0")
        self.assertEqual(dev.build_number, expected_build)
        self.assertEqual(dev.manifest_version_code, expected_build)
        self.assertEqual(dev.os_version, "15.8.8")
        self.assertEqual(dev.device_type, "iPhone10,1")
        self.assertEqual(dev.store_idc, expected_idc)
        self.assertEqual(dev.region, "DE")
        self.assertEqual(dev.store_country_code, "DE")
        self.assertEqual(dev.residence, "DE")
        self.assertEqual(dev.current_region, "DE")
        self.assertEqual(dev.sys_region, "DE")
        self.assertFalse(dev.uses_live_483_wire)
        self.assertEqual(dev.domain_selection.normal, EXPECTED_USEASTRED_BASE)
        self.assertEqual(base_url, EXPECTED_USEASTRED_BASE)
        self.assertEqual(
            dev.user_agent,
            f"TikTok 48.2.0 rv:{expected_build} (iPhone; iOS 15.8.8; de_DE) Cronet",
        )
        self.assertEqual(audit_device(dev, base_url=base_url), [])

    def test_sync_from_session_flat_json_preserves_original_device_without_build_override(self) -> None:
        signer = MagicMock()
        doc = _flat_export_482(store_idc_cookie="US-EastRed", build_number="482020")
        client = IOSClient.from_session(doc, signer=signer, network_region="DE")
        self._assert_preserved_482(client.device, client.transport.base_url)

    def test_sync_from_session_gg_account_export_preserves_original_device(self) -> None:
        signer = MagicMock()
        doc = _gg_export_482(store_idc_cookie="US-EastRed", build_number="482020")
        client = IOSClient.from_session(doc, signer=signer, network_region="DE")
        self._assert_preserved_482(client.device, client.transport.base_url)

    def test_from_session_without_build_number_uses_ios_builds_482_default(self) -> None:
        signer = MagicMock()
        doc = _flat_export_482(store_idc_cookie="US-EastRed", build_number=None)
        client = IOSClient.from_session(doc, signer=signer, network_region="DE")
        self._assert_preserved_482(
            client.device,
            client.transport.base_url,
            expected_build=IOS_BUILDS["48.2.0"].build_number,
        )

    def test_extra_info_only_device_fields_survive_from_dict_and_from_session(self) -> None:
        doc = _flat_export_482(
            store_idc_cookie="US-EastRed",
            build_number=482020,
            include_top_level_build=False,
        )
        dev_direct = IOSDevice.from_dict(doc)
        tr_direct = IOSTransport(dev_direct, signer=MagicMock())
        self._assert_preserved_482(dev_direct, tr_direct.base_url)

        client = IOSClient.from_session(doc, signer=MagicMock(), network_region="DE")
        self._assert_preserved_482(client.device, client.transport.base_url)

    def test_store_idc_case_variants_never_reset_to_maliva(self) -> None:
        for raw_idc, expected_norm in (
            ("US-EastRed", "us-eastred"),
            ("us-eastred", "us-eastred"),
            ("USEASTRED", "useastred"),
            ("useastred", "useastred"),
        ):
            with self.subTest(raw_idc=raw_idc):
                doc = _flat_export_482(store_idc_cookie=raw_idc)
                doc["cookies"] = {
                    "sessionid": "synth-sid",
                    "Store-IDC": raw_idc,
                    "Store-Country-Code": "de",
                    "install_id": _IID,
                }
                bundle = SessionBundle.from_dict(doc)
                self.assertEqual(bundle.store_idc, expected_norm)
                self.assertEqual(bundle.region, "DE")

                existing = IOSDevice(region="DE", app_version="48.3.0")
                self.assertEqual(existing.store_idc, "maliva")
                bundle.apply_to(existing)
                tr = IOSTransport(existing, signer=MagicMock())
                self._assert_preserved_482(existing, tr.base_url, expected_idc=expected_norm)

    def test_import_cookies_and_update_session_preserve_mixed_case_idc(self) -> None:
        dev = IOSDevice(region="US", app_version="48.2.0", os_version="15.8.8")
        dev.import_cookies("sessionid=synth; store-idc=US-EastRed; store-country-code=de")
        self.assertEqual(dev.store_idc, "us-eastred")
        self.assertEqual(dev.region, "DE")
        self.assertEqual(dev.domain_selection.normal, EXPECTED_USEASTRED_BASE)

        dev_tt = IOSDevice(region="US", app_version="48.2.0", os_version="15.8.8")
        dev_tt.import_cookies("sessionid=synth; tt-target-idc=US-EastRed; store-country-code=de")
        self.assertEqual(dev_tt.store_idc, "us-eastred")
        self.assertEqual(dev_tt.domain_selection.normal, EXPECTED_USEASTRED_BASE)

        dev_upd = IOSDevice(region="US", app_version="48.2.0", os_version="15.8.8")
        dev_upd.update_session(cookies={"store-idc": "US-EastRed", "store-country-code": "de"})
        self.assertEqual(dev_upd.store_idc, "us-eastred")
        self.assertEqual(dev_upd.region, "DE")

        dev_ctor = IOSDevice(region="DE", store_idc="US-EastRed")
        self.assertEqual(dev_ctor.store_idc, "us-eastred")
        self.assertEqual(dev_ctor.domain_selection.normal, EXPECTED_USEASTRED_BASE)

    def test_apply_to_without_build_number_realigns_build_from_483_device(self) -> None:
        doc = _flat_export_482(store_idc_cookie="US-EastRed", build_number=None)
        bundle = SessionBundle.from_dict(doc)
        dev = IOSDevice(region="DE", app_version="48.3.0")
        self.assertTrue(dev.uses_live_483_wire)
        bundle.apply_to(dev)
        self._assert_preserved_482(
            dev,
            IOSTransport(dev, signer=MagicMock()).base_url,
            expected_build=IOS_BUILDS["48.2.0"].build_number,
        )

    def test_explicit_build_override_still_wins_over_session_build(self) -> None:
        doc = _flat_export_482(
            store_idc_cookie="US-EastRed",
            build_number="482020",
            user_agent="TikTok 48.2.0 rv:482020 (iPhone; iOS 15.8.8; de_DE) Cronet",
        )
        client = IOSClient.from_session(doc, signer=MagicMock(), build="48.3.0", network_region="DE")
        dev = client.device
        self.assertEqual(dev.app_version, "48.3.0")
        self.assertEqual(dev.version_code, "48.3.0")
        self.assertEqual(dev.build_number, IOS_BUILDS["48.3.0"].build_number)
        self.assertEqual(dev.manifest_version_code, IOS_BUILDS["48.3.0"].build_number)
        self.assertTrue(dev.uses_live_483_wire)
        self.assertEqual(dev.store_idc, "us-eastred")
        self.assertEqual(client.transport.base_url, EXPECTED_USEASTRED_BASE)
        self.assertEqual(dev.custom_user_agent, "")
        self.assertIn("TikTok 48.3.0 rv:483034", dev.user_agent)

        # Passing the same build as the session preserves the exact session build_number.
        same = IOSClient.from_session(doc, signer=MagicMock(), build="48.2.0", network_region="DE")
        self.assertEqual(same.device.build_number, "482020")
        self.assertFalse(same.device.uses_live_483_wire)

    def test_prepare_session_client_args_with_explicit_device(self) -> None:
        existing = IOSDevice(region="DE", app_version="48.3.0")
        doc = _gg_export_482(store_idc_cookie="US-EastRed", build_number="482020")
        dev, _ = prepare_session_client_args("ios", doc, device=existing, network_region="DE")
        self.assertIs(dev, existing)
        self._assert_preserved_482(dev, IOSTransport(dev, signer=MagicMock()).base_url)


class TestAsyncIOSSessionPreserveW108(unittest.IsolatedAsyncioTestCase):
    async def test_async_from_session_flat_and_gg_preserve_device_and_useastred(self) -> None:
        for doc in (
            _flat_export_482(store_idc_cookie="US-EastRed", build_number="482020"),
            _gg_export_482(store_idc_cookie="US-EastRed", build_number="482020"),
        ):
            with self.subTest(is_gg="export" in doc):
                client = AsyncIOSClient.from_session(doc, signer=MagicMock(), network_region="DE")
                try:
                    self.assertIsInstance(client.transport, AsyncIOSTransport)
                    self.assertEqual(client.device.device_id, _DID)
                    self.assertEqual(client.device.install_id, _IID)
                    self.assertEqual(client.device.app_version, "48.2.0")
                    self.assertEqual(client.device.build_number, "482020")
                    self.assertEqual(client.device.os_version, "15.8.8")
                    self.assertEqual(client.device.store_idc, "us-eastred")
                    self.assertEqual(client.transport.base_url, EXPECTED_USEASTRED_BASE)
                    self.assertFalse(client.device.uses_live_483_wire)
                    self.assertEqual(
                        client.device.user_agent,
                        "TikTok 48.2.0 rv:482020 (iPhone; iOS 15.8.8; de_DE) Cronet",
                    )
                    self.assertEqual(
                        audit_device(client.device, base_url=client.transport.base_url),
                        [],
                    )
                finally:
                    await client.close()


if __name__ == "__main__":
    unittest.main()
