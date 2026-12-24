"""Unit tests for TikTok 48.x bdturing captcha/get + captcha/verify support."""
from __future__ import annotations

import base64
import io
import json
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

from tiktokflow.core import bdturing


def _make_ios48_device(**overrides):
    defaults = {
        "region": "sg",
        "device_platform": "iphone",
        "language": "ru",
        "locale": "ru_PL",
        "app_name": "musical_ly",
        "app_version": "48.0.0",
        "version_code": "48.0.0",
        "channel": "App Store",
        "aid": "1233",
        "device_id": "7412345678901234567",
        "install_id": "7412345678901234568",
        "device_brand": "iPhone",
        "device_type": "iPhone9,4",
        "os_version": "15.8.8",
        "resolution": "1242*2208",
        "screen_width": 414,
        "screen_height": 736,
        "store_region": "ua",
        "bdturing_sdk_version": "2.4.4",
        "user_agent": "TikTok 48.0.0 rv:480032 (iPhone; iOS 15.8.8; ru_PL) Cronet",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _dummy_codec():
    """Reversible test stub standing in for H5 VM module 56142 (IDs 49/50)."""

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


class TestCoordinateScaling48(unittest.TestCase):
    def test_scale_slide_offset_matches_live_552_to_288_capture(self):
        # Live capture: native solver offset 237 on 552px image -> CSS 124 on 288px slider.
        self.assertEqual(bdturing.scale_slide_offset(237), 124)
        self.assertEqual(
            bdturing.scale_slide_offset(237, bg_width=552, drag_width=288),
            124,
        )
        self.assertEqual(bdturing.scale_slide_offset(0, bg_width=552, drag_width=288), 0)
        self.assertEqual(bdturing.scale_slide_offset(552, bg_width=552, drag_width=288), 288)

    def test_scale_slide_offset_rejects_non_positive_widths(self):
        with self.assertRaises(ValueError):
            bdturing.scale_slide_offset(100, bg_width=0, drag_width=288)
        with self.assertRaises(ValueError):
            bdturing.scale_slide_offset(100, bg_width=552, drag_width=-1)

    def test_scale_reply_points_scales_without_mutating_input(self):
        original = [
            {"x": 2, "y": 0, "relative_time": 35},
            {"x": 237, "y": 0, "relative_time": 644},
        ]
        scaled = bdturing.scale_reply_points(original, bg_width=552, drag_width=288)
        self.assertEqual(scaled, [
            {"x": 1, "y": 0, "relative_time": 35},
            {"x": 124, "y": 0, "relative_time": 644},
        ])
        self.assertEqual(original[1]["x"], 237)

    def test_gen_trajectory_48_cadence_and_final_point(self):
        pts = bdturing.gen_trajectory_48(124, tip_y=0, duration_ms=644, step_ms=35)
        self.assertEqual(len(pts), 18)
        self.assertGreater(pts[0]["relative_time"], 0)
        self.assertEqual(pts[-1], {"x": 124, "y": 0, "relative_time": 644})
        times = [p["relative_time"] for p in pts]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(set(times)), len(times))
        self.assertTrue(all(p["y"] == 0 for p in pts))


