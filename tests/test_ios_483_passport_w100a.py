"""W100-A: iOS 48.3.0 signup parity with genuine iOS/Android passport wire.

Findings:
* Genuine iOS 48.x passport/AccountSDK requests carry extra query params
  (support_webview=1, multi_login=1, from_accountsdk=1, app_id=1233,
  install_id, ssmix=a, resolution=<W>*<H>) — W62-C / W66-A.
* Genuine iOS passport headers include passport-sdk-settings/sign
  (x-tt-token) and passport-sdk-serializer (W62-C); the lower TTNet wire
  layer also has x-ss-dp/x-bd-kmsv/x-tt-store-region*/x-tt-trace-id/
  accept-encoding (W69/W72/W74).
* Genuine iOS 48.3.0 wire has NO tt-device-guard-* headers (W69/W72/W74).
* verify_age on genuine 48.2.4 is POST with an empty body + extra flags.
"""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

from tiktokflow.api.passport import (
    PassportAPI,
    _ios_483_passport_headers,
    _ios_483_passport_params,
)
from tiktokflow.api.registration import register_email_account_48
from tiktokflow.ios.device import IOSDevice


class _Resp:
    def __init__(self, data=None):
        self._data = data or {"status_code": 0}
        self.status_code = 200
        self.content = json.dumps(self._data).encode()
        self.text = self.content.decode()
        self.headers = {"content-type": "application/json"}
        self.cookies: dict[str, str] = {}

    def json(self):
        return self._data


class _Rec:
    def __init__(self, responses=None):
        self.calls: list[tuple[str, str, dict]] = []
        self.responses = responses or {}
        self.device = SimpleNamespace(
            uses_live_483_wire=True,
            region="PL",
            store_country_code="PL",
            store_idc="no1a",
            install_id="7723709780086982402",
            aid="1233",
            resolution="1179x2556",
            passport_csrf_token="csrf_tok",
            is_authenticated=False,
            update_session=lambda *a, **k: None,
        )

    def _pick(self, path):
        for suffix, value in self.responses.items():
            if path.endswith(suffix):
                return value
        return {"status_code": 0}

    def post(self, path, **kw):
        self.calls.append(("POST", path, kw))
        body = self._pick(path)
        return _Resp(body) if kw.get("raw") else body

    def get(self, path, **kw):
        self.calls.append(("GET", path, kw))
        return self._pick(path)


class IosPassportParamHelperTests(unittest.TestCase):
    def test_ios_483_params_include_genuine_passport_extras(self):
        dev = IOSDevice(app_version="48.3.0", region="PL", device_type="iPhone15,2", os_version="18.1")
        p = _ios_483_passport_params(dev)
        self.assertEqual(p["support_webview"], "1")
        self.assertEqual(p["multi_login"], "1")
        self.assertEqual(p["from_accountsdk"], "1")
        self.assertEqual(p["app_id"], "1233")
        self.assertEqual(p["ssmix"], "a")
        self.assertEqual(p["install_id"], dev.install_id)
        self.assertIn("*", p["resolution"])
        self.assertNotIn("x", p["resolution"])

    def test_non_483_gets_no_ios_extras(self):
        dev = IOSDevice(app_version="48.0.0", region="PL")
        self.assertEqual(_ios_483_passport_params(dev), {})
        self.assertEqual(_ios_483_passport_headers(dev), {})
        android = SimpleNamespace(uses_live_483_wire=False)
        self.assertEqual(_ios_483_passport_params(android), {})
        self.assertEqual(_ios_483_passport_headers(android), {})

    def test_ios_483_headers_include_passport_sdk_and_wire_headers(self):
        dev = IOSDevice(
            app_version="48.3.0", region="PL", device_type="iPhone15,2", os_version="18.1",
            passport_csrf_token="csrf_tok",
        )
        h = _ios_483_passport_headers(dev)
        self.assertEqual(h["passport-sdk-settings"], "x-tt-token")
        self.assertEqual(h["passport-sdk-sign"], "x-tt-token")
        self.assertEqual(h["passport-sdk-serializer"], "1")
        self.assertEqual(h["x-tt-passport-csrf-token"], "csrf_tok")
        self.assertEqual(h["x-ss-dp"], "1233")
        self.assertEqual(h["x-bd-kmsv"], "0")
        self.assertEqual(h["x-tt-store-region"], "pl")
        self.assertEqual(h["x-tt-store-region-src"], "did")
        self.assertEqual(h["accept-encoding"], "gzip, deflate, br")
        self.assertTrue(h["x-tt-trace-id"].startswith("00-"))


