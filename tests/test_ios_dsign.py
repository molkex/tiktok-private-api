"""Offline unit tests for iOS 48.2.0 profile and /service/2/dsign/ bootstrap."""
from __future__ import annotations

import base64
import hashlib
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tiktokflow.api.enrollment import EnrollmentReport
from tiktokflow.core.audit import audit_device
from tiktokflow.errors import InvalidRequest
from tiktokflow.ios import (
    AsyncIOSClient,
    IOSClient,
    IOSDevice,
    refresh_device_guard,
    refresh_device_guard_async,
)
from tiktokflow.ios.dsign import (
    IOS_DSIGN_URL,
    _resolve_dsign_keypair,
    parse_dsign_response,
    resolve_dsign_url,
)
from tiktokflow.profiles.ios import IOS_BUILDS, IOS_OS_BUILD_IDS, get_ios_build


def _server_data_b64(**fields: str) -> str:
    return base64.b64encode(json.dumps(fields).encode("utf-8")).decode("ascii")


def _resp(body: dict, *, status: int = 200, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status_code=status,
        content=json.dumps(body).encode("utf-8"),
        headers={"content-type": "application/json", **(headers or {})},
    )


def _mock_sync_signer(captured: list[dict] | None = None) -> MagicMock:
    signer = MagicMock()

    def _ttencrypt(raw: bytes) -> bytes:
        return b"ENC:" + raw

    def _sign(**kw):
        if captured is not None:
            captured.append(kw)
        return {"X-Argus": "argus-ios", "X-Gorgon": "gorgon-ios"}, 1700000000

    signer.ttencrypt.side_effect = _ttencrypt
    signer.sign.side_effect = _sign
    return signer


def _mock_async_signer(captured: list[dict] | None = None) -> MagicMock:
    signer = MagicMock()

    async def _ttencrypt(raw: bytes) -> bytes:
        return b"ENC:" + raw

    async def _sign(**kw):
        if captured is not None:
            captured.append(kw)
        return {"X-Argus": "argus-ios-async", "X-Gorgon": "gorgon-ios-async"}, 1700000000

    signer.ttencrypt = AsyncMock(side_effect=_ttencrypt)
    signer.sign = AsyncMock(side_effect=_sign)
    return signer


def _make_gg_device(**overrides) -> IOSDevice:
    defaults = dict(
        device_id="7683480882107516436",
        install_id="7683482012775565076",
        app_version="48.2.0",
        os_version="16.7.16",
        device_type="iPhone10,1",
        region="DE",
        session_id="sess-gg-1",
        token="xtt-gg-1",
        ts_sign="ts.1.gg-1",
    )
    defaults.update(overrides)
    return IOSDevice(**defaults)


class TestIOS4820Profile(unittest.TestCase):
    def test_48_2_0_profile_exists_and_matches_gg_device(self) -> None:
        self.assertIn("48.2.0", IOS_BUILDS)
        self.assertEqual(IOS_OS_BUILD_IDS.get("16.7.16"), "20H392")

        build = get_ios_build("48.2.0")
        self.assertEqual(build.app_version, "48.2.0")
        self.assertEqual(build.build_number, "482000")
        self.assertEqual(build.bdturing_sdk_version, "2.4.4")
        self.assertEqual(build.passport_sdk_version, "5.12.1")
        self.assertEqual(build.impersonate, "safari18_0_ios")

        dev = _make_gg_device()
        self.assertEqual(dev.app_version, "48.2.0")
        self.assertEqual(dev.version_code, "48.2.0")
        self.assertEqual(dev.build_number, "482000")
        self.assertEqual(dev.manifest_version_code, "482000")
        self.assertEqual(dev.os_version, "16.7.16")
        self.assertEqual(dev.os_api, "16")
        self.assertEqual(dev.system_info.build_id, "20H392")
        self.assertEqual(dev.device_type, "iPhone10,1")
        self.assertEqual(dev.resolution, "750x1334")
        self.assertEqual(dev.dpi, 326)
        self.assertEqual(dev.hardware_info.marketing_name, "iPhone 8")
        self.assertEqual(dev.hardware_info.hw_model, "D20AP")
        self.assertEqual(
            dev.user_agent,
            "TikTok 48.2.0 rv:482000 (iPhone; iOS 16.7.16; de_DE) Cronet",
        )
        hdrs = dev.headers()
        self.assertEqual(hdrs["x-vc-bdturing-sdk-version"], "2.4.4")
        errors = [i for i in audit_device(dev) if i.severity == "error"]
        self.assertEqual(errors, [])


