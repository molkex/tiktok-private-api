"""Tests for the 48.x conditional phone-bind gate (W99-D).

Genuine Android 48.2.4 flow after register_verify_login answers 2100
``is_register_for_verify=true``:
  send_phone_bind_code -> /passport/mobile/send_code/v1/ with type 42
    (body: auto_read=0&account_sdk_source=app&unbind_exist=35&mix_mode=1&
     mobile=<mix>&is6Digits=1&multi_login=1&type=3137)
  conditional_bind_login -> /passport/mobile/conditional_bind_login/ with the
    origin register params + mixed mobile/sms_code, verify_logic_type=1,
    phone_number_source=15 and the fresh email_code_key.
"""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode

from tiktokflow.api.passport import PassportAPI, _mix
from tiktokflow.api.registration import (
    bind_phone_conditional,
    register_email_account_48,
)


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
    def __init__(self, responses: dict[str, dict] | None = None):
        self.calls: list[tuple[str, str, dict]] = []
        self._responses = responses or {}
        self.device = SimpleNamespace(
            uses_live_483_wire=False,
            region="PL",
            store_country_code="PL",
            store_idc="no1a",
            update_session=lambda *a, **k: None,
        )

    def _pick(self, path: str) -> dict:
        for suffix, value in self._responses.items():
            if path.endswith(suffix):
                return value
        return {"status_code": 0}

    def post(self, path, **kw):
        self.calls.append(("POST", path, kw))
        body = self._pick(path)
        if kw.get("raw"):
            return _Resp(body)
        return body

    def get(self, path, **kw):
        self.calls.append(("GET", path, kw))
        body = self._pick(path)
        return _Resp(body) if kw.get("raw") else body


class _Mailbox:
    def address(self):
        return "box@example.test"

    def wait_code(self, timeout=0):
        return "123456"


class _Phone:
    def __init__(self, number="+48 123456789", code="654321"):
        self._number = number
        self._code = code
        self.waits: list[float] = []

    def number(self):
        return self._number

    def wait_code(self, timeout=0):
        self.waits.append(timeout)
        return self._code


class TestPhoneBindEndpoints(unittest.TestCase):
    def test_send_phone_bind_code_matches_genuine_bind_body(self):
        t = _Transport()
        api = PassportAPI(t)
        api.send_phone_bind_code("+48 123456789", reg_store_region="PL",
                                 user_selected_region=0)
        method, path, kw = t.calls[-1]
        self.assertEqual(method, "POST")
        self.assertIn("/passport/mobile/send_code/v1/", path)
        self.assertEqual(
            urlencode(kw["data"]),
            "auto_read=0&account_sdk_source=app&unbind_exist=35&mix_mode=1&"
            f"mobile={_mix('+48 123456789')}&is6Digits=1&multi_login=1&type=3137",
        )
        self.assertEqual(kw["sign_mode"], "register")
        self.assertEqual(kw["params"],
                         {"reg_store_region": "pl", "user_selected_region": "0"})

    def test_send_phone_bind_code_without_region_omits_params(self):
        t = _Transport()
        PassportAPI(t).send_phone_bind_code("+48 123456789")
        _m, _path, kw = t.calls[-1]
        self.assertNotIn("params", kw)

    def test_conditional_bind_login_payload(self):
        t = _Transport()
        api = PassportAPI(t)
        api.conditional_bind_login(
            "a@b.test", "newkey", "+48 123456789", "654321",
            birthday="2000-12-22",
        )
        _m, path, kw = t.calls[-1]
        self.assertIn("/passport/mobile/conditional_bind_login/", path)
        self.assertEqual(kw["sign_mode"], "register")
        d = kw["data"]
        self.assertEqual(d["email_code_key"], "newkey")
        self.assertEqual(d["email"], _mix("a@b.test"))
        self.assertEqual(d["birthday"], "2000-12-22")
        self.assertEqual(d["mobile"], _mix("+48 123456789"))
        self.assertEqual(d["sms_code"], _mix("654321"))
        self.assertEqual(d["type"], "3137")  # mix("42")
        self.assertEqual(d["verify_logic_type"], "1")
        self.assertEqual(d["phone_number_source"], "15")
        self.assertEqual(d["mix_mode"], "1")
        self.assertEqual(d["fixed_mix_mode"], "1")
        self.assertEqual(d["multi_login"], "1")
        self.assertEqual(d["account_sdk_source"], "app")

    def test_verify_logic_type_profile_key_variant(self):
        t = _Transport()
        PassportAPI(t).conditional_bind_login(
            "a@b.test", "k", "+48 1", "654321",
            verify_logic_type=2, phone_number_source=6,
        )
        d = t.calls[-1][2]["data"]
        self.assertEqual(d["verify_logic_type"], "2")
        self.assertEqual(d["phone_number_source"], "6")


