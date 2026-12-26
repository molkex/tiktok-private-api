"""W97-A: status_code=9 (account suspended) handling, diagnostics and helpers."""
from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace

from tiktokflow.api.registration import (
    RegistrationResult,
    _classify,
    probe_account_suspension,
    register_email_account_48,
)
from tiktokflow.api.user import UserAPI
from tiktokflow.core.account_standing import (
    SUSPENDED_STATUS_CODE,
    is_suspended_response,
    parse_account_status,
    parse_ban_detail,
    raise_if_suspended,
    summarize_suspension,
    suspended_info,
)
from tiktokflow.errors import (
    AccountSuspendedError,
    AuthError,
    InvalidRequest,
    TikTokError,
)
from tiktokflow.transport.base import _parse_aweme_envelope_raw

SUSPENDED_MSG = "Twoje konto zostało tymczasowo zawieszone."

BAN_DETAIL = {
    "status_code": 0,
    "status_msg": "",
    "ban_infos": [{"ban_type": n} for n in (1, 2, 3, 4, 5, 6, 8)],
    "log_pb": {"impr_id": "ban-log-id"},
}

ACCOUNT_STATUS = {
    "status_code": 0,
    "status_msg": "",
    "account_status_info": {
        "title": "Twoje konto zostało zablokowane na stałe",
        "description_v2": {
            "text": "Twoje konto zostało trwale zablokowane z powodu wielu naruszeń zasad."
        },
        "warning_v2": {
            "text": "Poznaj lepiej te dokumenty: %1$s i %2$s",
            "links": [
                {
                    "url": "https://support.tiktok.com/en/safety-hc/account-and-user-safety/content-violations-and-bans",
                    "placeholder": "%1$s",
                    "link_text": "Polityka konta",
                },
                {
                    "url": "https://www.tiktok.com/community-guidelines",
                    "placeholder": "%2$s",
                    "link_text": "Zasady społeczności",
                },
            ],
        },
    },
    "account_appeal_info": {"appeal_status": 1, "appeal_url": ""},
    "avatarUrl": "https://example.invalid/a.jpeg",
}


class SuspendedEnvelopeTests(unittest.TestCase):
    def test_status_9_raises_account_suspended_error(self):
        body = json.dumps({"status_code": 9, "status_msg": SUSPENDED_MSG}).encode()
        with self.assertRaises(AccountSuspendedError) as ctx:
            _parse_aweme_envelope_raw(
                200, body, {"content-type": "application/json", "x-tt-logid": "log-1"},
            )
        exc = ctx.exception
        self.assertEqual(exc.code, "9")
        self.assertEqual(exc.status_msg, SUSPENDED_MSG)
        self.assertEqual(exc.log_id, "log-1")
        self.assertEqual(exc.status_code, 9)
        self.assertIn(SUSPENDED_MSG, str(exc))
        # Backwards compatible with both previous and new catch sites.
        self.assertIsInstance(exc, InvalidRequest)
        self.assertIsInstance(exc, AuthError)
        self.assertIsInstance(exc, TikTokError)

    def test_status_8_stays_plain_auth_error(self):
        body = json.dumps({"status_code": 8, "status_msg": "Logowanie wygasło"}).encode()
        with self.assertRaises(AuthError) as ctx:
            _parse_aweme_envelope_raw(200, body, {"content-type": "application/json"})
        self.assertNotIsInstance(ctx.exception, AccountSuspendedError)
        self.assertEqual(ctx.exception.code, "8")

    def test_other_status_unchanged(self):
        body = json.dumps({"status_code": 4, "status_msg": "bad"}).encode()
        with self.assertRaises(InvalidRequest) as ctx:
            _parse_aweme_envelope_raw(200, body, {"content-type": "application/json"})
        self.assertNotIsInstance(ctx.exception, AccountSuspendedError)
        self.assertEqual(ctx.exception.code, "4")


