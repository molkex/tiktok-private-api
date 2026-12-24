"""Offline tests for 48.x bdturing Whirl/Rotate captcha support."""
from __future__ import annotations

import base64
import io
import json
import math
import unittest
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import numpy as np
from PIL import Image

from tiktokflow.core import bdturing


def _make_ios48_device(**overrides):
    defaults = {
        "region": "pl",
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
        "store_region": "pl",
        "bdturing_sdk_version": "2.4.4",
        "user_agent": "TikTok 48.0.0 rv:480032 (iPhone; iOS 15.8.8; ru_PL) Cronet",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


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


def _make_whirl_images(
    angle_deg: int,
    *,
    outer_size: int = 240,
    outer_radius: float = 110.0,
    inner_size: int = 150,
    disc_radius: float = 64.0,
) -> tuple[bytes, bytes]:
    """Synthesize a coherent outer ring + inner disc pair with known offset.

    The inner disc's angular pattern is advanced by ``angle_deg`` so
    ``solve_whirl(outer, inner)`` should recover that angle.  Both images use
    the same pixel scale, with the outer ring's transparent hole matching the
    inner disc's radius (matching live TikTok whirl assets).
    """

    def _rgb(xx, yy, cx, cy, extra: float = 0.0):
        ang = np.arctan2(yy - cy, xx - cx) + extra
        rad = np.hypot(xx - cx, yy - cy)
        out = np.empty(xx.shape + (3,), dtype=np.float32)
        out[..., 0] = 127 + 100 * np.sin(ang + rad * 0.01)
        out[..., 1] = 127 + 100 * np.cos(3 * ang - rad * 0.02)
        out[..., 2] = 127 + 100 * np.sin(5 * ang + 2 * np.sin(2 * ang))
        return np.clip(out, 0, 255).astype(np.uint8)

    def _png(arr: np.ndarray) -> bytes:
        buf = io.BytesIO()
        Image.fromarray(arr, "RGBA").save(buf, format="PNG")
        return buf.getvalue()

    yy, xx = np.mgrid[0:outer_size, 0:outer_size]
    c = (outer_size - 1) / 2.0
    rad = np.hypot(xx - c, yy - c)
    outer_arr = np.zeros((outer_size, outer_size, 4), dtype=np.uint8)
    mask = (rad >= disc_radius) & (rad <= outer_radius)
    outer_arr[mask, :3] = _rgb(xx, yy, c, c)[mask]
    outer_arr[mask, 3] = 255

    yy, xx = np.mgrid[0:inner_size, 0:inner_size]
    c = (inner_size - 1) / 2.0
    rad = np.hypot(xx - c, yy - c)
    inner_arr = np.zeros((inner_size, inner_size, 4), dtype=np.uint8)
    mask = rad <= disc_radius
    inner_arr[mask, :3] = _rgb(xx, yy, c, c, math.radians(angle_deg))[mask]
    inner_arr[mask, 3] = 255
    return _png(outer_arr), _png(inner_arr)


class TestSolveWhirl(unittest.TestCase):
    def test_solve_whirl_recovers_known_angles(self):
        for angle in (0, 1, 45, 137, 236, 300, 359):
            with self.subTest(angle=angle):
                outer, inner = _make_whirl_images(angle)
                self.assertEqual(bdturing.solve_whirl(outer, inner), angle)

    def test_solve_whirl_rejects_unreadable_images(self):
        outer, inner = _make_whirl_images(90)
        with self.assertRaises(ValueError):
            bdturing.solve_whirl(b"", inner)
        with self.assertRaises(ValueError):
            bdturing.solve_whirl(outer, b"not-an-image")


class TestWhirlTrajectoryAndPayload(unittest.TestCase):
    def test_whirl_drag_distance_maps_angle_to_css_width(self):
        self.assertEqual(bdturing.whirl_drag_distance(0), 0)
        self.assertEqual(bdturing.whirl_drag_distance(360), 0)
        self.assertEqual(bdturing.whirl_drag_distance(90, drag_width=288), 72)
        self.assertEqual(bdturing.whirl_drag_distance(137, drag_width=288), 110)
        self.assertEqual(bdturing.whirl_drag_distance(236, drag_width=348), 228)
        with self.assertRaises(ValueError):
            bdturing.whirl_drag_distance(10, drag_width=0)

    def test_gen_trajectory_whirl_is_48_shape_without_tip_y(self):
        pts = bdturing.gen_trajectory_whirl(137, drag_width=288, duration_ms=644, step_ms=35)
        self.assertEqual(pts, bdturing.gen_trajectory_48(110, tip_y=0, duration_ms=644, step_ms=35))
        self.assertGreater(pts[0]["relative_time"], 0)
        self.assertEqual(pts[-1], {"x": 110, "y": 0, "relative_time": 644})
        times = [p["relative_time"] for p in pts]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(set(times)), len(times))
        self.assertTrue(all(p["y"] == 0 for p in pts))
        self.assertTrue(all("tip_y" not in p for p in pts))

    def test_build_whirl_verify_payload_48_exact_shape(self):
        reply = bdturing.gen_trajectory_whirl(137, drag_width=288, duration_ms=644, step_ms=35)
        payload = bdturing.build_whirl_verify_payload_48(
            captcha_id="chal_whirl",
            verify_id="Verify_whirl-uuid",
            reply=reply,
            drag_width=288,
        )
        self.assertEqual(payload["mode"], "whirl")
        self.assertEqual(payload["modified_img_width"], 288)
        self.assertEqual(payload["drag_width"], 288)
        self.assertEqual(payload["id"], "chal_whirl")
        self.assertEqual(payload["verify_id"], "Verify_whirl-uuid")
        self.assertEqual(payload["reply"], reply)
        self.assertEqual(payload["reply"][-1]["x"], 110)
        self.assertEqual(payload["version"], 2)
        self.assertEqual(payload["events"], '{"userMode":0}')
        self.assertEqual(payload["models"], {})
        self.assertEqual(payload["log_params"], {})
        self.assertEqual(payload["reply2"], [])
        self.assertEqual(payload["models2"], {})
        self.assertNotIn("secode", payload)
        self.assertNotIn("scaling", payload)
        self.assertEqual(payload["verify_requests"], [{
            "id": "chal_whirl",
            "modified_img_width": 288,
            "drag_width": 288,
            "mode": "whirl",
            "reply": reply,
            "models": {},
            "reply2": [],
            "models2": {},
            "events": '{"userMode":0}',
        }])

    def test_build_whirl_verify_payload_48_accepts_angle_and_validates_args(self):
        payload = bdturing.build_whirl_verify_payload_48(
            captcha_id="chal_a",
            verify_id="Verify_a",
            angle=137,
            drag_width=288,
        )
        self.assertEqual(payload["mode"], "whirl")
        self.assertEqual(payload["reply"][-1]["x"], 110)
        with self.assertRaises(ValueError):
            bdturing.build_whirl_verify_payload_48(
                captcha_id="c", verify_id="v", drag_width=288,
            )
        with self.assertRaises(ValueError):
            bdturing.build_whirl_verify_payload_48(
                captcha_id="c", verify_id="v", angle=10,
                reply=[{"x": 0, "y": 0, "relative_time": 1}], drag_width=288,
            )
        with self.assertRaises(ValueError):
            bdturing.build_whirl_verify_payload_48(
                captcha_id="c", verify_id="v", angle=10, drag_width=0,
            )