class TestResolveDsignURL(unittest.TestCase):
    def test_explicit_override_wins(self) -> None:
        dev = _make_gg_device()
        self.assertEqual(
            resolve_dsign_url(dev, dsign_url="https://custom.example/service/2/dsign/"),
            "https://custom.example/service/2/dsign/",
        )

    def test_uses_eu_host_for_eu_regions(self) -> None:
        dev = _make_gg_device(store_idc="maliva")  # region="DE"
        self.assertEqual(
            resolve_dsign_url(dev),
            "https://log16-normal-no1a.tiktokv.eu/service/2/dsign/",
        )

    def test_uses_idc_applog_host_for_us(self) -> None:
        dev = IOSDevice(region="US", store_idc="maliva")
        self.assertEqual(
            resolve_dsign_url(dev),
            "https://log16-normal-useast1a.tiktokv.com/service/2/dsign/",
        )

    def test_falls_back_to_log_boot_when_no_idc(self) -> None:
        dev = IOSDevice(region="", store_idc="")
        self.assertEqual(resolve_dsign_url(dev), IOS_DSIGN_URL)


class TestParseDsignResponse(unittest.TestCase):
    def test_header_success(self) -> None:
        resp = _resp(
            {"message": "success"},
            headers={
                "tt-device-guard-server-data": _server_data_b64(
                    device_token="dt-hdr", dtoken_sign="ds-hdr"
                )
            },
        )
        ok, parsed = parse_dsign_response(resp)
        self.assertTrue(ok)
        self.assertEqual(parsed, {"device_token": "dt-hdr", "dtoken_sign": "ds-hdr"})

    def test_body_success(self) -> None:
        resp = _resp(
            {
                "message": "success",
                "tt-device-guard-server-data": _server_data_b64(
                    device_token="dt-body", dtoken_sign="ds-body"
                ),
            }
        )
        ok, parsed = parse_dsign_response(resp)
        self.assertTrue(ok)
        self.assertEqual(parsed, {"device_token": "dt-body", "dtoken_sign": "ds-body"})

    def test_http_200_error_rejected(self) -> None:
        ok, parsed = parse_dsign_response(_resp({"message": "error"}))
        self.assertFalse(ok)
        self.assertEqual(parsed, {})

    def test_partial_guard_data_rejected(self) -> None:
        resp = _resp(
            {
                "message": "success",
                "tt-device-guard-server-data": _server_data_b64(device_token="dt-only"),
            }
        )
        ok, parsed = parse_dsign_response(resp)
        self.assertFalse(ok)
        self.assertEqual(parsed, {"device_token": "dt-only"})

    def test_http_500_rejected(self) -> None:
        resp = _resp(
            {
                "message": "error",
                "tt-device-guard-server-data": _server_data_b64(
                    device_token="dt", dtoken_sign="ds"
                ),
            },
            status=500,
        )
        ok, parsed = parse_dsign_response(resp)
        self.assertFalse(ok)
        self.assertEqual(parsed, {})

    def test_invalid_base64_rejected(self) -> None:
        resp = _resp({"message": "success"}, headers={"tt-device-guard-server-data": "!!!not-b64!!!"})
        ok, parsed = parse_dsign_response(resp)
        self.assertFalse(ok)
        self.assertEqual(parsed, {})


class TestDsignKeypair(unittest.TestCase):
    def test_preserves_existing_hex_guard_priv_d(self) -> None:
        priv = ec.generate_private_key(ec.SECP256R1())
        scalar_hex = format(priv.private_numbers().private_value, "064x")
        nums = priv.public_key().public_numbers()
        expected_pub = base64.b64encode(
            b"\x04" + nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")
        ).decode("ascii")

        dev = _make_gg_device(guard_priv_d=scalar_hex)
        pub_b64, new_priv = _resolve_dsign_keypair(dev)
        self.assertEqual(pub_b64, expected_pub)
        self.assertEqual(new_priv, "")

    def test_preserves_existing_pem_and_x963_keys(self) -> None:
        priv = ec.generate_private_key(ec.SECP256R1())
        nums = priv.public_key().public_numbers()
        expected_pub = base64.b64encode(
            b"\x04" + nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")
        ).decode("ascii")

        pem = priv.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("ascii")
        pub_pem, new_priv_pem = _resolve_dsign_keypair(_make_gg_device(guard_priv_d=pem))
        self.assertEqual(pub_pem, expected_pub)
        self.assertEqual(new_priv_pem, "")

        x963 = (
            b"\x04"
            + nums.x.to_bytes(32, "big")
            + nums.y.to_bytes(32, "big")
            + priv.private_numbers().private_value.to_bytes(32, "big")
        )
        pub_x963, new_priv_x963 = _resolve_dsign_keypair(_make_gg_device(guard_priv_d=x963))
        self.assertEqual(pub_x963, expected_pub)
        self.assertEqual(new_priv_x963, "")

    def test_generates_fresh_keypair_when_missing(self) -> None:
        dev = _make_gg_device(guard_priv_d="")
        pub_b64, new_priv = _resolve_dsign_keypair(dev)
        self.assertEqual(len(new_priv), 64)
        self.assertEqual(len(base64.b64decode(pub_b64)), 65)
        self.assertEqual(base64.b64decode(pub_b64)[0], 0x04)

    def test_explicit_pubkey_bypasses_key_generation(self) -> None:
        dev = _make_gg_device(guard_priv_d="")
        pub_b64, new_priv = _resolve_dsign_keypair(dev, pubkey_b64="EXPLICIT_PUB")
        self.assertEqual(pub_b64, "EXPLICIT_PUB")
        self.assertEqual(new_priv, "")


