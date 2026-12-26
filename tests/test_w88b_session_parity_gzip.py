"""Offline tests for W88-B: iOS 48.3.0 session/export parity and opt-in publish gzip."""
from __future__ import annotations

import gzip
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlparse

from tiktokflow.api.async_endpoints import AsyncUploadAPI
from tiktokflow.api.upload import CREATE_AWEME, CREATE_PHOTO, UploadAPI
from tiktokflow.core.fleet import prepare_session_client_args
from tiktokflow.core.session import SessionBundle
from tiktokflow.ios.async_transport import AsyncIOSTransport
from tiktokflow.ios.device import IOSDevice
from tiktokflow.ios.transport import IOSTransport


def _export(**overrides):
    """Synthetic iOS 48.3.0 phone export (no real credentials)."""
    data = {
        "platform": "ios",
        "device_id": "7000000000000000001",
        "install_id": "7000000000000000002",
        "cdid": "11111111-2222-3333-4444-555555555555",
        "openudid": "0123456789abcdef0123456789abcdef01234567",
        "idfv": "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
        "device_type": "iPhone9,4",
        "os_version": "15.8.8",
        "resolution": "1242*2208",
        "dpi": 401,
        "app_version": "48.3.0",
        "build_number": "483034",
        "region": "PL",
        "language": "ru",
        "locale": "ru-RU",
        "tz_name": "Europe/Moscow",
        "carrier_region": "",
        "mcc_mnc": "",
        "store_idc": "alisg",
        "user_agent": "TikTok 48.3.0 rv:483034 (iPhone; iOS 15.8.8; ru_PL) Cronet",
        "cookies": {
            "store-idc": "alisg",
            "store-country-code": "ru",
            "store-country-code-src": "uid",
            "install_id": "7000000000000000002",
            "sessionid": "fake-session-id",
            "sessionid_ss": "fake-session-id",
            "sid_tt": "fake-session-id",
            "uid_tt": "fake-uid-tt",
            "ttreq": "1$fake-ttreq",
            "store-country-sign": "fake-store-country-sign",
        },
        "_raw_cookies": (
            "store-idc=alisg; store-country-code=ru; store-country-code-src=uid; "
            "install_id=7000000000000000002; sessionid=fake-session-id; "
            "sessionid_ss=fake-session-id; sid_tt=fake-session-id; uid_tt=fake-uid-tt; "
            "ttreq=1$fake-ttreq; store-country-sign=fake-store-country-sign"
        ),
        "raw_cookie_header": (
            "store-idc=alisg; store-country-code=ru; store-country-code-src=uid; "
            "install_id=7000000000000000002; sessionid=fake-session-id; "
            "sessionid_ss=fake-session-id; sid_tt=fake-session-id; uid_tt=fake-uid-tt; "
            "ttreq=1$fake-ttreq; store-country-sign=fake-store-country-sign"
        ),
        "extra_info": {
            "account_region": "ru",
            "aid": 1233,
            "app_language": "ru",
            "app_version": "48.3.0",
            "build_number": 483034,
            "carrier_region": "",
            "content_language": "ru,uk",
            "current_region": "RU",
            "device_type": "iPhone9,4",
            "language": "ru",
            "locale": "ru-RU",
            "mcc_mnc": "",
            "op_region": "RU",
            "os_version": "15.8.8",
            "residence": "RU",
            "sys_region": "PL",
            "tz_name": "Europe/Moscow",
            "tz_offset": 10800,
        },
    }
    data.update(overrides)
    return data


def _v2_map(dev):
    return dict(parse_qsl(dev.common_params_v2(), keep_blank_values=True))


