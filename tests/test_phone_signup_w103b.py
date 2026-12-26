"""Tests for W103-B: iOS 48.3.0 phone-only signup endpoints.

- send_sms_code(scene="register") on iOS 48.3.0 adds AccountSDK query params,
  passport headers, account_sdk_source=app, multi_login=1 and signup region
  params (48.x parity); non-48.3 callers keep the legacy body.
- check_mobile_code48 -> /passport/mobile/check_code/ with mixed mobile/code/
  type (type 24 -> _mix("24") == "3731"), x_flow_key echo, session capture.
- sms_login_continue -> /passport/mobile/sms_login_continue/ with mixed
  mobile, plain sms_code_key and birthday.
"""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from urllib.parse import urlencode

from tiktokflow.api.passport import PassportAPI, _mix


class _Resp:
    def __init__(self, data: dict, status: int = 200):
        self._data = data
        self.status_code = status
        self.content = json.dumps(data).encode()
        self.text = self.content.decode()
        self.headers = {"content-type": "application/json"}
        self.cookies: dict[str, str] = {}

    def json(self):
        return self._data


class _Transport:
    def __init__(self, *, ios483: bool):
        self.calls: list[tuple[str, str, dict]] = []
        self.device = SimpleNamespace(
            uses_live_483_wire=ios483,
            region="PL",
            store_country_code="PL",
            store_idc="no1a",
            aid="1233",
            install_id="7000000000000000001",
            resolution="1179x2556",
            passport_csrf_token="csrf_fixture",
            is_authenticated=False,
            session_id="",
            update_session=lambda *a, **k: None,
        )

    def post(self, path, **kw):
        self.calls.append(("POST", path, kw))
        body = {"status_code": 0, "message": "success", "data": {}}
        if kw.get("raw"):
            return _Resp(body)
        return body

    def get(self, path, **kw):
        self.calls.append(("GET", path, kw))
        return {"status_code": 0}


class TestSendSmsCode483(unittest.TestCase):
    def test_ios483_register_body_params_headers(self):
        t = _Transport(ios483=True)
        api = PassportAPI(t)
        api.send_sms_code("+44 7712345678", scene="register", auto_captcha=False,
                          reg_store_region="PL", user_selected_region=0)
        _m, path, kw = t.calls[-1]
        self.assertIn("/passport/mobile/send_code/v1/", path)
        data = kw["data"]
        self.assertEqual(data["mobile"], _mix("+44 7712345678"))
        self.assertEqual(data["type"], _mix("24"))
        self.assertEqual(data["unbind_exist"], _mix("0"))
        self.assertEqual(data["check_register"], "1")
        self.assertEqual(data["account_sdk_source"], "app")
        self.assertEqual(data["multi_login"], "1")
        self.assertEqual(data["mix_mode"], "1")
        self.assertEqual(data["is6Digits"], "1")
        self.assertEqual(kw["sign_mode"], "register")
        self.assertTrue(kw["full_sign"])
        self.assertEqual(kw["params"]["support_webview"], "1")
        self.assertEqual(kw["params"]["multi_login"], "1")
        self.assertEqual(kw["params"]["from_accountsdk"], "1")
        self.assertEqual(kw["params"]["app_id"], "1233")
        self.assertEqual(kw["params"]["install_id"], "7000000000000000001")
        self.assertEqual(kw["params"]["resolution"], "1179*2556")
        self.assertEqual(kw["params"]["reg_store_region"], "pl")
        self.assertEqual(kw["params"]["user_selected_region"], "0")
        self.assertEqual(kw["headers"]["passport-sdk-settings"], "x-tt-token")
        self.assertEqual(kw["headers"]["passport-sdk-serializer"], "1")
        self.assertEqual(kw["headers"]["x-tt-store-region"], "pl")
        self.assertEqual(kw["headers"]["x-tt-passport-csrf-token"], "csrf_fixture")

    def test_legacy_non_483_body_unchanged(self):
        t = _Transport(ios483=False)
        api = PassportAPI(t)
        api.send_sms_code("+15550001111", scene="register", auto_captcha=False)
        _m, _path, kw = t.calls[-1]
        self.assertEqual(
            urlencode(kw["data"]),
            f"mobile={_mix('+15550001111')}&type={_mix('24')}&unbind_exist={_mix('0')}"
            "&mix_mode=1&is6Digits=1&auto_read=0&check_register=1",
        )
        self.assertNotIn("params", kw)
        self.assertNotIn("headers", kw)


class TestMobileSignup483(unittest.TestCase):
    def test_check_mobile_code48_mixes_fields_and_echoes_flow_key(self):
        t = _Transport(ios483=True)
        api = PassportAPI(t)
        api.check_mobile_code48("+44 7712345678", "123456", x_flow_key="flow_abc")
        _m, path, kw = t.calls[-1]
        self.assertTrue(path.endswith("/passport/mobile/check_code/"))
        self.assertTrue(kw["raw"])
        self.assertEqual(kw["sign_mode"], "register")
        self.assertFalse(kw["skip_app_id"])
        data = kw["data"]
        self.assertEqual(data["mobile"], _mix("+44 7712345678"))
        self.assertEqual(data["code"], _mix("123456"))
        self.assertEqual(data["type"], _mix("24"))
        self.assertEqual(data["type"], "3731")
        self.assertEqual(data["mix_mode"], "1")
        self.assertEqual(data["fixed_mix_mode"], "1")
        self.assertEqual(data["x_flow_key"], "flow_abc")
        self.assertEqual(data["account_sdk_source"], "app")
        self.assertEqual(data["multi_login"], "1")
        self.assertEqual(kw["params"]["support_webview"], "1")
        self.assertIn("passport-sdk-settings", kw["headers"])

    def test_check_mobile_code48_without_flow_key_omits_it(self):
        t = _Transport(ios483=True)
        PassportAPI(t).check_mobile_code48("+447712345678", "123456", mix_mode="0")
        _m, _path, kw = t.calls[-1]
        self.assertNotIn("x_flow_key", kw["data"])
        self.assertEqual(kw["data"]["mobile"], "+447712345678")
        self.assertEqual(kw["data"]["code"], "123456")

    def test_sms_login_continue_payload(self):
        t = _Transport(ios483=True)
        PassportAPI(t).sms_login_continue("+44 7712345678", "key_fixture", "2000-12-22")
        _m, path, kw = t.calls[-1]
        self.assertTrue(path.endswith("/passport/mobile/sms_login_continue/"))
        data = kw["data"]
        self.assertEqual(data["mobile"], _mix("+44 7712345678"))
        self.assertEqual(data["sms_code_key"], "key_fixture")
        self.assertEqual(data["birthday"], "2000-12-22")
        self.assertEqual(data["type"], _mix("24"))
        self.assertEqual(data["account_sdk_source"], "app")
        self.assertEqual(data["multi_login"], "1")
        self.assertEqual(kw["sign_mode"], "register")
        self.assertEqual(kw["params"]["support_webview"], "1")


if __name__ == "__main__":
    unittest.main()