class TestVerifyPayload48(unittest.TestCase):
    def test_build_verify_payload_48_exact_shape_and_no_secode(self):
        reply = [
            {"x": 1, "y": 0, "relative_time": 35},
            {"x": 124, "y": 0, "relative_time": 644},
        ]
        payload = bdturing.build_verify_payload_48(
            captcha_id="chal_123",
            verify_id="Verify_abc-def",
            reply=reply,
        )
        self.assertEqual(payload["modified_img_width"], 288)
        self.assertEqual(payload["drag_width"], 288)
        self.assertEqual(payload["id"], "chal_123")
        self.assertEqual(payload["mode"], "slide")
        self.assertEqual(payload["version"], 2)
        self.assertEqual(payload["verify_id"], "Verify_abc-def")
        self.assertEqual(payload["models"], {})
        self.assertEqual(payload["log_params"], {})
        self.assertEqual(payload["reply2"], [])
        self.assertEqual(payload["models2"], {})
        self.assertEqual(payload["events"], '{"userMode":0}')
        self.assertEqual(payload["reply"], reply)
        self.assertNotIn("secode", payload)
        self.assertNotIn("scaling", payload)

        self.assertEqual(len(payload["verify_requests"]), 1)
        vr = payload["verify_requests"][0]
        self.assertEqual(vr, {
            "id": "chal_123",
            "modified_img_width": 288,
            "drag_width": 288,
            "mode": "slide",
            "reply": reply,
            "models": {},
            "reply2": [],
            "models2": {},
            "events": '{"userMode":0}',
        })

    def test_build_verify_payload_48_scales_native_reply_when_bg_width_given(self):
        native_reply = [{"x": 237, "y": 0, "relative_time": 644}]
        payload = bdturing.build_verify_payload_48(
            captcha_id="chal_1",
            verify_id="Verify_1",
            reply=native_reply,
            bg_width=552,
            drag_width=288,
            events={"userMode": 0},
        )
        self.assertEqual(payload["reply"], [{"x": 124, "y": 0, "relative_time": 644}])
        self.assertEqual(payload["verify_requests"][0]["reply"], [{"x": 124, "y": 0, "relative_time": 644}])
        self.assertEqual(payload["events"], '{"userMode":0}')


