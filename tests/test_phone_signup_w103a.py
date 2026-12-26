"""Tests for W103-A: Android 48.2.4 phone wire + direct phone signup flow.

* ``send_sms_code`` / ``send_phone_bind_code`` on the Android 48.2.4 wire
  must keep aid/app_name (``skip_app_id=False``) and carry the signup headers
  (``x-tt-bypass-dp: 1``, ``passport-sdk-settings/sign: x-tt-token``), like
  ``send_email_code`` (W99-A/W102-B). Older builds / iOS stay unchanged.
* ``register_phone_account_48`` orchestrates send_sms_code(scene=register,
  type=24) -> wait SMS code -> mobile_register -> standing probe.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from tiktokflow.api.async_endpoints import AsyncPassportAPI
from tiktokflow.api.passport import PassportAPI, _mix
from tiktokflow.api.registration import register_phone_account_48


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
    def __init__(self, responses: dict[str, dict] | None = None, *, app_version: str = "48.2.4",
                 device_platform: str = "android"):
        self.calls: list[tuple[str, str, dict]] = []
        self._responses = responses or {}
        self.device = SimpleNamespace(
            uses_live_483_wire=False,
            app_version=app_version,
            device_platform=device_platform,
            bundle_id="",
            ios_version="",
            region="PL",
            store_country_code="PL",
            store_idc="no1a",
            passport_csrf_token="csrf",
            session_id="",
            user_id="",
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


class _AsyncTransport(_Transport):
    async def post(self, path, **kw):  # type: ignore[override]
        return super().post(path, **kw)


def _body_fields(kw: dict) -> dict:
    return dict(kw.get("data") or {})


def test_android_482_send_sms_code_headers_and_skip_app_id() -> None:
    t = _Transport()
    api = PassportAPI(t)
    api.send_sms_code("+44 7700900123", scene="register", auto_captcha=False)
    assert len(t.calls) == 1
    _m, path, kw = t.calls[0]
    assert path.endswith("/passport/mobile/send_code/v1/")
    body = _body_fields(kw)
    assert body["mobile"] == _mix("+44 7700900123")
    assert body["type"] == _mix("24")
    assert body["check_register"] == "1"
    assert kw["skip_app_id"] is False
    assert kw["headers"]["x-tt-bypass-dp"] == "1"
    assert kw["headers"]["passport-sdk-settings"] == "x-tt-token"
    assert kw["headers"]["x-tt-passport-csrf-token"] == "csrf"


def test_android_482_send_phone_bind_code_headers_and_skip_app_id() -> None:
    t = _Transport()
    api = PassportAPI(t)
    api.send_phone_bind_code("+44 7700900123", reg_store_region="pl", user_selected_region=0)
    _m, path, kw = t.calls[0]
    assert path.endswith("/passport/mobile/send_code/v1/")
    body = _body_fields(kw)
    assert body["type"] == _mix("42") == "3137"
    assert body["unbind_exist"] == _mix("0") == "35"
    assert kw["skip_app_id"] is False
    assert kw["headers"]["x-tt-bypass-dp"] == "1"
    assert kw["params"] == {"reg_store_region": "pl", "user_selected_region": "0"}


def test_old_android_and_ios_keep_legacy_wire() -> None:
    for ver, plat in (("48.0.4", "android"), ("48.3.0", "ios")):
        t = _Transport(app_version=ver, device_platform=plat)
        api = PassportAPI(t)
        api.send_sms_code("+44 7700900123", scene="register", auto_captcha=False)
        _m, _p, kw = t.calls[0]
        assert "skip_app_id" not in kw
        assert "headers" not in kw
        t2 = _Transport(app_version=ver, device_platform=plat)
        PassportAPI(t2).send_phone_bind_code("+44 7700900123")
        _m, _p, kw2 = t2.calls[0]
        assert "skip_app_id" not in kw2
        assert "headers" not in kw2


def test_async_send_sms_code_android_482_wire() -> None:
    t = _AsyncTransport()
    api = AsyncPassportAPI(t)
    asyncio.run(api.send_sms_code("+44 7700900123", scene="register", auto_captcha=False))
    _m, path, kw = t.calls[0]
    assert path.endswith("/passport/mobile/send_code/v1/")
    assert kw["skip_app_id"] is False
    assert kw["headers"]["x-tt-bypass-dp"] == "1"


class _Phone:
    def __init__(self, number="+44 7700900123", code="123456"):
        self._number = number
        self._code = code
        self.waited = 0.0

    def number(self):
        return self._number

    def wait_code(self, timeout=0):
        self.waited = timeout
        return self._code


def test_register_phone_account_48_success() -> None:
    t = _Transport(responses={
        "/passport/mobile/send_code/v1/": {"status_code": 0, "message": "success"},
        "/passport/mobile/register/": {"message": "success", "data": {
            "session_key": "s" * 32, "user_id": "7000000000000000001"}},
    })
    client = SimpleNamespace(passport=PassportAPI(t), device=t.device)
    phone = _Phone()
    result = register_phone_account_48(client, sms_provider=phone, password="pw", check_suspension=False)
    assert result.ok and result.step == "done" and not result.error
    paths = [c[1].rsplit("/passport/", 1)[1] for c in t.calls]
    assert paths == ["mobile/send_code/v1/", "mobile/register/"]
    reg = t.calls[1][2]
    body = _body_fields(reg)
    assert body["mobile"] == _mix("+44 7700900123")
    assert body["code"] == _mix("123456")
    assert body["password"] == _mix("pw")
    assert body["mix_mode"] == "1" and body["fixed_mix_mode"] == "1"
    assert reg["skip_app_id"] is False
    assert phone.waited == 180.0


def test_register_phone_account_48_error_7_and_no_code() -> None:
    t = _Transport(responses={
        "/passport/mobile/send_code/v1/": {"message": "error", "data": {
            "error_code": 7, "description": "Maximum number of attempts reached. Try again later."}},
    })
    client = SimpleNamespace(passport=PassportAPI(t), device=t.device)
    result = register_phone_account_48(client, sms_provider=_Phone(), check_suspension=False)
    assert not result.ok and result.step == "send_sms_code"
    assert result.error_code == "7" and result.error_class == "attempt_quota"
    assert len(t.calls) == 1

    t2 = _Transport(responses={"/passport/mobile/send_code/v1/": {"status_code": 0}})
    client2 = SimpleNamespace(passport=PassportAPI(t2), device=t2.device)
    result2 = register_phone_account_48(client2, sms_provider=_Phone(code=""), check_suspension=False)
    assert not result2.ok and result2.step == "wait_sms_code"
    assert result2.error_class == "sms_timeout"


def test_register_phone_account_48_no_number() -> None:
    t = _Transport()
    client = SimpleNamespace(passport=PassportAPI(t), device=t.device)
    result = register_phone_account_48(client, sms_provider=_Phone(number=""), check_suspension=False)
    assert not result.ok and result.error == "no_phone_number"
    assert not t.calls