class TestBindPhoneHelper(unittest.TestCase):
    def test_send_then_wait_then_bind(self):
        t = _Transport({"/passport/mobile/conditional_bind_login/":
                        {"message": "success", "data": {"user_id": 1}}})
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device)
        phone = _Phone()
        res = bind_phone_conditional(
            client, email="a@b.test", email_code_key="newkey",
            mobile=phone.number(), sms_code_provider=phone,
            reg_params={"reg_store_region": "pl", "user_selected_region": "0"},
        )
        self.assertTrue(res.ok, res.to_dict())
        self.assertTrue(res.phone_verified)
        self.assertEqual(len(t.calls), 2)
        self.assertIn("/passport/mobile/send_code/v1/", t.calls[0][1])
        self.assertIn("/passport/mobile/conditional_bind_login/", t.calls[1][1])
        self.assertEqual(phone.waits, [180.0])
        self.assertEqual(t.calls[1][2]["data"]["email_code_key"], "newkey")
        self.assertEqual(t.calls[1][2]["data"]["sms_code"], _mix("654321"))

    def test_send_error_7(self):
        t = _Transport({"/passport/mobile/send_code/v1/": {
            "message": "error",
            "data": {"error_code": 7, "description": "Maximum number of attempts reached"},
        }})
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device)
        res = bind_phone_conditional(
            client, email="a@b.test", email_code_key="k",
            mobile="+48 1", sms_code="654321",
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.step, "phone_bind_send_code")
        self.assertEqual(res.error_code, "7")
        self.assertEqual(res.error_class, "attempt_quota")

    def test_empty_sms_code(self):
        t = _Transport()
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device)
        res = bind_phone_conditional(
            client, email="a@b.test", email_code_key="k",
            mobile="+48 1", sms_code_provider=_Phone(code=""),
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.step, "phone_bind_wait_code")
        self.assertEqual(res.error, "no_sms_code")

    def test_bind_rejected(self):
        t = _Transport({"/passport/mobile/send_code/v1/": {"status_code": 0},
                        "/passport/mobile/conditional_bind_login/": {
                            "message": "error",
                            "data": {"error_code": 1388, "description": "Try again"},
                        }})
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device)
        res = bind_phone_conditional(
            client, email="a@b.test", email_code_key="k",
            mobile="+48 1", sms_code="654321",
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.step, "conditional_bind_login")
        self.assertEqual(res.error_code, "1388")
        self.assertEqual(res.error_class, "account_creation_blocked")