class TestWhirlProtocol48(unittest.TestCase):
    def test_verify_48_mode_whirl_wire_default_challenge_code(self):
        enc, dec = _dummy_codec()
        reply = bdturing.gen_trajectory_whirl(137, drag_width=288, duration_ms=644, step_ms=35)
        success_inner = {
            "code": 200,
            "data": None,
            "message": "Верификация пройдена",
            "msg_code": "200",
            "msg_sub_code": "success",
        }
        tr = _FakeTransport(_make_ios48_device(), [{"edata": enc(success_inner)}])

        out = bdturing.verify(
            tr,
            captcha_id="chal_whirl",
            mode="whirl",
            reply=reply,
            verify_id="Verify_whirl-48",
            use_48=True,
            edata_encoder=enc,
            edata_decoder=dec,
        )
        self.assertEqual(out, success_inner)
        self.assertEqual(tr.sign_calls, 0)

        req = tr.client.requests[0]
        self.assertEqual(req["method"], "POST")
        parsed_url = urlparse(req["url"])
        self.assertEqual(parsed_url.path, "/captcha/verify")
        qs = {k: v[0] for k, v in parse_qs(parsed_url.query, keep_blank_values=True).items()}
        self.assertEqual(qs["mode"], "whirl")
        self.assertEqual(qs["subtype"], "whirl")
        self.assertEqual(qs["challenge_code"], "99996")
        self.assertEqual(qs["verify_id"], "Verify_whirl-48")
        hdrs = req["headers"]
        self.assertNotIn("x-argus", hdrs)
        self.assertEqual(hdrs["content-type"], "application/json; encoding=utf-8")

        sent = json.loads(req["content"].decode("utf-8"))
        self.assertEqual(list(sent.keys()), ["edata"])
        inner = dec(sent["edata"])
        self.assertEqual(inner["mode"], "whirl")
        self.assertEqual(inner["modified_img_width"], 288)
        self.assertEqual(inner["drag_width"], 288)
        self.assertEqual(inner["verify_id"], "Verify_whirl-48")
        self.assertEqual(inner["reply"][-1]["x"], 110)
        self.assertTrue(all(p["y"] == 0 for p in inner["reply"]))

    def test_fetch_challenge_whirl_and_solve_and_replay_48(self):
        enc, dec = _dummy_codec()
        outer, inner = _make_whirl_images(137)
        inner_get = {
            "code": 200,
            "data": {
                "challenges": [{
                    "challenge_code": 99996,
                    "id": "chal_whirl_e2e",
                    "mode": "whirl",
                    "question": {
                        "url1": "https://img/outer.webp",
                        "url2": "https://img/inner.webp",
                        "object1": "o_outer",
                        "object2": "o_inner",
                        "objects": {
                            "o_outer": base64.b64encode(outer).decode(),
                            "o_inner": base64.b64encode(inner).decode(),
                        },
                    },
                }],
                "version": 2,
            },
        }
        get_wire = {
            "edata": enc(inner_get),
            "data": {"verify_id": "Verify_whirl-outer"},
        }
        verify_wire = {
            "edata": enc({
                "code": 200,
                "data": None,
                "message": "Верификация пройдена",
                "msg_code": "200",
                "msg_sub_code": "success",
            }),
        }
        tr = _FakeTransport(_make_ios48_device(), [get_wire, verify_wire])

        # First check parse_challenge_response exposes whirl + both images.
        fetched = bdturing.fetch_challenge(
            tr, challenge_code=None, detail="", use_48=True, edata_decoder=dec,
        )
        parsed = bdturing.parse_challenge_response(fetched)
        self.assertEqual(parsed["mode"], "whirl")
        self.assertEqual(parsed["captcha_id"], "chal_whirl_e2e")
        self.assertEqual(parsed["verify_id"], "Verify_whirl-outer")
        self.assertEqual(parsed["bg_bytes"], outer)
        self.assertEqual(parsed["piece_bytes"], inner)
        get_req = tr.client.requests[0]
        get_qs = {k: v[0] for k, v in parse_qs(urlparse(get_req["url"]).query).items()}
        self.assertEqual(get_qs["mode"], "unset")
        self.assertEqual(tr.sign_calls, 0)

        # Now full solve_and_replay through mocked GET+verify.
        tr2 = _FakeTransport(_make_ios48_device(), [get_wire, verify_wire])
        trigger = {
            "message": "error",
            "data": {"verify_center_decision_conf": "risk-blob", "verify_ticket": ""},
        }
        replayed = bdturing.solve_and_replay(
            tr2,
            lambda: {"status_code": 0, "replayed": True},
            trigger,
            url="https://api.tiktokv.com/passport/mobile/send_code/",
            use_48=True,
            edata_encoder=enc,
            edata_decoder=dec,
        )
        self.assertEqual(replayed, {"status_code": 0, "replayed": True})
        verify_req = tr2.client.requests[1]
        verify_url = urlparse(verify_req["url"])
        verify_qs = {k: v[0] for k, v in parse_qs(verify_url.query, keep_blank_values=True).items()}
        self.assertEqual(verify_qs["mode"], "whirl")
        self.assertEqual(verify_qs["subtype"], "whirl")
        self.assertEqual(verify_qs["challenge_code"], "99996")
        self.assertEqual(verify_qs["verify_id"], "Verify_whirl-outer")
        self.assertNotIn("x-argus", verify_req["headers"])

        sent = json.loads(verify_req["content"].decode("utf-8"))
        payload = dec(sent["edata"])
        self.assertEqual(payload["id"], "chal_whirl_e2e")
        self.assertEqual(payload["mode"], "whirl")
        self.assertEqual(payload["verify_id"], "Verify_whirl-outer")
        self.assertEqual(payload["modified_img_width"], 288)
        self.assertEqual(payload["drag_width"], 288)
        self.assertEqual(payload["reply"][-1]["x"], bdturing.whirl_drag_distance(137, drag_width=288))
        self.assertEqual(payload["reply"][-1]["x"], 110)
        self.assertTrue(all(p["y"] == 0 for p in payload["reply"]))
        self.assertEqual(payload["verify_requests"][0]["mode"], "whirl")
        self.assertEqual(payload["verify_requests"][0]["reply"], payload["reply"])

    def test_solve_and_replay_whirl_fetches_urls_when_objects_missing(self):
        enc, dec = _dummy_codec()
        outer, inner = _make_whirl_images(236)
        get_wire = {
            "edata": enc({
                "code": 200,
                "data": {
                    "challenges": [{
                        "challenge_code": 99996,
                        "id": "chal_whirl_urls",
                        "mode": "whirl",
                        "question": {
                            "url1": "https://img/outer.webp",
                            "url2": "https://img/inner.webp",
                            "objects": {},
                        },
                    }],
                    "version": 2,
                },
            }),
            "data": {"verify_id": "Verify_urls"},
        }
        verify_wire = {
            "edata": enc({
                "code": 200,
                "data": None,
                "msg_code": "200",
                "msg_sub_code": "success",
                "message": "ok",
            }),
        }
        tr = _FakeTransport(_make_ios48_device(), [get_wire, verify_wire])
        fetched_urls = []

        def fetcher(url: str) -> bytes:
            fetched_urls.append(url)
            return outer if url.endswith("outer.webp") else inner

        replayed = bdturing.solve_and_replay(
            tr,
            lambda: {"ok": True},
            {"message": "error", "data": {"verify_center_decision_conf": "blob"}},
            url="https://api.tiktokv.com/passport/mobile/send_code/",
            use_48=True,
            image_fetcher=fetcher,
            edata_encoder=enc,
            edata_decoder=dec,
        )
        self.assertEqual(replayed, {"ok": True})
        self.assertEqual(fetched_urls, ["https://img/outer.webp", "https://img/inner.webp"])
        sent = json.loads(tr.client.requests[1]["content"].decode("utf-8"))
        payload = dec(sent["edata"])
        self.assertEqual(payload["mode"], "whirl")
        self.assertEqual(payload["reply"][-1]["x"], bdturing.whirl_drag_distance(236, drag_width=288))
        self.assertEqual(payload["reply"][-1]["x"], 189)

    def test_whirl_verify_failure_raises(self):
        enc, dec = _dummy_codec()
        outer, inner = _make_whirl_images(90)
        get_wire = {
            "edata": enc({
                "code": 200,
                "data": {
                    "challenges": [{
                        "challenge_code": 99996,
                        "id": "chal_fail",
                        "mode": "whirl",
                        "question": {
                            "url1": "u1",
                            "url2": "u2",
                            "object1": "o1",
                            "object2": "o2",
                            "objects": {
                                "o1": base64.b64encode(outer).decode(),
                                "o2": base64.b64encode(inner).decode(),
                            },
                        },
                    }],
                    "version": 2,
                },
            }),
            "data": {"verify_id": "Verify_fail"},
        }
        verify_wire = {
            "edata": enc({
                "code": 500,
                "data": {"msg": "VerifyFailedErr"},
                "message": "Не удалось подтвердить.",
                "msg_code": "500",
                "msg_sub_code": "verify_err",
            }),
        }
        tr = _FakeTransport(_make_ios48_device(), [get_wire, verify_wire])
        with self.assertRaises(RuntimeError):
            bdturing.solve_and_replay(
                tr,
                lambda: {"should_not": "replay"},
                {"message": "error", "data": {"verify_center_decision_conf": "blob"}},
                url="https://api.tiktokv.com/passport/mobile/send_code/",
                use_48=True,
                edata_encoder=enc,
                edata_decoder=dec,
            )


if __name__ == "__main__":
    unittest.main()
