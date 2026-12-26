"""Tests for the pure-HTTP iOS 48.3.0 Passport IDV completion flow (error 2135)."""
from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, MagicMock

from tiktokflow.api.async_endpoints import AsyncPassportAPI
from tiktokflow.api.passport import (
    IDV_DECISION_CONF_HEADER,
    PASSPORT_BASE,
    PassportAPI,
    _idv_js_mix,
    _mix,
    build_idv_authenticate_payload,
    idv_factor,
    idv_factors,
    parse_idv_decision_conf,
)
from tiktokflow.errors import IdentityVerificationRequired, InvalidRequest
from urllib.parse import quote

INNER_URL = (
    "https://inapp.tiktokv.com/ucenter_web/idv_inapp/verification"
    "?api_domain=api16-normal-c-alisg.tiktokv.com"
    "&passport_ticket=PPTS_SAMPLE_TICKET&enter_from=suspicious_login"
)
DECISION_CONF = {
    "passport_ticket": "PPTS_SAMPLE_TICKET",
    "need_replay": True,
    "extra": [
        {
            "type": 2,
            "info": "c***1@example.com",
            "is_default": False,
            "pseudo_id": "PID_SAMPLE",
            "is_rate_limited": False,
        }
    ],
    "code": 0,
    "version": "v2.0.0",
    "url": "aweme://webview?url=" + quote(INNER_URL, safe=""),
}
DECISION_HEADER = json.dumps(DECISION_CONF)

IDV_STATE = {
    "error_code": 2135,
    "verify_ticket": "VTIS_SAMPLE_VERIFY_TICKET",
    "passport_ticket": "PPTS_SAMPLE_TICKET",
    "need_replay": True,
    "decision_conf": parse_idv_decision_conf(DECISION_HEADER),
    "factors": parse_idv_decision_conf(DECISION_HEADER)["factors"],
    "web_url": INNER_URL,
    "api_domain": "api16-normal-c-alisg.tiktokv.com",
}
CHALLENGES_RESP = {
    "data": {
        "challenges": [
            {"type": 2, "info": "c***1@example.com", "pseudo_id": "PID_SAMPLE",
             "is_default": False, "is_rate_limited": False, "extra": None},
        ]
    },
    "message": "success",
}


def _resp_2135() -> dict:
    return {
        "data": {
            "error_code": 2135,
            "verify_ticket": "VTIS_SAMPLE_VERIFY_TICKET",
            "description": "",
            "desc_url": "",
        },
        "message": "error",
        "_headers": {IDV_DECISION_CONF_HEADER: DECISION_HEADER},
        "_http_status": 200,
    }


