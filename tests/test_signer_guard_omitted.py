"""Unit tests for additive guard_omitted field in /v1/sign responses."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

import httpx

from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner

SIGN_URL = "https://sign.example.com"


class TestRemoteSignerGuardOmitted(unittest.TestCase):
    def test_guard_omitted_returned_by_server(self) -> None:
        signer = RemoteSigner(SIGN_URL, "sk_test")
        signer._client = MagicMock()
        signer._client.post.return_value = httpx.Response(
            200,
            json={
                "headers": {"X-Argus": "a"},
                "ts": 1700000000,
                "guard_omitted": ["device_guard:dtoken_sign_missing", "ticket_guard:ts_sign_missing"],
            },
        )
        hdrs, ts = signer.sign(query_string="aid=1233")
        self.assertEqual(hdrs["X-Argus"], "a")
        self.assertEqual(ts, 1700000000)
        self.assertEqual(
            signer.last_guard_omitted,
            ["device_guard:dtoken_sign_missing", "ticket_guard:ts_sign_missing"],
        )

    def test_old_server_without_guard_omitted(self) -> None:
        signer = RemoteSigner(SIGN_URL, "sk_test")
        signer._client = MagicMock()
        signer._client.post.return_value = httpx.Response(
            200,
            json={"headers": {"X-Argus": "a"}, "ts": 1700000000},
        )
        hdrs, ts = signer.sign(query_string="aid=1233")
        self.assertEqual(hdrs["X-Argus"], "a")
        self.assertEqual(ts, 1700000000)
        self.assertEqual(signer.last_guard_omitted, [])

    def test_last_guard_omitted_initialized_empty(self) -> None:
        signer = RemoteSigner(SIGN_URL, "sk_test")
        self.assertEqual(signer.last_guard_omitted, [])

    def test_guard_omitted_resets_on_old_server_after_previous(self) -> None:
        signer = RemoteSigner(SIGN_URL, "sk_test")
        signer._client = MagicMock()
        signer._client.post.return_value = httpx.Response(
            200,
            json={"headers": {"X-Argus": "a"}, "ts": 1, "guard_omitted": ["x"]},
        )
        signer.sign(query_string="aid=1233")
        self.assertEqual(signer.last_guard_omitted, ["x"])
        signer._client.post.return_value = httpx.Response(
            200,
            json={"headers": {"X-Argus": "a"}, "ts": 2},
        )
        signer.sign(query_string="aid=1233")
        self.assertEqual(signer.last_guard_omitted, [])


class TestAsyncRemoteSignerGuardOmitted(unittest.IsolatedAsyncioTestCase):
    async def test_guard_omitted_returned_by_server(self) -> None:
        signer = AsyncRemoteSigner(SIGN_URL, "sk_test")
        signer._client = MagicMock()
        signer._client.post = AsyncMock(return_value=httpx.Response(
            200,
            json={
                "headers": {"X-Argus": "a"},
                "ts": 1700000000,
                "guard_omitted": ["device_guard:dtoken_sign_missing"],
            },
        ))
        hdrs, ts = await signer.sign(query_string="aid=1233")
        self.assertEqual(hdrs["X-Argus"], "a")
        self.assertEqual(ts, 1700000000)
        self.assertEqual(signer.last_guard_omitted, ["device_guard:dtoken_sign_missing"])

    async def test_old_server_without_guard_omitted(self) -> None:
        signer = AsyncRemoteSigner(SIGN_URL, "sk_test")
        signer._client = MagicMock()
        signer._client.post = AsyncMock(return_value=httpx.Response(
            200,
            json={"headers": {"X-Argus": "a"}, "ts": 1700000000},
        ))
        hdrs, ts = await signer.sign(query_string="aid=1233")
        self.assertEqual(hdrs["X-Argus"], "a")
        self.assertEqual(ts, 1700000000)
        self.assertEqual(signer.last_guard_omitted, [])

    async def test_last_guard_omitted_initialized_empty(self) -> None:
        signer = AsyncRemoteSigner(SIGN_URL, "sk_test")
        self.assertEqual(signer.last_guard_omitted, [])


if __name__ == "__main__":
    unittest.main()
