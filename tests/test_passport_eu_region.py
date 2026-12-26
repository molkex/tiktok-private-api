"""W96-B regressions: EU passport host routing + mixed email_code_login fields."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from tiktokflow.api.passport import (
    PASSPORT_BASE,
    PASSPORT_EU_BASE,
    PassportAPI,
    _mix,
    _passport_base_for,
)
from tiktokflow.core.region import IDC_BASE_URLS, resolve_idc_base_url


class _Resp:
    def __init__(self):
        self.cookies = {}
        self.status_code = 200
        self.headers = {}
        self.content = b'{"message":"ok"}'


class _T:
    def __init__(self, region: str = "US", store_idc: str = ""):
        self.device = SimpleNamespace(
            region=region, store_idc=store_idc,
            update_session=lambda *a, **k: None,
        )
        self.calls: list[dict] = []

    def post(self, path, *, data=None, raw=False, **kw):
        self.calls.append({"path": path, "data": dict(data or {}), **kw})
        return _Resp() if raw else {}

    def get(self, path, *, params=None, raw=False, **kw):
        self.calls.append({"path": path, "params": dict(params or {}), **kw})
        return {}


class PassportEuHostTests(unittest.TestCase):
    def test_eu_device_routes_to_no1a_eu_host(self):
        t = _T(region="PL")
        PassportAPI(t).send_email_code("u@example.com", scene="register", auto_captcha=False)
        self.assertEqual(t.calls[-1]["path"], f"{PASSPORT_EU_BASE}/passport/email/send_code/")

    def test_us_device_keeps_global_host(self):
        t = _T(region="US")
        PassportAPI(t).send_email_code("u@example.com", scene="register", auto_captcha=False)
        self.assertEqual(t.calls[-1]["path"], f"{PASSPORT_BASE}/passport/email/send_code/")

    def test_no1a_store_idc_routes_eu(self):
        self.assertEqual(_passport_base_for(SimpleNamespace(region="", store_idc="no1a")), PASSPORT_EU_BASE)

    def test_idc_no1a_normal_host(self):
        self.assertEqual(IDC_BASE_URLS["no1a"], PASSPORT_EU_BASE)
        self.assertEqual(resolve_idc_base_url("no1a", default="x"), PASSPORT_EU_BASE)


class EmailCodeLoginMixTests(unittest.TestCase):
    def test_email_and_code_are_mix_encoded(self):
        t = _T(region="PL")
        PassportAPI(t).email_code_login(
            "a@b.test", "123456", type_=3433, account_sdk_source="app",
            enable_account_selection=1, multi_login=1, scene=0,
        )
        data = t.calls[-1]["data"]
        self.assertEqual(data["email"], _mix("a@b.test"))
        self.assertEqual(data["code"], _mix("123456"))
        self.assertEqual(data["type"], "3433")
        self.assertEqual(data["mix_mode"], "1")
        self.assertEqual(data["scene"], "0")

    def test_plaintext_when_mix_mode_disabled(self):
        t = _T(region="PL")
        PassportAPI(t).email_code_login("a@b.test", "123456", mix_mode="0")
        data = t.calls[-1]["data"]
        self.assertEqual(data["email"], "a@b.test")
        self.assertEqual(data["code"], "123456")


class ConsentPayloadTests(unittest.TestCase):
    def test_record_consent_uses_captured_gzip_payload(self):
        import hashlib
        from urllib.parse import urlencode

        t = _T(region="PL")
        PassportAPI(t).record_consent(birthday="2000-12-22")
        call = t.calls[-1]
        self.assertEqual(call["path"], "/consent/api/record/create/v2")
        data = call["data"]
        self.assertEqual(
            data["records"],
            '[{"flow":"age_gate_pass","coll_point_id":"747248640772",'
            '"entity_key":"conditions-policy-device-consent","status":1}]',
        )
        self.assertEqual(data["sdk_version"], "2.7.4.4")
        self.assertEqual(data["sdk_name"], "pns_consent_sdk")
        self.assertNotIn("birthday", data)
        self.assertTrue(call["gzip_body"])
        self.assertEqual(
            call["headers"]["x-ss-stub"],
            hashlib.md5(urlencode(data).encode()).hexdigest().upper(),
        )

    def test_record_consent_overrides(self):
        t = _T(region="PL")
        PassportAPI(t).record_consent(flow="other", coll_point_id="1", status=0)
        data = t.calls[-1]["data"]
        self.assertIn('"flow":"other"', data["records"])
        self.assertIn('"status":0', data["records"])

    def test_record_consent_legacy_explicit_fields(self):
        t = _T(region="PL")
        PassportAPI(t).record_consent(birthday="2000-12-22", extra_field="v")
        call = t.calls[-1]
        self.assertEqual(call["data"], {"extra_field": "v"})
        self.assertNotIn("gzip_body", call)


class TokenGuardHarvestTests(unittest.TestCase):
    def test_sync_transport_harvests_x_tt_token_header(self):
        from tiktokflow.ios.device import IOSDevice
        from tiktokflow.transport.base import MobileTransport

        dev = IOSDevice(app_version="48.3.0", region="PL")
        self.assertEqual(dev.token, "")
        fake = SimpleNamespace(device=dev, _custom_base_url=True)
        MobileTransport._harvest_cookies(fake, {"x-tt-token": "xtt-guard-123"})
        self.assertEqual(dev.token, "xtt-guard-123")
        self.assertEqual(dev.headers(method="GET")["x-tt-token"], "xtt-guard-123")

    def test_async_ios_transport_harvests_x_tt_token_header(self):
        from tiktokflow.ios.async_transport import AsyncIOSTransport
        from tiktokflow.ios.device import IOSDevice

        dev = IOSDevice(app_version="48.3.0", region="PL")
        fake = SimpleNamespace(device=dev, _custom_base_url=True)
        AsyncIOSTransport._harvest_cookies(fake, {"x-tt-token": "xtt-async-456"})
        self.assertEqual(dev.token, "xtt-async-456")

    def test_token_header_not_overwritten_when_absent(self):
        from tiktokflow.ios.device import IOSDevice
        from tiktokflow.transport.base import MobileTransport

        dev = IOSDevice(app_version="48.3.0", region="PL")
        dev.token = "keep-me"
        fake = SimpleNamespace(device=dev, _custom_base_url=True)
        MobileTransport._harvest_cookies(fake, {"x-tt-store-region": "pl"})
        self.assertEqual(dev.token, "keep-me")


class RegistrationEnrollTests(unittest.TestCase):
    def test_ios_483_enroll_uses_dsign(self):
        from tiktokflow.api.registration import _call_enroll

        class _Dev:
            uses_live_483_wire = True

        class _Client:
            device = _Dev()
            calls: list = []

            def enroll(self, **kw):
                self.calls.append(kw)
                return {"ok": True}

        c = _Client()
        _call_enroll(c, include_dc=False)
        self.assertEqual(c.calls, [{"include_dc": False, "include_dsign": True}])

    def test_android_enroll_unchanged(self):
        from tiktokflow.api.registration import _call_enroll

        class _Dev:
            uses_live_483_wire = False

        class _Client:
            device = _Dev()
            calls: list = []

            def enroll(self, **kw):
                self.calls.append(kw)
                return {"ok": True}

        c = _Client()
        _call_enroll(c, include_dc=True)
        self.assertEqual(c.calls, [{"include_dc": True, "include_dsign": True}])


if __name__ == "__main__":
    unittest.main()