class TestRefreshDeviceGuardSync(unittest.TestCase):
    def test_updates_tokens_sends_genuine_ios_48_2_0_request_and_preserves_priv(self) -> None:
        existing_priv = "11" * 32
        dev = _make_gg_device(guard_priv_d=existing_priv)
        captured_req: dict = {}
        captured_sign: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured_req["url"] = str(request.url)
            captured_req["body"] = request.content
            captured_req["headers"] = {k.lower(): v for k, v in request.headers.items()}
            return _resp(
                {"message": "success"},
                headers={
                    "tt-device-guard-server-data": _server_data_b64(
                        device_token="dtok-gg", dtoken_sign="ts.1.dsig-gg"
                    ),
                    "set-cookie": "ttreq=tt-gg; Path=/",
                },
            )

        signer = _mock_sync_signer(captured_sign)
        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        try:
            res = refresh_device_guard(dev, signer=signer, client=http_client)
        finally:
            http_client.close()

        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "ok")
        self.assertEqual(dev.device_token, "dtok-gg")
        self.assertEqual(dev.dtoken_sign, "ts.1.dsig-gg")
        self.assertEqual(dev.guard_priv_d, existing_priv)
        self.assertEqual(dev.ttreq, "tt-gg")

        parts = urlsplit(captured_req["url"])
        self.assertEqual(parts.path, "/service/2/dsign/")
        qs = parse_qs(parts.query)
        self.assertEqual(qs["app_version"], ["48.2.0"])
        self.assertEqual(qs["version_code"], ["48.2.0"])
        self.assertEqual(qs["build_number"], ["482000"])
        self.assertEqual(qs["os_version"], ["16.7.16"])
        self.assertEqual(qs["os_api"], ["16"])
        self.assertEqual(qs["device_type"], ["iPhone10,1"])
        self.assertEqual(qs["device_platform"], ["iphone"])
        self.assertEqual(qs["device_id"], ["7683480882107516436"])
        self.assertEqual(qs["iid"], ["7683482012775565076"])
        self.assertEqual(qs["tt_data"], ["a"])

        self.assertTrue(captured_req["body"].startswith(b"ENC:"))
        obj = json.loads(captured_req["body"][4:].decode("utf-8"))
        self.assertEqual(obj["app_version"], "48.2.0")
        self.assertEqual(obj["os"], "iOS")
        self.assertEqual(obj["model"], "iPhone10,1")
        self.assertEqual(obj["aid"], 1233)
        self.assertEqual(obj["properties_version"], "ios-1.0")
        self.assertEqual(
            obj["device_properties"]["device_model"],
            hashlib.sha256(b"iPhone10,1").hexdigest(),
        )
        self.assertEqual(
            obj["device_properties"]["resolution"],
            hashlib.sha256(b"750*1334").hexdigest(),
        )
        self.assertEqual(
            obj["device_properties"]["memory_size"],
            hashlib.sha256(str(dev.hardware_info.ram_total).encode("utf-8")).hexdigest(),
        )

        hdrs = captured_req["headers"]
        self.assertEqual(hdrs["tt-device-guard-iteration-version"], "1")
        self.assertEqual(hdrs["x-vc-bdturing-sdk-version"], "2.4.4")
        self.assertEqual(hdrs["content-type"], "application/octet-stream;tt-data=a")
        self.assertEqual(hdrs["x-tt-token"], "xtt-gg-1")
        self.assertTrue(hdrs["tt-ticket-guard-public-key"])
        self.assertEqual(hdrs["x-argus"], "argus-ios")

        self.assertEqual(captured_sign[0]["path"], "/service/2/dsign/")
        self.assertEqual(captured_sign[0]["device_platform"], "iphone")
        self.assertEqual(captured_sign[0]["guard_priv_d"], existing_priv)

    def test_fresh_device_persists_generated_priv_only_on_success(self) -> None:
        signer = _mock_sync_signer()

        # First: rejected HTTP 200 {"message":"error"} must NOT persist guard_priv_d.
        dev_fail = _make_gg_device(guard_priv_d="")
        c_fail = httpx.Client(transport=httpx.MockTransport(lambda _r: _resp({"message": "error"})))
        try:
            res_fail = refresh_device_guard(dev_fail, signer=signer, client=c_fail)
        finally:
            c_fail.close()
        self.assertFalse(res_fail["ok"])
        self.assertEqual(res_fail["status"], "failed")
        self.assertEqual(dev_fail.guard_priv_d, "")
        self.assertEqual(dev_fail.device_token, "")
        self.assertEqual(dev_fail.dtoken_sign, "")

        # Second: success persists newly generated 64-hex guard_priv_d.
        dev_ok = _make_gg_device(guard_priv_d="")
        c_ok = httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: _resp(
                    {
                        "message": "success",
                        "tt-device-guard-server-data": _server_data_b64(
                            device_token="dt-new", dtoken_sign="ds-new"
                        ),
                    }
                )
            )
        )
        try:
            res_ok = refresh_device_guard(dev_ok, signer=signer, client=c_ok)
        finally:
            c_ok.close()
        self.assertTrue(res_ok["ok"])
        self.assertEqual(dev_ok.device_token, "dt-new")
        self.assertEqual(dev_ok.dtoken_sign, "ds-new")
        self.assertEqual(len(dev_ok.guard_priv_d), 64)

    def test_skips_when_already_present_unless_forced(self) -> None:
        dev = _make_gg_device(device_token="dt-existing", dtoken_sign="ds-existing")
        signer = _mock_sync_signer()
        res_skip = refresh_device_guard(dev, signer=signer)
        self.assertTrue(res_skip["ok"])
        self.assertEqual(res_skip["status"], "skipped")
        signer.ttencrypt.assert_not_called()

        c = httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: _resp(
                    {
                        "message": "success",
                        "tt-device-guard-server-data": _server_data_b64(
                            device_token="dt-forced", dtoken_sign="ds-forced"
                        ),
                    }
                )
            )
        )
        try:
            res_force = refresh_device_guard(dev, signer=signer, force=True, client=c)
        finally:
            c.close()
        self.assertTrue(res_force["ok"])
        self.assertEqual(res_force["status"], "ok")
        self.assertEqual(dev.device_token, "dt-forced")
        self.assertEqual(dev.dtoken_sign, "ds-forced")

    def test_validation_errors(self) -> None:
        with self.assertRaises(InvalidRequest):
            refresh_device_guard(_make_gg_device(), signer=None)
        with self.assertRaises(InvalidRequest):
            refresh_device_guard(_make_gg_device(device_id="0"), signer=_mock_sync_signer())
        no_iid = _make_gg_device()
        no_iid.install_id = ""
        no_iid.iid = ""
        with self.assertRaises(InvalidRequest):
            refresh_device_guard(no_iid, signer=_mock_sync_signer())