class TestEdataAndWireRequests48(unittest.TestCase):
    def test_edata_helpers_raise_clear_not_implemented_without_codec(self):
        with self.assertRaises(NotImplementedError) as enc_ctx:
            bdturing.encode_edata_payload({"id": "c1"})
        self.assertIn("56142", str(enc_ctx.exception))
        self.assertIn("49", str(enc_ctx.exception))

        with self.assertRaises(NotImplementedError) as dec_ctx:
            bdturing.decode_edata_response({"edata": "AQID"})
        self.assertIn("56142", str(dec_ctx.exception))
        self.assertIn("50", str(dec_ctx.exception))

    def test_encode_edata_payload_accepts_pre_encrypted_edata_or_encoder(self):
        self.assertEqual(
            bdturing.encode_edata_payload({"a": 1}, edata="  Zm9v  "),
            {"edata": "Zm9v"},
        )
        enc, dec = _dummy_codec()
        wrapped = bdturing.encode_edata_payload({"hello": "world"}, edata_encoder=enc)
        self.assertIn("edata", wrapped)
        self.assertEqual(bdturing.decode_edata_response(wrapped, edata_decoder=dec), {"hello": "world"})

    def test_verify_48_wire_headers_query_and_encrypted_body(self):
        enc, dec = _dummy_codec()
        success_inner = {
            "code": 200,
            "data": None,
            "message": "Верификация пройдена",
            "msg_code": "200",
            "msg_sub_code": "success",
        }
        wire_resp = {"edata": enc(success_inner)}
        tr = _FakeTransport(_make_ios48_device(), [wire_resp])

        out = bdturing.verify(
            tr,
            captcha_id="chal_48",
            mode="slide",
            reply=[{"x": 237, "y": 0, "relative_time": 644}],
            verify_id="Verify_uuid-48",
            bg_width=552,
            use_48=True,
            edata_encoder=enc,
            edata_decoder=dec,
        )

        # No Argus/Gorgon signing called on BDT host in 48.x mode.
        self.assertEqual(tr.sign_calls, 0)
        self.assertEqual(out, success_inner)

        req = tr.client.requests[0]
        self.assertEqual(req["method"], "POST")
        parsed_url = urlparse(req["url"])
        self.assertEqual(parsed_url.netloc, "rc-verification-sg.tiktokv.com")
        self.assertEqual(parsed_url.path, "/captcha/verify")

        qs = {k: v[0] for k, v in parse_qs(parsed_url.query, keep_blank_values=True).items()}
        self.assertEqual(qs["verify_id"], "Verify_uuid-48")
        self.assertEqual(qs["mode"], "slide")
        self.assertEqual(qs["subtype"], "slide")
        self.assertEqual(qs["challenge_code"], "99999")
        self.assertEqual(qs["h5_sdk_version"], "2.35.11")
        self.assertEqual(qs["h5_sdk_use_type"], "goofy")
        self.assertEqual(qs["mobile_container"], "spark")
        self.assertEqual(qs["bundle"], "index.html")
        self.assertEqual(qs["back_up_host"], "https://verify-sg.tiktokv.com/")
        self.assertEqual(qs["verify_host"], "https://rc-verification-sg.tiktokv.com/")

        hdrs = req["headers"]
        self.assertEqual(hdrs["content-type"], "application/json; encoding=utf-8")
        self.assertEqual(hdrs["x-vc-bdturing-sdk-version"], "2.4.4")
        self.assertEqual(hdrs["x-tt-request-tag"], "n=0")
        self.assertEqual(hdrs["x-ttnet-request-api-type"], "request_api_type_binary")
        self.assertEqual(hdrs["x-tt-pba-encode"], "0020")
        self.assertEqual(hdrs["sdk-version"], "2")
        self.assertNotIn("x-ss-req-ticket", hdrs)
        self.assertNotIn("x-argus", hdrs)

        sent_body = json.loads(req["content"].decode("utf-8"))
        self.assertEqual(list(sent_body.keys()), ["edata"])
        decoded_inner = dec(sent_body["edata"])
        self.assertEqual(decoded_inner["modified_img_width"], 288)
        self.assertEqual(decoded_inner["drag_width"], 288)
        self.assertEqual(decoded_inner["version"], 2)
        self.assertEqual(decoded_inner["verify_id"], "Verify_uuid-48")
        self.assertEqual(decoded_inner["reply"], [{"x": 124, "y": 0, "relative_time": 644}])

    def test_legacy_verify_remains_backwards_compatible(self):
        tr = _FakeTransport(_make_ios48_device(), [{"data": {"ticket": "T_LEGACY"}}])
        out = bdturing.verify(
            tr,
            captcha_id="chal_old",
            mode="slide",
            reply=[{"x": 100, "y": 0, "relative_time": 300}],
        )
        self.assertEqual(out, {"data": {"ticket": "T_LEGACY"}})
        self.assertEqual(tr.sign_calls, 1)
        req = tr.client.requests[0]
        self.assertEqual(req["headers"]["content-type"], "application/json; charset=utf-8")
        self.assertIn("x-argus", req["headers"])
        body = json.loads(req["content"].decode("utf-8"))
        self.assertEqual(body["modified_img_width"], 552)
        self.assertNotIn("edata", body)

    def test_fetch_challenge_48_preserves_outer_verify_id_and_skips_sign(self):
        enc, dec = _dummy_codec()
        inner_get = {
            "code": 200,
            "data": {
                "challenges": [
                    {
                        "challenge_code": 99999,
                        "id": "chal_get_1",
                        "mode": "slide",
                        "question": {
                            "url1": "https://img/bg.webp",
                            "url2": "https://img/piece.webp",
                            "tip_y": 44,
                            "object1": "h1",
                            "object2": "h2",
                            "objects": {
                                "h1": base64.b64encode(b"bg_bytes").decode(),
                                "h2": base64.b64encode(b"piece_bytes").decode(),
                            },
                        },
                    }
                ],
                "version": 2,
            },
        }
        outer_get = {
            "edata": enc(inner_get),
            "data": {"verify_id": "Verify_outer-uuid"},
        }
        tr = _FakeTransport(_make_ios48_device(), [outer_get])
        decoded = bdturing.fetch_challenge(
            tr, challenge_code=None, detail="", use_48=True, edata_decoder=dec,
        )
        self.assertEqual(tr.sign_calls, 0)
        parsed = bdturing.parse_challenge_response(decoded)
        self.assertEqual(parsed["verify_id"], "Verify_outer-uuid")
        self.assertEqual(parsed["captcha_id"], "chal_get_1")
        self.assertEqual(parsed["tip_y"], 44)
        self.assertEqual(parsed["bg_bytes"], b"bg_bytes")
        self.assertEqual(parsed["piece_bytes"], b"piece_bytes")


