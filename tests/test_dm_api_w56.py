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


if __name__ == "__main__":
    unittest.main()
