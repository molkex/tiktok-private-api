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


if __name__ == "__main__":
    unittest.main()
