"""Unit tests for Android production readiness: webcast routing, async client parity, and register_device."""
from __future__ import annotations

import socket
import unittest
from unittest.mock import AsyncMock, MagicMock

from tiktokflow.android import AndroidClient, Device
from tiktokflow.android.async_client import AsyncAndroidClient
from tiktokflow.android.register import register_device
from tiktokflow.api import AsyncEnrollment, AsyncLiveAPI, LiveAPI, sticky_write_async
from tiktokflow.core.region import IDC_DOMAIN_SELECTION
from tiktokflow.core.telemetry import DomainSelection


class TestWebcastHostsAndLiveAPI(unittest.TestCase):
    def test_idc_domain_selection_uses_live_webcast_hosts(self) -> None:
        for idc, urls in IDC_DOMAIN_SELECTION.items():
            wc = urls["webcast"]
            self.assertTrue(wc.startswith("https://webcast"), f"{idc} webcast={wc!r}")
            self.assertTrue(
                "-c-" in wc or "webcast-va." in wc,
                f"{idc} still points to dead non-c webcast host: {wc!r}",
            )

    def test_live_api_routes_through_regional_webcast_host(self) -> None:
        transport = MagicMock()
        transport.device = Device()
        transport.device.domain_selection = DomainSelection(
            webcast="https://webcast16-normal-c-useast1a.tiktokv.com"
        )
        api = LiveAPI(transport)

        api.recommend(count=5)
        self.assertEqual(
            transport.get.call_args.args[0],
            "https://webcast16-normal-c-useast1a.tiktokv.com/webcast/feed/",
        )

        api.check_alive(["111", "222"])
        self.assertEqual(
            transport.get.call_args.args[0],
            "https://webcast16-normal-c-useast1a.tiktokv.com/webcast/room/check_alive/",
        )
        self.assertEqual(transport.get.call_args.kwargs["params"], {"room_ids": "111,222"})

        api.gift_list(room_id="111")
        self.assertEqual(
            transport.get.call_args.args[0],
            "https://webcast16-normal-c-useast1a.tiktokv.com/webcast/gift/list/",
        )

        api.room_info("111")
        self.assertEqual(
            transport.get.call_args.args[0],
            "https://webcast16-normal-c-useast1a.tiktokv.com/webcast/room/info/",
        )

        api.room_enter("111")
        self.assertEqual(
            transport.post.call_args.args[0],
            "https://webcast16-normal-c-useast1a.tiktokv.com/webcast/room/enter/",
        )

        api.comment_send("111", "hi")
        self.assertEqual(
            transport.post.call_args.args[0],
            "https://webcast16-normal-c-useast1a.tiktokv.com/webcast/room/chat/",
        )

        api.like("111", count=2)
        self.assertEqual(
            transport.post.call_args.args[0],
            "https://webcast16-normal-c-useast1a.tiktokv.com/webcast/room/like/",
        )


class TestAsyncLiveAndClientParity(unittest.IsolatedAsyncioTestCase):
    async def test_async_live_api_routes_through_webcast_host(self) -> None:
        transport = MagicMock()
        transport.device = Device()
        transport.device.domain_selection = DomainSelection(
            webcast="https://webcast19-normal-c-alisg.tiktokv.com"
        )
        transport.get = AsyncMock(return_value={"status_code": 0})
        transport.post = AsyncMock(return_value={"status_code": 0})

        api = AsyncLiveAPI(transport)
        await api.recommend(count=4)
        self.assertEqual(
            transport.get.call_args.args[0],
            "https://webcast19-normal-c-alisg.tiktokv.com/webcast/feed/",
        )
        await api.check_alive("999")
        self.assertEqual(
            transport.get.call_args.args[0],
            "https://webcast19-normal-c-alisg.tiktokv.com/webcast/room/check_alive/",
        )
        await api.gift_list()
        self.assertEqual(
            transport.get.call_args.args[0],
            "https://webcast19-normal-c-alisg.tiktokv.com/webcast/gift/list/",
        )

    def test_android_sync_and_async_client_parity(self) -> None:
        signer = MagicMock()
        dev = Device(region="US", language="en")
        sync_c = AndroidClient(dev, signer=signer)
        async_c = AsyncAndroidClient(dev, signer=signer)

        self.assertTrue(hasattr(sync_c, "effect"))
        for attr in (
            "effect",
            "enroll",
            "write_sticky",
            "register_sms",
            "send_sms_code",
            "setup_totp",
            "confirm_totp",
            "set_username",
        ):
            self.assertTrue(hasattr(async_c, attr), f"AsyncAndroidClient missing {attr}")
        sync_c.close()

    async def test_async_enrollment_and_sticky_write_async(self) -> None:
        transport = MagicMock()
        transport.device = Device(device_id="1234567890", install_id="0987654321")
        mssdk = MagicMock()
        mssdk.get_seed = AsyncMock(return_value=b"seed")
        mssdk.dyn_task = AsyncMock(return_value=b"task")
        mssdk.dyn_report = AsyncMock(return_value=b"rep")
        mssdk.get_token = AsyncMock(return_value=b"tok")
        mssdk.ri_report = AsyncMock(return_value=b"ri")
        mssdk.get_dctoken = AsyncMock(return_value=b"dc")
        mssdk.dc_at = AsyncMock(return_value={"status_code": 0})

        rep = await AsyncEnrollment(transport, mssdk).run(include_dc=True)
        self.assertTrue(rep.ready)
        self.assertTrue(rep.dc_at_ok)

        calls = {"n": 0, "reenroll": 0}

        async def _action():
            calls["n"] += 1
            return {"status_code": 0}

        async def _verify():
            return calls["n"] >= 2

        async def _reenroll():
            calls["reenroll"] += 1

        async def _noop_sleep(_t: float) -> None:
            return None

        res = await sticky_write_async(
            _action, _verify, attempts=3, reenroll=_reenroll, sleep=_noop_sleep
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.verified)
        self.assertEqual(res.attempts, 2)
        self.assertEqual(calls["reenroll"], 1)

    def test_android_register_device_accepts_positional_and_keyword_device(self) -> None:
        signer = MagicMock()
        signer.register.return_value = (b"enc", {"X-Argus": "a", "X-Gorgon": "g"}, 1700000000)

        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "device_id_str": "7711223344556677889",
            "install_id_str": "7711223344556677890",
            "device_token": "dtok",
        }
        resp.headers = MagicMock()
        resp.headers.get_list.return_value = []

        http_client = MagicMock()
        http_client.post.return_value = resp

        d1 = register_device(Device(region="US", language="en"), signer=signer, client=http_client)
        self.assertEqual(d1.device_id, "7711223344556677889")

        d2 = register_device(device=Device(region="US", language="en"), signer=signer, client=http_client)
        self.assertEqual(d2.device_id, "7711223344556677889")


if __name__ == "__main__":
    unittest.main()
