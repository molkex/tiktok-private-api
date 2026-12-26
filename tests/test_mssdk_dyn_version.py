"""Tests for MSSDK selector dyn_version/k propagation (Android 48.x f26)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tiktokflow.android.device import Device
from tiktokflow.api.mssdk import _apply_seed_response
from tiktokflow.core.telemetry import MSSDKState
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner


class _FakeResp:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def post(self, url: str, json: dict | None = None, **kwargs) -> _FakeResp:
        self.calls.append({"url": url, "json": json})
        return _FakeResp({"headers": {"X-Argus": "tok"}, "ts": 1797868620})

    async def post_async(self, url: str, json: dict | None = None, **kwargs) -> _FakeResp:
        return self.post(url, json=json, **kwargs)


class _AsyncFakeClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def post(self, url: str, json: dict | None = None, **kwargs) -> _FakeResp:
        self.calls.append({"url": url, "json": json})
        return _FakeResp({"headers": {"X-Argus": "tok"}, "ts": 1797868620})


def test_mssdk_state_dyn_version_field_and_helper():
    st = MSSDKState()
    assert st.dyn_version is None
    assert st.to_dict()["dyn_version"] is None
    st.set_dyn_version(6)
    assert st.dyn_version == 6 and st.k == 6
    assert st.to_dict()["dyn_version"] == 6
    st.k = 2
    assert st.dyn_version == 2
    st.set_dyn_version(None)
    assert st.dyn_version is None
    for bad in (0, 9, True, "6", 1.5):
        with pytest.raises(ValueError):
            st.set_dyn_version(bad)  # type: ignore[arg-type]


def test_device_dyn_version_property_and_setter():
    dev = Device(app_version="48.2.4", device_type="Pixel 4", region="US")
    assert dev.dyn_version is None
    dev.set_dyn_version(7)
    assert dev.dyn_version == 7
    assert dev.mssdk is not None and dev.mssdk.to_dict()["dyn_version"] == 7
    with pytest.raises(ValueError):
        dev.set_dyn_version(0)
    dev.set_dyn_version(None)
    assert dev.dyn_version is None

    dev2 = Device(
        app_version="48.2.4",
        device_type="Pixel 4",
        region="US",
        mssdk={"dyn_version": 4},
    )
    assert dev2.dyn_version == 4
    assert dev2.mssdk is not None and dev2.mssdk.dyn_version == 4


def test_seed_response_sets_dyn_version_only_in_range():
    dev = Device(app_version="48.2.4", device_type="Pixel 4", region="US")
    _apply_seed_response(dev, {"data": {"dynamic_seed": "seed-1", "dynamic_version": 6}})
    assert dev.mssdk is not None
    assert dev.mssdk.dynamic_version == 6
    assert dev.mssdk.dyn_version == 6
    assert dev.dyn_version == 6

    # Out-of-range legacy dynamic_version (12) is kept in dynamic_version but
    # is not forwarded as selector k.
    dev2 = Device(app_version="48.2.4", device_type="Pixel 4", region="US")
    _apply_seed_response(dev2, {"data": {"dynamic_seed": "seed-2", "dynamic_version": 12}})
    assert dev2.mssdk is not None
    assert dev2.mssdk.dynamic_version == 12
    assert dev2.mssdk.dyn_version is None

    # Explicit dyn_version key in seed payload wins.
    dev3 = Device(app_version="48.2.4", device_type="Pixel 4", region="US")
    _apply_seed_response(dev3, {"data": {"dynamic_seed": "seed-3", "dyn_version": 8}})
    assert dev3.mssdk is not None
    assert dev3.mssdk.dyn_version == 8


def test_seed_response_live_482_field2_byte_is_f26_tag_not_raw_k():
    """W102-B2: live 48.2.4 get_seed field 2 byte is f26 tag 2*k -> k=tag//2."""
    dev = Device(app_version="48.2.4", device_type="Pixel 4", region="PL")
    _apply_seed_response(
        dev,
        {"data": {
            "dyn_seed": "MDGj" + "A" * 128,
            "dynamic_seed": "MDGj" + "A" * 128,
            "f24_blob": "MDGj" + "A" * 128,
            "_plain_hex": (b"\x0a\x84\x01" + b"MDGj" + b"A" * 128 + bytes.fromhex("12030a010e")).hex(),
        }},
    )
    assert dev.mssdk is not None
    assert dev.mssdk.dynamic_seed.startswith("MDGj")
    assert dev.mssdk.dynamic_version == 7  # tag 14 -> k=7
    assert dev.mssdk.dyn_version == 7
    assert dev.dyn_version == 7

    # tag 10 -> k=5 (the common 48.2.4 passport-valid selector)
    dev_5 = Device(app_version="48.2.4", device_type="Pixel 4", region="PL")
    _apply_seed_response(
        dev_5,
        {"data": {
            "dyn_seed": "MDGn" + "A" * 128,
            "f24_blob": "MDGn" + "A" * 128,
            "_plain_hex": (b"\x0a\x84\x01" + b"MDGn" + b"A" * 128 + bytes.fromhex("12030a010a")).hex(),
        }},
    )
    assert dev_5.mssdk is not None and dev_5.mssdk.dyn_version == 5

    # explicit k from the signer payload wins when valid
    dev_direct = Device(app_version="48.2.4", device_type="Pixel 4", region="PL")
    _apply_seed_response(
        dev_direct,
        {"data": {
            "dyn_seed": "MDGn" + "A" * 128,
            "dyn_version": 3,
            "_plain_hex": (b"\x0a\x84\x01" + b"MDGn" + b"A" * 128 + bytes.fromhex("12030a010a")).hex(),
        }},
    )
    assert dev_direct.mssdk is not None and dev_direct.mssdk.dyn_version == 3

    # Even if a parser exposes the raw field-2 byte as dynamic_version (14),
    # it is out of k range [1, 8] and must not become the selector.
    dev2 = Device(app_version="48.2.4", device_type="Pixel 4", region="PL")
    _apply_seed_response(dev2, {"data": {"dynamic_seed": "seed", "dynamic_version": 14}})
    assert dev2.mssdk is not None
    assert dev2.mssdk.dynamic_version == 14
    assert dev2.mssdk.dyn_version is None

    # Explicit dyn_version/k still wins and is forwarded on /v1/sign.
    dev2.set_dyn_version(2)
    signer = RemoteSigner("https://sign.example.test", "sk_test_placeholder", timeout=2.0)
    fake = _FakeClient()
    signer._client = fake  # type: ignore[assignment]
    signer.sign(
        query_string="aid=1233", app_version="48.2.4",
        mssdk=dev2.mssdk.to_dict(), dyn_version=2,
    )
    body = fake.calls[-1]["json"]
    assert body["argus_proto"] == {"dyn_version": 2}
    assert body["mssdk"]["version"] == "v05.03.05-alpha.2-ov-android"
    assert body["mssdk"]["dyn_version"] == 2
    assert body["mssdk"]["dynamic_seed"] == "seed"