class StandingParserTests(unittest.TestCase):
    def test_is_suspended_response(self):
        self.assertTrue(is_suspended_response({"status_code": 9}))
        self.assertTrue(is_suspended_response({"status_code": "9"}))
        self.assertFalse(is_suspended_response({"status_code": 8}))
        self.assertFalse(is_suspended_response({"status_code": 0}))
        self.assertFalse(is_suspended_response(None))
        self.assertTrue(is_suspended_response(AccountSuspendedError("x")))

    def test_suspended_info(self):
        info = suspended_info({
            "status_code": 9, "status_msg": SUSPENDED_MSG,
            "_headers": {"X-Tt-Logid": "log-9"},
        })
        self.assertEqual(info, {
            "suspended": True, "status_code": 9,
            "status_msg": SUSPENDED_MSG, "log_id": "log-9",
        })
        self.assertFalse(suspended_info({"status_code": 0})["suspended"])

    def test_raise_if_suspended(self):
        ok = {"status_code": 0}
        self.assertIs(raise_if_suspended(ok), ok)
        with self.assertRaises(AccountSuspendedError) as ctx:
            raise_if_suspended({
                "status_code": 9, "status_msg": SUSPENDED_MSG,
                "_http_status": 200, "_headers": {"x-tt-logid": "log-x"},
            })
        self.assertEqual(ctx.exception.log_id, "log-x")
        self.assertEqual(ctx.exception.http_status, 200)

    def test_parse_account_status(self):
        parsed = parse_account_status(ACCOUNT_STATUS)
        self.assertTrue(parsed["blocked"])
        self.assertIn("zablokowane", parsed["title"])
        self.assertIn("trwale zablokowane", parsed["description"])
        self.assertEqual(parsed["appeal_status"], 1)
        self.assertEqual(parsed["appeal_url"], "")
        self.assertEqual(len(parsed["links"]), 2)
        self.assertTrue(parsed["links"][0]["url"].startswith("https://support.tiktok.com/"))

    def test_parse_account_status_empty(self):
        parsed = parse_account_status({"status_code": 0})
        self.assertFalse(parsed["blocked"])
        self.assertEqual(parsed["links"], [])

    def test_parse_ban_detail(self):
        parsed = parse_ban_detail(BAN_DETAIL)
        self.assertTrue(parsed["banned"])
        self.assertEqual(parsed["ban_types"], [1, 2, 3, 4, 5, 6, 8])
        self.assertEqual(parsed["log_id"], "ban-log-id")
        self.assertFalse(parse_ban_detail({"status_code": 0})["banned"])

    def test_summarize_suspension(self):
        summary = summarize_suspension(
            profile_resp={"status_code": 9, "status_msg": SUSPENDED_MSG,
                          "_headers": {"x-tt-logid": "p-log"}},
            account_status_resp=ACCOUNT_STATUS,
            ban_detail_resp=BAN_DETAIL,
        )
        self.assertTrue(summary["suspended"])
        self.assertTrue(summary["profile_suspended"])
        self.assertTrue(summary["banned"])
        self.assertEqual(summary["status_code"], SUSPENDED_STATUS_CODE)
        self.assertEqual(summary["status_msg"], SUSPENDED_MSG)
        self.assertEqual(summary["ban_types"], [1, 2, 3, 4, 5, 6, 8])
        self.assertEqual(summary["appeal_status"], 1)
        self.assertEqual(summary["log_id"], "p-log")
        self.assertFalse(summarize_suspension(profile_resp={"status_code": 0})["suspended"])


class _FakeUserTransport:
    """Signed-call recorder: profile_self -> status 9, standing/ban -> payloads."""

    def __init__(self, profile_suspended: bool = True):
        self.profile_suspended = profile_suspended
        self.calls: list[tuple[str, dict]] = []

    def get(self, path, **kw):
        self.calls.append((path, kw))
        if path.endswith("/profile/self/"):
            if self.profile_suspended:
                raise AccountSuspendedError(SUSPENDED_MSG, log_id="p-log")
            return {"status_code": 0, "user": {"uid": "1"}}
        if path.endswith("/tiktok/account/status/get/v1"):
            return dict(ACCOUNT_STATUS) if self.profile_suspended else {"status_code": 0}
        if path.endswith("/tiktok/account/ban/detail/get/v1/"):
            return dict(BAN_DETAIL) if self.profile_suspended else {"status_code": 0}
        return {"status_code": 0}


class UserSuspensionTests(unittest.TestCase):
    def test_account_status_and_ban_detail_are_signed(self):
        t = _FakeUserTransport(profile_suspended=False)
        api = UserAPI(t)
        api.account_status()
        api.ban_detail()
        self.assertTrue(t.calls[0][1].get("full_sign"))
        self.assertEqual(t.calls[0][0], "/tiktok/account/status/get/v1")
        self.assertNotIn("bare", t.calls[0][1])
        self.assertTrue(t.calls[1][1].get("full_sign"))
        self.assertEqual(t.calls[1][0], "/tiktok/account/ban/detail/get/v1/")

    def test_suspension_status_on_suspended_account(self):
        t = _FakeUserTransport(profile_suspended=True)
        summary = UserAPI(t).suspension_status()
        self.assertTrue(summary["suspended"])
        self.assertEqual(summary["status_code"], 9)
        self.assertEqual(summary["status_msg"], SUSPENDED_MSG)
        self.assertEqual(summary["log_id"], "p-log")
        self.assertEqual(summary["ban_types"], [1, 2, 3, 4, 5, 6, 8])
        self.assertEqual(summary["appeal_status"], 1)
        self.assertEqual(summary["appeal_url"], "")
        self.assertIn("zablokowane", summary["title"])

    def test_suspension_status_on_healthy_account(self):
        t = _FakeUserTransport(profile_suspended=False)
        summary = UserAPI(t).suspension_status()
        self.assertFalse(summary["suspended"])
        self.assertEqual(summary["status_code"], 0)
        self.assertFalse(summary["profile_suspended"])

    def test_async_suspension_status_parity(self):
        from tiktokflow.api.async_endpoints import AsyncUserAPI

        class _AsyncT:
            def __init__(self):
                self.calls = []

            async def get(self, path, **kw):
                self.calls.append((path, kw))
                if path.endswith("/profile/self/"):
                    raise AccountSuspendedError(SUSPENDED_MSG, log_id="a-log")
                if path.endswith("/tiktok/account/status/get/v1"):
                    return dict(ACCOUNT_STATUS)
                if path.endswith("/tiktok/account/ban/detail/get/v1/"):
                    return dict(BAN_DETAIL)
                return {"status_code": 0}

        t = _AsyncT()
        summary = asyncio.run(AsyncUserAPI(t).suspension_status())
        self.assertTrue(summary["suspended"])
        self.assertEqual(summary["ban_types"], [1, 2, 3, 4, 5, 6, 8])
        self.assertEqual(summary["log_id"], "a-log")
        self.assertTrue(all(kw.get("full_sign") for p, kw in t.calls
                            if not p.endswith("/profile/self/")))


