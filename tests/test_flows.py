"""Offline tests for the zero-device write/registration plumbing."""
from __future__ import annotations

import io
import unittest
from unittest import mock

from tiktokflow.api.enrollment import Enrollment, EnrollmentReport
from tiktokflow.api.registration import register_email_account
from tiktokflow.api.writes import sticky_write
from tiktokflow.core import bdturing


class _Device:
    device_id = "did_1"
    install_id = "iid_1"


class _Transport:
    def __init__(self, responses):
        self.device = _Device()
        self._responses = responses
        self.calls = []

    def post(self, path, **kw):
        self.calls.append(path)
        for suffix, value in self._responses.items():
            if path.endswith(suffix):
                return value
        return {"status_code": 0}


class TestEnrollment(unittest.TestCase):
    def test_ready_when_seed_token_report_ok(self):
        t = _Transport({
            "/ms/get_seed": {"status_code": 0, "data": {"dynamic_seed": "s1"}},
            "/sdi/get_token": {"status_code": 0, "data": {"token": "t1"}},
            "/ri/report": {"status_code": 0},
        })
        report = Enrollment(t).run(include_dc=False)
        self.assertIsInstance(report, EnrollmentReport)
        self.assertTrue(report.ready)
        self.assertEqual(report.device_id, "did_1")
        self.assertEqual(
            [p.rsplit('/', 1)[-1] for p in t.calls],
            ["get_seed", "task", "report", "get_token", "report"],
        )

    def test_not_ready_when_report_fails(self):
        t = _Transport({
            "/ms/get_seed": {"status_code": 0},
            "/sdi/get_token": {"status_code": 0},
            "/ri/report": {"status_code": 7},
        })
        report = Enrollment(t).run(include_dc=False)
        self.assertFalse(report.ready)
        self.assertEqual(report.steps["ri_report"], "failed")

    def test_error_is_captured_not_raised(self):
        class _Boom(_Transport):
            def post(self, path, **kw):
                raise RuntimeError("network down")

        report = Enrollment(_Boom({})).run(include_dc=True)
        self.assertFalse(report.ready)
        self.assertIn("error:RuntimeError", report.steps["get_seed"])


class TestStickyWrite(unittest.TestCase):
    def test_persists_first_try(self):
        result = sticky_write(lambda: {"status_code": 0}, lambda: True, sleep=lambda _s: None)
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 1)

    def test_retries_with_reenroll(self):
        seen = []
        state = {"verified": False}

        def verify():
            return state["verified"]

        def action():
            seen.append("action")
            return {"status_code": 0}

        def reenroll():
            seen.append("reenroll")
            state["verified"] = True

        result = sticky_write(
            action, verify, attempts=3, reenroll=reenroll, sleep=lambda _s: None,
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(seen, ["action", "reenroll", "action"])

    def test_reports_not_persisted(self):
        result = sticky_write(
            lambda: {"status_code": 0}, lambda: False, attempts=2, sleep=lambda _s: None,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "not_persisted")
        self.assertEqual(result.attempts, 2)

    def test_action_exception_is_captured(self):
        def boom():
            raise ValueError("nope")

        result = sticky_write(boom, lambda: False, attempts=1, sleep=lambda _s: None)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "action:ValueError")


class _Passport:
    def __init__(self, send=None, register=None):
        self.sent = []
        self._send = send if send is not None else {"status_code": 0}
        self._register = register if register is not None else {"status_code": 0}

    def send_email_code(self, email, *, scene="login", captcha=None):
        self.sent.append(("send", email, scene))
        return self._send

    def email_register(self, email, password, code, *, captcha=None):
        self.sent.append(("register", email, password, code))
        return self._register


class _Mailbox:
    def __init__(self, code="123456"):
        self.code = code

    def address(self):
        return "box@example.test"

    def wait_code(self, *, timeout=180.0, interval=5.0):
        return self.code


class _Client:
    def __init__(self, passport, enroll_report=None):
        self.passport = passport
        self.device = mock.Mock(session_id="sid_1", user_id="uid_1")
        self._report = enroll_report
        self.enrolled = 0

    def enroll(self, **_kw):
        self.enrolled += 1
        return self._report


class TestRegistrationFlow(unittest.TestCase):
    def test_happy_path(self):
        passport = _Passport()
        client = _Client(passport, enroll_report=EnrollmentReport(seed_ok=True))
        result = register_email_account(
            client, mailbox=_Mailbox(), password="pw123456", pre_enroll_wait=0,
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.step, "done")
        self.assertEqual(result.email, "box@example.test")
        self.assertEqual(result.session_id, "sid_1")
        self.assertEqual(client.enrolled, 2)  # pre-enroll + post-register enroll
        self.assertEqual(passport.sent[0][0], "send")
        self.assertEqual(passport.sent[1][0], "register")
        self.assertEqual(passport.sent[1][3], "123456")

    def test_send_code_rejected_stops_early(self):
        passport = _Passport(send={"_empty": True, "status_code": -1})
        client = _Client(passport)
        result = register_email_account(
            client, mailbox=_Mailbox(), password="x", pre_enroll_wait=0,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.step, "send_code")
        self.assertEqual(result.error, "empty_body")
        self.assertEqual(client.enrolled, 1)  # only the pre-enroll pass ran

    def test_missing_code_stops_before_register(self):
        passport = _Passport()
        client = _Client(passport)
        result = register_email_account(
            client, mailbox=_Mailbox(code=""), password="x", pre_enroll_wait=0,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "no_code_in_mailbox")
        self.assertEqual([s[0] for s in passport.sent], ["send"])


