"""Offline unit tests for DMAPI / AsyncDMAPI fixes (W56-A)."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

from tiktokflow.api.async_endpoints import AsyncDMAPI
from tiktokflow.api.dm import DMAPI, _decode_send_response, _is_send_ok, _raw_first
from tiktokflow.core.crypto import ProtoBuf
from tiktokflow.core.proto_decode import decode_generic, decode_raw


def _build_send_response_bytes(
    *,
    outer_status_code: int | None = 0,
    error_desc: str = "",
    inner_status: int | None = 0,
    include_inner_body: bool = True,
    server_message_id: str = "srv_1",
    client_message_id: str = "cid_1",
    new_ticket: str = "tkt_next",
) -> bytes:
    env_fields: dict[int, object] = {1: 1, 7: "log_1"}
    if outer_status_code is not None:
        env_fields[3] = outer_status_code
    if error_desc:
        env_fields[4] = error_desc
    if include_inner_body:
        inner_fields: dict[int, object] = {
            1: server_message_id,
            4: client_message_id,
            9: new_ticket,
        }
        if inner_status is not None:
            inner_fields[3] = inner_status
        resp_body = ProtoBuf({1: ProtoBuf(inner_fields).to_buf()}).to_buf()
        env_fields[6] = resp_body
    return ProtoBuf(env_fields).to_buf()


def _extract_sent_body(payload: bytes) -> dict:
    env = decode_raw(payload)
    return env[8][0][1][0]


class TestRawFirstHelper(unittest.TestCase):
    def test_unwraps_lists_tuples_and_keeps_scalars(self) -> None:
        self.assertEqual(_raw_first({"2": [77], "4": ["tkt"]}, 2), 77)
        self.assertEqual(_raw_first({"2": (88,), "4": ("tkt2",)}, "2"), 88)
        self.assertEqual(_raw_first({"4": ["tkt", "extra"]}, 4), "tkt")
        self.assertEqual(_raw_first({"2": 0, "4": ""}, 2), 0)
        self.assertEqual(_raw_first({"2": 0, "4": ""}, 4), "")
        self.assertEqual(_raw_first({"2": 77}, 2), 77)
        self.assertIsNone(_raw_first({"2": []}, 2))
        self.assertIsNone(_raw_first({"2": ()}, 2))
        self.assertIsNone(_raw_first({}, 2))
        self.assertIsNone(_raw_first("not-a-dict", 2))  # type: ignore[arg-type]

    def test_decode_send_response_handles_falsy_scalar_zero(self) -> None:
        decoded = _decode_send_response({"_raw": {"3": 0, "6": {"1": {"3": 0}}}})
        self.assertEqual(decoded["status_code"], 0)
        self.assertEqual(decoded["status"], 0)
        self.assertTrue(_is_send_ok(decoded))

    def test_is_send_ok_rejects_bool_values(self) -> None:
        self.assertFalse(_is_send_ok({"status_code": False, "status": 0}))
        self.assertFalse(_is_send_ok({"status_code": 0, "status": False}))


class TestDMAPISendAndCloudToken(unittest.IsolatedAsyncioTestCase):
    async def test_send_parses_real_decode_generic_detail_list_values(self) -> None:
        detail_buf = ProtoBuf({2: 77, 4: "tkt_old"}).to_buf()
        decoded_detail = decode_generic(detail_buf)
        self.assertEqual(decoded_detail["_raw"]["2"], [77])
        self.assertEqual(decoded_detail["_raw"]["4"], ["tkt_old"])

        reply = decode_generic(_build_send_response_bytes(outer_status_code=0, inner_status=0))

        st = MagicMock()
        st.get.return_value = decoded_detail
        st.post.return_value = reply

        at = MagicMock()
        at.get = AsyncMock(return_value=decoded_detail)
        at.post = AsyncMock(return_value=reply)

        res_s = DMAPI(st).send("0:1:10:20", "hi", client_message_id="cid_1")
        res_a = await AsyncDMAPI(at).send("0:1:10:20", "hi", client_message_id="cid_1")

        self.assertEqual(res_s, res_a)
        self.assertTrue(res_s["ok"])
        self.assertEqual(res_s["status_code"], 0)
        self.assertEqual(res_s["status"], 0)
        self.assertEqual(res_s["server_message_id"], "srv_1")
        self.assertEqual(res_s["new_ticket"], "tkt_next")

        sent_s = _extract_sent_body(st.post.call_args.kwargs["content"])
        sent_a = _extract_sent_body(at.post.call_args.kwargs["content"])
        self.assertEqual(sent_s, sent_a)
        self.assertEqual(sent_s[3], [77])
        self.assertEqual(sent_s[7], ["tkt_old"])

    async def test_send_scalar_fallback_and_non_str_ticket_ignored(self) -> None:
        st = MagicMock()
        st.get.return_value = {"_raw": {"2": 99, "4": "tkt_scalar"}}
        st.post.return_value = decode_generic(_build_send_response_bytes())

        at = MagicMock()
        at.get = AsyncMock(return_value={"_raw": {"2": 99, "4": "tkt_scalar"}})
        at.post = AsyncMock(return_value=decode_generic(_build_send_response_bytes()))

        DMAPI(st).send("0:1:10:20", "hi", client_message_id="cid_1")
        await AsyncDMAPI(at).send("0:1:10:20", "hi", client_message_id="cid_1")

        sent_s = _extract_sent_body(st.post.call_args.kwargs["content"])
        sent_a = _extract_sent_body(at.post.call_args.kwargs["content"])
        self.assertEqual(sent_s[3], [99])
        self.assertEqual(sent_s[7], ["tkt_scalar"])
        self.assertEqual(sent_s, sent_a)

        # Non-string ticket and bool short_id are safely ignored.
        st.get.return_value = {"_raw": {"2": [True], "4": [{"nested": 1}]}}
        at.get = AsyncMock(return_value={"_raw": {"2": [True], "4": [{"nested": 1}]}})

        DMAPI(st).send("0:1:10:20", "hi", client_message_id="cid_2")
        await AsyncDMAPI(at).send("0:1:10:20", "hi", client_message_id="cid_2")

        sent_s_bad = _extract_sent_body(st.post.call_args.kwargs["content"])
        sent_a_bad = _extract_sent_body(at.post.call_args.kwargs["content"])
        self.assertNotIn(3, sent_s_bad)
        self.assertNotIn(7, sent_s_bad)
        self.assertEqual(sent_s_bad, sent_a_bad)

    async def test_send_ok_checks_outer_and_inner_status(self) -> None:
        cases = [
            ("outer_0_inner_0", _build_send_response_bytes(outer_status_code=0, inner_status=0), True),
            ("outer_0_inner_none", _build_send_response_bytes(outer_status_code=0, inner_status=None), True),
            ("outer_0_no_body", _build_send_response_bytes(outer_status_code=0, include_inner_body=False), True),
            ("outer_0_inner_7", _build_send_response_bytes(outer_status_code=0, inner_status=7), False),
            ("outer_200001_inner_0", _build_send_response_bytes(outer_status_code=200001, inner_status=0), False),
            ("outer_500_no_body", _build_send_response_bytes(outer_status_code=500, include_inner_body=False), False),
            ("outer_none_inner_0", _build_send_response_bytes(outer_status_code=None, inner_status=0), False),
        ]
        for label, raw_bytes, expected_ok in cases:
            with self.subTest(label=label):
                reply = decode_generic(raw_bytes)
                st = MagicMock()
                st.post.return_value = reply
                at = MagicMock()
                at.post = AsyncMock(return_value=reply)

                res_s = DMAPI(st).send("0:1:10:20", "hi", ticket="tkt", client_message_id="cid")
                res_a = await AsyncDMAPI(at).send("0:1:10:20", "hi", ticket="tkt", client_message_id="cid")

                self.assertEqual(res_s, res_a)
                self.assertIs(res_s["ok"], expected_ok)

    async def test_send_empty_raw_does_not_crash_and_is_not_ok(self) -> None:
        st = MagicMock()
        st.get.return_value = {"_raw": {}}
        st.post.return_value = {}
        at = MagicMock()
        at.get = AsyncMock(return_value={"_raw": {}})
        at.post = AsyncMock(return_value={})

        res_s = DMAPI(st).send("0:1:10:20", "hi", client_message_id="cid")
        res_a = await AsyncDMAPI(at).send("0:1:10:20", "hi", client_message_id="cid")
        self.assertEqual(res_s, res_a)
        self.assertFalse(res_s["ok"])

    async def test_cloud_token_uses_proto_mode_generic_sync_and_async(self) -> None:
        st = MagicMock()
        st.get.return_value = {"_raw": {}}
        at = MagicMock()
        at.get = AsyncMock(return_value={"_raw": {}})

        DMAPI(st).cloud_token()
        await AsyncDMAPI(at).cloud_token()

        st.get.assert_called_once_with("/aweme/v1/im/cloud/token/", proto_mode="generic")
        at.get.assert_awaited_once_with("/aweme/v1/im/cloud/token/", proto_mode="generic")

    async def test_w90c2_im_200001_protobuf_envelope_and_transport_metadata(self) -> None:
        import httpx

        from tiktokflow.transport.async_base import AsyncMobileTransport
        from tiktokflow.transport.base import _parse_aweme_envelope_raw

        log_id = "20261227021259BDCD08FA9E6542FA6ADA"
        wire = ProtoBuf({3: 200001, 4: "200001", 7: log_id}).to_buf()

        gen = decode_generic(wire)
        self.assertEqual(gen["status_code"], 200001)
        self.assertEqual(gen["status_msg"], "200001")
        self.assertEqual(gen["log_id"], log_id)
        self.assertEqual(gen["_raw"]["3"], [200001])

        # BaseResp with field 1 present must NOT misread field 3 as status_code.
        base_resp = decode_generic(ProtoBuf({1: 0, 2: "ok", 3: 12345}).to_buf())
        self.assertEqual(base_resp["status_code"], 0)
        self.assertEqual(base_resp["status_msg"], "ok")
        self.assertNotIn("log_id", base_resp)

        # IM success envelope without field 1 lifts status_code=0 and log_id.
        ok_env = decode_generic(ProtoBuf({3: 0, 7: "log_ok"}).to_buf())
        self.assertEqual(ok_env["status_code"], 0)
        self.assertEqual(ok_env["log_id"], "log_ok")

        # Transport protobuf branch attaches _http_status, scrubbed _headers, and log_id.
        parsed = _parse_aweme_envelope_raw(
            200,
            wire,
            {
                "Content-Type": "application/x-protobuf",
                "x-tt-logid": "hdr_log_fallback",
                "set-cookie": "sessionid=secret",
                "x-tt-token": "tok_secret",
            },
            proto_mode="generic",
        )
        self.assertEqual(parsed["status_code"], 200001)
        self.assertEqual(parsed["status_msg"], "200001")
        self.assertEqual(parsed["log_id"], log_id)
        self.assertEqual(parsed["_http_status"], 200)
        self.assertIn("Content-Type", parsed["_headers"])
        self.assertNotIn("set-cookie", {k.lower() for k in parsed["_headers"]})
        self.assertNotIn("x-tt-token", {k.lower() for k in parsed["_headers"]})

        # Fallback to x-tt-logid header when field 7 is absent.
        wire_no_logid = ProtoBuf({3: 200001, 4: "200001"}).to_buf()
        parsed_hdr = _parse_aweme_envelope_raw(
            200,
            wire_no_logid,
            {"content-type": "application/x-protobuf", "x-tt-logid": "hdr_log_1"},
            proto_mode="generic",
        )
        self.assertEqual(parsed_hdr["log_id"], "hdr_log_1")
        self.assertEqual(parsed_hdr["_http_status"], 200)

        # AsyncMobileTransport end-to-end with mocked httpx.AsyncClient.
        async def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "application/x-protobuf", "set-cookie": "sid=hide"},
                content=wire,
            )

        dev = MagicMock()
        dev.is_authenticated = True
        dev.store_idc = "alisg"
        dev.headers.return_value = {"User-Agent": "test"}
        dev.common_params.return_value = {"aid": "1233"}
        dev.cookie_string.return_value = ""
        dev.device_id = "1"
        dev.install_id = "2"
        dev.device_type = "iPhone"
        dev.device_brand = "Apple"
        dev.device_platform = "iphone"
        dev.os_version = "18.0"
        dev.channel = "App Store"
        dev.app_version = "48.3.0"
        dev.version_code = "48.3.0"
        dev.manifest_version_code = "48300"
        dev.device_token = ""
        dev.dtoken_sign = ""
        dev.token = ""
        dev.ts_sign = ""
        dev.guard_priv_d = ""
        dev.mssdk = None
        dev.record = None
        dev.hardware_info = None
        dev.aid = "1233"
        dev.license_id = ""

        signer = MagicMock()
        signer.sign.return_value = ({"X-Argus": "sig"}, 1700000000)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
            transport = AsyncMobileTransport(dev, client=http_client, signer=signer)
            dm_async = AsyncDMAPI(transport)
            conv_res = await dm_async.conversations()
            unread_res = await dm_async.unread_count()

        for res in (conv_res, unread_res):
            self.assertEqual(res["status_code"], 200001)
            self.assertEqual(res["status_msg"], "200001")
            self.assertEqual(res["log_id"], log_id)
            self.assertEqual(res["_http_status"], 200)
            self.assertNotIn("set-cookie", {k.lower() for k in res["_headers"]})

    async def test_im_normalize_overrides_cmd_field_1_and_send_preserves_metadata(self) -> None:
        # Even if field 1 (cmd=200) is present alongside field 3 (status_code=200001),
        # DMAPI / AsyncDMAPI expose the real status_code=200001 and keep _http_status/_headers.
        wire_with_cmd = ProtoBuf({1: 200, 3: 200001, 4: "200001", 7: "log_cmd"}).to_buf()
        raw_reply = decode_generic(wire_with_cmd)
        raw_reply["_http_status"] = 200
        raw_reply["_headers"] = {"content-type": "application/x-protobuf"}

        st = MagicMock()
        st.get.return_value = dict(raw_reply)
        st.post.return_value = dict(raw_reply)

        at = MagicMock()
        at.get = AsyncMock(return_value=dict(raw_reply))
        at.post = AsyncMock(return_value=dict(raw_reply))

        cs = DMAPI(st).conversations()
        ca = await AsyncDMAPI(at).conversations()
        for res in (cs, ca):
            self.assertEqual(res["status_code"], 200001)
            self.assertEqual(res["status_msg"], "200001")
            self.assertEqual(res["log_id"], "log_cmd")
            self.assertEqual(res["_http_status"], 200)
            self.assertEqual(res["_headers"], {"content-type": "application/x-protobuf"})

        ss = DMAPI(st).send("0:1:10:20", "hi", ticket="tkt", client_message_id="cid")
        sa = await AsyncDMAPI(at).send("0:1:10:20", "hi", ticket="tkt", client_message_id="cid")
        for res in (ss, sa):
            self.assertFalse(res["ok"])
            self.assertEqual(res["status_code"], 200001)
            self.assertEqual(res["error_desc"], "200001")
            self.assertEqual(res["log_id"], "log_cmd")
            self.assertEqual(res["_http_status"], 200)
            self.assertEqual(res["_headers"], {"content-type": "application/x-protobuf"})

    async def test_w93b_conversations_unread_and_stranger_use_im_protobuf_envelope(self) -> None:
        conv_entry = ProtoBuf({
            1: "0:1:100:200",
            2: 1234567890123,
            3: 1,
            4: "tkt_abc",
            7: 2,
            8: 1,
            11: 0,
            13: 1700000000000,
        }).to_buf()
        badge_entry = ProtoBuf({1: 1234567890123, 2: 3}).to_buf()
        init_body = ProtoBuf({
            2: conv_entry,
            3: 1700000000000000,
            4: 5,
            5: 0,
            9: ProtoBuf({1: "0:1:100:200", 6: 7}).to_buf(),
            10: badge_entry,
        }).to_buf()
        init_wire = ProtoBuf({
            1: 203,
            3: 0,
            4: "OK",
            6: ProtoBuf({203: init_body}).to_buf(),
            7: "log_init_ok",
        }).to_buf()
        init_reply = decode_generic(init_wire)
        init_reply["_http_status"] = 200

        st = MagicMock()
        st.device = MagicMock(
            device_id="111",
            channel="App Store",
            device_platform="iphone",
            device_type="iPhone",
            os_version="18.0",
            version_code="48.3.0",
        )
        st.post.return_value = dict(init_reply)

        at = MagicMock()
        at.device = st.device
        at.post = AsyncMock(return_value=dict(init_reply))

        cs = DMAPI(st).conversations(cursor=7, count=15, inbox_type=0)
        ca = await AsyncDMAPI(at).conversations(cursor=7, count=15, inbox_type=0)
        for res in (cs, ca):
            self.assertEqual(res["status_code"], 0)
            self.assertEqual(res["status_msg"], "OK")
            self.assertEqual(res["log_id"], "log_init_ok")
            self.assertEqual(len(res["conversations"]), 1)
            c0 = res["conversations"][0]
            self.assertEqual(c0["conversation_id"], "0:1:100:200")
            self.assertEqual(c0["conversation_short_id"], 1234567890123)
            self.assertEqual(c0["ticket"], "tkt_abc")
            self.assertEqual(c0["badge_count"], 3)
            self.assertEqual(res["total_unread_count"], 3)
            self.assertEqual(res["next_cursor"], 5)
            self.assertFalse(res["has_more"])
            self.assertEqual(len(res["messages"]), 1)

        sent_env = decode_raw(st.post.call_args.kwargs["content"])
        self.assertEqual(sent_env[1], [203])
        self.assertEqual(sent_env[6], [0])
        self.assertEqual(sent_env[8][0][203][0][1], [7])
        self.assertEqual(sent_env[8][0][203][0][2], [15])
        self.assertEqual(st.post.call_args.args[0], "/v1/message/get_by_user_init/")
        self.assertEqual(st.post.call_args.kwargs["headers"]["Content-Type"], "application/x-protobuf")

        us = DMAPI(st).unread_count()
        ua = await AsyncDMAPI(at).unread_count()
        for res in (us, ua):
            self.assertEqual(res["status_code"], 0)
            self.assertEqual(res["unread_count"], 3)
            self.assertEqual(res["per_conversation"], {"1234567890123": 3})

        # Empty stranger list (ResponseBody.1000 == b"") decodes cleanly to [].
        stranger_wire = ProtoBuf({
            1: 1001,
            3: 0,
            4: "OK",
            6: ProtoBuf({1000: b""}).to_buf(),
            7: "log_stranger",
        }).to_buf()
        stranger_reply = decode_generic(stranger_wire)
        st.post.return_value = dict(stranger_reply)
        at.post = AsyncMock(return_value=dict(stranger_reply))

        sts = DMAPI(st).stranger_conversations(cursor=0, count=20)
        sta = await AsyncDMAPI(at).stranger_conversations(cursor=0, count=20)
        for res in (sts, sta):
            self.assertEqual(res["status_code"], 0)
            self.assertEqual(res["conversations"], [])
            self.assertFalse(res["has_more"])
        sent_s = decode_raw(st.post.call_args.kwargs["content"])
        self.assertEqual(sent_s[1], [1001])
        self.assertEqual(sent_s[8][0][1000][0][2], [20])
        self.assertEqual(st.post.call_args.args[0], "/v1/stranger/get_conversation_list/")

    async def test_w93b_init_v2_handles_empty_inbox(self) -> None:
        empty_body = ProtoBuf({3: 0, 4: 0, 5: 0, 6: 3}).to_buf()
        empty_wire = ProtoBuf({
            1: 203,
            3: 0,
            4: "OK",
            6: ProtoBuf({203: empty_body}).to_buf(),
            7: "log_empty",
        }).to_buf()
        st = MagicMock()
        st.device = None
        st.post.return_value = decode_generic(empty_wire)
        res = DMAPI(st).unread_count(inbox_type=1)
        self.assertEqual(res["status_code"], 0)
        self.assertEqual(res["conversations"], [])
        self.assertEqual(res["unread_count"], 0)
        self.assertEqual(res["per_conversation"], {})
        self.assertEqual(decode_raw(st.post.call_args.kwargs["content"])[6], [1])


if __name__ == "__main__":
    unittest.main()
