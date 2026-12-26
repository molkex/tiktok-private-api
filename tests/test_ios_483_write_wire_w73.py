"""Offline tests for iOS 48.3.0 write wire (like/follow/comment) — W73-B.

Covers:
  * common params in ``x-common-params-v2`` header + empty wire query ("?")
  * signer ``query_string`` = wire query + x-common-params-v2 (f14 input)
  * plain body -> MD5 (decoded) x-ss-stub / f13 input, gzip for follow/comment
  * ``x-tt-request-tag: n=0;s=-1``, x-opti-ut only on digg
  * ticket-guard preserved, tt-device-guard stripped, ObjC-only headers absent
  * 48.0.x / Android paths unchanged
"""
from __future__ import annotations

import gzip
import hashlib
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx

from tiktokflow.android.device import Device
from tiktokflow.api.async_endpoints import AsyncCommentAPI, AsyncSocialAPI
from tiktokflow.api.comment import CommentAPI
from tiktokflow.api.social import SocialAPI
from tiktokflow.ios.async_transport import AsyncIOSTransport
from tiktokflow.ios.device import IOS_483_COMMON_V2_ORDER, IOSDevice
from tiktokflow.ios.transport import IOSTransport
from tiktokflow.transport.async_base import AsyncMobileTransport
from tiktokflow.transport.base import MobileTransport

BASE = "https://api16-normal-ycru.tiktokv.com"


def _ios483(**kwargs) -> IOSDevice:
    defaults = dict(
        device_type="iPhone9,4",
        os_version="15.8.8",
        app_version="48.3.0",
        region="RU",
        language="ru",
        sys_region="PL",
        store_country_code="RU",
        session_id="sid_live",
        sid_tt="sid_tt_live",
        token="xtt_live",
        ts_sign="ts_sign_live",
        opti_ut="o" * 220,
    )
    defaults.update(kwargs)
    return IOSDevice(**defaults)


def _lower(headers: dict[str, str]) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in headers.items()}


class _RecordingSigner:
    """Mimics RemoteSigner /v1/sign for iOS write requests."""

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
            # Server emits both guards when device has tokens+signatures.
            "tt-device-guard-client-data": "device_guard_should_be_stripped",
            "tt-device-guard-iteration-version": "1",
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

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": dict(headers or {})})
        return _FakeResp()


class _FakeAsyncSession:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def request(self, method, url, headers=None, content=None, timeout=None):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": dict(headers or {}),
            "content": content,
        })
        return _FakeResp()


class TestIOS483CommonV2(unittest.TestCase):
    def test_common_params_v2_exact_wire_order_and_encoding(self) -> None:
        dev = _ios483()
        raw = dev.common_params_v2()
        qs = raw.split("&")
        self.assertEqual([part.split("=", 1)[0] for part in qs], list(IOS_483_COMMON_V2_ORDER))
        self.assertEqual(len(qs), 28)
        self.assertNotIn("openudid=", raw)
        self.assertNotIn("cdid=", raw)
        self.assertNotIn("idfv=", raw)
        self.assertNotIn("idfa=", raw)
        self.assertIn("channel=App%20Store", raw)
        self.assertNotIn("App+Store", raw)
        self.assertIn("content_language=ru,uk", raw)
        self.assertNotIn("%2C", raw)
        self.assertTrue(raw.startswith("residence=RU&device_id="))

    def test_480_device_has_no_483_wire_flag(self) -> None:
        dev = IOSDevice(app_version="48.0.0", region="RU")
        self.assertFalse(dev.uses_live_483_wire)


