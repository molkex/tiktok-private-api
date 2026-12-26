"""Tests for the live-verified 48.x signup flow fixes (W99-C).

* ``email_code_login`` answers 1011 + ``email_code_key`` for a fresh email —
  the normal signup branch, not a rejection.
* genuine 48.2.4 register calls send ``reg_store_region`` /
  ``user_selected_region`` query params derived from the device region.
"""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from tiktokflow.api.passport import PassportAPI
from tiktokflow.api.registration import register_email_account_48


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


class _PassportTransport:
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


class TestPassportRegionParams(unittest.TestCase):
    def test_send_email_code_forwards_region_params(self):
        t = _PassportTransport()
        api = PassportAPI(t)
        api.send_email_code(
            "a@b.test", scene="register", auto_captcha=False,
            reg_store_region="PL", user_selected_region=0,
        )
        _m, path, kw = t.calls[-1]
        self.assertIn("/passport/email/send_code/", path)
        self.assertEqual(kw["params"], {"reg_store_region": "pl", "user_selected_region": "0"})

    def test_send_email_code_without_region_omits_params(self):
        t = _PassportTransport()
        PassportAPI(t).send_email_code("a@b.test", scene="register", auto_captcha=False)
        _m, _path, kw = t.calls[-1]
        self.assertNotIn("params", kw)

    def test_register_verify_login_forwards_region_params(self):
        t = _PassportTransport()
        api = PassportAPI(t)
        api.register_verify_login(
            "a@b.test", "key1", birthday="2000-12-22",
            reg_store_region="gb", user_selected_region="0",
        )
        _m, path, kw = t.calls[-1]
        self.assertIn("/passport/email/register_verify_login/", path)
        self.assertEqual(kw["params"], {"reg_store_region": "gb", "user_selected_region": "0"})
        self.assertEqual(kw["sign_mode"], "register")

    def test_register_verify_login_without_region_omits_params(self):
        t = _PassportTransport()
        PassportAPI(t).register_verify_login("a@b.test", "key1", birthday="2000-12-22")
        _m, _path, kw = t.calls[-1]
        self.assertNotIn("params", kw)


class _Mailbox:
    def address(self):
        return "box@example.test"

    def wait_code(self, timeout=0):
        return "123456"


class TestSignup1011Branch(unittest.TestCase):
    def _responses(self, code_login: dict) -> dict[str, dict]:
        return {
            "/passport/email/send_code/": {"status_code": 0, "data": {"email_ticket": "t"}},
            "/passport/app/email/code_login/": code_login,
            "/aweme/v3/verification/age/": {"status_code": 0},
            "/consent/api/record/create/v2": {"status_code": 0},
            "/passport/email/register_verify_login/": {"message": "success", "status_code": 0},
        }

    def test_1011_with_key_continues_to_register(self):
        t = _PassportTransport(self._responses({
            "message": "error",
            "data": {"error_code": 1011, "description": "Konto nie istnieje",
                     "email_code_key": "key_abc"},
        }))
        client = SimpleNamespace(
            passport=PassportAPI(t), device=t.device, user=None,
        )
        result = register_email_account_48(
            client, mailbox=_Mailbox(), password="pw", pre_enroll_wait=0,
            enroll=False, check_suspension=False,
        )
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.step, "done")
        rvl = [kw for m, p, kw in t.calls if p.endswith("/register_verify_login/")]
        self.assertEqual(len(rvl), 1)
        self.assertEqual(rvl[0]["data"]["email_code_key"], "key_abc")
        self.assertEqual(rvl[0]["params"],
                         {"reg_store_region": "pl", "user_selected_region": "0"})

    def test_1011_without_key_still_fails(self):
        t = _PassportTransport(self._responses({
            "message": "error",
            "data": {"error_code": 1011, "description": "Konto nie istnieje"},
        }))
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device, user=None)
        result = register_email_account_48(
            client, mailbox=_Mailbox(), password="pw", pre_enroll_wait=0,
            enroll=False, check_suspension=False,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.step, "email_code_login")
        self.assertEqual(result.error_code, "1011")

    def test_other_error_with_key_is_not_signup_branch(self):
        t = _PassportTransport(self._responses({
            "message": "error",
            "data": {"error_code": 1703, "email_code_key": "key_abc"},
        }))
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device, user=None)
        result = register_email_account_48(
            client, mailbox=_Mailbox(), password="pw", pre_enroll_wait=0,
            enroll=False, check_suspension=False,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.step, "email_code_login")
        self.assertEqual(result.error_code, "1703")

    def test_send_code_gets_region_params(self):
        t = _PassportTransport(self._responses({
            "message": "success",
            "data": {"email_ticket": "t", "email_code_key": "k"},
        }))
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device, user=None)
        register_email_account_48(
            client, mailbox=_Mailbox(), password="pw", pre_enroll_wait=0,
            enroll=False, check_suspension=False,
        )
        send = [kw for m, p, kw in t.calls if p.endswith("/passport/email/send_code/")][0]
        self.assertEqual(send["params"],
                         {"reg_store_region": "pl", "user_selected_region": "0"})

    def test_non_iso_device_region_adds_no_params(self):
        t = _PassportTransport(self._responses({
            "message": "success",
            "data": {"email_ticket": "t", "email_code_key": "k"},
        }))
        t.device.store_country_code = "not-a-region"
        t.device.region = "not-a-region"
        client = SimpleNamespace(passport=PassportAPI(t), device=t.device, user=None)
        register_email_account_48(
            client, mailbox=_Mailbox(), password="pw", pre_enroll_wait=0,
            enroll=False, check_suspension=False,
        )
        for _m, path, kw in t.calls:
            if path.endswith("/passport/email/send_code/"):
                self.assertNotIn("params", kw)

    def test_minimal_fake_passports_without_kwargs_still_work(self):
        class _StrictPassport:
            def __init__(self):
                self.rvl: list[tuple] = []

            def send_email_code(self, email, *, scene="login", captcha=None):
                return {"status_code": 0, "data": {"email_ticket": "t"}}

            def email_code_login(self, *a, **k):
                return {"status_code": 0, "data": {"email_code_key": "key1"}}

            def verify_age(self, *a, **k):
                return {"status_code": 0}

            def record_consent(self, *a, **k):
                return {"status_code": 0}

            def register_verify_login(self, email, key, *, birthday=None, captcha=None):
                self.rvl.append((email, key, birthday))
                return {"status_code": 0}

        passport = _StrictPassport()
        device = SimpleNamespace(session_id="sid", user_id="uid", store_country_code="PL")
        client = SimpleNamespace(passport=passport, device=device, user=None)
        result = register_email_account_48(
            client, mailbox=_Mailbox(), password="pw", pre_enroll_wait=0,
            enroll=False, check_suspension=False,
        )
        self.assertTrue(result.ok, result.error)
        self.assertEqual(passport.rvl, [("box@example.test", "key1", "2000-12-22")])


if __name__ == "__main__":
    unittest.main()