class TestIOSExportHydration(unittest.TestCase):
    def test_from_dict_hydrates_store_tz_cookies_and_split_regions(self) -> None:
        export = _export()
        dev = IOSDevice.from_dict(export)

        self.assertEqual(dev.store_country_code, "RU")
        self.assertEqual(dev.store_idc, "alisg")
        self.assertEqual(dev.timezone_name, "Europe/Moscow")
        self.assertEqual(dev.timezone_offset, "10800")
        self.assertEqual(dev.language, "ru")
        self.assertEqual(dev.locale, "ru-RU")
        self.assertEqual(dev.content_language, "ru,uk")
        self.assertEqual(dev.sys_region, "PL")
        self.assertEqual(dev.op_region, "RU")
        self.assertEqual(dev.residence, "RU")
        self.assertEqual(dev.current_region, "RU")
        self.assertTrue(dev.is_authenticated)
        self.assertEqual(dev.session_id, "fake-session-id")
        self.assertEqual(dev.store_country_sign, "fake-store-country-sign")
        self.assertEqual(dev.cookie_string(), export["_raw_cookies"])
        self.assertEqual(dev.user_agent, export["user_agent"])

        v2 = dev.common_params_v2()
        self.assertEqual(len(v2), 469)
        self.assertIn("tz_name=Europe/Moscow", v2)
        self.assertNotIn("Europe%2FMoscow", v2)
        self.assertIn("channel=App%20Store", v2)
        fields = _v2_map(dev)
        self.assertEqual(fields["account_region"], "ru")
        self.assertEqual(fields["sys_region"], "PL")
        self.assertEqual(fields["op_region"], "RU")
        self.assertEqual(fields["residence"], "RU")
        self.assertEqual(fields["current_region"], "RU")
        self.assertEqual(fields["tz_name"], "Europe/Moscow")
        self.assertEqual(fields["content_language"], "ru,uk")

        hdrs = {k.lower(): v for k, v in dev._headers_483().items()}
        self.assertEqual(hdrs["rpc-persist-pns-region-1"], "PL|798544|858787")

    def test_from_dict_and_bundle_network_region_match_genuine_fields(self) -> None:
        export = _export()
        dev_dict = IOSDevice.from_dict(export)
        dev_dict.set_network_region("PL")
        dev_bundle, _ = prepare_session_client_args("ios", export, network_region="PL")
        dev_to_device = SessionBundle.from_dict(export).to_device("ios")
        dev_to_device.set_network_region("PL")

        expected_sha = hashlib.sha256(dev_dict.common_params_v2().encode()).hexdigest()
        for dev in (dev_dict, dev_bundle, dev_to_device):
            self.assertEqual(len(dev.common_params_v2()), 469)
            self.assertEqual(
                hashlib.sha256(dev.common_params_v2().encode()).hexdigest(),
                expected_sha,
            )
            fields = _v2_map(dev)
            self.assertEqual(fields["account_region"], "ru")
            self.assertEqual(fields["tz_name"], "Europe/Moscow")
            self.assertEqual(fields["residence"], "PL")
            self.assertEqual(fields["current_region"], "PL")
            self.assertEqual(fields["sys_region"], "PL")
            self.assertEqual(fields["op_region"], "RU")
            self.assertEqual(fields["language"], "ru")
            self.assertEqual(fields["locale"], "ru-RU")
            self.assertEqual(fields["content_language"], "ru,uk")
            self.assertEqual(dev.store_country_code, "RU")
            self.assertEqual(dev.store_idc, "alisg")
            self.assertTrue(dev.is_authenticated)
            self.assertEqual(dev.pns_region, "PL|798544|858787")

    def test_bundle_preserves_export_geo_without_network_override(self) -> None:
        bundle = SessionBundle.from_dict(_export())
        self.assertEqual(bundle.region, "RU")
        self.assertEqual(bundle.tz_name, "Europe/Moscow")
        self.assertEqual(bundle.content_language, "ru,uk")
        self.assertEqual(bundle.sys_region, "PL")
        self.assertEqual(bundle.op_region, "RU")
        self.assertEqual(bundle.residence, "RU")
        self.assertEqual(bundle.current_region, "RU")
        self.assertEqual(bundle.store_country_sign, "fake-store-country-sign")

        dev = bundle.to_device("ios")
        self.assertEqual(dev.store_country_code, "RU")
        self.assertEqual(dev.timezone_name, "Europe/Moscow")
        self.assertEqual(dev.content_language, "ru,uk")
        self.assertEqual(dev.sys_region, "PL")
        self.assertEqual(dev.op_region, "RU")
        self.assertEqual(dev.residence, "RU")
        self.assertEqual(dev.current_region, "RU")
        self.assertEqual(dev.pns_region, "PL|798544|858787")
        fields = _v2_map(dev)
        self.assertEqual(fields["account_region"], "ru")
        self.assertEqual(fields["sys_region"], "PL")
        self.assertEqual(fields["residence"], "RU")
        self.assertEqual(fields["current_region"], "RU")
        self.assertEqual(fields["tz_name"], "Europe/Moscow")

    def test_gg_style_export_uses_its_own_region_timezone_language(self) -> None:
        export = _export(
            region="UA",
            language="de",
            locale="de-DE",
            tz_name="Europe/Berlin",
            store_idc="maliva",
            user_agent="TikTok 48.3.0 rv:483034 (iPhone; iOS 15.8.8; de_UA) Cronet",
            cookies={
                "store-idc": "maliva",
                "store-country-code": "de",
                "sessionid": "fake-session-id",
                "store-country-sign": "fake-de-sign",
            },
            _raw_cookies=(
                "store-idc=maliva; store-country-code=de; sessionid=fake-session-id; "
                "store-country-sign=fake-de-sign"
            ),
            raw_cookie_header=(
                "store-idc=maliva; store-country-code=de; sessionid=fake-session-id; "
                "store-country-sign=fake-de-sign"
            ),
            extra_info={
                "account_region": "de",
                "app_language": "de",
                "content_language": "de",
                "current_region": "UA",
                "language": "de",
                "locale": "de-DE",
                "op_region": "DE",
                "residence": "UA",
                "sys_region": "UA",
                "tz_name": "Europe/Berlin",
                "tz_offset": 3600,
            },
        )
        for dev in (
            IOSDevice.from_dict(export),
            SessionBundle.from_dict(export).to_device("ios"),
        ):
            fields = _v2_map(dev)
            self.assertEqual(dev.store_country_code, "DE")
            self.assertEqual(dev.store_idc, "maliva")
            self.assertEqual(dev.timezone_name, "Europe/Berlin")
            self.assertEqual(dev.timezone_offset, "3600")
            self.assertEqual(dev.language, "de")
            self.assertEqual(dev.locale, "de-DE")
            self.assertEqual(dev.content_language, "de")
            self.assertEqual(fields["account_region"], "de")
            self.assertEqual(fields["tz_name"], "Europe/Berlin")
            self.assertEqual(fields["language"], "de")
            self.assertEqual(fields["locale"], "de-DE")
            self.assertEqual(fields["sys_region"], "UA")
            self.assertEqual(fields["op_region"], "DE")
            self.assertEqual(fields["residence"], "UA")
            self.assertEqual(fields["current_region"], "UA")
            self.assertEqual(dev.user_agent, export["user_agent"])
            hdrs = {k.lower(): v for k, v in dev._headers_483().items()}
            self.assertEqual(hdrs["rpc-persist-pns-region-1"], "UA|690791|703446")
            self.assertEqual(dev.cookie_string().count("store-country-code=de"), 1)

    def test_flat_roundtrip_still_works(self) -> None:
        dev = IOSDevice.from_dict(_export())
        restored = IOSDevice.from_dict(dev.to_dict())
        self.assertEqual(restored.store_country_code, "RU")
        self.assertEqual(restored.timezone_name, "Europe/Moscow")
        self.assertTrue(restored.is_authenticated)
        self.assertEqual(restored.common_params_v2(), dev.common_params_v2())
        self.assertEqual(restored.cookie_string(), dev.cookie_string())


