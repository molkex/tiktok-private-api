"""Unit tests for W63 iOS 48.0.0 live-capture parity fixes (from W62 report)."""
from __future__ import annotations

import base64
import json
import unittest
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from tiktokflow.core import bdturing
from tiktokflow.ios.device import IOSDevice
from tiktokflow.ios.dsign import _build_ios_dsign_query, parse_dsign_response
from tiktokflow.profiles.ios import (
    IOS_APP_VERSION,
    IOS_BUILDS,
    IPHONE_MODELS,
    build_ios_telemetry,
    get_ios_build,
    resolve_ios_os_api,
)


def _server_data_b64(**fields: str) -> str:
    raw = json.dumps(fields, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def _dummy_codec():
    def encode(payload: dict) -> str:
        raw = b"\x01" + json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return base64.b64encode(raw).decode("ascii")

    def decode(edata: str) -> dict:
        raw = base64.b64decode(edata)
        assert raw[:1] == b"\x01"
        return json.loads(raw[1:].decode("utf-8"))

    return encode, decode


class _FakeHTTPClient:
    def __init__(self, responses: list[dict]):
        self._responses = list(responses)
        self.requests: list[dict] = []

    def request(self, method: str, url: str, *, headers=None, content=None):
        self.requests.append({
            "method": method,
            "url": url,
            "headers": dict(headers or {}),
            "content": content,
        })
        payload = self._responses.pop(0)
        return SimpleNamespace(json=lambda: payload)


class _FakeTransport:
    def __init__(self, device, responses: list[dict]):
        self.device = device
        self.client = _FakeHTTPClient(responses)
        self.sign_calls = 0

    def _get_client(self, _arg):
        return self.client

    def _sign_and_guard(self, **kwargs):
        self.sign_calls += 1
        return {"x-argus": "stub_argus", "x-gorgon": "stub_gorgon"}, 123456


class TestIOS48ProfileParity(unittest.TestCase):
    def test_48_builds_use_live_pba_encode_and_oec_cs_sdk_version(self) -> None:
        expected = {
            "48.0.0": ("0020", "2.4.4"),
            "48.2.0": ("0020", "2.4.4"),
            "48.3.0": ("4020", "2.4.5"),
        }
        for ver, (exp_pba, exp_bdt) in expected.items():
            build = IOS_BUILDS[ver]
            self.assertEqual(build.pba_encode, exp_pba)
            self.assertEqual(build.bdturing_sdk_version, exp_bdt)
            self.assertEqual(build.oec_cs_sdk_version, "v10.03.04_V67")

            dev = IOSDevice(app_version=ver, region="PL")
            hdrs = dev.headers()
            self.assertEqual(hdrs["x-tt-pba-encode"], exp_pba)
            self.assertEqual(hdrs["x-vc-bdturing-sdk-version"], exp_bdt)
            self.assertEqual(hdrs["oec-cs-sdk-version"], "v10.03.04_V67")

    def test_ios_4830_build_profile_and_device(self) -> None:
        self.assertEqual(IOS_APP_VERSION, "48.0.0")
        self.assertIn("48.3.0", IOS_BUILDS)

        b4830 = get_ios_build("48.3.0")
        b4820 = get_ios_build("48.2.0")
        self.assertEqual(b4830.app_version, "48.3.0")
        self.assertEqual(b4830.build_number, "483034")
        self.assertEqual(b4830.bdturing_sdk_version, "2.4.5")
        self.assertEqual(b4830.pba_encode, "4020")
        for field in (
            "os_api",
            "oec_cs_sdk_version",
            "oec_vc_sdk_version",
            "passport_sdk_version",
            "impersonate",
            "cronet_version",
            "ttnet_version",
            "mssdk_version",
            "h5_sdk_version",
            "release_build",
        ):
            self.assertEqual(getattr(b4830, field), getattr(b4820, field), field)

        dev = IOSDevice(app_version="48.3.0", os_version="18.1", region="DE", language="de")
        self.assertEqual(dev.app_version, "48.3.0")
        self.assertEqual(dev.version_code, "48.3.0")
        self.assertEqual(dev.build_number, "483034")
        self.assertEqual(dev.common_params()["app_version"], "48.3.0")
        self.assertEqual(dev.common_params()["version_code"], "48.3.0")
        self.assertIn("TikTok 48.3.0 rv:483034 ", dev.user_agent)
        self.assertTrue(bdturing._resolve_use_48(dev, None))

    def test_iphone94_uses_live_resolution_and_logical_dimensions(self) -> None:
        self.assertEqual(IPHONE_MODELS["iPhone9,4"], ("1242*2208", 401))

        dev = IOSDevice(device_type="iPhone9,4", os_version="15.8.8", app_version="48.0.0", region="RU")
        self.assertEqual(dev.resolution, "1242*2208")
        self.assertEqual(dev.dpi, 401)
        self.assertEqual(dev.common_params()["screen_width"], "1242")
        self.assertEqual(dev.screen_width, 414)
        self.assertEqual(dev.screen_height, 736)


class TestIOSDeviceParity(unittest.TestCase):
    def test_os_api_maps_ios_15_to_18_while_preserving_other_majors_and_explicit(self) -> None:
        self.assertEqual(resolve_ios_os_api("15.8.8"), "18")
        self.assertEqual(resolve_ios_os_api("15.0"), "18")
        self.assertEqual(resolve_ios_os_api("16.7.16"), "16")
        self.assertEqual(resolve_ios_os_api("17.6"), "17")
        self.assertEqual(resolve_ios_os_api(""), "18")

        dev = IOSDevice(device_type="iPhone9,4", os_version="15.8.8", app_version="48.0.0", region="RU")
        self.assertEqual(dev.os_api, "18")
        self.assertEqual(dev.common_params()["os_api"], "18")
        self.assertEqual(dev.system_info.os_api, "18")

        dev16 = IOSDevice(device_type="iPhone10,1", os_version="16.7.16", app_version="48.2.0", region="DE")
        self.assertEqual(dev16.os_api, "16")
        dev16.set_hardware(os_version="15.8.8")
        self.assertEqual(dev16.os_api, "18")
        self.assertEqual(dev16.system_info.os_api, "18")

        explicit = IOSDevice(device_type="iPhone9,4", os_version="15.8.8", os_api="15", region="RU")
        self.assertEqual(explicit.os_api, "15")
        explicit.set_hardware(os_version="16.7.16")
        self.assertEqual(explicit.os_api, "15")

        _, sys_prof, _, _, _ = build_ios_telemetry("iPhone9,4", "15.8.8", app_version="48.0.0")
        self.assertEqual(sys_prof.os_api, "18")

        mock_dev = SimpleNamespace(
            region="RU",
            language="ru",
            os_version="15.8.8",
            os_api="",
            app_version="48.0.0",
            resolution="1242*2208",
            device_id="7412345678901234567",
            install_id="7412345678901234568",
            openudid="a" * 40,
            device_type="iPhone9,4",
        )
        self.assertEqual(_build_ios_dsign_query(mock_dev)["os_api"], "18")

    def test_split_regions_fallback_and_ua_locale(self) -> None:
        # Unset split fields fall back to region
        fallback = IOSDevice(region="RU", language="ru")
        params = fallback.common_params()
        self.assertEqual(params["sys_region"], "RU")
        self.assertEqual(params["op_region"], "RU")
        self.assertEqual(params["residence"], "RU")
        self.assertEqual(params["current_region"], "RU")
        self.assertEqual(fallback.ua_locale, "ru_RU")
        self.assertIn("; ru_RU) Cronet", fallback.user_agent)

        # Explicit split regions match live W62 capture shape
        split = IOSDevice(
            device_type="iPhone9,4",
            os_version="15.8.8",
            region="RU",
            language="ru",
            sys_region="PL",
            op_region="RU",
            residence="RU",
            current_region="RU",
            store_country_code="UA",
        )
        sp = split.common_params()
        self.assertEqual(sp["sys_region"], "PL")
        self.assertEqual(sp["op_region"], "RU")
        self.assertEqual(sp["residence"], "RU")
        self.assertEqual(sp["current_region"], "RU")
        self.assertEqual(sp["account_region"], "ua")
        self.assertEqual(split.ua_locale, "ru_PL")
        self.assertIn("; ru_PL) Cronet", split.user_agent)
        self.assertEqual(split.store_region, "ua")

        # Pulled from extra_info in IOSDevice.from_dict()
        imported = IOSDevice.from_dict({
            "device_id": "7412345678901234567",
            "install_id": "7412345678901234568",
            "region": "RU",
            "language": "ru",
            "store_country_code": "UA",
            "extra_info": {
                "sys_region": "PL",
                "op_region": "RU",
                "residence": "RU",
                "current_region": "RU",
                "store_country_sign": "sign_from_extra",
            },
        })
        self.assertEqual(imported.sys_region, "PL")
        self.assertEqual(imported.op_region, "RU")
        self.assertEqual(imported.residence, "RU")
        self.assertEqual(imported.current_region, "RU")
        self.assertEqual(imported.store_country_sign, "sign_from_extra")
        self.assertEqual(imported.ua_locale, "ru_PL")
        self.assertIn("store-country-sign=sign_from_extra", imported.cookie_string())

    def test_store_country_sign_preserved_across_import_update_and_roundtrip(self) -> None:
        raw_ck = (
            "install_id=7412345678901234568; store-idc=alisg; "
            "store-country-code=ua; store-country-code-src=did; "
            "store-country-sign=MEQCIE_live_sign"
        )
        dev = IOSDevice(region="UA")
        dev.import_cookies(raw_ck)
        self.assertEqual(dev.store_country_sign, "MEQCIE_live_sign")
        self.assertEqual(dev.cookie_string(), raw_ck)

        # Round-trip without _raw_cookies still emits store-country-sign
        data = dev.to_dict()
        data["_raw_cookies"] = ""
        rebuilt = IOSDevice.from_dict(data)
        self.assertEqual(rebuilt.store_country_sign, "MEQCIE_live_sign")
        self.assertIn("store-country-sign=MEQCIE_live_sign", rebuilt.cookie_string())

        # update_session updates store_country_sign
        rebuilt.update_session(cookies={"store-country-sign": "MEQCIE_rotated"})
        self.assertEqual(rebuilt.store_country_sign, "MEQCIE_rotated")
        self.assertIn("store-country-sign=MEQCIE_rotated", rebuilt.cookie_string())

        # Dict cookies in from_dict also hydrate store_country_sign
        from_ck_dict = IOSDevice.from_dict({
            "region": "UA",
            "cookies": {"store-country-sign": "MEQCIE_dict_sign"},
        })
        self.assertEqual(from_ck_dict.store_country_sign, "MEQCIE_dict_sign")
        self.assertIn("store-country-sign=MEQCIE_dict_sign", from_ck_dict.cookie_string())


class TestDsignDtokenAlias(unittest.TestCase):
    def test_parse_dsign_response_accepts_dtoken_alias(self) -> None:
        resp_dtoken = SimpleNamespace(
            status_code=200,
            headers={
                "tt-device-guard-server-data": _server_data_b64(
                    dtoken="dt-from-dtoken",
                    dtoken_sign="ds-from-dtoken",
                )
            },
            json=lambda: {"message": "success"},
        )
        ok, parsed = parse_dsign_response(resp_dtoken)
        self.assertTrue(ok)
        self.assertEqual(
            parsed,
            {"device_token": "dt-from-dtoken", "dtoken_sign": "ds-from-dtoken"},
        )

        # device_token takes precedence over dtoken when both are present
        resp_both = SimpleNamespace(
            status_code=200,
            headers={
                "tt-device-guard-server-data": _server_data_b64(
                    device_token="dt-primary",
                    dtoken="dt-alias",
                    dtoken_sign="ds-both",
                )
            },
            json=lambda: {"message": "success"},
        )
        ok2, parsed2 = parse_dsign_response(resp_both)
        self.assertTrue(ok2)
        self.assertEqual(parsed2["device_token"], "dt-primary")

        # dtoken without dtoken_sign is still rejected
        resp_partial = SimpleNamespace(
            status_code=200,
            headers={
                "tt-device-guard-server-data": _server_data_b64(dtoken="dt-only")
            },
            json=lambda: {"message": "success"},
        )
        ok3, parsed3 = parse_dsign_response(resp_partial)
        self.assertFalse(ok3)
        self.assertEqual(parsed3, {"device_token": "dt-only"})


class TestBDTuringIOS48Parity(unittest.TestCase):
    def test_query_params_read_store_region_ua_locale_and_logical_screen_from_ios_device(self) -> None:
        dev7p = IOSDevice(
            device_type="iPhone9,4",
            os_version="15.8.8",
            app_version="48.0.0",
            region="SG",
            language="ru",
            sys_region="PL",
            store_country_code="UA",
        )
        qs7p = bdturing._captcha_query_params(
            dev7p, challenge_code=None, detail="", mode="unset", use_48=True,
        )
        self.assertEqual(qs7p["store_region"], "ua")
        self.assertEqual(qs7p["locale"], "ru_PL")
        self.assertEqual(qs7p["screen_width"], "414")
        self.assertEqual(qs7p["screen_height"], "736")
        self.assertEqual(qs7p["resolution"], "1242*2208")

        dev14p = IOSDevice(
            device_type="iPhone15,2",
            os_version="18.1",
            app_version="48.2.0",
            region="DE",
            language="de",
            store_country_code="DE",
        )
        qs14p = bdturing._captcha_query_params(
            dev14p, challenge_code=None, detail="", mode="unset", use_48=True,
        )
        self.assertEqual(qs14p["store_region"], "de")
        self.assertEqual(qs14p["locale"], "de_DE")
        self.assertEqual(qs14p["screen_width"], "393")
        self.assertEqual(qs14p["screen_height"], "852")

    def test_resolve_use_48_auto_mode_and_backwards_compat(self) -> None:
        dev48 = IOSDevice(app_version="48.0.0", region="SG")
        dev46 = IOSDevice(app_version="46.7.3", region="SG")

        self.assertTrue(bdturing._resolve_use_48(dev48, None))
        self.assertFalse(bdturing._resolve_use_48(dev46, None))
        self.assertFalse(bdturing._resolve_use_48(dev48, False))
        self.assertTrue(bdturing._resolve_use_48(dev46, True))

        enc, dec = _dummy_codec()
        get_wire = {
            "edata": enc({
                "code": 200,
                "data": {
                    "challenges": [{
                        "id": "chal_auto",
                        "mode": "slide",
                        "challenge_code": 99999,
                        "question": {"url1": "https://img/bg.webp", "url2": "https://img/p.webp", "tip_y": 0},
                    }],
                    "version": 2,
                },
            }),
            "data": {"verify_id": "Verify_auto"},
        }
        tr48 = _FakeTransport(dev48, [get_wire])
        decoded = bdturing.fetch_challenge(
            tr48, challenge_code=None, detail="", use_48=None, edata_decoder=dec,
        )
        self.assertEqual(tr48.sign_calls, 0)
        self.assertEqual(decoded["data"]["verify_id"], "Verify_auto")
        req_qs = parse_qs(urlparse(tr48.client.requests[0]["url"]).query)
        self.assertEqual(req_qs["h5_sdk_use_type"], ["goofy"])

        verify_wire = {
            "edata": enc({
                "code": 200, "data": None, "msg_code": "200", "msg_sub_code": "success",
            }),
        }
        tr_verify = _FakeTransport(dev48, [verify_wire])
        out = bdturing.verify(
            tr_verify,
            captcha_id="chal_auto",
            mode="slide",
            reply=[{"x": 10, "y": 0, "relative_time": 100}],
            verify_id="Verify_auto",
            use_48=None,
            edata_encoder=enc,
            edata_decoder=dec,
        )
        self.assertEqual(tr_verify.sign_calls, 0)
        self.assertEqual(out["msg_sub_code"], "success")

        # 46.7.3 with use_48=None stays legacy
        tr46 = _FakeTransport(dev46, [{"data": {"id": "chal_legacy"}}])
        bdturing.fetch_challenge(tr46, challenge_code=1104, detail="", use_48=None)
        self.assertEqual(tr46.sign_calls, 1)


if __name__ == "__main__":
    unittest.main()