class IosPassportRequestTests(unittest.TestCase):
    def test_send_email_code_sends_ios_params_and_headers(self):
        t = _Rec()
        PassportAPI(t).send_email_code(
            "a@b.test", scene="register", auto_captcha=False,
            reg_store_region="pl", user_selected_region=0,
        )
        _m, _path, kw = t.calls[-1]
        self.assertEqual(kw["params"]["support_webview"], "1")
        self.assertEqual(kw["params"]["multi_login"], "1")
        self.assertEqual(kw["params"]["reg_store_region"], "pl")
        self.assertEqual(kw["params"]["user_selected_region"], "0")
        self.assertEqual(kw["headers"]["passport-sdk-settings"], "x-tt-token")
        self.assertEqual(kw["headers"]["passport-sdk-sign"], "x-tt-token")
        self.assertFalse(kw["skip_app_id"])

    def test_email_code_login_and_register_verify_login_get_ios_context(self):
        t = _Rec()
        api = PassportAPI(t)
        api.email_code_login("a@b.test", "123456", type_=3433)
        _m, _path, kw = t.calls[-1]
        self.assertEqual(kw["params"]["support_webview"], "1")
        self.assertEqual(kw["params"]["from_accountsdk"], "1")
        self.assertEqual(kw["headers"]["passport-sdk-serializer"], "1")

        api.register_verify_login(
            "a@b.test", "key1", birthday="2000-12-22",
            reg_store_region="pl", user_selected_region=0,
        )
        _m, _path, kw = t.calls[-1]
        self.assertEqual(kw["params"]["support_webview"], "1")
        self.assertEqual(kw["params"]["reg_store_region"], "pl")
        self.assertEqual(kw["params"]["user_selected_region"], "0")
        self.assertEqual(kw["headers"]["passport-sdk-settings"], "x-tt-token")
        self.assertEqual(kw["sign_mode"], "register")

    def test_verify_age_is_post_with_genuine_fields(self):
        t = _Rec()
        PassportAPI(t).verify_age(
            "2000-12-22", reg_store_region="pl", user_selected_region=0,
        )
        method, path, kw = t.calls[-1]
        self.assertEqual(method, "POST")
        self.assertIn("/aweme/v3/verification/age/", path)
        self.assertEqual(kw["content"], b"")
        self.assertEqual(kw["params"]["birthday"], "2000-12-22")
        self.assertEqual(kw["params"]["is_guest"], "false")
        self.assertEqual(kw["params"]["birthday_confidence"], "0")
        self.assertEqual(kw["params"]["support_webview"], "1")
        self.assertEqual(kw["params"]["reg_store_region"], "pl")
        self.assertEqual(kw["headers"]["passport-sdk-sign"], "x-tt-token")

    def test_non_ios_transport_behavior_unchanged(self):
        t = _Rec()
        t.device.uses_live_483_wire = False
        PassportAPI(t).send_email_code("a@b.test", scene="register", auto_captcha=False)
        _m, _path, kw = t.calls[-1]
        self.assertNotIn("params", kw)
        self.assertNotIn("headers", kw)
        self.assertTrue(kw["skip_app_id"])


class _FakeSigner:
    def sign(self, **kw):
        return (
            {
                "x-argus": "A" * 10,
                "x-gorgon": "G" * 10,
                "x-tt-device-guard-client-data": "guard",
                "tt-device-guard-client-data": "guard",
                "tt-device-guard-iteration-version": "1",
                "tt-ticket-guard-version": "3",
            },
            1700000000,
        )


class _CaptureTransport:
    def __init__(self, dev):
        self.calls = []


