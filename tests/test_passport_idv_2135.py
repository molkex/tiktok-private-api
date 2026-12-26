"""Unit tests for Passport error_code 2135 (IDV identity verification) handling."""
from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote

from tiktokflow.api.async_endpoints import AsyncPassportAPI
from tiktokflow.api.passport import (
    IDV_DECISION_CONF_HEADER,
    PASSPORT_BASE,
    PassportAPI,
    _is_captcha_blocked,
    idv_error_from_response,
    parse_idv_challenge,
    parse_idv_decision_conf,
)
from tiktokflow.errors import IdentityVerificationRequired, TikTokError

INNER_URL = (
    "https://inapp.tiktokv.com/ucenter_web/idv_inapp/verification"
    "?api_domain=api16-normal-c-alisg.tiktokv.com"
    "&passport_ticket=PPTS_SAMPLE_TICKET"
    "&enter_from=suspicious_login&page=suspicious_login"
    "&faq_id=7025833138303539718&version=v2.0.0&aid=1233"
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
    "url": "aweme://webview?hide_nav_bar=1&use_spark=1&url=" + quote(INNER_URL, safe=""),
}
DECISION_HEADER = json.dumps(DECISION_CONF)


def _idv_response(error_code: int = 2135) -> dict:
    return {
        "data": {
            "captcha": "",
            "desc_url": "https://example.invalid/idv-desc",
            "description": "",
            "error_code": error_code,
            "verify_ticket": "VTIS_SAMPLE_VERIFY_TICKET",
        },
        "message": "error",
        "_headers": {
            IDV_DECISION_CONF_HEADER: DECISION_HEADER,
            "x-tt-logid": "20261227000000SAMPLELOGID",
        },
        "_http_status": 200,
    }


class TestParseIDV(unittest.TestCase):
    def test_parse_decision_conf_header(self) -> None:
        parsed = parse_idv_decision_conf(DECISION_HEADER)
        self.assertEqual(parsed["passport_ticket"], "PPTS_SAMPLE_TICKET")
        self.assertTrue(parsed["need_replay"])
        self.assertEqual(parsed["web_url"], INNER_URL)
        self.assertEqual(parsed["api_domain"], "api16-normal-c-alisg.tiktokv.com")
        self.assertEqual(parsed["enter_from"], "suspicious_login")
        self.assertEqual(parsed["page"], "suspicious_login")
        self.assertEqual(len(parsed["factors"]), 1)
        factor = parsed["factors"][0]
        self.assertEqual(factor["type"], 2)
        self.assertEqual(factor["factor"], "email")
        self.assertEqual(factor["info"], "c***1@example.com")
        self.assertEqual(factor["pseudo_id"], "PID_SAMPLE")
        self.assertFalse(factor["is_default"])
        self.assertFalse(factor["is_rate_limited"])

    def test_parse_decision_conf_invalid_or_empty(self) -> None:
        self.assertIsNone(parse_idv_decision_conf(""))
        self.assertIsNone(parse_idv_decision_conf("not-json"))
        self.assertIsNone(parse_idv_decision_conf("[]"))
        self.assertIsNone(parse_idv_decision_conf(None))

    def test_parse_idv_challenge_detects_2135(self) -> None:
        hint = parse_idv_challenge(_idv_response())
        self.assertIsNotNone(hint)
        self.assertEqual(hint["error_code"], 2135)
        self.assertEqual(hint["verify_ticket"], "VTIS_SAMPLE_VERIFY_TICKET")
        self.assertEqual(hint["passport_ticket"], "PPTS_SAMPLE_TICKET")
        self.assertTrue(hint["need_replay"])
        self.assertEqual(hint["web_url"], INNER_URL)
        self.assertEqual(hint["api_domain"], "api16-normal-c-alisg.tiktokv.com")
        self.assertEqual([f["factor"] for f in hint["factors"]], ["email"])
        self.assertEqual(hint["desc_url"], "https://example.invalid/idv-desc")
        self.assertEqual(hint["log_id"], "20261227000000SAMPLELOGID")

    def test_parse_idv_challenge_ignores_non_idv(self) -> None:
        clean = {"data": {"error_code": 0}, "message": "success"}
        self.assertIsNone(parse_idv_challenge(clean))
        not_found = {"data": {"error_code": 1011, "description": "Account doesn't exist"}}
        self.assertIsNone(parse_idv_challenge(not_found))
        captcha = {
            "data": {
                "error_code": 1105,
                "verify_center_decision_conf": "blob",
                "verify_ticket": "CAPTCHA_TICKET",
            }
        }
        self.assertIsNone(parse_idv_challenge(captcha))
        self.assertIsNone(parse_idv_challenge(None))

    def test_2135_is_not_misclassified_as_captcha(self) -> None:
        needs, hint = _is_captcha_blocked(_idv_response())
        self.assertFalse(needs)
        self.assertIsNone(hint)

    def test_idv_error_from_response_fields(self) -> None:
        err = idv_error_from_response(_idv_response())
        self.assertIsInstance(err, IdentityVerificationRequired)
        self.assertIsInstance(err, TikTokError)
        self.assertEqual(err.code, "2135")
        self.assertEqual(err.verify_ticket, "VTIS_SAMPLE_VERIFY_TICKET")
        self.assertEqual(err.passport_ticket, "PPTS_SAMPLE_TICKET")
        self.assertEqual(err.factors[0]["factor"], "email")
        self.assertEqual(err.web_url, INNER_URL)
        self.assertEqual(err.desc_url, "https://example.invalid/idv-desc")
        self.assertTrue(err.need_replay)
        self.assertEqual(err.log_id, "20261227000000SAMPLELOGID")
        self.assertIn("email", str(err))
        self.assertIn("code=2135", str(err))
        self.assertIsNone(idv_error_from_response({"data": {"error_code": 1011}}))