class RegistrationSuspensionTests(unittest.TestCase):
    def test_classify_status_9(self):
        ok, why, code, klass, detail = _classify({
            "status_code": 9, "status_msg": SUSPENDED_MSG,
        })
        self.assertFalse(ok)
        self.assertEqual(why, "status_code=9")
        self.assertEqual(code, "9")
        self.assertEqual(klass, "account_suspended")
        self.assertEqual(detail, SUSPENDED_MSG)

    def test_result_to_dict_includes_suspension_fields(self):
        r = RegistrationResult(ok=True, suspended=True, suspension={"ban_types": [1]})
        d = r.to_dict()
        self.assertTrue(d["suspended"])
        self.assertEqual(d["suspension"], {"ban_types": [1]})
        self.assertFalse(RegistrationResult().to_dict()["suspended"])

    def test_probe_account_suspension_tolerates_missing_and_errors(self):
        self.assertEqual(probe_account_suspension(SimpleNamespace()), {})

        class _Boom:
            def suspension_status(self):
                raise RuntimeError("x")

        self.assertEqual(probe_account_suspension(SimpleNamespace(user=_Boom())),
                         {"error": "RuntimeError"})

        class _User:
            def suspension_status(self):
                return {"suspended": True, "ban_types": [1, 2]}

        self.assertEqual(probe_account_suspension(SimpleNamespace(user=_User()))["ban_types"], [1, 2])

    def test_48_flow_sets_suspended_flag(self):
        class _Passport:
            def send_email_code(self, *a, **k):
                return {"status_code": 0, "data": {"email_ticket": "t"}}

            def email_code_login(self, *a, **k):
                return {"status_code": 0, "data": {"email_code_key": "key1"}}

            def verify_age(self, *a, **k):
                return {"status_code": 0}

            def record_consent(self, *a, **k):
                return {"status_code": 0}

            def register_verify_login(self, *a, **k):
                return {"status_code": 0}

        class _User:
            def suspension_status(self):
                return {"suspended": True, "status_code": 9,
                        "status_msg": SUSPENDED_MSG, "ban_types": [1, 2]}

        class _Mailbox:
            def address(self):
                return "box@example.test"

            def wait_code(self, timeout=0):
                return "123456"

        client = SimpleNamespace(
            passport=_Passport(), user=_User(),
            device=SimpleNamespace(session_id="sid_1", user_id="uid_1"),
        )
        result = register_email_account_48(
            client, mailbox=_Mailbox(), password="pw123456",
            pre_enroll_wait=0, enroll=False, check_suspension=True,
        )
        self.assertTrue(result.ok)
        self.assertTrue(result.suspended)
        self.assertEqual(result.suspension["ban_types"], [1, 2])
        self.assertEqual(result.step, "done")

    def test_48_flow_probe_can_be_disabled(self):
        class _Passport:
            def send_email_code(self, *a, **k):
                return {"status_code": 0}

            def email_code_login(self, *a, **k):
                return {"status_code": 0, "data": {"email_code_key": "k"}}

            def verify_age(self, *a, **k):
                return {"status_code": 0}

            def record_consent(self, *a, **k):
                return {"status_code": 0}

            def register_verify_login(self, *a, **k):
                return {"status_code": 0}

        class _User:
            def suspension_status(self):
                raise AssertionError("should not be called")

        class _Mailbox:
            def address(self):
                return "box@example.test"

            def wait_code(self, timeout=0):
                return "123456"

        client = SimpleNamespace(
            passport=_Passport(), user=_User(),
            device=SimpleNamespace(session_id="sid_1", user_id="uid_1"),
        )
        result = register_email_account_48(
            client, mailbox=_Mailbox(), password="pw123456",
            pre_enroll_wait=0, enroll=False, check_suspension=False,
        )
        self.assertTrue(result.ok)
        self.assertFalse(result.suspended)
        self.assertEqual(result.suspension, {})


if __name__ == "__main__":
    unittest.main()