class TestIDVPayload(unittest.TestCase):
    def test_send_code_action_1_has_zero_mix_flags(self) -> None:
        payload = build_idv_authenticate_payload(
            "PPTS_T", "PID_1", 2, 1,
        )
        self.assertEqual(payload, {
            "passport_ticket": "PPTS_T",
            "pseudo_id": "PID_1",
            "challenge_type": 2,
            "action": 1,
            "skip_handler": "error_handler",
            "mix_mode": 0,
            "fixed_mix_mode": 0,
        })

    def test_verify_code_action_2_mixes_code_like_web_js(self) -> None:
        payload = build_idv_authenticate_payload("PPTS_T", "PID_1", 2, 2, code="123456")
        self.assertEqual(payload["code"], _idv_js_mix("123456"))
        self.assertEqual(payload["mix_mode"], 1)
        self.assertEqual(payload["fixed_mix_mode"], 1)
        self.assertNotIn("password", payload)
        self.assertNotIn("pin", payload)
        # Web JS XOR-hex is NOT zero-padded, unlike the login _mix().
        self.assertEqual(_idv_js_mix("\n"), "f")
        self.assertEqual(_mix("\n"), "0f")
        self.assertEqual(_idv_js_mix("123456"), "343736313033")

    def test_password_action_5_and_pin_action_15(self) -> None:
        pw = build_idv_authenticate_payload("PPTS_T", "PID_1", 3, 5, password="hunter2")
        self.assertEqual(pw["password"], _idv_js_mix("hunter2"))
        self.assertEqual(pw["mix_mode"], 1)
        pin = build_idv_authenticate_payload("PPTS_T", "PID_1", 12, 15, pin="0000")
        self.assertEqual(pin["pin"], _idv_js_mix("0000"))
        self.assertEqual(pin["challenge_type"], 12)
        self.assertEqual(pin["action"], 15)

    def test_totp_action_23_is_plaintext(self) -> None:
        payload = build_idv_authenticate_payload("PPTS_T", "PID_1", 14, 23, code="654321")
        self.assertEqual(payload["code"], "654321")
        self.assertNotIn("mix_mode", payload)
        self.assertNotIn("fixed_mix_mode", payload)

    def test_oauth_action_22_is_plaintext(self) -> None:
        payload = build_idv_authenticate_payload(
            "PPTS_T", "PID_1", 13, 22,
            platform="google", code="oauth-code", access_token="at",
            access_token_secret="ats", id_token="it", platform_app_id="app",
            nonce="n",
        )
        self.assertEqual(payload["platform"], "google")
        self.assertEqual(payload["access_token"], "at")
        self.assertEqual(payload["id_token"], "it")
        self.assertEqual(payload["nonce"], "n")
        self.assertNotIn("mix_mode", payload)

    def test_security_questions_action_14_and_device_poll_17(self) -> None:
        q = build_idv_authenticate_payload(
            "PPTS_T", "PID_1", 9, 14,
            questions=[{"question_id": 1, "answer": "blue"}],
        )
        self.assertEqual(json.loads(q["questions"]), [{"question_id": 1, "answer": "blue"}])
        self.assertEqual(q["questions"], '[{"question_id":1,"answer":"blue"}]')
        poll = build_idv_authenticate_payload("PPTS_T", "PID_1", 6, 17, record_id="REC_1")
        self.assertEqual(poll["record_id"], "REC_1")

    def test_extra_params_and_skip_handler_override(self) -> None:
        payload = build_idv_authenticate_payload(
            "PPTS_T", "PID_1", 8, 12, skip_handler=None,
            extra_params={"foo": "bar", "ignored": None},
        )
        self.assertNotIn("skip_handler", payload)
        self.assertEqual(payload["foo"], "bar")
        self.assertNotIn("ignored", payload)

    def test_validation_errors_are_clear(self) -> None:
        with self.assertRaises(InvalidRequest) as ctx:
            build_idv_authenticate_payload("", "PID_1", 2, 1)
        self.assertIn("passport_ticket", str(ctx.exception))
        with self.assertRaises(InvalidRequest):
            build_idv_authenticate_payload("PPTS_T", "", 2, 1)
        with self.assertRaises(InvalidRequest) as ctx:
            build_idv_authenticate_payload("PPTS_T", "PID_1", 2, 2)
        self.assertIn("requires code", str(ctx.exception))
        with self.assertRaises(InvalidRequest):
            build_idv_authenticate_payload("PPTS_T", "PID_1", 3, 5)
        with self.assertRaises(InvalidRequest):
            build_idv_authenticate_payload("PPTS_T", "PID_1", 12, 15)
        with self.assertRaises(InvalidRequest):
            build_idv_authenticate_payload("PPTS_T", "PID_1", 14, 23)
        with self.assertRaises(InvalidRequest):
            build_idv_authenticate_payload("PPTS_T", "PID_1", 6, 17)
        with self.assertRaises(InvalidRequest):
            build_idv_authenticate_payload("PPTS_T", "PID_1", "x", 1)


