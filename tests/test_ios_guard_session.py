"""Unit tests for iOS account export guard key mapping and SignRequest forwarding."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

import tiktokflow
from tiktokflow.core.session import SessionBundle
from tiktokflow.ios import AsyncIOSClient, IOSClient, IOSDevice
from tiktokflow.transport.signer import RemoteSigner


class TestIOSGuardExportMapping(unittest.TestCase):
    def test_session_bundle_maps_ktt_account_token_guard_keys(self) -> None:
        raw_priv = bytes.fromhex("11" * 32)
        export = {
            "platform": "ios",
            "device_id": "7683480882107516436",
            "install_id": "7683482012775565076",
            "region": "DE",
            "app_version": "48.2.0",
            "kTTAccountTokenGuardXTTToken": "xtt-guard-tok",
            "kTTAccountTokenGuardTsSign": "ts.1.guard-sig",
            "guard_priv_d": raw_priv,
            "cookies": {"sessionid": "sess-de-1", "store-idc": "maliva"},
        }

        bundle = SessionBundle.from_dict(export)
        self.assertEqual(bundle.token, "xtt-guard-tok")
        self.assertEqual(bundle.ts_sign, "ts.1.guard-sig")
        self.assertEqual(bundle.guard_priv_d, "11" * 32)
        self.assertEqual(bundle.device_token, "")
        self.assertEqual(bundle.dtoken_sign, "")

        dev = bundle.to_device("ios", build="48.2.0", region="DE")
        self.assertEqual(dev.token, "xtt-guard-tok")
        self.assertEqual(dev.ts_sign, "ts.1.guard-sig")
        self.assertEqual(dev.guard_priv_d, "11" * 32)
        self.assertEqual(dev.app_version, "48.2.0")
        self.assertEqual(dev.region, "DE")
        self.assertEqual(dev.headers()["x-tt-token"], "xtt-guard-tok")

    def test_session_bundle_maps_nested_and_legacy_ios_guard_keys(self) -> None:
        export = {
            "device_id": "7001",
            "install_id": "7002",
            "cookies": "sessionid=sid1",
            "extra_info": {
                "kTTAccountTokenGuardTicket": "ticket-legacy",
                "kTTAccountTokenGuardTSSign": "ts.1.legacy",
                "kTTAccountTokenGuardPrivD": "22" * 32,
            },
        }
        bundle = SessionBundle.from_dict(export)
        self.assertEqual(bundle.token, "ticket-legacy")
        self.assertEqual(bundle.ts_sign, "ts.1.legacy")
        self.assertEqual(bundle.guard_priv_d, "22" * 32)

    def test_ios_device_from_dict_maps_ktt_account_token_guard_keys(self) -> None:
        dev = IOSDevice.from_dict({
            "device_id": "7001",
            "install_id": "7002",
            "region": "DE",
            "kTTAccountTokenGuardXTTToken": "xtt-tok-2",
            "kTTAccountTokenGuardTsSign": "ts.1.sig-2",
            "guard_priv_d": "33" * 32,
        })
        self.assertEqual(dev.token, "xtt-tok-2")
        self.assertEqual(dev.ts_sign, "ts.1.sig-2")
        self.assertEqual(dev.guard_priv_d, "33" * 32)

    def test_save_and_load_session_env_preserves_guard_priv_d_and_dtoken_sign(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_path = os.path.join(td, ".secrets.env")
            Path(env_path).write_text(
                "TIKTOK_IOS_GUARD_TICKET='stale-ticket'\n"
                "TIKTOK_IOS_GUARD_TS_SIGN='stale-ts'\n"
                "TIKTOK_IOS_GUARD_PRIV_D='stale-priv'\n",
                encoding="utf-8",
            )
            dev = IOSDevice(
                device_id="7683480882107516436",
                install_id="7683482012775565076",
                region="DE",
                session_id="sid-1",
                token="fresh-xtt",
                ts_sign="ts.1.fresh",
                device_token="dtok-1",
                dtoken_sign="ts.1.dsig-1",
                guard_priv_d="44" * 32,
            )
            dev.save_session_env(env_path)

            loaded = IOSDevice(region="DE")
            loaded.load_session_env(env_path)
            self.assertEqual(loaded.token, "fresh-xtt")
            self.assertEqual(loaded.ts_sign, "ts.1.fresh")
            self.assertEqual(loaded.device_token, "dtok-1")
            self.assertEqual(loaded.dtoken_sign, "ts.1.dsig-1")
            self.assertEqual(loaded.guard_priv_d, "44" * 32)

            bundle = SessionBundle.from_file(env_path)
            self.assertEqual(bundle.token, "fresh-xtt")
            self.assertEqual(bundle.ts_sign, "ts.1.fresh")
            self.assertEqual(bundle.dtoken_sign, "ts.1.dsig-1")
            self.assertEqual(bundle.guard_priv_d, "44" * 32)

    def test_remote_signer_normalizes_bytes_guard_priv_d_and_forwards_ktt_export(self) -> None:
        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "headers": {
                        "X-Argus": "a",
                        "X-Gorgon": "g",
                        "X-Ladon": "l",
                        "X-Khronos": "1700000000",
                    },
                    "ts": 1700000000,
                    "guard_omitted": ["device_guard:device_token+dtoken_sign_missing"],
                },
            )

        signer = RemoteSigner("https://sign.example.com", "sk_test")
        signer._client = httpx.Client(transport=httpx.MockTransport(handler))
        signer.sign(
            query_string="aid=1233",
            path="/aweme/v1/create/aweme/",
            method="POST",
            device_platform="iphone",
            token="xtt-tok",
            ts_sign="ts.1.sig",
            guard_priv_d=bytes.fromhex("55" * 32),  # type: ignore[arg-type]
        )
        self.assertEqual(captured[0]["guard_priv_d"], "55" * 32)

        export = {
            "platform": "ios",
            "device_id": "7683480882107516436",
            "install_id": "7683482012775565076",
            "region": "DE",
            "app_version": "48.2.0",
            "kTTAccountTokenGuardXTTToken": "xtt-de",
            "kTTAccountTokenGuardTsSign": "ts.1.de",
            "guard_priv_d": "66" * 32,
            "cookies": {"sessionid": "sid-de"},
        }
        client = IOSClient.from_session(export, signer=signer, region="DE", build="48.2.0")
        cffi_resp = MagicMock(status_code=200, content=b'{"status_code":0}', headers={})
        cffi_sess = MagicMock()
        cffi_sess.post.return_value = cffi_resp
        with patch.object(client.transport, "_get_cffi_session", return_value=cffi_sess):
            resp = client.transport.post("/aweme/v1/create/aweme/", data={"text": "hi"}, write=True)
        self.assertEqual(resp["status_code"], 0)
        sign_req = captured[-1]
        self.assertEqual(sign_req["device_platform"], "iphone")
        self.assertEqual(sign_req["app_version"], "48.2.0")
        self.assertEqual(sign_req["token"], "xtt-de")
        self.assertEqual(sign_req["ts_sign"], "ts.1.de")
        self.assertEqual(sign_req["guard_priv_d"], "66" * 32)
        self.assertEqual(sign_req["device_token"], "")
        self.assertEqual(sign_req["dtoken_sign"], "")


class TestAsyncIOSGuardExportMapping(unittest.IsolatedAsyncioTestCase):
    async def test_async_ios_client_from_session_forwards_ktt_guard_fields(self) -> None:
        signer = MagicMock()
        signer.sign.return_value = ({"X-Argus": "a"}, 1700000000)
        export = {
            "platform": "ios",
            "device_id": "7683480882107516436",
            "install_id": "7683482012775565076",
            "region": "DE",
            "app_version": "48.2.0",
            "kTTAccountTokenGuardXTTToken": "xtt-async",
            "kTTAccountTokenGuardTsSign": "ts.1.async",
            "guard_priv_d": "77" * 32,
            "cookies": {"sessionid": "sid-async"},
        }
        client = AsyncIOSClient.from_session(export, signer=signer, region="DE", build="48.2.0")
        self.assertEqual(client.device.token, "xtt-async")
        self.assertEqual(client.device.ts_sign, "ts.1.async")
        self.assertEqual(client.device.guard_priv_d, "77" * 32)
        await client.transport._sign_and_guard(
            query_string="aid=1233",
            body=b"text=hi",
            path="/aweme/v1/create/aweme/",
            method="POST",
        )
        kw = signer.sign.call_args.kwargs
        self.assertEqual(kw["token"], "xtt-async")
        self.assertEqual(kw["ts_sign"], "ts.1.async")
        self.assertEqual(kw["guard_priv_d"], "77" * 32)
        self.assertEqual(kw["device_platform"], "iphone")

    def test_tiktok_api_factory_preserves_ktt_export_on_ios_48_2_0(self) -> None:
        export = {
            "platform": "ios",
            "device_id": "7683480882107516436",
            "install_id": "7683482012775565076",
            "kTTAccountTokenGuardXTTToken": "xtt-factory",
            "kTTAccountTokenGuardTsSign": "ts.1.factory",
            "guard_priv_d": "88" * 32,
            "cookies": {"sessionid": "sid-factory"},
        }
        client = tiktokflow.TikTokAPI(
            api_key="sk_test",
            platform="ios",
            region="DE",
            build="48.2.0",
            session=export,
        )
        try:
            self.assertEqual(client.device.token, "xtt-factory")
            self.assertEqual(client.device.ts_sign, "ts.1.factory")
            self.assertEqual(client.device.guard_priv_d, "88" * 32)
            self.assertEqual(client.device.region, "DE")
            self.assertEqual(client.device.app_version, "48.2.0")
        finally:
            client.close()

    def test_save_session_env_syncs_guard_xtt_and_ktt_aliases(self) -> None:
        import tempfile
        from pathlib import Path
        from tiktokflow.ios.device import IOSDevice

        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "TIKTOK_IOS_GUARD_XTT_TOKEN=old-xtt\n"
                "kTTAccountTokenGuardXTTToken=old-ktt-xtt\n"
                "kTTAccountTokenGuardTsSign=old-ktt-ts\n"
                "kTTAccountTokenGuardPrivD=old-ktt-priv\n",
                encoding="utf-8",
            )
            dev = IOSDevice(region="DE")
            dev.token = "new-xtt"
            dev.ts_sign = "new-ts"
            dev.guard_priv_d = "99" * 32
            dev.save_session_env(str(env_path))

            reloaded = IOSDevice(region="DE")
            reloaded.load_session_env(str(env_path))
            self.assertEqual(reloaded.token, "new-xtt")
            self.assertEqual(reloaded.ts_sign, "new-ts")
            self.assertEqual(reloaded.guard_priv_d, "99" * 32)
            text = env_path.read_text(encoding="utf-8")
            self.assertIn("TIKTOK_IOS_GUARD_XTT_TOKEN=new-xtt", text)
            self.assertIn("kTTAccountTokenGuardXTTToken=new-xtt", text)
            self.assertIn("kTTAccountTokenGuardTsSign=new-ts", text)
            self.assertIn(f"kTTAccountTokenGuardPrivD={'99' * 32}", text)


class TestIOSRawCookieAndIDCMapping(unittest.TestCase):
    def test_ios_device_from_dict_maps_raw_cookie_header(self) -> None:
        raw_hdr = (
            "sessionid=sid-full; sid_tt=st-1; store-idc=ycru; "
            "store-country-code=ru; store-country-sign=MEIE-test-sign; odin_tt=od-1"
        )
        dev = IOSDevice.from_dict({
            "device_id": "7001",
            "install_id": "7002",
            "region": "RU",
            "store_idc": "ycru",
            "raw_cookie_header": raw_hdr,
        })
        self.assertEqual(dev._raw_cookies, raw_hdr)
        self.assertEqual(dev.cookie_string(), raw_hdr)
        self.assertEqual(dev.store_country_sign, "MEIE-test-sign")

        # Round-trip through to_dict/from_dict preserves full raw cookie header.
        restored = IOSDevice.from_dict(dev.to_dict())
        self.assertEqual(restored.cookie_string(), raw_hdr)

        # Explicit _raw_cookies wins over raw_cookie_header.
        dev_explicit = IOSDevice.from_dict({
            "device_id": "7001",
            "install_id": "7002",
            "_raw_cookies": "sessionid=explicit",
            "raw_cookie_header": raw_hdr,
        })
        self.assertEqual(dev_explicit.cookie_string(), "sessionid=explicit")

        # cookie_string fallback also works when neither _raw_cookies nor raw_cookie_header is set.
        dev_cs = IOSDevice.from_dict({
            "device_id": "7001",
            "install_id": "7002",
            "cookie_string": "sessionid=from-cs; store-country-sign=sig-cs",
        })
        self.assertEqual(dev_cs.cookie_string(), "sessionid=from-cs; store-country-sign=sig-cs")
        self.assertEqual(dev_cs.store_country_sign, "sig-cs")

    def test_session_bundle_from_dict_reads_raw_cookie_header(self) -> None:
        raw_hdr = "sessionid=sid-bundle; store-idc=useastred; store-country-code=pl"
        bundle = SessionBundle.from_dict({
            "device_id": "7001",
            "install_id": "7002",
            "raw_cookie_header": raw_hdr,
        })
        self.assertEqual(bundle.raw_cookie_header, raw_hdr)
        self.assertEqual(bundle.cookies["sessionid"], "sid-bundle")
        self.assertEqual(bundle.store_idc, "useastred")
        self.assertEqual(bundle.region, "PL")

    def test_region_idc_ycru_and_useastred(self) -> None:
        from tiktokflow.core.region import (
            IDC_BASE_URLS,
            IDC_DOMAIN_SELECTION,
            resolve_domain_selection,
            resolve_idc_base_url,
            resolve_search_base_url,
        )

        self.assertEqual(IDC_BASE_URLS["ycru"], "https://api16-normal-ycru.tiktokv.com")
        self.assertEqual(
            resolve_idc_base_url("ycru", default="https://fallback.invalid"),
            "https://api16-normal-ycru.tiktokv.com",
        )
        self.assertEqual(
            resolve_domain_selection("ycru")["normal"],
            "https://api16-normal-ycru.tiktokv.com",
        )
        self.assertIn("ycru", IDC_DOMAIN_SELECTION)

        self.assertEqual(
            IDC_BASE_URLS["useastred"],
            "https://api16-normal-useastred.tiktokv.eu",
        )
        self.assertEqual(
            resolve_idc_base_url("USEASTRED", default="https://fallback.invalid"),
            "https://api16-normal-useastred.tiktokv.eu",
        )
        eu_domains = resolve_domain_selection("useastred")
        self.assertEqual(eu_domains["normal"], "https://api16-normal-useastred.tiktokv.eu")
        self.assertEqual(eu_domains["applog"], "https://log16-normal-no1a.tiktokv.eu")
        self.assertEqual(eu_domains["mssdk"], "https://mssdk16-normal-no1a.tiktokv.eu")
        self.assertEqual(eu_domains["search"], "https://search16-normal-no1a.tiktokv.eu")
        self.assertEqual(
            resolve_search_base_url("useastred"),
            "https://search16-normal-no1a.tiktokv.eu",
        )
        # Hyphenated cookie variant (`store-idc=us-eastred`) must also resolve cleanly.
        self.assertEqual(
            IDC_BASE_URLS["us-eastred"],
            "https://api16-normal-useastred.tiktokv.eu",
        )
        self.assertEqual(
            resolve_idc_base_url("us-eastred", default="https://fallback.invalid"),
            "https://api16-normal-useastred.tiktokv.eu",
        )
        self.assertEqual(
            resolve_domain_selection("us-eastred")["normal"],
            "https://api16-normal-useastred.tiktokv.eu",
        )

    def test_unwrap_ts_sign_and_pns_header_alias(self) -> None:
        import json

        from tiktokflow.core.session import unwrap_ts_sign
        from tiktokflow.ios.transport import IOSTransport

        wrapped = json.dumps({"ticket": "tk-123", "ts_sign": "ts.2.inner_token_xyz"})
        self.assertEqual(unwrap_ts_sign(wrapped), "ts.2.inner_token_xyz")
        self.assertEqual(unwrap_ts_sign({"ts_sign": "ts.2.dict_inner"}), "ts.2.dict_inner")
        self.assertEqual(unwrap_ts_sign("ts.2.plain"), "ts.2.plain")
        self.assertEqual(unwrap_ts_sign("{not-json"), "{not-json")

        payload = {
            "device_id": "7001",
            "install_id": "7002",
            "cookies": "sessionid=sid; store-idc=us-eastred; store-country-code=de",
            "ts_sign": wrapped,
            "extra_info": {"PNSRegionHeader": "UA|690791|703447"},
        }
        dev = IOSDevice.from_dict(payload)
        self.assertEqual(dev.ts_sign, "ts.2.inner_token_xyz")
        self.assertEqual(dev.pns_region, "UA|690791|703447")
        self.assertEqual(dev.store_idc, "us-eastred")
        tr = IOSTransport(device=dev, signer=object())
        self.assertEqual(tr.base_url, "https://api16-normal-useastred.tiktokv.eu")

        bundle = SessionBundle.from_dict(payload)
        self.assertEqual(bundle.ts_sign, "ts.2.inner_token_xyz")
        self.assertEqual(bundle.pns_region, "UA|690791|703447")


class TestIOSNetworkRegion(unittest.TestCase):
    def test_set_network_region_aligns_geo_without_touching_store_region(self) -> None:
        dev = IOSDevice(app_version="48.3.0", region="RU")
        dev.set_network_region("PL")
        self.assertEqual(dev.region, "RU")
        self.assertEqual(dev.store_country_code, "RU")
        self.assertEqual(dev.residence, "PL")
        self.assertEqual(dev.current_region, "PL")
        self.assertEqual(dev.sys_region, "PL")
        self.assertEqual(dev.pns_region, "PL|798544|858787")
        params = dev.common_params_v2()
        self.assertIn("residence=PL", params)
        self.assertIn("current_region=PL", params)
        self.assertIn("sys_region=PL", params)
        self.assertIn("op_region=RU", params)

    def test_from_session_network_region(self) -> None:
        from tiktokflow.core.fleet import prepare_session_client_args

        dev, _ = prepare_session_client_args(
            "ios",
            {
                "device_id": "7001",
                "install_id": "7002",
                "cookies": "sessionid=sid; store-country-code=ru",
                "platform": "ios",
                "app_version": "48.3.0",
            },
            region="RU",
            network_region="PL",
        )
        self.assertEqual(dev.residence, "PL")
        self.assertEqual(dev.current_region, "PL")
        self.assertEqual(dev.sys_region, "PL")
        self.assertEqual(dev.pns_region, "PL|798544|858787")


if __name__ == "__main__":
    unittest.main()