class TestIOS483SyncWrites(unittest.TestCase):
    def _setup(self, dev: IOSDevice | None = None):
        dev = dev or _ios483()
        signer = _RecordingSigner()
        transport = IOSTransport(dev, signer=signer, base_url=BASE)
        session = _FakeSyncSession()
        patcher = patch.object(transport, "_get_cffi_session", return_value=session)
        patcher.start()
        self.addCleanup(patcher.stop)
        return dev, signer, transport, session

    def _assert_common_wire_headers(self, dev, hdrs, *, opti_ut: bool) -> None:
        lower = _lower(hdrs)
        self.assertEqual(lower["x-common-params-v2"], dev.common_params_v2())
        self.assertEqual(lower["content-type"], "application/x-www-form-urlencoded")
        self.assertEqual(lower["x-tt-request-tag"], "n=0;s=-1")
        self.assertEqual(lower["x-ss-dp"], "1233")
        self.assertEqual(lower["x-bd-kmsv"], "0")
        self.assertEqual(lower["x-tt-store-region"], "ru")
        self.assertEqual(lower["x-tt-store-region-src"], "uid")
        self.assertEqual(lower["rpc-persist-pyxis-policy-1"], "1")
        self.assertEqual(lower["rpc-persist-pyxis-policy-v-tnc"], "1")
        self.assertEqual(lower["accept-encoding"], "gzip, deflate, br")
        self.assertIn("x-tt-trace-id", lower)
        self.assertIn("x-ss-stub", lower)
        # ticket guard preserved, device guard stripped (absent on live writes)
        self.assertEqual(lower["tt-ticket-guard-client-data"], "ticket_guard_client_data")
        self.assertEqual(lower["tt-ticket-guard-public-key"], "ticket_guard_pubkey")
        self.assertEqual(lower["tt-ticket-guard-version"], "3")
        self.assertEqual(lower["tt-ticket-guard-iteration-version"], "1")
        self.assertNotIn("tt-device-guard-client-data", lower)
        self.assertNotIn("tt-device-guard-iteration-version", lower)
        # ObjC-only / wire-absent headers
        for gone in (
            "x-metasec-event-source",
            "x-metasec-tspk-non-native",
            "x-metasec-tspk-original-url",
            "x-metasec-tspk-task-id",
            "x-ttnet-request-api-type",
            "x-ss-cookie",
            "tt-request-time",
        ):
            self.assertNotIn(gone, lower)
        self.assertEqual("x-opti-ut" in lower, opti_ut)
        if opti_ut:
            self.assertEqual(lower["x-opti-ut"], dev.opti_ut)

    def test_like_plain_body_empty_query_and_signer_input(self) -> None:
        dev, signer, transport, session = self._setup()
        res = SocialAPI(transport).like("7412345678901234567")
        self.assertEqual(res["status_code"], 0)
        expected_body = (
            b"aweme_id=7412345678901234567&channel_id=0"
            b"&dm_share_scene=0&enter_from=homepage_hot&type=1"
        )
        self.assertEqual(len(expected_body), 89)

        call = session.calls[0]
        self.assertEqual(parse_qs(urlparse(call["url"]).query, keep_blank_values=True), {})
        self.assertTrue(call["url"].endswith("/aweme/v1/commit/item/digg/?"))
        self.assertEqual(call["content"], expected_body)

        sign = signer.calls[0]
        self.assertEqual(sign["query_string"], dev.common_params_v2())
        self.assertEqual(sign["body"], expected_body)
        self.assertEqual(sign["path"], "/aweme/v1/commit/item/digg/")
        self.assertEqual(sign["method"], "POST")
        self.assertEqual(sign["token"], "xtt_live")
        self.assertEqual(sign["ts_sign"], "ts_sign_live")

        lower = _lower(call["headers"])
        self._assert_common_wire_headers(dev, call["headers"], opti_ut=True)
        self.assertEqual(lower["x-ss-stub"], hashlib.md5(expected_body).hexdigest().upper())
        self.assertNotIn("x-bd-content-encoding", lower)
        self.assertNotIn("content-encoding", lower)

    def test_unlike_omits_dm_share_scene(self) -> None:
        dev, signer, transport, session = self._setup()
        SocialAPI(transport).unlike("7412345678901234567")
        expected = (
            b"aweme_id=7412345678901234567&channel_id=0"
            b"&enter_from=homepage_hot&type=0"
        )
        self.assertEqual(len(expected), 72)
        self.assertEqual(session.calls[0]["content"], expected)
        self.assertEqual(signer.calls[0]["body"], expected)
        self.assertEqual(signer.calls[0]["query_string"], dev.common_params_v2())

    def test_signer_query_string_is_query_plus_common_v2(self) -> None:
        dev, signer, transport, session = self._setup()
        transport.post(
            "/aweme/v1/commit/item/digg/",
            params={"extra": "1"},
            data=b"x=1",
            write=True,
            full_sign=True,
        )
        self.assertTrue(session.calls[0]["url"].endswith("/aweme/v1/commit/item/digg/?extra=1"))
        self.assertEqual(
            signer.calls[0]["query_string"],
            "extra=1" + dev.common_params_v2(),
        )
        self.assertEqual(
            _lower(session.calls[0]["headers"])["x-common-params-v2"],
            dev.common_params_v2(),
        )

    def test_follow_gzip_signed_over_decoded_body(self) -> None:
        dev, signer, transport, session = self._setup()
        SocialAPI(transport).follow(
            "7412345678901234567",
            sec_user_id="MS4wLjABAAAAsec7",
            channel_id=0,
            from_page=18,
            from_pre=0,
            item_id="7300000000000000001",
        )
        call = session.calls[0]
        self.assertTrue(call["url"].endswith("/aweme/v1/commit/follow/user/?"))
        self.assertEqual(parse_qs(urlparse(call["url"]).query, keep_blank_values=True), {})
        wire_body = call["content"]
        plain = gzip.decompress(wire_body)
        fields = parse_qs(plain.decode(), keep_blank_values=True)
        self.assertEqual(
            list(fields.keys()),
            [
                "action_time", "channel_id", "from", "from_pre",
                "is_network_available", "item_id", "sec_user_id", "type", "user_id",
            ],
        )
        self.assertNotIn("previous_page", fields)
        self.assertEqual(fields["type"], ["1"])
        self.assertEqual(fields["from"], ["18"])

        sign = signer.calls[0]
        self.assertEqual(sign["body"], plain)
        self.assertEqual(sign["query_string"], dev.common_params_v2())
        self.assertEqual(sign["path"], "/aweme/v1/commit/follow/user/")

        lower = _lower(call["headers"])
        self._assert_common_wire_headers(dev, call["headers"], opti_ut=False)
        self.assertEqual(lower["x-bd-content-encoding"], "gzip")
        self.assertNotIn("content-encoding", lower)
        self.assertEqual(lower["x-ss-stub"], hashlib.md5(plain).hexdigest().upper())

    def test_unfollow_gzip_action_zero(self) -> None:
        dev, signer, transport, session = self._setup()
        SocialAPI(transport).unfollow("42", sec_user_id="sec42")
        plain = gzip.decompress(session.calls[0]["content"])
        fields = parse_qs(plain.decode(), keep_blank_values=True)
        self.assertEqual(fields["type"], ["0"])
        self.assertEqual(signer.calls[0]["body"], plain)
        self.assertEqual(
            _lower(session.calls[0]["headers"])["x-bd-content-encoding"], "gzip",
        )

    def test_comment_publish_gzip_empty_query(self) -> None:
        dev, signer, transport, session = self._setup()
        CommentAPI(transport).publish("7412345678901234567", "hello", reply_id="cid1")
        call = session.calls[0]
        self.assertTrue(call["url"].endswith("/aweme/v1/comment/publish/?"))
        self.assertEqual(parse_qs(urlparse(call["url"]).query, keep_blank_values=True), {})
        plain = gzip.decompress(call["content"])
        fields = parse_qs(plain.decode(), keep_blank_values=True)
        self.assertEqual(fields["aweme_id"], ["7412345678901234567"])
        self.assertEqual(fields["text"], ["hello"])
        self.assertEqual(fields["reply_id"], ["cid1"])
        sign = signer.calls[0]
        self.assertEqual(sign["body"], plain)
        self.assertEqual(sign["query_string"], dev.common_params_v2())
        self.assertEqual(sign["path"], "/aweme/v1/comment/publish/")
        lower = _lower(call["headers"])
        self._assert_common_wire_headers(dev, call["headers"], opti_ut=False)
        self.assertEqual(lower["x-bd-content-encoding"], "gzip")
        self.assertEqual(lower["x-ss-stub"], hashlib.md5(plain).hexdigest().upper())

    def test_comment_delete_gzip_empty_query(self) -> None:
        dev, signer, transport, session = self._setup()
        CommentAPI(transport).delete("7412345678901234567", "cid9")
        call = session.calls[0]
        self.assertTrue(call["url"].endswith("/aweme/v1/comment/delete/?"))
        plain = gzip.decompress(call["content"])
        fields = parse_qs(plain.decode(), keep_blank_values=True)
        self.assertEqual(fields["cid"], ["cid9"])
        self.assertEqual(signer.calls[0]["body"], plain)
        self.assertEqual(signer.calls[0]["query_string"], dev.common_params_v2())
        lower = _lower(call["headers"])
        self._assert_common_wire_headers(dev, call["headers"], opti_ut=False)
        self.assertEqual(lower["x-bd-content-encoding"], "gzip")

    def test_ios_480_write_path_unchanged(self) -> None:
        dev = IOSDevice(app_version="48.0.0", region="US", session_id="sid")
        signer = _RecordingSigner()
        transport = IOSTransport(dev, signer=signer, base_url=BASE)
        session = _FakeSyncSession()
        with patch.object(transport, "_get_cffi_session", return_value=session):
            SocialAPI(transport).like("7412345678901234567")
        call = session.calls[0]
        parsed = urlparse(call["url"])
        qs = parse_qs(parsed.query, keep_blank_values=True)
        self.assertIn("aweme_id", qs)
        self.assertIn("device_id", qs)
        self.assertEqual(signer.calls[0]["query_string"], parsed.query)
        self.assertEqual(signer.calls[0]["body"], b"body=null")
        lower = _lower(call["headers"])
        self.assertNotIn("x-common-params-v2", lower)
        self.assertFalse(call["url"].endswith("/?"))

    def test_ios_480_follow_not_gzipped(self) -> None:
        dev = IOSDevice(app_version="48.0.0", region="US", session_id="sid")
        signer = _RecordingSigner()
        transport = IOSTransport(dev, signer=signer, base_url=BASE)
        session = _FakeSyncSession()
        with patch.object(transport, "_get_cffi_session", return_value=session):
            SocialAPI(transport).follow("7", sec_user_id="sec7")
        call = session.calls[0]
        self.assertNotIn("x-bd-content-encoding", _lower(call["headers"]))
        self.assertNotIn("content-encoding", _lower(call["headers"]))
        self.assertIn(b"previous_page=", call["content"])
        self.assertEqual(signer.calls[0]["body"], call["content"])
        self.assertIn("device_id=", signer.calls[0]["query_string"])
        self.assertNotIn("x-common-params-v2", _lower(call["headers"]))

    def test_android_write_path_unchanged(self) -> None:
        dev = Device(region="US")
        signer = _RecordingSigner()
        transport = MobileTransport(dev, signer=signer, base_url=BASE)
        session = _FakeSyncSession()
        with patch.object(transport, "_get_cffi_session", return_value=session):
            SocialAPI(transport).follow("7", sec_user_id="sec7")
        call = session.calls[0]
        self.assertIn("device_id=", call["url"].split("?")[1])
        self.assertNotIn("x-common-params-v2", _lower(call["headers"]))
        self.assertNotIn("x-bd-content-encoding", _lower(call["headers"]))
        self.assertEqual(signer.calls[0]["body"], call["content"])