class _RawTransport:
    """Minimal sync/async transport returning a raw 2135 response."""

    def __init__(self, body_dict: dict, headers: dict) -> None:
        self.device = MagicMock()
        self.device.uses_live_483_wire = False
        self.device.passport_csrf_token = ""
        self.calls: list[dict] = []
        self._body = json.dumps(body_dict).encode()
        self._headers = headers

    def _raw(self):
        resp = MagicMock()
        resp.cookies = {"d_ticket": "D_TICKET"}
        resp.status_code = 200
        resp.headers = dict(self._headers)
        resp.content = self._body
        resp.text = self._body.decode()
        resp.json.return_value = json.loads(self._body)
        return resp

    def post(self, path, *, data=None, headers=None, raw=False, full_sign=None,
             skip_app_id=False, sign_mode="", **kw):
        self.calls.append({"path": path, "data": data, "raw": raw})
        if raw:
            return self._raw()
        return {"status_code": 0}

    def get(self, path, *, params=None, headers=None, full_sign=None, **kw):
        self.calls.append({"method": "GET", "path": path, "params": params, "full_sign": full_sign})
        return {"data": {"challenges": []}, "message": "success"}

    async def _raw_async(self):
        return self._raw()

    async def async_post(self, path, **kw):
        return self._raw() if kw.get("raw") else {"status_code": 0}


class TestPassportIDVRequest(unittest.TestCase):
    def test_sync_login_attaches_idv_and_raise_helper(self) -> None:
        body = {"data": _idv_response()["data"], "message": "error"}
        tr = _RawTransport(body, _idv_response()["_headers"])
        api = PassportAPI(tr)
        resp = api.username_login("user", "pw123")
        self.assertEqual(tr.calls[-1]["path"], f"{PASSPORT_BASE}/passport/user/login/")
        self.assertEqual(resp["data"]["error_code"], 2135)
        self.assertIn("idv", resp)
        self.assertEqual(resp["idv"]["verify_ticket"], "VTIS_SAMPLE_VERIFY_TICKET")
        self.assertEqual(resp["idv"]["factors"][0]["factor"], "email")
        self.assertEqual(resp["idv"]["passport_ticket"], "PPTS_SAMPLE_TICKET")

        with self.assertRaises(IdentityVerificationRequired) as ctx:
            api.raise_if_idv(resp)
        self.assertEqual(ctx.exception.passport_ticket, "PPTS_SAMPLE_TICKET")
        # Non-IDV responses pass through unchanged.
        self.assertEqual(api.raise_if_idv({"data": {"error_code": 0}}), {"data": {"error_code": 0}})

    def test_sync_idv_challenges_uses_api_domain(self) -> None:
        tr = _RawTransport({}, {})
        api = PassportAPI(tr)
        api.idv_challenges("PPTS_SAMPLE_TICKET", api_domain="api16-normal-c-alisg.tiktokv.com")
        call = tr.calls[-1]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["path"], "https://api16-normal-c-alisg.tiktokv.com/passport/aaas/challenges/")
        self.assertEqual(call["params"], {"passport_ticket": "PPTS_SAMPLE_TICKET", "skip_handler": "error_handler"})
        self.assertTrue(call["full_sign"])

        api.idv_challenges("PPTS_SAMPLE_TICKET")
        self.assertEqual(tr.calls[-1]["path"], "https://api16-normal-c-alisg.tiktokv.com/passport/aaas/challenges/")


class TestAsyncPassportIDV(unittest.IsolatedAsyncioTestCase):
    async def test_async_login_attaches_idv(self) -> None:
        tr = MagicMock()
        tr.device = MagicMock()
        tr.device.uses_live_483_wire = False
        tr.device.passport_csrf_token = ""
        raw = MagicMock()
        resp_body = {"data": _idv_response()["data"], "message": "error"}
        raw.cookies = {"d_ticket": "D_TICKET"}
        raw.status_code = 200
        raw.headers = dict(_idv_response()["_headers"])
        raw.content = json.dumps(resp_body).encode()
        raw.text = raw.content.decode()
        raw.json.return_value = resp_body

        async def _post(path, **kw):
            return raw if kw.get("raw") else {"status_code": 0}

        tr.post = AsyncMock(side_effect=_post)
        tr.get = AsyncMock(return_value={"data": {"challenges": []}, "message": "success"})
        api = AsyncPassportAPI(tr)
        resp = await api.username_login("user", "pw123")
        self.assertEqual(resp["data"]["error_code"], 2135)
        self.assertEqual(resp["idv"]["verify_ticket"], "VTIS_SAMPLE_VERIFY_TICKET")
        self.assertEqual(resp["idv"]["factors"][0]["factor"], "email")
        with self.assertRaises(IdentityVerificationRequired):
            await api.raise_if_idv(resp)

        await api.idv_challenges("PPTS_SAMPLE_TICKET")
        path, kw = tr.get.call_args.args[0], tr.get.call_args.kwargs
        self.assertEqual(path, "https://api16-normal-c-alisg.tiktokv.com/passport/aaas/challenges/")
        self.assertEqual(kw["params"]["passport_ticket"], "PPTS_SAMPLE_TICKET")
        self.assertTrue(kw["full_sign"])


if __name__ == "__main__":
    unittest.main()
