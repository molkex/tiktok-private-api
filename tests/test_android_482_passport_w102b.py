"""Tests for the Android 48.2.4 native passport wire (W102-B live fix).

* ``send_email_code`` and the signup helpers must send the 48.2.4 query params
  (``passport-sdk-version=1``, ``support_webview=1``, ``reg_store_region``,
  ``user_selected_region``) and headers (``x-tt-bypass-dp: 1``,
  ``passport-sdk-settings/sign: x-tt-token``); without them TikTok answers
  ``message=error`` / ``error_code=6``.
* Older Android builds keep the legacy wire unchanged.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from tiktokflow.android.device import Device
from tiktokflow.api.passport import PassportAPI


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
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.device = SimpleNamespace(
            uses_live_483_wire=False,
            app_version="48.2.4",
            region="PL",
            store_country_code="PL",
            passport_csrf_token="",
            update_session=lambda *a, **k: None,
        )

    def post(self, path, **kw):
        self.calls.append(("POST", path, kw))
        if kw.get("raw"):
            return _Resp({"status_code": 0})
        return {"status_code": 0}

    def get(self, path, **kw):
        self.calls.append(("GET", path, kw))
        return _Resp({"status_code": 0})


def _android(version: str = "48.2.4") -> Device:
    return Device(app_version=version, region="PL", device_type="Pixel 4")


def test_device_common_params_add_482_passport_fields() -> None:
    params = _android().common_params()
    assert params["passport-sdk-version"] == "1"
    assert params["support_webview"] == "1"
    assert params["reg_store_region"] == "pl"
    assert params["user_selected_region"] == "0"
    legacy = _android("48.0.4").common_params()
    assert "support_webview" not in legacy
    assert "passport-sdk-version" not in legacy
    assert "reg_store_region" not in legacy


def test_send_email_code_482_headers_and_region_params() -> None:
    t = _Transport()
    PassportAPI(t).send_email_code(
        "a@b.test", scene="register", auto_captcha=False,
        reg_store_region="PL", user_selected_region=0,
    )
    _m, path, kw = t.calls[-1]
    assert "/passport/email/send_code/" in path
    assert kw["skip_app_id"] is False
    assert kw["sign_mode"] == "register"
    assert kw["params"] == {"reg_store_region": "pl", "user_selected_region": "0"}
    assert kw["headers"]["x-tt-bypass-dp"] == "1"
    assert kw["headers"]["passport-sdk-settings"] == "x-tt-token"
    assert kw["headers"]["passport-sdk-sign"] == "x-tt-token"


def test_email_code_login_and_register_verify_login_get_482_headers() -> None:
    t = _Transport()
    api = PassportAPI(t)
    api.email_code_login("a@b.test", "123456", type_=3433, scene=0)
    _m, path, kw = t.calls[-1]
    assert "/passport/app/email/code_login/" in path
    assert kw["headers"]["x-tt-bypass-dp"] == "1"
    assert kw["headers"]["passport-sdk-settings"] == "x-tt-token"
    api.register_verify_login(
        "a@b.test", "key1", birthday="2000-12-22", reg_store_region="pl",
        user_selected_region="0",
    )
    _m, path, kw = t.calls[-1]
    assert "/passport/email/register_verify_login/" in path
    assert kw["headers"]["x-tt-bypass-dp"] == "1"
    assert kw["params"]["reg_store_region"] == "pl"


def test_verify_age_and_record_consent_get_482_headers() -> None:
    t = _Transport()
    api = PassportAPI(t)
    api.verify_age("2000-12-22", reg_store_region="pl", user_selected_region=0)
    _m, path, kw = t.calls[-1]
    assert "/aweme/v3/verification/age/" in path
    assert kw["headers"]["x-tt-bypass-dp"] == "1"
    assert kw["params"]["reg_store_region"] == "pl"
    api.record_consent()
    _m, path, kw = t.calls[-1]
    assert "/consent/api/record/create/v2" in path
    assert kw["headers"]["x-tt-bypass-dp"] == "1"
    assert "x-ss-stub" in kw["headers"]


def test_legacy_android_does_not_get_482_headers() -> None:
    t = _Transport()
    t.device.app_version = "48.0.4"
    PassportAPI(t).send_email_code("a@b.test", scene="register", auto_captcha=False)
    _m, _path, kw = t.calls[-1]
    assert "headers" not in kw


