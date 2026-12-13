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

    def test_android_48_is_default_and_get_seed_retries_on_13(self):
        from unittest import mock
        from tiktokflow.api.enrollment import Enrollment

        default_dev = Device(region="US")
        self.assertEqual(default_dev.app_version, "48.0.4")
        self.assertEqual(default_dev.version_code, "480004")
        self.assertEqual(default_dev.manifest_version_code, "2024800040")
        self.assertEqual(default_dev.headers()["x-vc-bdturing-sdk-version"], "2.4.4.i18n")

        signer = _MockSigner()

        class _RetrySigner(_MockSigner):
            def __init__(self) -> None:
                super().__init__()
                self.seed_calls = 0

            def parse_mssdk(self, *, data: bytes, endpoint: str = "auto") -> dict:
                if endpoint == "get_seed":
                    self.seed_calls += 1
                    if self.seed_calls == 1:
                        return {"status_code": 13, "error_code": 13}
                    return {"dynamic_seed": "dyn-seed-retry", "dynamic_version": 12}
                return super().parse_mssdk(data=data, endpoint=endpoint)

        rs = _RetrySigner()
        t = _MockTransport(default_dev, rs)
        with mock.patch("tiktokflow.api.enrollment.time.sleep"):
            rep = Enrollment(t).run(include_dc=False)
        self.assertTrue(rep.ready)
        self.assertEqual(rs.seed_calls, 2)
        self.assertEqual(default_dev.mssdk.dynamic_seed, "dyn-seed-retry")

    def test_maliva_useast1a_server_error_fails_over_to_useast2a(self):
        from tiktokflow.errors import ServerError

        dev = Device(region="PL", store_idc="maliva")

        class _FailoverTransport:
            def __init__(self, device) -> None:
                self.device = device
                self.signer = _MockSigner()
                self.urls: list[str] = []

            def post(self, url: str, **kw):
                self.urls.append(url)
                if "useast1a" in url:
                    raise ServerError("service discovery failure", http_status=500)
                return SimpleNamespace(status_code=200, content=b"OK")

        ft = _FailoverTransport(dev)
        out = MSSDKAPI(ft).ri_report()
        self.assertEqual(out["status_code"], 0)
        self.assertEqual(len(ft.urls), 2)
        self.assertIn("mssdk16-normal-useast1a.tiktokv.com", ft.urls[0])
        self.assertIn("mssdk16-normal-useast2a.tiktokv.com", ft.urls[1])

    def test_passport_get_qrcode_alias_and_default_service(self):
        from tiktokflow.api.passport import PassportAPI

        seen: list[tuple[str, dict]] = []

        class _T:
            def post(self, path: str, *, data=None, **kw):
                seen.append((path, dict(data or {})))
                return {"data": {"token": "qr_tok"}}

        p = PassportAPI(_T())
        res = p.get_qrcode()
        self.assertEqual(res["data"]["token"], "qr_tok")
        self.assertEqual(seen[0][0], "/passport/mobile/get_qrcode/")
        self.assertEqual(seen[0][1]["service"], "https://www.tiktok.com")


if __name__ == "__main__":
    unittest.main()