class TestVerifyResponseHandling48(unittest.TestCase):
    def test_code_200_data_null_success_recognition_no_ticket_required(self):
        resp = {
            "code": 200,
            "data": None,
            "message": "Верификация пройдена",
            "msg_code": "200",
            "msg_sub_code": "success",
        }
        self.assertEqual(bdturing.extract_ticket(resp), "")
        self.assertTrue(bdturing.is_verify_success(resp))
        result = bdturing.parse_verify_response(resp)
        self.assertTrue(result.passed)
        self.assertTrue(result.server_side_pass)
        self.assertEqual(result.code, 200)
        self.assertEqual(result.msg_sub_code, "success")
        self.assertEqual(result.ticket, "")

    def test_encrypted_edata_verify_response_recognition(self):
        enc, dec = _dummy_codec()
        wire_ok = {
            "edata": enc({
                "code": 200,
                "data": None,
                "message": "Верификация пройдена",
                "msg_code": "200",
                "msg_sub_code": "success",
            })
        }
        self.assertTrue(bdturing.is_verify_success(wire_ok, edata_decoder=dec))

        wire_fail = {
            "edata": enc({
                "code": 500,
                "data": {"msg": "VerifyFailedErr"},
                "message": "Не удалось подтвердить.",
                "msg_code": "500",
                "msg_sub_code": "verify_err",
            })
        }
        res_fail = bdturing.parse_verify_response(wire_fail, edata_decoder=dec)
        self.assertFalse(res_fail.passed)
        self.assertEqual(res_fail.code, 500)
        self.assertEqual(res_fail.msg_sub_code, "verify_err")
        self.assertEqual(res_fail.error_msg, "VerifyFailedErr")

    def test_solve_and_replay_48_end_to_end_scales_552_to_288_and_accepts_data_null(self):
        import numpy as np
        from PIL import Image

        rng = np.random.default_rng(42)
        bg = rng.integers(0, 255, (344, 552, 3), dtype=np.uint8)
        piece = rng.integers(0, 255, (110, 110, 3), dtype=np.uint8)
        bg[44:154, 237:347] = piece
        bg_buf, piece_buf = io.BytesIO(), io.BytesIO()
        Image.fromarray(bg).save(bg_buf, format="PNG")
        Image.fromarray(piece).save(piece_buf, format="PNG")

        enc, dec = _dummy_codec()
        get_wire = {
            "edata": enc({
                "code": 200,
                "data": {
                    "challenges": [
                        {
                            "challenge_code": 99999,
                            "id": "chal_e2e",
                            "mode": "slide",
                            "question": {
                                "url1": "https://img/bg.webp",
                                "url2": "https://img/piece.webp",
                                "tip_y": 44,
                                "object1": "o1",
                                "object2": "o2",
                                "objects": {
                                    "o1": base64.b64encode(bg_buf.getvalue()).decode(),
                                    "o2": base64.b64encode(piece_buf.getvalue()).decode(),
                                },
                            },
                        }
                    ],
                    "version": 2,
                },
            }),
            "data": {"verify_id": "Verify_e2e-uuid"},
        }
        verify_wire = {
            "edata": enc({
                "code": 200,
                "data": None,
                "message": "Верификация пройдена",
                "msg_code": "200",
                "msg_sub_code": "success",
            })
        }
        tr = _FakeTransport(_make_ios48_device(), [get_wire, verify_wire])

        replayed = bdturing.solve_and_replay(
            tr,
            lambda: {"status_code": 0, "replayed": True},
            {"error_code": 1104, "message": "error"},
            url="https://api.tiktokv.com/passport/mobile/send_code/",
            use_48=True,
            edata_encoder=enc,
            edata_decoder=dec,
        )
        self.assertEqual(replayed, {"status_code": 0, "replayed": True})

        verify_req = tr.client.requests[1]
        sent = json.loads(verify_req["content"].decode("utf-8"))
        inner = dec(sent["edata"])
        self.assertEqual(inner["modified_img_width"], 288)
        self.assertEqual(inner["drag_width"], 288)
        self.assertEqual(inner["verify_id"], "Verify_e2e-uuid")
        # 237 * 288 / 552 = 123.65 -> ~124 (within template-match tolerance)
        self.assertLessEqual(abs(inner["reply"][-1]["x"] - 124), 4)


