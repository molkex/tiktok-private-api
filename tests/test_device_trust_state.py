"""Offline tests for device-trust state after /device_register.

device_register?SdkToken=all&GetSeed=all returns device_token plus the MSSDK
seed/token and tt* cookies.  It does NOT issue dsign guard material
(dtoken_sign / ts_sign / opti_ut / bd_client_key): those come from the separate
dsign path, so they must stay empty here instead of being faked.
"""
from __future__ import annotations

import unittest

import httpx

from tiktokflow.android.device import Device
from tiktokflow.android.register import (
    _parse_register_response,
    parse_all_cookies,
    persist_register_cookies,
)


def _response(payload, *, status_code=200, cookies=()):
    headers = [("content-type", "application/json")]
    headers.extend(("set-cookie", c) for c in cookies)
    return httpx.Response(
        status_code,
        json=payload,
        headers=headers,
    )


class TestDeviceTrustState(unittest.TestCase):
    def _device(self):
        return Device(
            device_type="SM-S928B",
            device_brand="samsung",
            os_version="14",
            os_api="34",
        )

    def test_register_persists_device_token_mssdk_and_ttreq(self):
        device = self._device()
        device.mssdk.dynamic_seed = "keep_seed"
        resp = _response(
            {
                "device_id": 7412345678901234567,
                "device_id_str": "7412345678901234567",
                "install_id": 7498765432109876543,
                "install_id_str": "7498765432109876543",
                "device_token": "dtok_abc123",
                "mssdk": {
                    "version": "2.4.2",
                    "default_version": "2.4.2",
                    "dynamic_seed": "",  # blank must not clobber existing seed
                    "dynamic_version": "4",
                    "token": "mssdk_tok_1",
                    "lanusk": "lan_1",
                    "report_string": "rs_1",
                },
            },
            cookies=["ttreq=req_xyz; Path=/; HttpOnly"],
        )

        out = _parse_register_response(resp, device)

        self.assertIs(out, device)
        self.assertEqual(device.device_token, "dtok_abc123")
        self.assertTrue(device._registered)
        self.assertEqual(device.ttreq, "req_xyz")
        self.assertEqual(device.mssdk.version, "2.4.2")
        self.assertEqual(device.mssdk.default_version, "2.4.2")
        self.assertEqual(device.mssdk.dynamic_seed, "keep_seed")
        self.assertEqual(device.mssdk.token, "mssdk_tok_1")
        self.assertEqual(device.mssdk.lanusk, "lan_1")
        self.assertEqual(device.mssdk.report_string, "rs_1")

    def test_register_does_not_fake_dsign_guard_material(self):
        device = self._device()
        resp = _response({
            "device_id": 7412345678901234567,
            "install_id": 7498765432109876543,
            "device_token": "dtok_abc123",
        })

        _parse_register_response(resp, device)

        self.assertEqual(device.dtoken_sign, "")
        self.assertEqual(device.ts_sign, "")
        self.assertEqual(device.opti_ut, "")
        self.assertEqual(device.bd_client_key, "")

    def test_persist_register_cookies_maps_known_attrs(self):
        device = self._device()
        resp = _response(
            {"ok": True},
            cookies=[
                "ttreq=req_1; Path=/",
                "ttwid=ttwid_1; Path=/",
                "odin_tt=odin_1; Path=/",
                "sessionid=sess_1; Path=/",
                "sid_guard=sg_1; Path=/",
                "unknown_cookie=ignored; Path=/",
            ],
        )

        cookies = persist_register_cookies(resp, device)

        self.assertEqual(cookies["ttreq"], "req_1")
        self.assertEqual(cookies["sessionid"], "sess_1")
        self.assertEqual(device.ttreq, "req_1")
        self.assertEqual(device.ttwid, "ttwid_1")
        self.assertEqual(device.odin_tt, "odin_1")
        self.assertEqual(device.session_id, "sess_1")
        self.assertEqual(device.sid_guard, "sg_1")
        # Unknown cookies are returned in the raw map but never set on Device.
        self.assertEqual(cookies["unknown_cookie"], "ignored")
        self.assertFalse(hasattr(device, "unknown_cookie"))

    def test_parse_all_cookies_keeps_equals_in_value(self):
        resp = _response(
            {"ok": True},
            cookies=["ttreq=a=b=c; Path=/", "ttwid=x; Path=/"],
        )
        cookies = parse_all_cookies(resp)
        self.assertEqual(cookies["ttreq"], "a=b=c")
        self.assertEqual(cookies["ttwid"], "x")

    def test_register_http_error_raises_without_mutation(self):
        device = self._device()
        original_id = device.device_id
        resp = _response({"message": "error"}, status_code=500)
        with self.assertRaises(RuntimeError):
            _parse_register_response(resp, device)
        self.assertEqual(device.device_id, original_id)
        self.assertEqual(device.device_token, "")


if __name__ == "__main__":
    unittest.main()