class TestIDVFactorHelpers(unittest.TestCase):
    def test_factors_from_all_sources(self) -> None:
        from_state = idv_factors({"idv": IDV_STATE})
        from_resp = idv_factors(_resp_2135())
        from_challenges = idv_factors(CHALLENGES_RESP)
        from_state_direct = idv_factors(IDV_STATE)
        from_devconf = idv_factors(DECISION_CONF)
        from_list = idv_factors(DECISION_CONF["extra"])
        for factors in (from_state, from_resp, from_challenges, from_state_direct, from_devconf, from_list):
            self.assertEqual(len(factors), 1)
            f = factors[0]
            self.assertEqual(f["type"], 2)
            self.assertEqual(f["factor"], "email")
            self.assertEqual(f["pseudo_id"], "PID_SAMPLE")
            self.assertEqual(f["info"], "c***1@example.com")
            self.assertFalse(f["is_default"])
        self.assertEqual(idv_factors(None), [])
        self.assertEqual(idv_factors({"data": {"error_code": 0}}), [])

    def test_factor_selection(self) -> None:
        challenges = {
            "data": {"challenges": [
                {"type": 2, "pseudo_id": "PID_EMAIL", "is_default": False},
                {"type": 3, "pseudo_id": "PID_PW", "is_default": True},
                {"type": 14, "pseudo_id": "PID_TOTP", "is_default": False},
            ]}
        }
        self.assertEqual(idv_factor(challenges, factor="password")["pseudo_id"], "PID_PW")
        self.assertEqual(idv_factor(challenges, type_=14)["pseudo_id"], "PID_TOTP")
        self.assertIsNone(idv_factor(challenges, factor="sms"))
        # Default preferred when several match.
        dupes = {"data": {"challenges": [
            {"type": 2, "pseudo_id": "A", "is_default": False},
            {"type": 2, "pseudo_id": "B", "is_default": True},
        ]}}
        self.assertEqual(idv_factor(dupes, factor="email")["pseudo_id"], "B")


class _SyncTransport:
    def __init__(self, post_response: dict | None = None) -> None:
        self.device = MagicMock()
        self.device.uses_live_483_wire = False
        self.device.passport_csrf_token = ""
        self.calls: list[tuple[str, dict]] = []
        self._post_response = post_response or {"data": {"error_code": 0}, "message": "success"}

    def post(self, path, **kw):
        self.calls.append((path, kw))
        if kw.get("raw"):
            raw = MagicMock()
            body = json.dumps(self._post_response).encode()
            raw.cookies = {"sessionid": "SID"}
            raw.status_code = 200
            raw.headers = {}
            raw.content = body
            raw.text = body.decode()
            raw.json.return_value = self._post_response
            return raw
        return self._post_response