class TestRefreshDeviceGuardAsyncAndEnroll(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_device_guard_async_happy_path(self) -> None:
        dev = _make_gg_device(guard_priv_d="22" * 32)
        signer = _mock_async_signer()

        def handler(_req: httpx.Request) -> httpx.Response:
            return _resp(
                {"message": "success"},
                headers={
                    "tt-device-guard-server-data": _server_data_b64(
                        device_token="dt-async", dtoken_sign="ds-async"
                    )
                },
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            res = await refresh_device_guard_async(dev, signer=signer, client=client)
        finally:
            await client.aclose()

        self.assertTrue(res["ok"])
        self.assertEqual(dev.device_token, "dt-async")
        self.assertEqual(dev.dtoken_sign, "ds-async")
        self.assertEqual(dev.guard_priv_d, "22" * 32)

    def test_ios_client_enroll_default_skips_dsign_and_opt_in_runs_it(self) -> None:
        dev = _make_gg_device(guard_priv_d="33" * 32)
        signer = _mock_sync_signer()
        client = IOSClient(dev, signer=signer)
        try:
            fake_report = EnrollmentReport(
                device_id=dev.device_id,
                install_id=dev.install_id,
                seed_ok=True,
                token_ok=True,
                ri_report_ok=True,
            )
            # Default include_dsign=False preserves existing enroll() contract.
            with patch("tiktokflow.ios.register.register_device") as reg_mock, \
                    patch("tiktokflow.ios.dsign.refresh_device_guard") as dsign_mock, \
                    patch("tiktokflow.api.enrollment.Enrollment.run", return_value=fake_report) as run_mock:
                r1 = client.enroll(include_dc=False)
            reg_mock.assert_not_called()
            dsign_mock.assert_not_called()
            run_mock.assert_called_once_with(include_dc=False, include_did_cert=False)
            self.assertNotIn("dsign", r1.steps)

            # Opt-in include_dsign=True runs dsign without re-registering.
            def _populate(d, **_kw):
                d.device_token = "dt-enroll"
                d.dtoken_sign = "ds-enroll"
                return {"ok": True, "status": "ok", "device_token": "dt-enroll", "dtoken_sign": "ds-enroll"}

            fake_report_ok = EnrollmentReport(
                device_id=dev.device_id,
                install_id=dev.install_id,
                seed_ok=True,
                token_ok=True,
                ri_report_ok=True,
                dtoken_sign_ok=True,
                ts_sign_ok=True,
            )
            with patch("tiktokflow.ios.register.register_device") as reg_mock, \
                    patch("tiktokflow.ios.dsign.refresh_device_guard", side_effect=_populate) as dsign_mock, \
                    patch("tiktokflow.api.enrollment.Enrollment.run", return_value=fake_report_ok):
                r2 = client.enroll(include_dc=False, include_dsign=True)
            reg_mock.assert_not_called()
            dsign_mock.assert_called_once()
            self.assertEqual(r2.steps["dsign"], "ok")
            self.assertTrue(r2.attested)
            self.assertEqual(dev.device_token, "dt-enroll")
            self.assertEqual(dev.dtoken_sign, "ds-enroll")

            # Already populated -> skipped.
            with patch("tiktokflow.ios.dsign.refresh_device_guard") as dsign_mock, \
                    patch("tiktokflow.api.enrollment.Enrollment.run", return_value=fake_report_ok):
                r3 = client.enroll(include_dc=False, include_dsign=True)
            dsign_mock.assert_not_called()
            self.assertEqual(r3.steps["dsign"], "skipped")

            # Exception during dsign is recorded, not raised.
            dev.device_token = ""
            dev.dtoken_sign = ""
            with patch("tiktokflow.ios.dsign.refresh_device_guard", side_effect=RuntimeError("boom")), \
                    patch("tiktokflow.api.enrollment.Enrollment.run", return_value=fake_report):
                r4 = client.enroll(include_dc=False, include_dsign=True)
            self.assertEqual(r4.steps["dsign"], "error:RuntimeError")
        finally:
            client.close()

    async def test_async_ios_client_enroll_opt_in_dsign(self) -> None:
        dev = _make_gg_device(guard_priv_d="44" * 32)
        signer = _mock_async_signer()
        client = AsyncIOSClient(dev, signer=signer)
        try:
            fake_report = EnrollmentReport(
                device_id=dev.device_id,
                install_id=dev.install_id,
                seed_ok=True,
                token_ok=True,
                ri_report_ok=True,
                dtoken_sign_ok=True,
                ts_sign_ok=True,
            )

            async def _populate(d, **_kw):
                d.device_token = "dt-aenroll"
                d.dtoken_sign = "ds-aenroll"
                return {"ok": True, "status": "ok", "device_token": "dt-aenroll", "dtoken_sign": "ds-aenroll"}

            with patch("tiktokflow.ios.register.register_device_async") as reg_mock, \
                    patch("tiktokflow.ios.dsign.refresh_device_guard_async", side_effect=_populate) as dsign_mock, \
                    patch("tiktokflow.api.enrollment.AsyncEnrollment.run", new_callable=AsyncMock, return_value=fake_report):
                report = await client.enroll(include_dc=False, include_dsign=True)
            reg_mock.assert_not_called()
            dsign_mock.assert_called_once()
            self.assertEqual(report.steps["dsign"], "ok")
            self.assertTrue(report.attested)

            # Rejection -> "failed" step, no crash.
            dev.device_token = ""
            dev.dtoken_sign = ""
            with patch(
                "tiktokflow.ios.dsign.refresh_device_guard_async",
                new_callable=AsyncMock,
                return_value={"ok": False, "status": "failed"},
            ), patch("tiktokflow.api.enrollment.AsyncEnrollment.run", new_callable=AsyncMock, return_value=fake_report):
                r_fail = await client.enroll(include_dc=False, include_dsign=True)
            self.assertEqual(r_fail.steps["dsign"], "failed")
        finally:
            await client.close()


if __name__ == "__main__":
    unittest.main()
