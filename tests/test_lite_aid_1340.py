"""Offline unit tests for optional aid/license_id forwarding and TikTok Lite (aid=1340) scaffolding."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx

from tiktokflow.core.constants import (
    TIKTOK_AID,
    TIKTOK_APP_NAME,
    TIKTOK_LITE_APP_ID,
    TIKTOK_LITE_APP_NAME,
    TIKTOK_LITE_PACKAGE,
    normalize_aid,
    normalize_license_id,
)
from tiktokflow.profiles import (
    ANDROID_APP_VARIANTS,
    ANDROID_BUILDS,
    build_android_lite_profile,
    get_android_build,
)
from tiktokflow.transport.async_base import AsyncMobileTransport
from tiktokflow.transport.base import MobileTransport, _device_signing_id_kwargs
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner

SIGN_URL = "https://sign.example.com"


def _make_device(**overrides):
    base = {
        "device_id": "7689601211570308626",
        "install_id": "7720490573665355572",
        "device_type": "Pixel 8",
        "device_brand": "google",
        "device_platform": "android",
        "os_version": "14",
        "channel": "googleplay",
        "app_version": "48.0.4",
        "version_code": "480004",
        "manifest_version_code": "2024800040",
        "device_token": "",
        "dtoken_sign": "",
        "token": "",
        "ts_sign": "",
        "is_authenticated": False,
        "store_idc": "",
        "user_agent": "okhttp/3.12.1",
    }
    base.update(overrides)
    dev = SimpleNamespace(**base)
    dev.cookie_string = lambda: ""
    dev.headers = lambda **kw: {"User-Agent": dev.user_agent}
    return dev


def _ok_sign_response() -> httpx.Response:
    return httpx.Response(200, json={"headers": {"X-Argus": "a"}, "ts": 1700000000})


class TestLiteConstantsAndValidation(unittest.TestCase):
    def test_constants(self) -> None:
        self.assertEqual(TIKTOK_AID, "1233")
        self.assertEqual(TIKTOK_APP_NAME, "musical_ly")
        self.assertEqual(TIKTOK_LITE_APP_ID, "1340")
        self.assertEqual(TIKTOK_LITE_APP_NAME, "musically_lite")
        self.assertEqual(TIKTOK_LITE_PACKAGE, "com.zhiliaoapp.musically.go")
        self.assertEqual(ANDROID_APP_VARIANTS, ("standard", "lite"))

    def test_normalize_aid_valid(self) -> None:
        self.assertEqual(normalize_aid(), "1233")
        self.assertEqual(normalize_aid(None), "1233")
        self.assertEqual(normalize_aid(""), "1233")
        self.assertEqual(normalize_aid("1340"), "1340")
        self.assertEqual(normalize_aid(1340), "1340")
        self.assertEqual(normalize_aid("  1340  "), "1340")

    def test_normalize_aid_invalid(self) -> None:
        for bad in (0, -1, True, False, "0", "-10", "abc", "   ", "١٣٤٠", 1.5, []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize_aid(bad)  # type: ignore[arg-type]

    def test_normalize_license_id_valid(self) -> None:
        self.assertEqual(normalize_license_id(123456), 123456)
        self.assertEqual(normalize_license_id("123456"), 123456)
        self.assertEqual(normalize_license_id("  987654  "), 987654)

    def test_normalize_license_id_invalid(self) -> None:
        for bad in (None, "", 0, -5, True, False, "0", "-1", "abc", "   ", "١٢٣", 1.2):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize_license_id(bad)  # type: ignore[arg-type]


class TestAndroidLiteProfile(unittest.TestCase):
    def test_standard_build_defaults_unchanged(self) -> None:
        build = get_android_build()
        self.assertIs(build, ANDROID_BUILDS["48.0.4"])
        self.assertEqual(build.aid, "1233")
        self.assertEqual(build.app_name, "musical_ly")
        self.assertEqual(build.package_name, "com.zhiliaoapp.musically")
        self.assertEqual(build.app_variant, "standard")
        self.assertIsNone(build.license_id)

    def test_standard_build_license_override_does_not_mutate_registry(self) -> None:
        custom = get_android_build("48.0.4", license_id="112233")
        self.assertEqual(custom.license_id, 112233)
        self.assertIsNone(ANDROID_BUILDS["48.0.4"].license_id)

    def test_get_android_build_rejects_unbundled_lite_and_unknown_variant(self) -> None:
        with self.assertRaisesRegex(ValueError, "build_android_lite_profile"):
            get_android_build(app_variant="lite")
        with self.assertRaisesRegex(ValueError, "Unknown Android app_variant"):
            get_android_build(app_variant="pro")

    def test_build_android_lite_profile_leaves_license_id_none(self) -> None:
        lite = build_android_lite_profile(
            app_version="99.0.0",
            version_code="990000",
            manifest_version_code="2029900000",
        )
        self.assertEqual(lite.aid, "1340")
        self.assertEqual(lite.app_name, "musically_lite")
        self.assertEqual(lite.package_name, "com.zhiliaoapp.musically.go")
        self.assertEqual(lite.app_variant, "lite")
        self.assertEqual(lite.app_version, "99.0.0")
        self.assertEqual(lite.version_code, "990000")
        self.assertEqual(lite.manifest_version_code, "2029900000")
        self.assertIsNone(lite.license_id)

    def test_build_android_lite_profile_accepts_explicit_license_id(self) -> None:
        lite = build_android_lite_profile(
            app_version="99.0.0",
            version_code="990000",
            manifest_version_code="2029900000",
            license_id="445566",
        )
        self.assertEqual(lite.license_id, 445566)

    def test_build_android_lite_profile_validates_inputs(self) -> None:
        with self.assertRaises(ValueError):
            build_android_lite_profile(
                app_version="",
                version_code="990000",
                manifest_version_code="2029900000",
            )
        with self.assertRaises(ValueError):
            build_android_lite_profile(
                app_version="99.0.0",
                version_code=" ",
                manifest_version_code="2029900000",
            )
        with self.assertRaises(ValueError):
            build_android_lite_profile(
                app_version="99.0.0",
                version_code="990000",
                manifest_version_code="2029900000",
                license_id=True,
            )


class TestRemoteSignerAidLicense(unittest.TestCase):
    def _signer(self) -> RemoteSigner:
        signer = RemoteSigner(SIGN_URL, "sk_test")
        signer._client = MagicMock()
        signer._client.post.return_value = _ok_sign_response()
        return signer

    def _sent_payload(self, signer: RemoteSigner) -> dict:
        return signer._client.post.call_args.kwargs["json"]

    def test_default_payload_omits_aid_and_license_id(self) -> None:
        signer = self._signer()
        signer.sign(query_string="aid=1233")
        payload = self._sent_payload(signer)
        self.assertNotIn("aid", payload)
        self.assertNotIn("license_id", payload)

    def test_empty_string_omits_aid_and_license_id(self) -> None:
        signer = self._signer()
        signer.sign(query_string="aid=1233", aid="", license_id="")
        payload = self._sent_payload(signer)
        self.assertNotIn("aid", payload)
        self.assertNotIn("license_id", payload)

    def test_explicit_aid_1340_without_license_id(self) -> None:
        signer = self._signer()
        signer.sign(query_string="aid=1340", aid="1340")
        payload = self._sent_payload(signer)
        self.assertEqual(payload["aid"], "1340")
        self.assertNotIn("license_id", payload)

    def test_explicit_aid_and_license_id_normalized(self) -> None:
        signer = self._signer()
        signer.sign(query_string="aid=1340", aid=1340, license_id="123456")
        payload = self._sent_payload(signer)
        self.assertEqual(payload["aid"], "1340")
        self.assertEqual(payload["license_id"], 123456)

    def test_explicit_aid_1233_is_forwarded(self) -> None:
        signer = self._signer()
        signer.sign(query_string="aid=1233", aid="1233")
        payload = self._sent_payload(signer)
        self.assertEqual(payload["aid"], "1233")
        self.assertNotIn("license_id", payload)

    def test_explicit_license_id_without_aid(self) -> None:
        signer = self._signer()
        signer.sign(query_string="aid=1233", license_id=987654)
        payload = self._sent_payload(signer)
        self.assertNotIn("aid", payload)
        self.assertEqual(payload["license_id"], 987654)

    def test_invalid_values_raise_before_http_call(self) -> None:
        for kw in (
            {"aid": "abc"},
            {"aid": "   "},
            {"aid": 0},
            {"aid": -1},
            {"aid": True},
            {"license_id": "abc"},
            {"license_id": "   "},
            {"license_id": 0},
            {"license_id": -5},
            {"license_id": False},
        ):
            with self.subTest(kw=kw):
                signer = self._signer()
                with self.assertRaises(ValueError):
                    signer.sign(query_string="aid=1340", **kw)
                signer._client.post.assert_not_called()


class TestAsyncRemoteSignerAidLicense(unittest.IsolatedAsyncioTestCase):
    def _signer(self) -> AsyncRemoteSigner:
        signer = AsyncRemoteSigner(SIGN_URL, "sk_test")
        signer._client = MagicMock()
        signer._client.post = AsyncMock(return_value=_ok_sign_response())
        return signer

    def _sent_payload(self, signer: AsyncRemoteSigner) -> dict:
        return signer._client.post.call_args.kwargs["json"]

    async def test_default_payload_omits_aid_and_license_id(self) -> None:
        signer = self._signer()
        await signer.sign(query_string="aid=1233")
        payload = self._sent_payload(signer)
        self.assertNotIn("aid", payload)
        self.assertNotIn("license_id", payload)

    async def test_explicit_aid_1340_and_license_id_forwarded(self) -> None:
        signer = self._signer()
        await signer.sign(query_string="aid=1340", aid=1340, license_id="654321")
        payload = self._sent_payload(signer)
        self.assertEqual(payload["aid"], "1340")
        self.assertEqual(payload["license_id"], 654321)

    async def test_explicit_aid_1340_only_does_not_fabricate_license_id(self) -> None:
        signer = self._signer()
        await signer.sign(query_string="aid=1340", aid="1340")
        payload = self._sent_payload(signer)
        self.assertEqual(payload["aid"], "1340")
        self.assertNotIn("license_id", payload)

    async def test_invalid_values_raise_before_http_call(self) -> None:
        signer = self._signer()
        with self.assertRaises(ValueError):
            await signer.sign(query_string="aid=1340", aid="bad")
        with self.assertRaises(ValueError):
            await signer.sign(query_string="aid=1340", license_id=0)
        signer._client.post.assert_not_called()


class TestTransportForwarding(unittest.IsolatedAsyncioTestCase):
    def test_device_signing_id_kwargs_helper(self) -> None:
        self.assertEqual(_device_signing_id_kwargs(_make_device()), {})
        self.assertEqual(_device_signing_id_kwargs(_make_device(aid="1233", license_id=None)), {})
        self.assertEqual(_device_signing_id_kwargs(_make_device(aid="1340")), {"aid": "1340"})
        self.assertEqual(
            _device_signing_id_kwargs(_make_device(aid="1340", license_id="555555")),
            {"aid": "1340", "license_id": 555555},
        )
        self.assertEqual(
            _device_signing_id_kwargs(_make_device(aid="1233", license_id=555555)),
            {"license_id": 555555},
        )

    def test_sync_transport_omits_default_1233_and_forwards_lite(self) -> None:
        signer_default = RemoteSigner(SIGN_URL, "sk_test")
        signer_default._client = MagicMock()
        signer_default._client.post.return_value = _ok_sign_response()
        transport_default = MobileTransport(_make_device(aid="1233"), signer=signer_default)
        transport_default._sign_and_guard(query_string="aid=1233", body=None, path="/")
        default_payload = signer_default._client.post.call_args.kwargs["json"]
        self.assertNotIn("aid", default_payload)
        self.assertNotIn("license_id", default_payload)

        signer_lite = RemoteSigner(SIGN_URL, "sk_test")
        signer_lite._client = MagicMock()
        signer_lite._client.post.return_value = _ok_sign_response()
        transport_lite = MobileTransport(
            _make_device(aid="1340", license_id=777888),
            signer=signer_lite,
        )
        transport_lite._sign_and_guard(query_string="aid=1340", body=None, path="/")
        lite_payload = signer_lite._client.post.call_args.kwargs["json"]
        self.assertEqual(lite_payload["aid"], "1340")
        self.assertEqual(lite_payload["license_id"], 777888)

    async def test_async_transport_omits_default_1233_and_forwards_lite(self) -> None:
        signer_default = AsyncRemoteSigner(SIGN_URL, "sk_test")
        signer_default._client = MagicMock()
        signer_default._client.post = AsyncMock(return_value=_ok_sign_response())
        transport_default = AsyncMobileTransport(
            _make_device(aid="1233"),
            signer=signer_default,
            client=MagicMock(spec=httpx.AsyncClient),
        )
        await transport_default._sign_and_guard(
            query_string="aid=1233", body=None, path="/", method="GET", use_full_sign=True,
        )
        default_payload = signer_default._client.post.call_args.kwargs["json"]
        self.assertNotIn("aid", default_payload)
        self.assertNotIn("license_id", default_payload)

        signer_lite = AsyncRemoteSigner(SIGN_URL, "sk_test")
        signer_lite._client = MagicMock()
        signer_lite._client.post = AsyncMock(return_value=_ok_sign_response())
        transport_lite = AsyncMobileTransport(
            _make_device(aid="1340", license_id="777888"),
            signer=signer_lite,
            client=MagicMock(spec=httpx.AsyncClient),
        )
        await transport_lite._sign_and_guard(
            query_string="aid=1340", body=None, path="/", method="GET", use_full_sign=True,
        )
        lite_payload = signer_lite._client.post.call_args.kwargs["json"]
        self.assertEqual(lite_payload["aid"], "1340")
        self.assertEqual(lite_payload["license_id"], 777888)


if __name__ == "__main__":
    unittest.main()