class TestSyncIDVFlow(unittest.TestCase):
    def test_idv_authenticate_posts_to_api_domain_with_params_and_body(self) -> None:
        tr = _SyncTransport()
        api = PassportAPI(tr)
        resp = api.idv_authenticate(
            IDV_STATE["passport_ticket"], "PID_SAMPLE", 2, 2, code="123456",
        )
        self.assertEqual(resp["data"]["error_code"], 0)
        path, kw = tr.calls[-1]
        self.assertEqual(path, "https://api16-normal-c-alisg.tiktokv.com/passport/aaas/authenticate/")
        self.assertTrue(kw["full_sign"])
        self.assertEqual(kw["params"], kw["data"])
        payload = kw["data"]
        self.assertEqual(payload["passport_ticket"], "PPTS_SAMPLE_TICKET")
        self.assertEqual(payload["pseudo_id"], "PID_SAMPLE")
        self.assertEqual(payload["challenge_type"], 2)
        self.assertEqual(payload["action"], 2)
        self.assertEqual(payload["code"], _idv_js_mix("123456"))
        self.assertEqual(payload["mix_mode"], 1)
        self.assertEqual(payload["skip_handler"], "error_handler")

    def test_idv_authenticate_accepts_idv_dict_and_custom_domain(self) -> None:
        tr = _SyncTransport()
        api = PassportAPI(tr)
        api.idv_authenticate(IDV_STATE, "PID_SAMPLE", 2, 1, api_domain="api16-normal-c-alisg.tiktokv.com")
        path, kw = tr.calls[-1]
        self.assertEqual(path, "https://api16-normal-c-alisg.tiktokv.com/passport/aaas/authenticate/")
        self.assertEqual(kw["data"]["action"], 1)
        self.assertEqual(kw["data"]["mix_mode"], 0)

    def test_idv_authenticate_logging_is_redacted(self) -> None:
        tr = _SyncTransport()
        api = PassportAPI(tr)
        with self.assertLogs("tiktokflow.api.passport", level="INFO") as logs:
            api.idv_authenticate("PPTS_SECRET_TICKET", "PID_SAMPLE", 3, 5, password="SUPER_SECRET_PW")
            api.idv_authenticate("PPTS_SECRET_TICKET", "PID_SAMPLE", 2, 2, code="SECRET_OTP_123")
        joined = "\n".join(logs.output)
        self.assertIn("action=5", joined)
        self.assertIn("action=2", joined)
        for secret in ("PPTS_SECRET_TICKET", "SUPER_SECRET_PW", "SECRET_OTP_123"):
            self.assertNotIn(secret, joined)

    def test_replay_login_sends_tickets_and_recaptures_session(self) -> None:
        tr = _SyncTransport()
        api = PassportAPI(tr)
        resp = api.replay_login(
            username="SomeUser",
            password="pw123",
            passport_ticket="PPTS_SAMPLE_TICKET",
            verify_ticket="VTIS_SAMPLE_VERIFY_TICKET",
            use_passport_ticket=True,
        )
        self.assertEqual(resp["data"]["error_code"], 0)
        path, kw = tr.calls[-1]
        self.assertEqual(path, f"{PASSPORT_BASE}/passport/user/login/")
        self.assertTrue(kw["raw"])
        data = kw["data"]
        self.assertEqual(data["username"], "someuser")
        self.assertEqual(data["password"], _mix("pw123"))
        self.assertEqual(data["mix_mode"], "1")
        self.assertEqual(data["passport_ticket"], "PPTS_SAMPLE_TICKET")
        self.assertEqual(data["verify_ticket"], "VTIS_SAMPLE_VERIFY_TICKET")
        self.assertEqual(data["use_passport_ticket"], "1")
        tr.device.update_session.assert_called_once()

    def test_replay_login_custom_fields_and_base_data(self) -> None:
        tr = _SyncTransport()
        api = PassportAPI(tr)
        api.replay_login(
            base_data={"email": "a@b.c", "code": "123", "type": "3433", "mix_mode": "1"},
            login_path="/passport/app/email/code_login/",
            verify_ticket="VTIS_T",
            passport_ticket_field="idv_passport_ticket",
            verify_ticket_field="idv_verify_ticket",
            use_passport_ticket="2",
            use_passport_ticket_field="idv_use",
            extra_params={"scene": "3"},
        )
        path, kw = tr.calls[-1]
        self.assertEqual(path, f"{PASSPORT_BASE}/passport/app/email/code_login/")
        self.assertEqual(kw["data"]["idv_verify_ticket"], "VTIS_T")
        self.assertEqual(kw["data"]["idv_use"], "2")
        self.assertEqual(kw["data"]["scene"], "3")
        self.assertEqual(kw["data"]["code"], "123")

    def test_replay_login_validation_and_need_replay_flow(self) -> None:
        tr = _SyncTransport(post_response=_resp_map_2135())
        api = PassportAPI(tr)
        with self.assertRaises(InvalidRequest):
            api.replay_login(username="u", password="p")
        with self.assertRaises(InvalidRequest):
            api.replay_login(passport_ticket="PPTS_T")
        with self.assertRaises(InvalidRequest):
            api.replay_login(base_data={"a": 1}, extra_params={})
        # Still-2135 replay response is attached and raise_if_idv raises.
        resp = api.replay_login(
            email="a@b.c", password="pw", passport_ticket="PPTS_T",
        )
        self.assertIn("idv", resp)
        with self.assertRaises(IdentityVerificationRequired):
            api.raise_if_idv(resp)
        with self.assertLogs("tiktokflow.api.passport", level="INFO") as logs:
            api.replay_login(email="a@b.c", password="SUPER_SECRET", verify_ticket="VTIS_SECRET")
        joined = "\n".join(logs.output)
        self.assertNotIn("SUPER_SECRET", joined)
        self.assertNotIn("VTIS_SECRET", joined)
        self.assertNotIn("a@b.c", joined)


def _resp_map_2135() -> dict:
    body = {"data": _resp_2135()["data"], "message": "error"}
    return body