class TestIOS483AsyncWrites(unittest.IsolatedAsyncioTestCase):
    def _setup(self):
        dev = _ios483()
        signer = _RecordingSigner()
        transport = AsyncIOSTransport(dev, signer=signer, base_url=BASE)
        session = _FakeAsyncSession()
        return dev, signer, transport, session

    async def test_async_like_follow_comment(self) -> None:
        dev, signer, transport, session = self._setup()
        with patch.object(transport, "_get_session", return_value=session):
            await AsyncSocialAPI(transport).like("7412345678901234567")
            await AsyncSocialAPI(transport).follow(
                "42", sec_user_id="sec42", channel_id=0, from_page=18, from_pre=0,
            )
            await AsyncCommentAPI(transport).publish("7412345678901234567", "hi", reply_id="c1")
        self.assertEqual(len(session.calls), 3)

        like_call, follow_call, comment_call = session.calls
        self.assertTrue(like_call["url"].endswith("/aweme/v1/commit/item/digg/?"))
        self.assertEqual(like_call["content"], (
            b"aweme_id=7412345678901234567&channel_id=0"
            b"&dm_share_scene=0&enter_from=homepage_hot&type=1"
        ))
        self.assertNotIn("x-bd-content-encoding", _lower(like_call["headers"]))
        self.assertEqual(_lower(like_call["headers"])["x-tt-request-tag"], "n=0;s=-1")
        self.assertEqual(_lower(like_call["headers"])["x-common-params-v2"], dev.common_params_v2())

        self.assertTrue(follow_call["url"].endswith("/aweme/v1/commit/follow/user/?"))
        follow_plain = gzip.decompress(follow_call["content"])
        self.assertEqual(signer.calls[1]["body"], follow_plain)
        self.assertEqual(_lower(follow_call["headers"])["x-bd-content-encoding"], "gzip")
        self.assertNotIn("x-opti-ut", _lower(follow_call["headers"]))

        self.assertTrue(comment_call["url"].endswith("/aweme/v1/comment/publish/?"))
        comment_plain = gzip.decompress(comment_call["content"])
        self.assertEqual(parse_qs(comment_plain.decode())["text"], ["hi"])
        self.assertEqual(signer.calls[2]["body"], comment_plain)
        self.assertEqual(_lower(comment_call["headers"])["x-bd-content-encoding"], "gzip")
        self.assertNotIn("tt-device-guard-client-data", _lower(comment_call["headers"]))
        self.assertEqual(
            _lower(comment_call["headers"])["tt-ticket-guard-client-data"],
            "ticket_guard_client_data",
        )
        for call in signer.calls:
            self.assertEqual(call["query_string"], dev.common_params_v2())

    async def test_async_mobile_transport_483_follow(self) -> None:
        dev = _ios483()
        signer = _RecordingSigner()
        captured: list[httpx.Request] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={"status_code": 0})

        client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        transport = AsyncMobileTransport(dev, signer=signer, client=client, base_url=BASE)
        try:
            await AsyncSocialAPI(transport).follow("42", sec_user_id="sec42", channel_id=0)
        finally:
            await transport.close()
        req = captured[0]
        self.assertIn("/aweme/v1/commit/follow/user/?", str(req.url))
        self.assertEqual(req.url.query, b"")
        headers = {k.lower(): v for k, v in req.headers.items()}
        self.assertEqual(headers["x-common-params-v2"], dev.common_params_v2())
        self.assertEqual(headers["x-bd-content-encoding"], "gzip")
        self.assertEqual(headers["x-tt-request-tag"], "n=0;s=-1")
        self.assertNotIn("tt-device-guard-client-data", headers)
        self.assertEqual(headers["tt-ticket-guard-client-data"], "ticket_guard_client_data")
        plain = gzip.decompress(req.content)
        self.assertEqual(signer.calls[0]["body"], plain)
        self.assertEqual(signer.calls[0]["query_string"], dev.common_params_v2())
        self.assertEqual(headers["x-ss-stub"], hashlib.md5(plain).hexdigest().upper())


if __name__ == "__main__":
    unittest.main()
