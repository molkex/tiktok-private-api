"""Offline tests for the zero-device write/registration plumbing."""
from __future__ import annotations

import io
import unittest
from unittest import mock

from tiktokflow.api.enrollment import AsyncEnrollment, Enrollment, EnrollmentReport
from tiktokflow.api.passport import PassportAPI
from tiktokflow.api.registration import (
    register_email_account,
    register_email_account_48,
)
from tiktokflow.api.writes import sticky_write
from tiktokflow.core import bdturing


class _Device:
    device_id = "did_1"
    install_id = "iid_1"

    def update_session(self, *a, **k):
        return None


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


import types as _types


class _Transport48(_Transport):
    def get(self, path, **kw):
        self.calls.append(path)
        for suffix, value in self._responses.items():
            if path.endswith(suffix):
                return value
        return {"status_code": 0}

    def post(self, path, **kw):
        self.calls.append(path)
        resp_data = {"status_code": 0}
        for suffix, value in self._responses.items():
            if path.endswith(suffix):
                resp_data = value
                break
        if kw.get("raw"):
            import json as _json

            content = _json.dumps(resp_data).encode()
            fake = _types.SimpleNamespace()
            fake.cookies = {}
            fake.status_code = int(resp_data.get("status_code", 200) or 200)
            fake.headers = {"content-type": "application/json"}
            fake.content = content
            fake.text = content.decode()
            fake.json = lambda: resp_data
            return fake
        return resp_data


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

    def test_empty_dict_is_not_a_successful_step(self):
        from tiktokflow.api.enrollment import _ok

        self.assertFalse(_ok({}))

    def test_ready_does_not_imply_dc_attestation(self):
        # ready == "enough chain to attempt a write", NOT "attested".
        # dc_at is the attestation step and must be reported honestly.
        t = _Transport({
            "/ms/get_seed": {"status_code": 0},
            "/sdi/get_token": {"status_code": 0},
            "/ri/report": {"status_code": 0},
            "/dc_at": {"_empty": True, "status_code": -1},
        })
        report = Enrollment(t).run(include_dc=True)
        self.assertTrue(report.ready)
        self.assertFalse(report.dc_at_ok)
        self.assertEqual(report.steps["dc_at"], "failed")

    def test_fresh_device_ready_not_attested(self):
        t = _Transport({
            "/ms/get_seed": {"status_code": 0},
            "/sdi/get_token": {"status_code": 0},
            "/ri/report": {"status_code": 0},
        })
        report = Enrollment(t).run(include_dc=False)
        self.assertTrue(report.ready)
        self.assertFalse(report.attested)
        self.assertFalse(report.dtoken_sign_ok)
        self.assertFalse(report.ts_sign_ok)

    def test_enrolled_device_attested_sync(self):
        t = _Transport({
            "/ms/get_seed": {"status_code": 0},
            "/sdi/get_token": {"status_code": 0},
            "/ri/report": {"status_code": 0},
        })
        t.device.dtoken_sign = "dsig"
        t.device.ts_sign = "tsig"
        report = Enrollment(t).run(include_dc=False)
        self.assertTrue(report.ready)
        self.assertTrue(report.attested)
        self.assertTrue(report.dtoken_sign_ok)
        self.assertTrue(report.ts_sign_ok)
        payload = report.to_dict()
        self.assertIn("dtoken_sign_ok", payload)
        self.assertIn("ts_sign_ok", payload)
        self.assertIn("attested", payload)

    def test_fresh_device_ready_not_attested_async(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock

        transport = MagicMock()
        transport.device = _Device()
        mssdk = MagicMock()
        mssdk.get_seed = AsyncMock(return_value={"status_code": 0})
        mssdk.dyn_task = AsyncMock(return_value={"status_code": 0})
        mssdk.dyn_report = AsyncMock(return_value={"status_code": 0})
        mssdk.get_token = AsyncMock(return_value={"status_code": 0})
        mssdk.ri_report = AsyncMock(return_value={"status_code": 0})

        async def _run():
            return await AsyncEnrollment(transport, mssdk).run(include_dc=False)

        report = asyncio.run(_run())
        self.assertTrue(report.ready)
        self.assertFalse(report.attested)
        self.assertFalse(report.dtoken_sign_ok)
        self.assertFalse(report.ts_sign_ok)

    def test_enrolled_device_attested_async(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock

        transport = MagicMock()
        device = _Device()
        device.dtoken_sign = "dsig"
        device.ts_sign = "tsig"
        transport.device = device
        mssdk = MagicMock()
        mssdk.get_seed = AsyncMock(return_value={"status_code": 0})
        mssdk.dyn_task = AsyncMock(return_value={"status_code": 0})
        mssdk.dyn_report = AsyncMock(return_value={"status_code": 0})
        mssdk.get_token = AsyncMock(return_value={"status_code": 0})
        mssdk.ri_report = AsyncMock(return_value={"status_code": 0})

        async def _run():
            return await AsyncEnrollment(transport, mssdk).run(include_dc=False)

        report = asyncio.run(_run())
        self.assertTrue(report.ready)
        self.assertTrue(report.attested)
        self.assertTrue(report.dtoken_sign_ok)
        self.assertTrue(report.ts_sign_ok)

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

    def test_status_zero_without_verify_is_ghost(self):
        # TikTok answers a silently dropped write with status_code 0; only the
        # verifying read may mark it persisted.
        result = sticky_write(
            lambda: {"status_code": 0, "message": "success"},
            lambda: False,
            attempts=1,
            sleep=lambda _s: None,
        )
        self.assertFalse(result.ok)
        self.assertFalse(result.verified)
        self.assertEqual(result.reason, "not_persisted")
        self.assertEqual(result.responses, [{"status_code": 0, "message": "success"}])

    def test_async_status_zero_without_verify_is_ghost(self):
        import asyncio

        from tiktokflow.api.writes import sticky_write_async

        async def _run():
            async def action():
                return {"status_code": 0}

            async def verify():
                return False

            return await sticky_write_async(
                action, verify, attempts=1, sleep=lambda _s: None,
            )

        result = asyncio.run(_run())
        self.assertFalse(result.ok)
        self.assertFalse(result.verified)
        self.assertEqual(result.reason, "not_persisted")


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

    def test_status_classifier_distinguishes_wall_codes(self):
        from tiktokflow.api.registration import _status

        self.assertEqual(_status({}), (False, "no_response"))
        self.assertEqual(
            _status({"message": "error", "data": {"error_code": 6}}),
            (False, "error_code=6"),
        )
        self.assertEqual(
            _status({"message": "error", "data": {"error_code": 7}}),
            (False, "error_code=7"),
        )
        self.assertEqual(
            _status({"message": "error", "data": {
                "error_code": 2100, "is_register_for_verify": True}}),
            (False, "phone_gate"),
        )
        self.assertEqual(
            _status({"status_code": 0, "data": {"email_ticket": "t"}}),
            (True, ""),
        )

    def test_pre_enroll_failure_does_not_pollute_success(self):
        class _BoomEnroll(_Client):
            def enroll(self, **_kw):
                self.enrolled += 1
                raise RuntimeError("enroll down")

        result = register_email_account(
            _BoomEnroll(_Passport()), mailbox=_Mailbox(), password="x",
            pre_enroll_wait=0,
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.error, "")

    def _send_failure(self, resp):
        passport = _Passport(send=resp)
        result = register_email_account(
            _Client(passport), mailbox=_Mailbox(), password="x", pre_enroll_wait=0,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.step, "send_code")
        return result

    def test_error_6_is_device_trust(self):
        result = self._send_failure({
            "message": "error", "data": {"error_code": 6},
        })
        self.assertEqual(result.error, "error_code=6")
        self.assertEqual(result.error_code, "6")
        self.assertEqual(result.error_class, "device_trust")
        self.assertIn("trust", result.error_detail.lower())

    def test_error_7_is_attempt_quota(self):
        result = self._send_failure({
            "message": "error",
            "data": {
                "error_code": 7,
                "description": "Maximum number of attempts reached. Try again later.",
            },
        })
        self.assertEqual(result.error, "error_code=7")
        self.assertEqual(result.error_code, "7")
        self.assertEqual(result.error_class, "attempt_quota")
        self.assertIn("Maximum number of attempts", result.error_detail)

    def test_error_2100_is_phone_gate(self):
        result = self._send_failure({
            "message": "error",
            "data": {"error_code": 2100, "is_register_for_verify": True},
        })
        self.assertEqual(result.error, "phone_gate")
        self.assertEqual(result.error_code, "2100")
        self.assertEqual(result.error_class, "phone_gate")

    def test_error_1388_is_account_creation_blocked(self):
        result = self._send_failure({
            "message": "error",
            "data": {"error_code": 1388, "description": "Couldn't create account. Try again."},
        })
        self.assertEqual(result.error, "error_code=1388")
        self.assertEqual(result.error_class, "account_creation_blocked")
        self.assertIn("Couldn't create account", result.error_detail)

    def test_error_2013_on_register_is_bad_body_or_flow(self):
        passport = _Passport(
            send={"status_code": 0, "data": {"email_ticket": "t"}},
            register={"message": "error", "data": {"error_code": 2013}},
        )
        result = register_email_account(
            _Client(passport), mailbox=_Mailbox(), password="x", pre_enroll_wait=0,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.step, "register")
        self.assertEqual(result.error, "error_code=2013")
        self.assertEqual(result.error_code, "2013")
        self.assertEqual(result.error_class, "bad_body_or_flow")

    def test_captcha_codes_are_classified(self):
        for code in (1104, 1105, 1107, 1108, 3058, 3059):
            result = self._send_failure({
                "message": "error", "data": {"error_code": code},
            })
            self.assertEqual(result.error_code, str(code))
            self.assertEqual(result.error_class, "captcha_challenge")

    def test_result_to_dict_includes_taxonomy_fields(self):
        result = self._send_failure({
            "message": "error", "data": {"error_code": 6, "description": "nope"},
        })
        payload = result.to_dict()
        self.assertEqual(payload["error_code"], "6")
        self.assertEqual(payload["error_class"], "device_trust")
        self.assertEqual(payload["error_detail"], "nope")
        self.assertNotIn("password", payload)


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


class TestPassport48Methods(unittest.TestCase):
    def _api(self, responses=None):
        t = _Transport48(responses or {})
        return PassportAPI(t), t

    def test_verify_age_hits_aweme_endpoint(self):
        api, t = self._api()
        api.verify_age("2000-12-22")
        self.assertTrue(any("/aweme/v3/verification/age/" in p for p in t.calls))

    def test_record_consent_hits_consent_endpoint(self):
        api, t = self._api()
        api.record_consent(birthday="2000-12-22")
        self.assertTrue(any("/consent/api/record/create/v2" in p for p in t.calls))

    def test_register_verify_login_hits_endpoint(self):
        api, t = self._api()
        api.register_verify_login("a@b.test", "key1", birthday="2000-12-22")
        self.assertTrue(any("/passport/email/register_verify_login/" in p for p in t.calls))

    def test_email_code_login_forwards_48_fields(self):
        api, t = self._api()
        api.email_code_login(
            "a@b.test", "123456", type_=3433,
            account_sdk_source="app", enable_account_selection=1,
            multi_login=1, scene=0,
        )
        self.assertTrue(any("/passport/app/email/code_login/" in p for p in t.calls))

    def test_aliases_resolve(self):
        api, _t = self._api()
        for name in ("age_verify", "verification_age", "check_age", "age_verification",
                     "consent_record", "create_consent", "consent_create",
                     "email_register_verify_login", "register_verify"):
            self.assertTrue(hasattr(api, name), name)


class TestRegistrationFlow48(unittest.TestCase):
    def _make(self, responses):
        t = _Transport48(responses)
        passport = PassportAPI(t)
        client = _Client(passport, enroll_report=EnrollmentReport(seed_ok=True))
        client.device = t.device
        client.passport = passport
        return client, t

    def test_happy_path(self):
        client, t = self._make({
            "/passport/email/send_code/": {"status_code": 0, "data": {"email_ticket": "t"}},
            "/passport/app/email/code_login/": {"status_code": 0, "data": {"email_code_key": "key1"}},
            "/aweme/v3/verification/age/": {"status_code": 0, "data": {"is_eligible": True}},
            "/consent/api/record/create/v2": {"status_code": 0},
            "/passport/email/register_verify_login/": {"status_code": 0},
        })
        result = register_email_account_48(
            client, mailbox=_Mailbox(), password="pw123456", pre_enroll_wait=0,
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.step, "done")
        self.assertTrue(any(p.endswith("/passport/email/send_code/") for p in t.calls))
        self.assertTrue(any(p.endswith("/passport/app/email/code_login/") for p in t.calls))
        self.assertTrue(any(p.endswith("/aweme/v3/verification/age/") for p in t.calls))
        self.assertTrue(any("/consent/api/record/create/v2" in p for p in t.calls))
        self.assertTrue(any(p.endswith("/passport/email/register_verify_login/") for p in t.calls))

    def test_phone_gate_final_step(self):
        client, _t = self._make({
            "/passport/email/send_code/": {"status_code": 0},
            "/passport/app/email/code_login/": {"status_code": 0, "data": {"email_code_key": "key1"}},
            "/aweme/v3/verification/age/": {"status_code": 0},
            "/consent/api/record/create/v2": {"status_code": 0},
            "/passport/email/register_verify_login/": {
                "message": "error",
                "data": {"error_code": 2100, "is_register_for_verify": True},
            },
        })
        result = register_email_account_48(
            client, mailbox=_Mailbox(), password="x", pre_enroll_wait=0,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.step, "register_verify_login")
        self.assertEqual(result.error, "phone_gate")
        self.assertEqual(result.error_code, "2100")

    def test_send_code_rejected_stops_early(self):
        client, _t = self._make({
            "/passport/email/send_code/": {"_empty": True, "status_code": -1},
        })
        result = register_email_account_48(
            client, mailbox=_Mailbox(), password="x", pre_enroll_wait=0,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.step, "send_code")

    def test_missing_code_stops_before_login(self):
        client, _t = self._make({
            "/passport/email/send_code/": {"status_code": 0},
        })
        result = register_email_account_48(
            client, mailbox=_Mailbox(code=""), password="x", pre_enroll_wait=0,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "no_code_in_mailbox")

if __name__ == "__main__":
    unittest.main()