class _RecordingSigner:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def sign(self, **kw):
        self.calls.append(dict(kw))
        body = kw.get("body") or b""
        headers = {
            "X-Khronos": "1798285321",
            "X-Gorgon": "gorgon",
            "X-Argus": "argus",
            "X-Ladon": "ladon",
            "tt-ticket-guard-client-data": "ticket_guard_client_data",
            "tt-ticket-guard-public-key": "ticket_guard_pubkey",
            "tt-ticket-guard-version": "3",
            "tt-ticket-guard-iteration-version": "1",
        }
        if body:
            headers["X-SS-STUB"] = hashlib.md5(body).hexdigest().upper()
        return headers, 1798285321


class _FakeResp:
    status_code = 200
    content = b'{"status_code":0}'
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
            "method": method, "url": url,
            "headers": dict(headers or {}), "content": content,
        })
        return _FakeResp()


def _lower(headers):
    return {str(k).lower(): str(v) for k, v in headers.items()}


class TestIOS483PublishGzipOptIn(unittest.TestCase):
    def _dev(self):
        dev = IOSDevice.from_dict(_export())
        dev.set_network_region("PL")
        return dev

    def test_create_photo_default_stays_plain_and_gzip_is_opt_in(self) -> None:
        for path in (CREATE_PHOTO, CREATE_AWEME):
            for gzip_body in (False, True):
                with self.subTest(path=path, gzip_body=gzip_body):
                    dev = self._dev()
                    signer = _RecordingSigner()
                    transport = IOSTransport(
                        dev, signer=signer, base_url="https://api16-normal-c-alisg.tiktokv.com",
                    )
                    session = _FakeSyncSession()
                    params = {"text": "hello", "is_private": 0}
                    with patch.object(transport, "_get_cffi_session", return_value=session):
                        res = transport.post(
                            path, data=params, write=True, full_sign=True,
                            gzip_body=gzip_body,
                        )
                    self.assertEqual(res["status_code"], 0)
                    call = session.calls[0]
                    sign = signer.calls[0]
                    plain = b"text=hello&is_private=0"
                    self.assertEqual(sign["body"], plain)
                    self.assertEqual(sign["query_string"], dev.common_params_v2())
                    self.assertEqual(parse_qsl(urlparse(call["url"]).query, keep_blank_values=True), [])
                    self.assertTrue(call["url"].endswith(path + "?"))
                    lower = _lower(call["headers"])
                    self.assertEqual(lower["x-common-params-v2"], dev.common_params_v2())
                    self.assertEqual(lower["x-tt-store-region"], "ru")
                    self.assertEqual(lower["x-tt-store-region-src"], "uid")
                    self.assertEqual(lower["x-ss-stub"], hashlib.md5(plain).hexdigest().upper())
                    self.assertEqual(lower["content-type"], "application/x-www-form-urlencoded")
                    if gzip_body:
                        self.assertEqual(gzip.decompress(call["content"]), plain)
                        self.assertEqual(lower["x-bd-content-encoding"], "gzip")
                        self.assertNotIn("content-encoding", lower)
                    else:
                        self.assertEqual(call["content"], plain)
                        self.assertNotIn("x-bd-content-encoding", lower)
                        self.assertNotIn("content-encoding", lower)