class TestEdataCodec48(unittest.TestCase):
    # Reference vector generated by executing the shipped H5 VM:
    # webpack module 56142 bytecode ID 49 with ChaCha20 module 73172,
    # key = 0x01..0x20, nonce = 0x64..0x6f (12 bytes).
    REF_PAYLOAD = {
        "modified_img_width": 288,
        "id": "chal_123",
        "mode": "slide",
        "reply": [{"x": 1, "y": 0, "relative_time": 35}],
        "verify_id": "Verify_test",
    }
    REF_EDATA = (
        "AQECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8gZGVmZ2hpamtsbW5v"
        "3IClY2/d2OfaXAAtNPX3DHLQEWAZdcqpfzAr1RMnL7x5sZ5rPY4ufe70hrH9"
        "ThAHcbEm5qMokq4w4wqldqoM4bEfADX3Vw/7Q2TJlFweQixAui5DMNsB1QQ"
        "OyKEA/2aPcijO1wMLMAEqYwK9RZZVuqCH2rQ3soz6Lrvz/YD3"
    )
    REF_KEY = bytes(range(1, 33))
    REF_NONCE = bytes(range(100, 112))

    def setUp(self):
        bdturing.reset_edata_48_state()

    def tearDown(self):
        bdturing.reset_edata_48_state()

    def test_encode_matches_h5_vm_bytecode_49_reference(self):
        enc = bdturing.encode_edata_48(
            self.REF_PAYLOAD, key=self.REF_KEY, nonce=self.REF_NONCE,
        )
        self.assertEqual(enc, self.REF_EDATA)
        raw = base64.b64decode(enc)
        self.assertEqual(raw[0], 0x01)
        self.assertEqual(raw[1:33], self.REF_KEY)
        self.assertEqual(raw[33:45], self.REF_NONCE)

    def test_decode_matches_h5_vm_bytecode_50_and_updates_state(self):
        state = bdturing.EdataState()
        decoded = bdturing.decode_edata_48(self.REF_EDATA, state=state)
        self.assertEqual(decoded, self.REF_PAYLOAD)
        self.assertEqual(state.key, self.REF_KEY)
        self.assertEqual(state.nonce, self.REF_NONCE)

        # Default state also seeds encode_edata_payload without explicit codec.
        self.assertEqual(
            bdturing.decode_edata_48(self.REF_EDATA), self.REF_PAYLOAD,
        )
        out = bdturing.encode_edata_payload({"hello": "мир"})
        sent = base64.b64decode(out["edata"])
        self.assertEqual(sent[1:33], self.REF_KEY)
        self.assertEqual(sent[33:45], self.REF_NONCE)
        self.assertEqual(
            bdturing.decode_edata_48(out["edata"], state=bdturing.EdataState()),
            {"hello": "мир"},
        )

    def test_decode_rejects_malformed_envelopes(self):
        with self.assertRaises(ValueError):
            bdturing.decode_edata_48("not-base64!!!")
        with self.assertRaises(ValueError):
            bdturing.decode_edata_48(base64.b64encode(b"\x00" * 45).decode())
        with self.assertRaises(ValueError):
            bdturing.decode_edata_48(base64.b64encode(b"\x01" + b"x" * 10).decode())

    def test_chacha20_matches_rfc8439_vector(self):
        key = bytes(range(32))
        nonce = bytes.fromhex("000000090000004a00000000")
        block = bdturing._chacha20_block([
            0x61707865, 0x3320646e, 0x79622d32, 0x6b206574,
            *__import__("struct").unpack("<8I", key),
            1, *__import__("struct").unpack("<3I", nonce),
        ])
        self.assertEqual(
            block.hex(),
            "10f1e7e4d13b5915500fdd1fa32071c4c7d1f4c733c068030422aa9ac3d46c4e"
            "d2826446079faa0914c2d705d98b02a2b5129cd1de164eb9cbd083e8a2503c4e",
        )

    def test_fetch_and_verify_default_to_builtin_codec_when_use_48(self):
        get_key = bytes([7] * 32)
        get_nonce = bytes([9] * 12)
        inner_get = {
            "code": 200,
            "data": {
                "challenges": [{
                    "id": "chal_default",
                    "mode": "slide",
                    "challenge_code": 99999,
                    "question": {
                        "url1": "https://img/bg.webp",
                        "url2": "https://img/piece.webp",
                        "tip_y": 0,
                        "objects": {},
                    },
                }],
                "version": 2,
            },
        }
        outer_get = {
            "edata": bdturing.encode_edata_48(
                inner_get, key=get_key, nonce=get_nonce,
            ),
            "data": {"verify_id": "Verify_default"},
        }
        verify_key = bytes([11] * 32)
        verify_nonce = bytes([13] * 12)
        verify_inner = {
            "code": 200,
            "data": None,
            "msg_code": "200",
            "msg_sub_code": "success",
            "message": "ok",
        }
        wire_verify = {
            "edata": bdturing.encode_edata_48(
                verify_inner, key=verify_key, nonce=verify_nonce,
            )
        }
        # Separate states: fetch response populates default state with
        # get_key/get_nonce; the verify request must reuse that state.
        tr = _FakeTransport(_make_ios48_device(), [outer_get, wire_verify])
        decoded = bdturing.fetch_challenge(
            tr, challenge_code=None, detail="", use_48=True,
        )
        self.assertEqual(decoded["data"]["verify_id"], "Verify_default")
        parsed = bdturing.parse_challenge_response(decoded)
        self.assertEqual(parsed["captcha_id"], "chal_default")

        out = bdturing.verify(
            tr,
            captcha_id="chal_default",
            mode="slide",
            reply=[{"x": 10, "y": 0, "relative_time": 100}],
            verify_id="Verify_default",
            use_48=True,
        )
        self.assertEqual(out, verify_inner)
        sent = json.loads(tr.client.requests[1]["content"].decode())
        sent_envelope = base64.b64decode(sent["edata"])
        self.assertEqual(sent_envelope[1:33], get_key)
        self.assertEqual(sent_envelope[33:45], get_nonce)


