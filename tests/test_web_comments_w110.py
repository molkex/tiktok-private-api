"""Offline unit tests for WebClient/AsyncWebClient comment diagnostics and use_session."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from tiktokflow.core.session import SessionBundle
from tiktokflow.errors import WebUnavailableError
from tiktokflow.web import AsyncWebClient, WebClient, WebSignature

AWEME = "6918779205014588674"


class _DummyWebSigner:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def sign(
        self,
        url: str,
        *,
        body: str = "",
        user_agent: str = "",
        timestamp: int | None = None,
        canvas_value: int = 0,
    ) -> WebSignature:
        self.calls.append(url)
        sep = "&" if "?" in url else "?"
        return WebSignature(
            signed_url=f"{url}{sep}X-Bogus=XB1&X-Gnarly=XG1",
            x_bogus="XB1",
            x_gnarly="XG1",
        )


class TestWebPublishCommentDiagnostics(unittest.TestCase):
    def test_persisted_comment_sets_persisted_true_and_comment_id(self) -> None:
        wc = WebClient(session=SessionBundle(cookies={"sessionid": "s1"}), web_signer=_DummyWebSigner())
        payload = {"status_code": 0, "status_msg": "", "comment": {"cid": "7400000000000000123", "text": "hi"}}
        hdrs = {
            "x-tt-logid": "20261227TESTLOG1",
            "tt-orcas-res": "0",
            "set-cookie": "secret=should_not_appear_in_res; Path=/",
        }
        wc._send_raw = lambda *_a, **_kw: (200, hdrs, json.dumps(payload))  # type: ignore[method-assign]
        res = wc.publish_comment(AWEME, "hi")
        self.assertTrue(res["persisted"])
        self.assertEqual(res["comment_id"], "7400000000000000123")
        self.assertEqual(res["log_id"], "20261227TESTLOG1")
        self.assertEqual(res["orcas_res"], "0")
        self.assertNotIn("_reason", res)
        self.assertNotIn("set-cookie", res)
        wc.close()

    def test_silent_drop_missing_comment_cid(self) -> None:
        wc = WebClient(session=SessionBundle(cookies={"sessionid": "s1"}), web_signer=_DummyWebSigner())
        wc._send_raw = lambda *_a, **_kw: (200, {}, json.dumps({"status_code": 0, "ok": True}))  # type: ignore[method-assign]
        with self.assertLogs("tiktokflow.web.client", level="WARNING") as logs:
            res = wc.publish_comment(AWEME, "hi")
        self.assertTrue(res["ok"])
        self.assertFalse(res["persisted"])
        self.assertIsNone(res["comment_id"])
        self.assertEqual(res["_reason"], "missing_comment_id")
        self.assertTrue(any("without comment.cid" in line for line in logs.output))
        wc.close()

    def test_empty_http_200_propagates_safe_diag_headers_and_raises_strict(self) -> None:
        hdrs = {
            "content-type": "application/json",
            "content-length": "0",
            "x-tt-logid": "20261227EMPTYLOG",
            "tt-ticket-guard-result": "1234",
            "set-cookie": "sessionid=never_expose",
        }
        wc = WebClient(session=SessionBundle(cookies={"sessionid": "s1"}), web_signer=_DummyWebSigner())
        wc._send_raw = lambda *_a, **_kw: (200, hdrs, "")  # type: ignore[method-assign]
        with self.assertLogs("tiktokflow.web.client", level="WARNING"):
            res = wc.publish_comment(AWEME, "test")
        self.assertFalse(res["persisted"])
        self.assertIsNone(res["comment_id"])
        self.assertTrue(res["_empty"])
        self.assertTrue(res["_blocked"])
        self.assertEqual(res["_reason"], "empty_response")
        self.assertEqual(res["log_id"], "20261227EMPTYLOG")
        self.assertEqual(res["ticket_guard_result"], "1234")
        self.assertNotIn("never_expose", json.dumps(res))

        # Next request clears stale diagnostic headers
        wc._send_raw = lambda *_a, **_kw: (200, {}, json.dumps({"status_code": 0, "comment": {"cid": "99"}}))  # type: ignore[method-assign]
        res2 = wc.publish_comment(AWEME, "test2")
        self.assertTrue(res2["persisted"])
        self.assertNotIn("log_id", res2)
        self.assertNotIn("ticket_guard_result", res2)
        wc.close()

        wc_strict = WebClient(raise_on_block=True, web_signer=_DummyWebSigner())
        wc_strict._send_raw = lambda *_a, **_kw: (200, hdrs, "")  # type: ignore[method-assign]
        with self.assertRaises(WebUnavailableError) as ctx:
            wc_strict.publish_comment(AWEME, "test")
        self.assertEqual(ctx.exception.reason, "empty_response")
        wc_strict.close()

    def test_nonzero_status_and_non_200_empty(self) -> None:
        wc = WebClient(web_signer=_DummyWebSigner())
        wc._send_raw = lambda *_a, **_kw: (  # type: ignore[method-assign]
            200,
            {},
            json.dumps({"status_code": 10000, "status_msg": "comment failed"}),
        )
        res = wc.publish_comment(AWEME, "test")
        self.assertFalse(res["persisted"])
        self.assertIsNone(res["comment_id"])
        self.assertEqual(res["_reason"], "status_10000")

        wc._send_raw = lambda *_a, **_kw: (403, {}, "")  # type: ignore[method-assign]
        res_403 = wc.publish_comment(AWEME, "test")
        self.assertFalse(res_403["persisted"])
        self.assertIsNone(res_403["comment_id"])
        self.assertEqual(res_403["_reason"], "http_403")
        wc.close()

    def test_captcha_challenge_body_and_headers(self) -> None:
        wc = WebClient(web_signer=_DummyWebSigner())
        for payload in (
            {"status_code": 0, "verify_code": "1105", "comment": {"cid": "1"}},
            {"status_code": 0, "status_msg": "Please verify to continue"},
            {"status_code": 0, "extra": {"captcha": {"type": "slide"}}},
        ):
            wc._send_raw = lambda *_a, p=payload, **_kw: (200, {}, json.dumps(p))  # type: ignore[method-assign]
            res = wc.publish_comment(AWEME, "test")
            self.assertFalse(res["persisted"])
            self.assertTrue(res["_captcha"])
            self.assertTrue(res["_blocked"])
            self.assertEqual(res["_reason"], "captcha_challenge")
            self.assertEqual(wc.last_block_reason, "captcha_challenge")

        hdrs = {
            "x-tt-logid": "20261227CAPLOG",
            "x-vc-bdturing-parameters": '{"sensitive_blob":"do_not_leak"}',
        }
        wc._send_raw = lambda *_a, **_kw: (200, hdrs, json.dumps({"status_code": 0}))  # type: ignore[method-assign]
        res_hdr = wc.publish_comment(AWEME, "test")
        self.assertFalse(res_hdr["persisted"])
        self.assertTrue(res_hdr["_captcha"])
        self.assertEqual(res_hdr["log_id"], "20261227CAPLOG")
        self.assertNotIn("do_not_leak", json.dumps(res_hdr))
        wc.close()

        wc_strict = WebClient(raise_on_block=True, web_signer=_DummyWebSigner())
        wc_strict._send_raw = lambda *_a, **_kw: (200, hdrs, json.dumps({"status_code": 0}))  # type: ignore[method-assign]
        with self.assertRaises(WebUnavailableError) as ctx:
            wc_strict.publish_comment(AWEME, "test")
        self.assertEqual(ctx.exception.reason, "captcha_challenge")
        self.assertEqual(ctx.exception.log_id, "20261227CAPLOG")
        wc_strict.close()


class TestWebCommentsUseSession(unittest.TestCase):
    def test_default_use_session_false_preserves_scraper_path(self) -> None:
        wc = WebClient(proxy="http://proxy.local:8080")
        with (
            patch("tiktokflow.web.client.comments_web", return_value={"comments": []}) as cw,
            patch("tiktokflow.web.client.comment_replies_web", return_value={"comments": []}) as crw,
        ):
            self.assertEqual(wc.comments(AWEME, cursor=5, count=10), {"comments": []})
            self.assertEqual(wc.comment_replies(AWEME, "123", cursor=2, count=7), {"comments": []})
            cw.assert_called_once_with(AWEME, cursor=5, count=10, proxy="http://proxy.local:8080")
            crw.assert_called_once_with(AWEME, "123", cursor=2, count=7, proxy="http://proxy.local:8080")
        wc.close()

    def test_use_session_true_forwards_cookies_mstoken_and_signer(self) -> None:
        signer = _DummyWebSigner()
        session = SessionBundle(cookies={"sessionid": "s1", "msToken": "ms_tok_1"})
        wc = WebClient(session=session, web_signer=signer)
        seen: list[tuple[str, str, dict[str, str] | None]] = []

        def fake_send(method: str, url: str, *, headers=None, data=None):
            seen.append((method, url, headers))
            return 200, {}, json.dumps({"status_code": 0, "comments": [], "total": 0})

        wc._send_raw = fake_send  # type: ignore[method-assign]
        res = wc.comments(AWEME, cursor=0, count=5, use_session=True)
        res_rep = wc.comment_replies(AWEME, "555", cursor=1, count=3, use_session=True)

        self.assertEqual(res["status_code"], 0)
        self.assertEqual(res_rep["status_code"], 0)
        self.assertEqual(len(signer.calls), 2)

        q1 = parse_qs(urlparse(seen[0][1]).query)
        self.assertEqual(q1["aweme_id"], [AWEME])
        self.assertEqual(q1["count"], ["5"])
        self.assertEqual(q1["msToken"], ["ms_tok_1"])
        self.assertEqual(q1["X-Bogus"], ["XB1"])
        self.assertEqual(seen[0][2]["Referer"], f"https://www.tiktok.com/@_/video/{AWEME}")

        q2 = parse_qs(urlparse(seen[1][1]).query)
        self.assertEqual(q2["item_id"], [AWEME])
        self.assertEqual(q2["comment_id"], ["555"])
        self.assertEqual(q2["cursor"], ["1"])
        self.assertEqual(q2["count"], ["3"])
        self.assertEqual(q2["msToken"], ["ms_tok_1"])
        wc.close()

    def test_use_session_true_without_signer_sends_unsigned_without_warning(self) -> None:
        session = SessionBundle(cookies={"sessionid": "s1", "msToken": "ms_tok_2"})
        wc = WebClient(session=session)
        seen: list[str] = []

        def fake_send(method: str, url: str, *, headers=None, data=None):
            seen.append(url)
            return 200, {}, json.dumps({"status_code": 0, "comments": []})

        wc._send_raw = fake_send  # type: ignore[method-assign]
        with patch("tiktokflow.web.client._logger.warning") as warn_mock:
            res = wc.comments(AWEME, count=5, use_session=True)
        self.assertEqual(res["status_code"], 0)
        self.assertNotIn("X-Bogus", seen[0])
        warn_mock.assert_not_called()
        wc.close()


class TestAsyncWebCommentsParity(unittest.IsolatedAsyncioTestCase):
    async def test_async_comments_and_replies_forward_use_session(self) -> None:
        session = SessionBundle(cookies={"sessionid": "s1", "msToken": "ms_async"})
        async with AsyncWebClient(session=session, web_signer=_DummyWebSigner()) as awc:
            seen: list[str] = []

            def fake_send(method: str, url: str, *, headers=None, data=None):
                seen.append(url)
                return 200, {}, json.dumps({"status_code": 0, "comments": []})

            awc._sync._send_raw = fake_send  # type: ignore[method-assign]
            await awc.comments(AWEME, count=5, use_session=True)
            await awc.comment_replies(AWEME, "777", count=4, use_session=True)
            self.assertIn("/api/comment/list/", seen[0])
            self.assertIn("msToken=ms_async", seen[0])
            self.assertIn("/api/comment/list/reply/", seen[1])
            self.assertIn("comment_id=777", seen[1])

            awc._sync._send_raw = lambda *_a, **_kw: (200, {}, json.dumps({"status_code": 0, "comment": {"cid": "321"}}))  # type: ignore[method-assign]
            pub = await awc.publish_comment(AWEME, "hello")
            self.assertTrue(pub["persisted"])
            self.assertEqual(pub["comment_id"], "321")


if __name__ == "__main__":
    unittest.main()