class TestUploadPhotoGzipForwarding(unittest.TestCase):
    def test_sync_upload_photo_forwards_gzip_body_only_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "img.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0fake")
            for gzip_body in (False, True):
                with self.subTest(gzip_body=gzip_body):
                    class _Transport:
                        def __init__(self):
                            self.device = IOSDevice.from_dict(_export())
                            self.calls = []

                        def get(self, path, **kw):
                            return {
                                "photo_upload_config": {
                                    "imageHostName": "imagex.example",
                                    "uploadRegion": "DE",
                                    "authorization2": {
                                        "space_name": "img",
                                        "access_key_id": "ak",
                                        "secret_access_key": "sk",
                                        "session_token": "st",
                                    },
                                },
                            }

                        def post(self, path, **kw):
                            self.calls.append((path, kw))
                            return {"status_code": 0, "aweme_id": "1"}

                    t = _Transport()
                    api = UploadAPI(t)
                    with patch.object(
                        api, "_vod_upload_file",
                        return_value=("uri-1", {"ImageWidth": 1080, "ImageHeight": 1920}),
                    ):
                        api.upload_photo(
                            [str(img)], title="t", max_workers=1,
                            gzip_body=gzip_body,
                        )
                    posts = [kw for path, kw in t.calls if path == CREATE_PHOTO]
                    self.assertEqual(len(posts), 1)
                    if gzip_body:
                        self.assertIs(posts[0].get("gzip_body"), True)
                    else:
                        self.assertNotIn("gzip_body", posts[0])