class TestPassportBdturing48(unittest.TestCase):
    def setUp(self):
        bdturing.reset_edata_48_state()

    def tearDown(self):
        bdturing.reset_edata_48_state()

    def _inline_slide_challenge(self, *, offset_x: int = 237):
        import numpy as np
        from PIL import Image

        rng = np.random.default_rng(123)
        bg = rng.integers(0, 255, (344, 552, 3), dtype=np.uint8)
        piece = rng.integers(0, 255, (110, 110, 3), dtype=np.uint8)
        bg[44:154, offset_x:offset_x + 110] = piece
        bg_buf, piece_buf = io.BytesIO(), io.BytesIO()
        Image.fromarray(bg).save(bg_buf, format="PNG")
        Image.fromarray(piece).save(piece_buf, format="PNG")
        return bg_buf.getvalue(), piece_buf.getvalue()

    def test_default_solver_uses_48_edata_scaling_and_accepts_data_null(self):
        from tiktokflow.api import passport as passport_mod

        bg_bytes, piece_bytes = self._inline_slide_challenge()
        inner_get = {
            "code": 200,
            "data": {
                "challenges": [
                    {
                        "challenge_code": 99999,
                        "id": "chal_passport_48",
                        "mode": "slide",
                        "question": {
                            "url1": "https://img/bg.webp",
                            "url2": "https://img/piece.webp",
                            "tip_y": 44,
                            "object1": "o1",
                            "object2": "o2",
                            "objects": {
                                "o1": base64.b64encode(bg_bytes).decode(),
                                "o2": base64.b64encode(piece_bytes).decode(),
                            },
                        },
                    }
                ],
                "version": 2,
            },
        }
        outer_get = {
            "edata": bdturing.encode_edata_48(
                inner_get, key=bytes([21] * 32), nonce=bytes([22] * 12),
            ),
            "data": {"verify_id": "Verify_passport-48"},
        }
        verify_inner = {
            "code": 200,
            "data": None,
            "message": "ok",
            "msg_code": "200",
            "msg_sub_code": "success",
        }
        verify_wire = {
            "edata": bdturing.encode_edata_48(
                verify_inner, key=bytes([23] * 32), nonce=bytes([24] * 12),
            )
        }
        tr = _FakeTransport(_make_ios48_device(), [outer_get, verify_wire])

        ticket = passport_mod._solve_bdturing_ticket(
            tr, detail="blob", challenge_code=1105,
        )
        self.assertEqual(ticket, "")
        self.assertEqual(tr.sign_calls, 0)
        self.assertEqual(len(tr.client.requests), 2)

        get_req, verify_req = tr.client.requests
        get_qs = parse_qs(urlparse(get_req["url"]).query, keep_blank_values=True)
        self.assertEqual(get_qs["h5_sdk_version"], ["2.35.11"])
        self.assertEqual(get_qs["h5_sdk_use_type"], ["goofy"])
        self.assertEqual(get_qs["mobile_container"], ["spark"])

        parsed_verify_url = urlparse(verify_req["url"])
        self.assertEqual(parsed_verify_url.path, "/captcha/verify")
        verify_qs = parse_qs(parsed_verify_url.query, keep_blank_values=True)
        self.assertEqual(verify_qs["verify_id"], ["Verify_passport-48"])
        self.assertEqual(verify_qs["mode"], ["slide"])
        self.assertNotIn("x-argus", verify_req["headers"])

        sent = json.loads(verify_req["content"].decode("utf-8"))
        inner = bdturing.decode_edata_48(sent["edata"])
        self.assertEqual(inner["modified_img_width"], 288)
        self.assertEqual(inner["drag_width"], 288)
        self.assertEqual(inner["verify_id"], "Verify_passport-48")
        self.assertEqual(inner["mode"], "slide")
        self.assertLessEqual(abs(inner["reply"][-1]["x"] - 124), 4)
        self.assertGreaterEqual(inner["reply"][0]["relative_time"], 1)

    def test_solver_48_failure_and_empty_ticket_raise(self):
        from tiktokflow.api import passport as passport_mod

        challenge = {
            "data": {
                "id": "cid_fail",
                "question": {"url1": "u1", "url2": "u2", "tip_y": 0},
            }
        }
        bg_bytes, piece_bytes = self._inline_slide_challenge()
        fake_http = [
            SimpleNamespace(content=bg_bytes),
            SimpleNamespace(content=piece_bytes),
        ]
        tr = _FakeTransport(_make_ios48_device(), [])
        verify_fail = {
            "code": 500,
            "data": {"msg": "VerifyFailedErr"},
            "msg_code": "500",
            "msg_sub_code": "verify_err",
        }

        with (
            mock.patch.object(bdturing, "fetch_challenge", return_value=challenge),
            mock.patch.object(bdturing, "verify", return_value=verify_fail),
            mock.patch("httpx.get", side_effect=fake_http),
            self.assertRaises(RuntimeError) as ctx,
        ):
            passport_mod._solve_bdturing_ticket(
                tr, detail="blob", challenge_code=1105,
            )
        self.assertIn("VerifyFailedErr", str(ctx.exception))

        fake_http = [
            SimpleNamespace(content=bg_bytes),
            SimpleNamespace(content=piece_bytes),
        ]
        with (
            mock.patch.object(bdturing, "fetch_challenge", return_value=challenge),
            mock.patch.object(bdturing, "verify", return_value={"data": {}}),
            mock.patch("httpx.get", side_effect=fake_http),
            self.assertRaises(RuntimeError),
        ):
            passport_mod._solve_bdturing_ticket(
                tr, detail="blob", challenge_code=1105,
            )

    def test_solver_48_accepts_minimal_code_200_data_null(self):
        from tiktokflow.api import passport as passport_mod

        challenge = {
            "data": {
                "id": "cid_bare_pass",
                "question": {"url1": "u1", "url2": "u2", "tip_y": 0},
            }
        }
        bg_bytes, piece_bytes = self._inline_slide_challenge()
        fake_http = [
            SimpleNamespace(content=bg_bytes),
            SimpleNamespace(content=piece_bytes),
        ]
        tr = _FakeTransport(_make_ios48_device(), [])
        with (
            mock.patch.object(bdturing, "fetch_challenge", return_value=challenge),
            mock.patch.object(
                bdturing, "verify", return_value={"code": 200, "data": None},
            ),
            mock.patch("httpx.get", side_effect=fake_http),
        ):
            ticket = passport_mod._solve_bdturing_ticket(
                tr, detail="blob", challenge_code=1105,
            )
        self.assertEqual(ticket, "")

    def test_legacy_mode_still_requires_and_returns_ticket(self):
        from tiktokflow.api import passport as passport_mod

        challenge = {
            "data": {
                "id": "cid_legacy",
                "question": {"url1": "u1", "url2": "u2", "tip_y": 0},
            }
        }
        bg_bytes, piece_bytes = self._inline_slide_challenge()
        fake_http = [
            SimpleNamespace(content=bg_bytes),
            SimpleNamespace(content=piece_bytes),
        ]
        tr = _FakeTransport(_make_ios48_device(), [])

        with (
            mock.patch.object(bdturing, "fetch_challenge", return_value=challenge) as fetch_mock,
            mock.patch.object(
                bdturing, "verify", return_value={"data": {"ticket": "LEGACY_T"}},
            ) as verify_mock,
            mock.patch("httpx.get", side_effect=fake_http),
        ):
            ticket = passport_mod._solve_bdturing_ticket(
                tr, detail="blob", challenge_code=1105, use_48=False,
            )
        self.assertEqual(ticket, "LEGACY_T")
        fetch_mock.assert_called_once_with(tr, challenge_code=1105, detail="blob")
        self.assertNotIn("use_48", verify_mock.call_args.kwargs)

        fake_http = [
            SimpleNamespace(content=bg_bytes),
            SimpleNamespace(content=piece_bytes),
        ]
        with (
            mock.patch.object(bdturing, "fetch_challenge", return_value=challenge),
            mock.patch.object(bdturing, "verify", return_value={"data": {}}),
            mock.patch("httpx.get", side_effect=fake_http),
            self.assertRaises(RuntimeError),
        ):
            passport_mod._solve_bdturing_ticket(
                tr, detail="blob", challenge_code=1105, use_48=False,
            )

    def test_captcha_retry_accepts_48_server_side_pass_without_ticket(self):
        from tiktokflow.api import passport as passport_mod

        blocked = {
            "message": "error",
            "data": {"verify_center_decision_conf": "blob_48"},
        }
        seen_calls: list[str | None] = []

        def fake_call(captcha):
            seen_calls.append(captcha)
            if len(seen_calls) == 1:
                return blocked
            return {"status_code": 0, "message": "success"}

        tr = _FakeTransport(_make_ios48_device(), [])
        with mock.patch.object(
            passport_mod, "_solve_bdturing_ticket", return_value="",
        ) as solve_mock, mock.patch("time.sleep"):
            out = passport_mod._captcha_retry(
                tr, fake_call, label="send_email_code(register)",
            )
        self.assertEqual(out["status_code"], 0)
        self.assertEqual(seen_calls, [None, None])
        solve_mock.assert_called_once_with(
            tr, detail="blob_48", challenge_code=1105, use_48=True,
        )

    def test_captcha_retry_forwards_explicit_legacy_mode(self):
        from tiktokflow.api import passport as passport_mod

        blocked = {"error_code": 1105, "message": "error"}
        seen_calls: list[str | None] = []

        def fake_call(captcha):
            seen_calls.append(captcha)
            if captcha is None:
                return blocked
            return {"status_code": 0}

        tr = _FakeTransport(_make_ios48_device(), [])
        with mock.patch.object(
            passport_mod, "_solve_bdturing_ticket", return_value="LEGACY_TICKET",
        ) as solve_mock, mock.patch("time.sleep"):
            out = passport_mod._captcha_retry(
                tr, fake_call, label="legacy", use_48=False,
            )
        self.assertEqual(out, {"status_code": 0})
        self.assertEqual(seen_calls, [None, "LEGACY_TICKET"])
        solve_mock.assert_called_once_with(
            tr, detail="", challenge_code=1105, use_48=False,
        )


if __name__ == "__main__":
    unittest.main()
