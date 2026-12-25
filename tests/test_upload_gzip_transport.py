"""Offline tests for opt-in gzip form-body transport support (upload gzip_body=True)."""
from __future__ import annotations

import gzip
import unittest
from unittest.mock import patch

import httpx

from tiktokflow.android.device import Device
from tiktokflow.ios.async_transport import AsyncIOSTransport
from tiktokflow.ios.device import IOSDevice
from tiktokflow.ios.transport import IOSTransport
from tiktokflow.transport.async_base import AsyncMobileTransport


class _RecordingSigner:
    def __init__(self) -> None:
        self.bodies: list[bytes | None] = []

    def sign(self, **kw):
        self.bodies.append(kw.get("body"))
        return {"X-Gorgon": "g1", "x-ss-stub": "STUB"}, 1700000000


class _FakeResp:
    status_code = 200
    content = b'{"status_code": 0}'
    headers: dict[str, str] = {}


class _FakeSyncSession:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def post(self, url, headers=None, content=None, timeout=None):
        self.calls.append({"url": url, "headers": dict(headers or {}), "content": content})
        return _FakeResp()


class _FakeAsyncSession:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def request(self, method, url, headers=None, content=None, timeout=None):
        self.calls.append({
            "method": method, "url": url, "headers": dict(headers or {}), "content": content,
        })
        return _FakeResp()


def _header(headers: dict[str, str], name: str) -> str:
    for k, v in headers.items():
        if k.lower() == name.lower():
            return v
    raise AssertionError(f"missing header {name}: {headers!r}")


class TestGzipBodyTransport(unittest.TestCase):
    def test_sync_ios_write_gzip_body_signs_plain_and_sends_gzip(self) -> None:
        signer = _RecordingSigner()
        transport = IOSTransport(IOSDevice(region="US"), signer=signer)
        session = _FakeSyncSession()
        with patch.object(transport, "_get_cffi_session", return_value=session):
            res = transport.post(
                "/aweme/v1/create/aweme/", data={"a": "b", "c": "d"},
                write=True, full_sign=True, gzip_body=True,
            )
        self.assertEqual(res["status_code"], 0)
        self.assertEqual(signer.bodies, [b"a=b&c=d"])
        self.assertEqual(len(session.calls), 1)
        call = session.calls[0]
        self.assertEqual(call["content"], gzip.compress(b"a=b&c=d"))
        self.assertEqual(_header(call["headers"], "Content-Encoding"), "gzip")
        self.assertEqual(_header(call["headers"], "x-bd-content-encoding"), "gzip")
        self.assertEqual(
            _header(call["headers"], "Content-Type"),
            "application/x-www-form-urlencoded; charset=UTF-8",
        )

    def test_sync_default_without_gzip_body_is_unchanged(self) -> None:
        signer = _RecordingSigner()
        transport = IOSTransport(IOSDevice(region="US"), signer=signer)
        session = _FakeSyncSession()
        with patch.object(transport, "_get_cffi_session", return_value=session):
            transport.post("/aweme/v1/create/aweme/", data={"a": "b"}, write=True, full_sign=True)
        call = session.calls[0]
        self.assertEqual(call["content"], b"a=b")
        with self.assertRaises(AssertionError):
            _header(call["headers"], "Content-Encoding")


class TestAsyncGzipBodyTransport(unittest.IsolatedAsyncioTestCase):
    async def test_async_android_gzip_body_signs_plain_and_sends_gzip(self) -> None:
        signer = _RecordingSigner()
        captured: list[httpx.Request] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={"status_code": 0})

        client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        transport = AsyncMobileTransport(Device(region="US"), signer=signer, client=client)
        try:
            res = await transport.post(
                "/aweme/v1/create/aweme/", data={"a": "b", "c": "d"},
                write=True, full_sign=True, gzip_body=True,
            )
        finally:
            await transport.close()
        self.assertEqual(res["status_code"], 0)
        self.assertEqual(signer.bodies, [b"a=b&c=d"])
        req = captured[0]
        self.assertEqual(req.content, gzip.compress(b"a=b&c=d"))
        self.assertEqual(req.headers.get("content-encoding"), "gzip")
        self.assertEqual(req.headers.get("x-bd-content-encoding"), "gzip")
        self.assertEqual(
            req.headers.get("content-type"),
            "application/x-www-form-urlencoded; charset=UTF-8",
        )

    async def test_async_ios_gzip_body_signs_plain_and_sends_gzip(self) -> None:
        signer = _RecordingSigner()
        transport = AsyncIOSTransport(IOSDevice(region="US"), signer=signer)
        session = _FakeAsyncSession()
        with patch.object(transport, "_get_session", return_value=session):
            res = await transport.post(
                "/aweme/v1/create/aweme/", data={"a": "b", "c": "d"},
                write=True, full_sign=True, gzip_body=True,
            )
        self.assertEqual(res["status_code"], 0)
        self.assertEqual(signer.bodies, [b"a=b&c=d"])
        call = session.calls[0]
        self.assertEqual(call["content"], gzip.compress(b"a=b&c=d"))
        self.assertEqual(_header(call["headers"], "Content-Encoding"), "gzip")
        self.assertEqual(_header(call["headers"], "x-bd-content-encoding"), "gzip")
        self.assertEqual(
            _header(call["headers"], "Content-Type"),
            "application/x-www-form-urlencoded; charset=UTF-8",
        )


if __name__ == "__main__":
    unittest.main()
