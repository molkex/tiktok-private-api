"""Tests for Android 48.x ``/service/2/dsign/`` device-guard bootstrap."""
from __future__ import annotations

import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

from tiktokflow.android.device import Device
from tiktokflow.android.dsign import (
    build_dsign_payload,
    parse_dsign_response,
    refresh_device_guard,
    resolve_dsign_url,
)
from tiktokflow.android.register import resolve_register_url


class _Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {"message": "error"}
        self.headers = headers or {}
        self.content = json.dumps(self._body).encode()

    def json(self):
        return self._body


class _FakeSigner:
    def __init__(self):
        self.sign_kwargs = None

    def ttencrypt(self, data: bytes) -> bytes:
        return b"ENC:" + data

    def sign(self, **kwargs):
        self.sign_kwargs = kwargs
        return {"x-argus": "a", "x-gorgon": "g"}, 1700000000


class _FakeClient:
    def __init__(self, resp):
        self.resp = resp
        self.last = None

    def post(self, url, content=None, headers=None):
        self.last = {"url": url, "content": content, "headers": headers}
        return self.resp


def _server_data(**fields) -> str:
    return base64.b64encode(json.dumps(fields).encode()).decode()


def test_eu_device_defaults_to_no1a_and_dsign_host() -> None:
    dev = Device(region="PL", device_type="SM-A546B")
    assert dev.domain_selection.applog == "https://log16-normal-no1a.tiktokv.eu"
    assert dev.domain_selection.mssdk == "https://mssdk16-normal-no1a.tiktokv.eu"
    assert resolve_register_url(dev) == "https://log16-normal-no1a.tiktokv.eu/service/2/device_register/"
    assert resolve_dsign_url(dev) == "https://log16-normal-no1a.tiktokv.eu/service/2/dsign/"


def test_us_device_dsign_url_follows_register_host() -> None:
    dev = Device(region="US")
    assert resolve_dsign_url(dev) == resolve_register_url(dev).replace(
        "/service/2/device_register/", "/service/2/dsign/"
    )


def test_payload_matches_genuine_48_2_4_shape() -> None:
    dev = Device(region="PL", device_type="SM-A546B", os_version="15")
    obj = build_dsign_payload(dev)
    assert set(obj) == {
        "device_id", "install_id", "aid", "app_version", "model", "os",
        "openudid", "google_aid", "properties_version", "device_properties",
    }
    assert obj["os"] == "Android"
    assert obj["properties_version"] == "android-1.0"
    assert obj["model"] == dev.device_type
    props = obj["device_properties"]
    assert set(props) == {
        "device_model", "device_manufacturer", "disk_size",
        "memory_size", "resolution",
    }
    assert props["device_model"] == hashlib.sha256(dev.device_type.encode()).hexdigest()
    w, _, h = dev.resolution.partition("x")
    assert props["resolution"] == hashlib.sha256(f"{h}x{w}".encode()).hexdigest()
    assert all(len(v) == 64 for v in props.values())


def test_parse_rejects_http_200_error_body() -> None:
    ok, parsed = parse_dsign_response(_Resp(200, {"message": "error"}))
    assert ok is False
    assert parsed == {}


def test_refresh_applies_guard_state_and_sends_genuine_headers() -> None:
    dev = Device(region="PL", device_type="SM-A546B", os_version="15")
    sd = _server_data(device_token="tok" * 10, dtoken_sign="sig" * 10)
    client = _FakeClient(_Resp(200, {"message": "success"}, {"tt-device-guard-server-data": sd}))
    signer = _FakeSigner()

    res = refresh_device_guard(dev, signer=signer, client=client)

    assert res["ok"] is True
    assert dev.device_token == "tok" * 10
    assert dev.dtoken_sign == "sig" * 10
    assert len(dev.guard_priv_d) == 64
    assert "key" not in res and "device_token" not in res

    parts = urlsplit(client.last["url"])
    assert parts.path == "/service/2/dsign/"
    qs = parse_qs(parts.query)
    assert qs["from"] == ["normal"]
    assert qs["from_error"] == ["normal"]
    assert qs["tt_data"] == ["a"]
    assert client.last["content"].startswith(b"ENC:")
    assert json.loads(client.last["content"][4:])["model"] == "SM-A546B"

    headers = {k.lower(): v for k, v in client.last["headers"].items()}
    assert headers["content-type"] == "application/octet-stream;tt-data=a"
    assert headers["tt-device-guard-iteration-version"] == "1"
    pub = base64.b64decode(headers["tt-ticket-guard-public-key"])
    assert len(pub) == 65 and pub[0] == 0x04

    kw = signer.sign_kwargs
    assert kw["path"] == "/service/2/dsign/"
    assert kw["guard_priv_d"] == dev.guard_priv_d
    assert kw["device_id"] == dev.device_id


def test_refresh_failure_does_not_set_guard_fields() -> None:
    dev = Device(region="PL")
    client = _FakeClient(_Resp(200, {"message": "error"}))
    res = refresh_device_guard(dev, signer=_FakeSigner(), client=client)
    assert res["ok"] is False
    assert "error" in res
    assert dev.dtoken_sign == ""
    assert dev.guard_priv_d == ""


def test_refresh_skips_when_already_enrolled() -> None:
    dev = Device(region="PL", device_token="t", dtoken_sign="s")
    res = refresh_device_guard(dev, signer=_FakeSigner(), client=_FakeClient(_Resp()))
    assert res["status"] == "skipped"