class TestAsyncUploadPhotoGzipForwarding(unittest.IsolatedAsyncioTestCase):
    async def test_async_upload_photo_forwards_gzip_body(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "img.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0fake")

            class _Transport:
                def __init__(self):
                    self.device = IOSDevice.from_dict(_export())
                    self.calls = []

                async def get(self, path, **kw):
                    return {
                        "photo_upload_config": {
                            "imageHostName": "imagex.example",
                            "uploadRegion": "DE",
                            "authorization2": {
                                "space_name": "img",
                                "access_key_id": "ak",
                                "secret_access_key": "sk",
                                "session_token": "st",
                            },
                        },
                    }

                async def post(self, path, **kw):
                    self.calls.append((path, kw))
                    return {"status_code": 0, "aweme_id": "1"}

            async def _fake_vod(data, auth2, **kw):
                return "uri-1", {"ImageWidth": 1080, "ImageHeight": 1920}

            t = _Transport()
            api = AsyncUploadAPI(t)
            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                await api.upload_photo([str(img)], title="t", max_workers=1, gzip_body=True)
            posts = [kw for path, kw in t.calls if path == CREATE_PHOTO]
            self.assertEqual(len(posts), 1)
            self.assertIs(posts[0].get("gzip_body"), True)


class TestIOS483PublishGzipAsync(unittest.IsolatedAsyncioTestCase):
    async def test_async_create_photo_gzip_wire(self) -> None:
        dev = IOSDevice.from_dict(_export())
        dev.set_network_region("PL")
        signer = _RecordingSigner()
        transport = AsyncIOSTransport(
            dev, signer=signer, base_url="https://api16-normal-c-alisg.tiktokv.com",
        )
        session = _FakeAsyncSession()
        with patch.object(transport, "_get_session", return_value=session):
            res = await transport.post(
                CREATE_PHOTO, data={"text": "hi"}, write=True, full_sign=True,
                gzip_body=True,
            )
        self.assertEqual(res["status_code"], 0)
        call = session.calls[0]
        plain = b"text=hi"
        self.assertEqual(signer.calls[0]["body"], plain)
        self.assertEqual(signer.calls[0]["query_string"], dev.common_params_v2())
        self.assertEqual(gzip.decompress(call["content"]), plain)
        lower = _lower(call["headers"])
        self.assertEqual(lower["x-bd-content-encoding"], "gzip")
        self.assertNotIn("content-encoding", lower)
        self.assertEqual(lower["x-ss-stub"], hashlib.md5(plain).hexdigest().upper())
        self.assertEqual(lower["x-common-params-v2"], dev.common_params_v2())
        self.assertEqual(lower["x-tt-store-region"], "ru")
        self.assertEqual(lower["x-tt-store-region-src"], "uid")


if __name__ == "__main__":
    unittest.main()
