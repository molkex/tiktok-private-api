"""Tests for public-sdk RemoteSigner MSSDK builder/parser wiring (no private crypto)."""
from __future__ import annotations

import base64
import unittest
from types import SimpleNamespace

from tiktokflow.android.device import Device
from tiktokflow.api.mssdk import MSSDKAPI, _mssdk_params


class _MockSigner:
    def __init__(self) -> None:
        self.built: list[tuple[str, dict]] = []

    def build_mssdk(self, *, endpoint: str, device: dict | None = None, ts_ms: int | None = None) -> dict:
        self.built.append((endpoint, dict(device or {})))
        return {"endpoint": endpoint, "body_b64": base64.b64encode(f"ENC:{endpoint}".encode()).decode()}

    def parse_mssdk(self, *, data: bytes, endpoint: str = "auto") -> dict:
        if endpoint == "get_seed":
            return {"dynamic_seed": "dyn-seed-48", "dynamic_version": 8}
        if endpoint == "get_token":
            return {"token": "A85FIM8_test", "f16_token": "A85FIM8_test", "ttl": 400}
        if endpoint == "ri_report":
            return {"f32_token": "65d4" * 13}
        return {}


class _MockTransport:
    def __init__(self, device, signer) -> None:
        self.device = device
        self.signer = signer
        self.posts: list[tuple[str, bytes, dict | None, bool]] = []

    def post(self, url: str, *, params=None, content: bytes = b"", headers=None, bare=False, raw=False):
        self.posts.append((url, content, params, bare))
        return SimpleNamespace(status_code=200, content=b"BINARY_OK")


class TestMSSDKRemoteBuilder(unittest.TestCase):
    def test_48_sdk_ver_and_remote_build_parse(self):
        dev = Device(app_version="48.0.4", device_type="Pixel 4", region="US")
        params = _mssdk_params(dev)
        self.assertEqual(params["sdk_ver"], "v05.03.04-alpha.2-ov-android")
        self.assertEqual(params["sdk_ver_code"], "84083744")

        signer = _MockSigner()
        t = _MockTransport(dev, signer)
        api = MSSDKAPI(t)

        r_seed = api.get_seed()
        r_dyn = api.dyn_task()
        r_ri = api.ri_report()
        r_tok = api.get_token()

        self.assertEqual(r_seed["status_code"], 0)
        self.assertEqual(r_tok["status_code"], 0)
        self.assertEqual(r_ri["status_code"], 0)
        self.assertEqual(r_dyn["status_code"], 0)

        self.assertEqual(dev.mssdk.dynamic_seed, "dyn-seed-48")
        self.assertEqual(dev.mssdk.f24_blob, "dyn-seed-48")
        self.assertEqual(dev.mssdk.f16_token, "A85FIM8_test")
        self.assertEqual(dev.mssdk.f32_token, "65d4" * 13)
        self.assertEqual(t.posts[2][1], b"ENC:ri_report")
        self.assertEqual(t.posts[2][2]["msgtk"], "1")
        self.assertTrue(all(bare is False for _, _, _, bare in t.posts))
        self.assertEqual([ep for ep, _ in signer.built], ["get_seed", "dyn_task", "ri_report", "get_token"])

    def test_android_device_region_cookie_consistency(self):
        kz = Device(region="KZ", store_idc="alisg")
        self.assertEqual(kz.store_country_code, "KZ")
        ck = kz.cookie_string()
        self.assertNotIn("store-country-code=us", ck)
        self.assertIn("store-idc=alisg", ck)

    def test_android_48_enrollment_and_bootstrap_order(self):
        from tiktokflow.api.enrollment import Enrollment

        dev = Device(app_version="48.0.4", device_type="Pixel 4", region="KZ")
        signer = _MockSigner()
        t = _MockTransport(dev, signer)
        rep = Enrollment(t).run(include_dc=False)
        self.assertTrue(rep.ready)
        self.assertEqual(
            [p[0].rsplit("/", 1)[-1] for p in t.posts],
            ["task", "get_seed", "report", "get_token"],
        )


if __name__ == "__main__":
    unittest.main()