class _AsyncTransport:
    def __init__(self, post_response: dict | None = None) -> None:
        self.device = MagicMock()
        self.device.uses_live_483_wire = False
        self.device.passport_csrf_token = ""
        self.calls: list[tuple[str, dict]] = []
        self._post_response = post_response or {"data": {"error_code": 0}, "message": "success"}

    async def post(self, path, **kw):
        self.calls.append((path, kw))
        if kw.get("raw"):
            raw = MagicMock()
            body = json.dumps(self._post_response).encode()
            raw.cookies = {"sessionid": "SID"}
            raw.status_code = 200
            raw.headers = {}
            raw.content = body
            raw.text = body.decode()
            raw.json.return_value = self._post_response
            return raw
        return self._post_response

    async def get(self, path, **kw):
        self.calls.append((path, kw))
        return CHALLENGES_RESP


class TestAsyncIDVFlow(unittest.IsolatedAsyncioTestCase):
    async def test_async_idv_authenticate(self) -> None:
        tr = _AsyncTransport()
        api = AsyncPassportAPI(tr)
        resp = await api.idv_authenticate(
            IDV_STATE, "PID_SAMPLE", 2, 2, code="123456",
            api_domain="api16-normal-c-alisg.tiktokv.com",
        )
        self.assertEqual(resp["data"]["error_code"], 0)
        path, kw = tr.calls[-1]
        self.assertEqual(path, "https://api16-normal-c-alisg.tiktokv.com/passport/aaas/authenticate/")
        self.assertTrue(kw["full_sign"])
        self.assertEqual(kw["data"]["code"], _idv_js_mix("123456"))
        self.assertEqual(kw["params"], kw["data"])
        with self.assertLogs("tiktokflow.api.passport", level="INFO") as logs:
            await api.idv_authenticate("PPTS_SECRET", "PID_SAMPLE", 14, 23, code="SECRET_TOTP")
        self.assertNotIn("SECRET_TOTP", "\n".join(logs.output))
        self.assertNotIn("PPTS_SECRET", "\n".join(logs.output))

    async def test_async_replay_login(self) -> None:
        tr = _AsyncTransport()
        api = AsyncPassportAPI(tr)
        resp = await api.replay_login(
            email="User@Example.com", password="pw123",
            passport_ticket="PPTS_SAMPLE_TICKET",
            verify_ticket="VTIS_SAMPLE_VERIFY_TICKET",
            use_passport_ticket=True,
        )
        self.assertIn("data", resp)
        path, kw = tr.calls[-1]
        self.assertEqual(path, f"{PASSPORT_BASE}/passport/user/login/")
        self.assertEqual(kw["data"]["password"], _mix("pw123"))
        self.assertEqual(kw["data"]["passport_ticket"], "PPTS_SAMPLE_TICKET")
        self.assertEqual(kw["data"]["verify_ticket"], "VTIS_SAMPLE_VERIFY_TICKET")
        self.assertEqual(kw["data"]["use_passport_ticket"], "1")
        with self.assertRaises(InvalidRequest):
            await api.replay_login(username="u", password="p")

    async def test_async_replay_login_attaches_2135_with_mock_raw(self) -> None:
        tr = MagicMock()
        tr.device = MagicMock()
        tr.device.uses_live_483_wire = False
        tr.device.passport_csrf_token = ""
        raw_body = _resp_map_2135()
        raw = MagicMock()
        raw.cookies = {"d_ticket": "D"}
        raw.status_code = 200
        raw.headers = {IDV_DECISION_CONF_HEADER: DECISION_HEADER}
        raw.content = json.dumps(raw_body).encode()
        raw.text = raw.content.decode()
        raw.json.return_value = raw_body
        tr.post = AsyncMock(return_value=raw)
        api = AsyncPassportAPI(tr)
        resp = await api.replay_login(email="a@b.c", password="pw", passport_ticket="PPTS_T")
        self.assertEqual(resp["idv"]["passport_ticket"], "PPTS_SAMPLE_TICKET")
        with self.assertRaises(IdentityVerificationRequired):
            await api.raise_if_idv(resp)


if __name__ == "__main__":
    unittest.main()