def test_remote_signer_forwards_dyn_version_and_k():
    signer = RemoteSigner("https://sign.example.test", "sk_test_placeholder", timeout=2.0)
    fake = _FakeClient()
    signer._client = fake  # type: ignore[assignment]

    hdrs, ts = signer.sign(query_string="aid=1233", app_version="48.2.4", dyn_version=6)
    assert hdrs == {"X-Argus": "tok"} and ts == 1797868620
    body = fake.calls[-1]["json"]
    assert body["argus_proto"] == {"dyn_version": 6}

    signer.sign(query_string="aid=1233", app_version="48.2.4", k=2, argus_proto={"id3": 4})
    body = fake.calls[-1]["json"]
    assert body["argus_proto"] == {"id3": 4, "dyn_version": 2}

    # dyn_version wins over k if both are given
    signer.sign(query_string="aid=1233", app_version="48.2.4", dyn_version=4, k=2)
    body = fake.calls[-1]["json"]
    assert body["argus_proto"]["dyn_version"] == 4

    with pytest.raises(ValueError):
        signer.sign(query_string="aid=1233", app_version="48.2.4", dyn_version=9)


def test_async_remote_signer_forwards_dyn_version():
    signer = AsyncRemoteSigner("https://sign.example.test", "sk_test_placeholder", timeout=2.0)
    fake = _AsyncFakeClient()
    signer._client = fake  # type: ignore[assignment]
    hdrs, ts = asyncio.run(
        signer.sign(query_string="aid=1233", app_version="48.2.4", dyn_version=7)
    )
    assert hdrs == {"X-Argus": "tok"} and ts == 1797868620
    assert fake.calls[-1]["json"]["argus_proto"] == {"dyn_version": 7}
