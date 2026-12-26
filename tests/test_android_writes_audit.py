"""Offline audit tests for Android write endpoints, signing/guard headers, x-ss-stub, region/host, and sync/async parity."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs

import httpx

from tiktokflow.android import AndroidClient, Device
from tiktokflow.android.async_client import AsyncAndroidClient
from tiktokflow.api.async_endpoints import (
    AsyncCommentAPI,
    AsyncDMAPI,
    AsyncSocialAPI,
    AsyncVideoAPI,
)
from tiktokflow.api.comment import CommentAPI
from tiktokflow.api.dm import DMAPI
from tiktokflow.api.social import SocialAPI
from tiktokflow.api.video import VideoAPI
from tiktokflow.core.region import IDC_BASE_URLS
from tiktokflow.transport.async_base import AsyncMobileTransport
from tiktokflow.transport.base import MobileTransport


def _make_device(**overrides) -> Device:
    defaults = dict(
        device_id="7711223344556677889",
        install_id="7711223344556677890",
        region="DE",
        store_country_code="DE",
        store_idc="alisg",
        language="de",
        device_token="dtok_test",
        dtoken_sign="dsign_test",
        ts_sign="tsign_test",
        guard_priv_d="priv_d_test",
        token="xtt_tok_test",
    )
    defaults.update(overrides)
    return Device(**defaults)


def _mock_signer():
    signer = MagicMock()
    signer.sign.return_value = (
        {
            "X-Argus": "argus_val",
            "X-Gorgon": "gorgon_val",
            "tt-ticket-guard-client-data": "guard_val",
            "x-ss-stub": "STUB_HASH",
        },
        1700000000,
    )
    return signer


class TestTransportWriteHeadersAndRegion(unittest.TestCase):
    def test_sync_transport_forwards_argus_guard_stub_and_region(self) -> None:
        dev = _make_device()
        signer = _mock_signer()
        tr = MobileTransport(dev, signer=signer)
        self.assertEqual(tr.base_url, IDC_BASE_URLS["alisg"])

        captured: dict = {}

        def _fake_read(method, full_url, hdrs, body_bytes, json_data=None):
            captured["method"] = method
            captured["url"] = full_url
            captured["headers"] = hdrs
            captured["body"] = body_bytes
            return httpx.Response(200, json={"status_code": 0})

        tr._cffi_read = _fake_read  # type: ignore[method-assign]

        # POST with body preserves x-ss-stub and deduplicates Content-Type
        tr.post(
            "/aweme/v1/commit/item/digg/",
            params={"aweme_id": "123", "type": 1},
            content=b"body=null",
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            full_sign=True,
        )
        sign_kw = signer.sign.call_args.kwargs
        self.assertEqual(sign_kw["guard_priv_d"], "priv_d_test")
        self.assertEqual(sign_kw["ts_sign"], "tsign_test")
        self.assertEqual(sign_kw["dtoken_sign"], "dsign_test")
        self.assertEqual(sign_kw["body"], b"body=null")
        self.assertTrue(captured["url"].startswith(IDC_BASE_URLS["alisg"]))
        self.assertEqual(captured["headers"]["X-Argus"], "argus_val")
        self.assertEqual(captured["headers"]["tt-ticket-guard-client-data"], "guard_val")
        self.assertEqual(captured["headers"]["x-ss-stub"], "STUB_HASH")
        self.assertEqual(captured["headers"]["x-tt-store-region"], "de")
        self.assertEqual(captured["headers"]["rpc-persist-pns-region-1"], "DE|2921044")
        ct_keys = [k for k in captured["headers"] if k.lower() == "content-type"]
        self.assertEqual(ct_keys, ["Content-Type"])

        # POST without body strips stale x-ss-stub from signer response
        tr.post("/aweme/v1/aweme/collect/", params={"aweme_id": "123", "action": 1}, full_sign=True)
        self.assertFalse(any(k.lower() == "x-ss-stub" for k in captured["headers"]))
        tr.close()


class TestAsyncTransportWriteHeadersAndRegion(unittest.IsolatedAsyncioTestCase):
    async def test_async_transport_dedups_headers_routes_idc_and_handles_stub(self) -> None:
        dev = _make_device()
        signer = _mock_signer()
        captured: list[httpx.Request] = []

        async def _handler(req: httpx.Request) -> httpx.Response:
            captured.append(req)
            return httpx.Response(200, json={"status_code": 0})

        client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        tr = AsyncMobileTransport(dev, signer=signer, client=client)
        self.assertEqual(tr.base_url, IDC_BASE_URLS["alisg"])

        # POST with body + write=True preserves x-ss-stub and deduplicates Content-Type
        await tr.post(
            "/aweme/v1/commit/follow/user/",
            content=b"user_id=1&type=1",
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            write=True,
            full_sign=True,
        )
        req1 = captured[0]
        self.assertTrue(str(req1.url).startswith(IDC_BASE_URLS["alisg"]))
        self.assertEqual(req1.headers.get("X-Argus"), "argus_val")
        self.assertEqual(req1.headers.get("tt-ticket-guard-client-data"), "guard_val")
        self.assertEqual(req1.headers.get("x-ss-stub"), "STUB_HASH")
        self.assertEqual(req1.headers.get("x-tt-store-region"), "de")
        self.assertEqual(req1.headers.get("rpc-persist-pns-region-1"), "DE|2921044")
        self.assertEqual(len(req1.headers.get_list("content-type")), 1)
        sign_kw = signer.sign.call_args.kwargs
        self.assertEqual(sign_kw["guard_priv_d"], "priv_d_test")
        self.assertEqual(sign_kw["ts_sign"], "tsign_test")
        self.assertEqual(sign_kw["dtoken_sign"], "dsign_test")

        # POST without body strips stale x-ss-stub
        await tr.post("/aweme/v1/aweme/collect/", params={"aweme_id": "123", "action": 1}, write=True, full_sign=True)
        self.assertNotIn("x-ss-stub", captured[1].headers)
        await tr.close()


class TestWriteEndpointsParity(unittest.IsolatedAsyncioTestCase):
    async def test_social_like_follow_repost_block_parity(self) -> None:
        st = MagicMock()
        st.post.return_value = {"status_code": 0}
        at = MagicMock()
        at.post = AsyncMock(return_value={"status_code": 0})

        SocialAPI(st).like("111", enter_from="personal_homepage", channel_id=5)
        await AsyncSocialAPI(at).like("111", enter_from="personal_homepage", channel_id=5)
        self.assertEqual(st.post.call_args.args, at.post.call_args.args)
        self.assertEqual(st.post.call_args.kwargs, at.post.call_args.kwargs)
        self.assertEqual(st.post.call_args.kwargs["content"], b"body=null")
        self.assertEqual(st.post.call_args.kwargs["params"]["friends_upvote"], "false")
        self.assertTrue(st.post.call_args.kwargs["write"])
        self.assertTrue(st.post.call_args.kwargs["full_sign"])

        SocialAPI(st).follow("222", raw=True)
        await AsyncSocialAPI(at).follow("222", raw=True)
        self.assertTrue(at.post.call_args.kwargs["write"])
        self.assertTrue(at.post.call_args.kwargs["raw"])
        self.assertTrue(at.post.call_args.kwargs["full_sign"])

        SocialAPI(st).unfollow("222", raw=True)
        await AsyncSocialAPI(at).unfollow("222", raw=True)
        self.assertTrue(at.post.call_args.kwargs["raw"])
        self.assertEqual(parse_qs(at.post.call_args.kwargs["data"].decode())["type"], ["0"])

        for fn_name, args in (
            ("block", ("333",)),
            ("remove_follower", ("333",)),
            ("repost", ("444",)),
            ("unrepost", ("444",)),
        ):
            getattr(SocialAPI(st), fn_name)(*args)
            await getattr(AsyncSocialAPI(at), fn_name)(*args)
            self.assertEqual(st.post.call_args.args, at.post.call_args.args)
            self.assertEqual(st.post.call_args.kwargs, at.post.call_args.kwargs)
            self.assertTrue(at.post.call_args.kwargs["write"])
            self.assertTrue(at.post.call_args.kwargs["full_sign"])

    async def test_comment_and_collect_write_flags(self) -> None:
        st = MagicMock()
        st.post.return_value = {"status_code": 0}
        at = MagicMock()
        at.post = AsyncMock(return_value={"status_code": 0})

        CommentAPI(st).publish("111", "nice", reply_id="9")
        await AsyncCommentAPI(at).publish("111", "nice", reply_id="9")
        self.assertTrue(st.post.call_args.kwargs["write"])
        self.assertTrue(at.post.call_args.kwargs["write"])
        self.assertTrue(at.post.call_args.kwargs["full_sign"])

        for fn_name, args in (
            ("delete", ("111", "222")),
            ("digg", ("111", "222")),
            ("pin", ("111", "222")),
            ("unpin", ("111", "222")),
        ):
            getattr(CommentAPI(st), fn_name)(*args)
            await getattr(AsyncCommentAPI(at), fn_name)(*args)
            self.assertTrue(at.post.call_args.kwargs["write"])
            self.assertTrue(at.post.call_args.kwargs["full_sign"])

        VideoAPI(st).collect("555")
        await AsyncVideoAPI(at).collect("555")
        self.assertEqual(st.post.call_args.args, at.post.call_args.args)
        self.assertEqual(st.post.call_args.kwargs, at.post.call_args.kwargs)
        self.assertTrue(at.post.call_args.kwargs["full_sign"])

        VideoAPI(st).uncollect("555")
        await AsyncVideoAPI(at).uncollect("555")
        self.assertEqual(at.post.call_args.kwargs["params"]["action"], 0)

    async def test_dm_send_uses_protobuf_envelope_in_sync_and_async(self) -> None:
        proto_reply = {
            "_raw": {
                "1": [1],
                "3": [0],
                "4": [""],
                "6": [{"1": [{"1": ["srv_9"], "3": [0], "4": ["cid_1"], "9": ["tkt_new"]}]}],
                "7": ["log_9"],
            }
        }
        # Real decode_generic() stores _raw values as lists; also verify scalar fallback.
        detail_reply: dict = {"_raw": {"2": [77], "4": ["tkt_old"]}}

        def _post_route(path: str, *args, **kwargs):
            if path == "/v1/conversation/get_info_v2/":
                return detail_reply
            return proto_reply

        async def _async_post_route(path: str, *args, **kwargs):
            if path == "/v1/conversation/get_info_v2/":
                return detail_reply
            return proto_reply

        st = MagicMock()
        st.post.side_effect = _post_route

        at = MagicMock()
        at.post = AsyncMock(side_effect=_async_post_route)

        res_s = DMAPI(st).send("0:1:10:20", "hello", client_message_id="cid_1")
        res_a = await AsyncDMAPI(at).send("0:1:10:20", "hello", client_message_id="cid_1", to_user_id="20")

        self.assertEqual(res_s, res_a)
        self.assertTrue(res_a["ok"])
        self.assertEqual(res_a["server_message_id"], "srv_9")
        self.assertEqual(res_a["new_ticket"], "tkt_new")

        self.assertEqual(st.post.call_args.args, at.post.call_args.args)
        self.assertEqual(st.post.call_args.kwargs["content"], at.post.call_args.kwargs["content"])
        self.assertIsInstance(at.post.call_args.kwargs["content"], bytes)
        self.assertTrue(at.post.call_args.kwargs["write"])
        self.assertTrue(at.post.call_args.kwargs["full_sign"])
        self.assertEqual(at.post.call_args.kwargs["proto_mode"], "generic")

        from tiktokflow.core.proto_decode import decode_raw

        sent_env = decode_raw(at.post.call_args.kwargs["content"])
        sent_inner = sent_env[8][0][1][0]
        self.assertEqual(sent_inner[3], [77])
        self.assertEqual(sent_inner[7], ["tkt_old"])

        # Backwards-compatible scalar _raw fixture produces identical protobuf bytes.
        detail_reply = {"_raw": {"2": 77, "4": "tkt_old"}}
        res_s_scalar = DMAPI(st).send("0:1:10:20", "hello", client_message_id="cid_1")
        res_a_scalar = await AsyncDMAPI(at).send("0:1:10:20", "hello", client_message_id="cid_1")
        self.assertEqual(res_s_scalar, res_a_scalar)
        self.assertEqual(st.post.call_args.kwargs["content"], at.post.call_args.kwargs["content"])
        scalar_env = decode_raw(st.post.call_args.kwargs["content"])
        scalar_inner = scalar_env[8][0][1][0]
        self.assertEqual(scalar_inner[3], [77])
        self.assertEqual(scalar_inner[7], ["tkt_old"])

        DMAPI(st).create_group_conversation(["1", "2"], name="grp")
        await AsyncDMAPI(at).create_group_conversation(["1", "2"], name="grp")
        self.assertEqual(st.post.call_args.kwargs, at.post.call_args.kwargs)

    def test_android_client_oracle_account_parity(self) -> None:
        dev = _make_device()
        signer = _mock_signer()
        sc = AndroidClient(dev, signer=signer, oracle_account="acc_1")
        ac = AsyncAndroidClient(dev, signer=signer, oracle_account="acc_1")
        self.assertEqual(sc.oracle_account, ac.oracle_account)
        sc.close()


if __name__ == "__main__":
    unittest.main()