class TestCaptchaSolver(unittest.TestCase):
    def _images(self):
        import numpy as np
        from PIL import Image

        rng = np.random.default_rng(7)
        canvas = rng.integers(0, 255, (160, 320, 3), dtype=np.uint8)
        patch = rng.integers(0, 255, (40, 40, 3), dtype=np.uint8)
        canvas[40:80, 137:177] = patch
        buf_bg, buf_piece = io.BytesIO(), io.BytesIO()
        Image.fromarray(canvas).save(buf_bg, format="PNG")
        Image.fromarray(patch).save(buf_piece, format="PNG")
        return buf_bg.getvalue(), buf_piece.getvalue()

    def test_solve_slide_finds_offset(self):
        bg_bytes, piece_bytes = self._images()
        offset = bdturing.solve_slide(bg_bytes, piece_bytes)
        self.assertLessEqual(abs(offset - 137), 8, offset)

    def test_numpy_fallback_finds_offset(self):
        bg_bytes, piece_bytes = self._images()
        offset = bdturing._solve_slide_numpy(bg_bytes, piece_bytes)
        self.assertLessEqual(abs(offset - 137), 8, offset)

    def test_trajectory_is_well_formed(self):
        reply = bdturing.gen_trajectory(120, 0)
        self.assertGreaterEqual(len(reply), 8)
        self.assertIn("relative_time", reply[0])
        self.assertIn("x", reply[-1])

    def test_solve_ticket_glue(self):
        from tiktokflow.api import passport as passport_mod

        bg_bytes, piece_bytes = self._images()
        challenge = {
            "data": {"id": "cid_1", "question": {"url1": "u1", "url2": "u2", "tip_y": 0}},
        }

        class _Resp:
            def __init__(self, content):
                self.content = content

        def fake_get(url, **kw):
            return _Resp(bg_bytes if url == "u1" else piece_bytes)

        with mock.patch.object(bdturing, "fetch_challenge", return_value=challenge), \
                mock.patch.object(bdturing, "verify",
                                  return_value={"data": {"ticket": "TICKET123"}}), \
                mock.patch("httpx.get", side_effect=fake_get):
            ticket = passport_mod._solve_bdturing_ticket(
                _Transport({}), detail="blob", challenge_code=1105,
            )
        self.assertEqual(ticket, "TICKET123")


class TestPassportCaptchaDetection(unittest.TestCase):
    def test_empty_response_is_not_treated_as_captcha(self):
        from tiktokflow.api import passport as passport_mod

        empty_resp = {"_empty": True, "status_code": -1}
        self.assertEqual(passport_mod._is_captcha_blocked(empty_resp), (False, None))

        seen_calls = []

        def fake_call(captcha):
            seen_calls.append(captcha)
            return empty_resp

        with mock.patch.object(passport_mod, "_solve_bdturing_ticket") as solve_mock:
            out = passport_mod._captcha_retry(
                _Transport({}), fake_call, label="send_sms_code(register)",
            )
        self.assertEqual(out, empty_resp)
        self.assertEqual(seen_calls, [None])
        solve_mock.assert_not_called()

    def test_decision_conf_triggers_bdturing_and_replays(self):
        from tiktokflow.api import passport as passport_mod

        blocked = {
            "message": "error",
            "data": {"verify_center_decision_conf": "blob_xyz"},
        }
        needs, hint = passport_mod._is_captcha_blocked(blocked)
        self.assertTrue(needs)
        self.assertIsNotNone(hint)
        self.assertEqual(hint["decision_conf"], "blob_xyz")

        seen_calls = []

        def fake_call(captcha):
            seen_calls.append(captcha)
            if captcha is None:
                return blocked
            return {"status_code": 0, "message": "success"}

        with mock.patch.object(passport_mod, "_solve_bdturing_ticket", return_value="TICKET_OK") as solve_mock, \
                mock.patch("time.sleep"):
            out = passport_mod._captcha_retry(
                _Transport({}), fake_call, label="send_email_code(register)",
            )
        self.assertEqual(out["status_code"], 0)
        self.assertEqual(seen_calls, [None, "TICKET_OK"])
        solve_mock.assert_called_once()

    def test_image_captcha_codes_top_and_nested(self):
        from tiktokflow.api import passport as passport_mod

        needs_top, hint_top = passport_mod._is_captcha_blocked({"error_code": 1105})
        self.assertTrue(needs_top)
        self.assertEqual(hint_top["challenge_code"], 1105)

        needs_nested, hint_nested = passport_mod._is_captcha_blocked(
            {"message": "error", "data": {"error_code": 1107}},
        )
        self.assertTrue(needs_nested)
        self.assertEqual(hint_nested["challenge_code"], 1107)

        self.assertEqual(
            passport_mod._is_captcha_blocked({"status_code": 0, "error_code": 1105}),
            (False, None),
        )


if __name__ == "__main__":
    unittest.main()