class TestFlowPhoneGate(unittest.TestCase):
    def _responses(self, rvl: dict) -> dict[str, dict]:
        return {
            "/passport/email/send_code/": {"status_code": 0, "data": {"email_ticket": "t"}},
            "/passport/app/email/code_login/": {
                "message": "error",
                "data": {"error_code": 1011, "email_code_key": "origkey"},
            },
            "/aweme/v3/verification/age/": {"status_code": 0},
            "/consent/api/record/create/v2": {"status_code": 0},
            "/passport/email/register_verify_login/": rvl,
            "/passport/mobile/send_code/v1/": {"status_code": 0, "data": {}},
            "/passport/mobile/conditional_bind_login/": {
                "message": "success", "data": {"user_id": 1},
            },
        }

    def _run(self, rvl: dict, phone=_Phone()):
        t = _Transport(self._responses(rvl))
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device, user=None)
        res = register_email_account_48(
            client, mailbox=_Mailbox(), password="pw", pre_enroll_wait=0,
            enroll=False, check_suspension=False, phone=phone,
        )
        return res, t

    def test_2100_phone_gate_uses_fresh_key_and_binds(self):
        res, t = self._run({
            "message": "error",
            "data": {"error_code": 2100, "is_register_for_verify": "true",
                     "email_code_key": "freshkey"},
        })
        self.assertTrue(res.ok, res.error)
        self.assertTrue(res.phone_gate)
        self.assertTrue(res.phone_verified)
        self.assertEqual(res.step, "done")
        paths = [p for _m, p, _kw in t.calls]
        self.assertTrue(any(p.endswith("/passport/mobile/send_code/v1/") for p in paths))
        bind = [kw for _m, p, kw in t.calls
                if p.endswith("/passport/mobile/conditional_bind_login/")][0]
        self.assertEqual(bind["data"]["email_code_key"], "freshkey")
        self.assertEqual(bind["data"]["email"], _mix("box@example.test"))

    def test_2100_without_phone_remains_failure(self):
        res, _t = self._run({
            "message": "error",
            "data": {"error_code": 2100, "is_register_for_verify": "true",
                     "email_code_key": "freshkey"},
        }, phone=None)
        self.assertFalse(res.ok)
        self.assertEqual(res.error_class, "phone_gate")
        self.assertTrue(res.phone_gate)

    def test_success_new_user_also_binds_when_phone_given(self):
        res, t = self._run({
            "message": "success",
            "data": {"new_user": 1, "user_verified": False,
                     "phone_collected": False},
        })
        self.assertTrue(res.ok, res.error)
        self.assertFalse(res.phone_gate)
        self.assertTrue(res.phone_verified)
        bind = [kw for _m, p, kw in t.calls
                if p.endswith("/passport/mobile/conditional_bind_login/")][0]
        self.assertEqual(bind["data"]["email_code_key"], "origkey")

    def test_bind_failure_reported(self):
        t = _Transport(self._responses({
            "message": "error",
            "data": {"error_code": 2100, "is_register_for_verify": "true",
                     "email_code_key": "freshkey"},
        }))
        t._responses["/passport/mobile/conditional_bind_login/"] = {
            "message": "error",
            "data": {"error_code": 7, "description": "Maximum number of attempts reached"},
        }
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device, user=None)
        res = register_email_account_48(
            client, mailbox=_Mailbox(), password="pw", pre_enroll_wait=0,
            enroll=False, check_suspension=False, phone=_Phone(),
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.step, "conditional_bind_login")
        self.assertEqual(res.error_code, "7")

    def test_sms_timeout_reported(self):
        res, _t = self._run({
            "message": "error",
            "data": {"error_code": 2100, "is_register_for_verify": "true",
                     "email_code_key": "freshkey"},
        }, phone=_Phone(code=""))
        self.assertFalse(res.ok)
        self.assertEqual(res.step, "phone_bind_wait_code")
        self.assertEqual(res.error, "no_sms_code")


if __name__ == "__main__":
    unittest.main()


class TestBindMobileFallback(unittest.TestCase):
    def test_bind_v1_payload(self):
        t = _Transport()
        PassportAPI(t).bind_mobile("+48 123456789", "654321",
                                   phone_number_source=6)
        _m, path, kw = t.calls[-1]
        self.assertIn("/passport/mobile/bind/v1/", path)
        self.assertEqual(kw["sign_mode"], "register")
        d = kw["data"]
        self.assertEqual(d["mobile"], _mix("+48 123456789"))
        self.assertEqual(d["code"], _mix("654321"))
        self.assertEqual(d["unbind_exist"], _mix("0"))
        self.assertEqual(d["phone_number_source"], "6")
        self.assertEqual(d["mix_mode"], "1")