class IosTransportDeviceGuardTests(unittest.TestCase):
    def _run(self, dev):
        from tiktokflow.ios.transport import IOSTransport

        tr = IOSTransport(dev, signer=_FakeSigner(), base_url="https://api16-normal-no1a.tiktokv.eu")
        seen = {}

        def fake_read(method, url, hdrs, body, json_data=None):
            seen["headers"] = dict(hdrs)
            return _Resp({})

        tr._cffi_read = fake_read
        tr.post(
            "https://api16-normal-no1a.tiktokv.eu/passport/email/send_code/",
            data={"a": "b"}, full_sign=True, raw=True, sign_mode="register",
        )
        return {k.lower(): v for k, v in seen["headers"].items()}

    def test_ios_483_generic_path_keeps_device_guard_headers(self):
        # W99-D live finding: stripping device-guard on passport calls makes
        # send_email_code answer error_code=31 with tt-device-guard-result=1101.
        dev = IOSDevice(app_version="48.3.0", region="PL", language="pl")
        hdrs = self._run(dev)
        self.assertEqual(hdrs["tt-device-guard-client-data"], "guard")
        self.assertEqual(hdrs["tt-device-guard-iteration-version"], "1")
        self.assertEqual(hdrs["x-argus"], "A" * 10)
        self.assertEqual(hdrs["tt-ticket-guard-version"], "3")

    def test_ios_480_keeps_device_guard_headers(self):
        dev = IOSDevice(app_version="48.0.0", region="PL", language="pl")
        hdrs = self._run(dev)
        self.assertEqual(hdrs["tt-device-guard-client-data"], "guard")


class _FakeFlowClient:
    def __init__(self):
        self.device = SimpleNamespace(
            uses_live_483_wire=True,
            region="PL",
            store_country_code="PL",
            store_idc="no1a",
            install_id="7723709780086982402",
            aid="1233",
            resolution="1179x2556",
            passport_csrf_token="",
            is_authenticated=False,
            update_session=lambda *a, **k: None,
        )
        self.calls = []
        outer = self

        class _P:
            def send_email_code(self, email, **kw):
                outer.calls.append(("send_email_code", kw))
                return {"status_code": 0, "data": {"email_ticket": "t"}}

            def email_code_login(self, email, code, **kw):
                outer.calls.append(("email_code_login", kw))
                return {"message": "error", "data": {"error_code": 1011, "email_code_key": "k"}}

            def verify_age(self, birthday, **kw):
                outer.calls.append(("verify_age", kw))
                return {"status_code": 0}

            def record_consent(self, **kw):
                outer.calls.append(("record_consent", kw))
                return {"status_code": 0}

            def register_verify_login(self, email, key, **kw):
                outer.calls.append(("register_verify_login", kw))
                return {"message": "success", "data": {"new_user": 1}}

        self.passport = _P()


class _FlowMailbox:
    def address(self):
        return "box@example.test"

    def wait_code(self, timeout=0):
        return "123456"


class FlowRegionPassThroughTests(unittest.TestCase):
    def test_flow_passes_region_params_to_verify_age(self):
        c = _FakeFlowClient()
        res = register_email_account_48(
            c, mailbox=_FlowMailbox(), password="x", birthday="2000-12-22",
            pre_enroll=False, check_suspension=False, enroll=False,
        )
        self.assertTrue(res.ok)
        kw = dict(c.calls)["verify_age"]
        self.assertEqual(kw.get("reg_store_region"), "pl")
        self.assertEqual(kw.get("user_selected_region"), "0")

    def test_flow_reports_ok_for_ios_1011_branch(self):
        c = _FakeFlowClient()
        res = register_email_account_48(
            c, mailbox=_FlowMailbox(), password="x",
            pre_enroll=False, check_suspension=False, enroll=False,
        )
        self.assertTrue(res.ok)
        self.assertEqual([n for n, _ in c.calls], [
            "send_email_code", "email_code_login", "verify_age",
            "record_consent", "register_verify_login",
        ])


if __name__ == "__main__":
    unittest.main()
