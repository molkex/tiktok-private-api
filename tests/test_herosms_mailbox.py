"""Offline tests for HeroSmsMailbox (httpx.MockTransport only — never buys anything)."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import tiktokflow.core.mailbox as mailbox_mod
from tiktokflow.core import HeroSmsMailbox as CoreHeroSmsMailbox
from tiktokflow.core.mailbox import HeroSmsMailbox, Mailbox, mask_email, mask_text

API_KEY = "test-api-key-do-not-log"
BASE_ACTIVATION = {
    "id": 11675484,
    "site": "tiktok.com",
    "email": "azpaniqogom64@gmail.com",
    "status": "WAIT",
    "value": None,
    "message": None,
    "cost": 0.135,
    "currency": 840,
    "date": "2026-12-26T19:24:40.000000Z",
}


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_handler(responses):
    """Build a MockTransport handler from a list of payloads/tuples/exceptions."""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        idx = len(calls)
        calls.append(request)
        item = responses[min(idx, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            status, payload = item
        else:
            status, payload = 200, item
        return httpx.Response(status, json=payload)

    return handler, calls


def make_mailbox(handler, **kwargs) -> HeroSmsMailbox:
    real_client = httpx.Client
    kwargs.setdefault("max_retries", 0)

    def factory(*args, **opts):
        opts["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **opts)

    if "api_key" not in kwargs:
        kwargs["api_key"] = API_KEY
    with patch.object(mailbox_mod.httpx, "Client", side_effect=factory):
        return HeroSmsMailbox(**kwargs)


class HeroSmsConstructionTests(unittest.TestCase):
    def test_exported_from_core(self):
        self.assertIs(CoreHeroSmsMailbox, HeroSmsMailbox)
        self.assertTrue(issubclass(HeroSmsMailbox, Mailbox))

    def test_missing_api_key_raises(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"HERO_SMS_API_KEY": ""}, clear=False), \
                patch.object(mailbox_mod, "_SECRETS_PATH", str(Path(tmp) / "absent.env")):
            with self.assertRaises(ValueError):
                HeroSmsMailbox(activation_id=11675484, purchase=False)

    def test_purchase_false_requires_activation_id(self):
        with self.assertRaises(ValueError):
            HeroSmsMailbox(api_key=API_KEY, purchase=False)

    def test_env_api_key_fallback(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["Authorization"], "ApiKey env-key")
            return httpx.Response(200, json={"data": BASE_ACTIVATION})

        with patch.dict(os.environ, {"HERO_SMS_API_KEY": "env-key"}, clear=False):
            mb = make_mailbox(handler, activation_id=11675484, purchase=False, api_key="")
        self.addCleanup(mb.close)
        self.assertEqual(mb.address(), BASE_ACTIVATION["email"])

    def test_secrets_file_api_key_fallback(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers["Authorization"]
            return httpx.Response(200, json={"data": BASE_ACTIVATION})

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secrets.env"
            path.write_text('export HERO_SMS_API_KEY="file-key"\n', encoding="utf-8")
            with patch.dict(os.environ, {"HERO_SMS_API_KEY": ""}, clear=False), \
                    patch.object(mailbox_mod, "_SECRETS_PATH", str(path)):
                mb = make_mailbox(handler, activation_id=11675484, purchase=False, api_key="")
        self.addCleanup(mb.close)
        mb.address()
        self.assertEqual(seen["auth"], "ApiKey file-key")

    def test_close_and_context_manager(self):
        handler, _ = make_handler([{"data": BASE_ACTIVATION}])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False)
        with mb as ctx:
            self.assertIs(ctx, mb)
        self.assertTrue(mb._c.is_closed)


class HeroSmsPurchaseTests(unittest.TestCase):
    def test_purchase_calls_batch_and_marks_cost(self):
        body = {
            "data": [{"id": 777, "email": "abc123@gmail.com", "status": "WAIT", "cost": 0.12,
                      "currency": "USD"}],
            "meta": {"cost": 0.12, "count": 1},
        }
        handler, calls = make_handler([body])
        with self.assertLogs("tiktokflow.core.mailbox", level=logging.DEBUG) as cm:
            mb = make_mailbox(handler, site="tiktok.com", domain="gmail.com", count=1)
            self.assertEqual(mb.address(), "abc123@gmail.com")
        self.addCleanup(mb.close)
        self.assertEqual(len(calls), 1)
        req = calls[0]
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.url.path, "/api/v1/emails/batch")
        self.assertEqual(req.headers["Authorization"], f"ApiKey {API_KEY}")
        self.assertEqual(json.loads(req.content), {"site": "tiktok.com", "domain": "gmail.com", "count": 1})
        self.assertTrue(mb.purchased)
        self.assertEqual(mb.activation_id, "777")
        self.assertEqual(mb.cost, 0.12)
        self.assertEqual(mb.currency, "USD")
        self.assertEqual(mb.status, "WAIT")
        # address() is idempotent: no second purchase, no extra GET.
        self.assertEqual(len(calls), 1)
        logs = "\n".join(cm.output)
        self.assertNotIn(API_KEY, logs)
        self.assertNotIn("abc123@gmail.com", logs)
        self.assertIn("a***@gmail.com", logs)

    def test_meta_cost_used_when_data_has_no_cost(self):
        body = {"data": [{"id": 778, "email": "x@gmail.com", "status": "WAIT"}], "meta": {"cost": 0.2}}
        handler, _ = make_handler([body])
        mb = make_mailbox(handler)
        self.addCleanup(mb.close)
        self.assertEqual(mb.cost, 0.2)

    def test_existing_activation_never_purchases(self):
        handler, calls = make_handler([{"data": BASE_ACTIVATION}])
        mb = make_mailbox(handler, activation_id=11675484)  # purchase=True by default
        self.addCleanup(mb.close)
        self.assertEqual(len(calls), 0)
        self.assertFalse(mb.purchased)
        self.assertEqual(mb.address(), BASE_ACTIVATION["email"])
        self.assertEqual(mb.address(), BASE_ACTIVATION["email"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].method, "GET")
        self.assertEqual(calls[0].url.path, "/api/v1/emails/11675484")
        self.assertEqual(calls[0].headers["Authorization"], f"ApiKey {API_KEY}")

    def test_purchase_false_with_activation_is_read_only(self):
        handler, calls = make_handler([{"data": BASE_ACTIVATION}])
        mb = make_mailbox(handler, activation_id="11675484", purchase=False)
        self.addCleanup(mb.close)
        mb.address()
        self.assertTrue(all(c.method == "GET" for c in calls))
        self.assertFalse(mb.purchased)
        self.assertEqual(mb.cost, 0.135)  # informational cost from API, nothing was bought

    def test_purchase_http_error_raises_without_key_leak(self):
        handler, _ = make_handler([(500, {"error": "boom"})])
        with self.assertRaises(RuntimeError) as ctx:
            make_mailbox(handler, max_retries=0)
        msg = str(ctx.exception)
        self.assertIn("HTTP 500", msg)
        self.assertNotIn(API_KEY, msg)

    def test_purchase_empty_response_raises(self):
        handler, _ = make_handler([{"data": [], "meta": {}}])
        with self.assertRaises(RuntimeError):
            make_mailbox(handler)

    def test_purchase_retries_transient_error(self):
        body = {"data": [{"id": 779, "email": "r@gmail.com", "status": "WAIT", "cost": 0.1}]}
        handler, calls = make_handler([(503, {"error": "busy"}), body])
        mb = make_mailbox(handler, max_retries=1, retry_backoff=0)
        self.addCleanup(mb.close)
        self.assertEqual(len(calls), 2)
        self.assertTrue(mb.purchased)


class HeroSmsPollingTests(unittest.TestCase):
    def test_wait_code_from_value(self):
        states = [
            {"data": BASE_ACTIVATION},
            {"data": dict(BASE_ACTIVATION, status="READY", value="Your TikTok code is 483920")},
        ]
        handler, calls = make_handler(states)
        mb = make_mailbox(handler, activation_id=11675484, purchase=False)
        self.addCleanup(mb.close)
        clock = FakeClock()
        with patch.object(mailbox_mod.time, "monotonic", clock.monotonic), \
                self.assertLogs("tiktokflow.core.mailbox", level=logging.DEBUG) as cm:
            code = mb.wait_code(timeout=10, interval=5, sleep=clock.sleep)
        self.assertEqual(code, "483920")
        self.assertEqual(clock.sleeps, [5.0])
        self.assertEqual(len(calls), 2)
        self.assertEqual(mb.status, "READY")
        logs = "\n".join(cm.output)
        self.assertNotIn("483920", logs)
        self.assertNotIn("azpaniqogom64@gmail.com", logs)
        self.assertNotIn(API_KEY, logs)

    def test_wait_code_from_message_and_nested_value(self):
        handler, _ = make_handler([{"data": dict(BASE_ACTIVATION, status="RECEIVED",
                                                  message="verification code: 102938")}])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False)
        self.addCleanup(mb.close)
        self.assertEqual(mb.wait_code(timeout=0, sleep=lambda _: None), "102938")

        handler, _ = make_handler([{"data": dict(BASE_ACTIVATION, status="READY",
                                                  value={"sms": "code is 654321"})}])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False)
        self.addCleanup(mb.close)
        self.assertEqual(mb.wait_code(timeout=0, sleep=lambda _: None), "654321")

    def test_code_regex_is_strict(self):
        self.assertEqual(HeroSmsMailbox.extract_code({"value": "id 1234567 order 12"}), "")
        self.assertEqual(HeroSmsMailbox.extract_code({"value": "id 1234567 code: 654321."}), "654321")
        self.assertEqual(HeroSmsMailbox.extract_code({"status": "SENT code 111222"}), "111222")
        self.assertEqual(HeroSmsMailbox.extract_code({"value": "12345"}), "")
        self.assertEqual(HeroSmsMailbox.extract_code({}), "")
        # TikTok mail HTML splits the code across styled spans (2+1+3 digits)
        html = ('<div><span style="letter-spacing:2px">12</span>'
                '<span style="letter-spacing:2px">3</span>'
                '<span style="letter-spacing:2px">456</span></div>')
        self.assertEqual(HeroSmsMailbox.extract_code({"message": html}), "123456")

    def test_code_split_across_letter_spacing_spans(self):
        # Live 11675668 format: deeplink URL in `value`, 2+1+3 digits in spans,
        # CSS colours in attributes must not be picked as the code.
        html = (
            '<html><body><div style="background-color:#f8f8f8;color:#000000">'
            'Zweryfikuj adres e-mail</div>'
            '<td style="font-size:32px;line-height:40px;font-weight:700;color:#161823">'
            '<span style="letter-spacing:1.2px">12</span>'
            '<span style="letter-spacing:12.6px">3</span>'
            '<span style="letter-spacing:1.2px">456</span>'
            '</td></body></html>'
        )
        data = {
            "status": "SUCCESS",
            "value": "https://www.tiktok.com/ucenter_web/deeplink/email_verification?"
                     "aid=1233&code=c08e77c9-d861-40ba-a8ff-5202940f5219&type=16",
            "message": html,
        }
        self.assertEqual(HeroSmsMailbox.extract_code(data), "123456")

    def test_code_split_spans_in_wait_code(self):
        html = ('<div style="color:#111111">Kod</div>'
                '<span style="letter-spacing:2px">98</span>'
                '<span style="letter-spacing:2px">7</span>'
                '<span style="letter-spacing:2px">654</span>')
        handler, _ = make_handler([{"data": dict(
            BASE_ACTIVATION, status="SUCCESS", message=html,
            value="https://www.tiktok.com/deeplink?code=00000000-0000-0000-0000-000000000000",
        )}])
        mb = make_mailbox(handler, activation_id=11675668, purchase=False)
        self.addCleanup(mb.close)
        with self.assertLogs("tiktokflow.core.mailbox", level=logging.DEBUG) as cm:
            code = mb.wait_code(timeout=0, sleep=lambda _: None)
        self.assertEqual(code, "987654")
        self.assertNotIn("987654", "\n".join(cm.output))

    def test_code_from_visible_text_with_spaces(self):
        # Live 11675484 format: visible "Kliknij link lub wprowadź kod 123456"
        # or a code rendered with spaces between digits.
        html = ('<style>.x{color:#123456}</style>'
                '<div style="color:#000000">Kliknij link lub wprowadź kod</div>'
                '<td>12 3 456</td>')
        self.assertEqual(HeroSmsMailbox.extract_code({"message": html}), "123456")
        self.assertEqual(
            HeroSmsMailbox.extract_code({"message": "<p>Your code: 65 43 21</p>"}),
            "654321",
        )
        # A 7-digit spaced number is not a 6-digit code.
        self.assertEqual(
            HeroSmsMailbox.extract_code({"message": "<p>order 1 2 3 4 5 6 7</p>"}), "",
        )

    def test_code_deeplink_value_fallback(self):
        self.assertEqual(
            HeroSmsMailbox.extract_code({"value": "https://www.tiktok.com/x?code=123456"}),
            "123456",
        )
        # URL UUID code is not a 6-digit code.
        self.assertEqual(
            HeroSmsMailbox.extract_code({
                "value": "https://www.tiktok.com/x?code=12345678-1234-1234-1234-123456789012",
                "message": "<span style='letter-spacing:1px'>11</span>"
                           "<span style='letter-spacing:1px'>2</span>"
                           "<span style='letter-spacing:1px'>233</span>",
            }),
            "112233",
        )

    def test_wait_code_timeout(self):
        handler, calls = make_handler([{"data": BASE_ACTIVATION}])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False)
        self.addCleanup(mb.close)
        clock = FakeClock()
        with patch.object(mailbox_mod.time, "monotonic", clock.monotonic):
            code = mb.wait_code(timeout=12, interval=5, sleep=clock.sleep)
        self.assertEqual(code, "")
        self.assertEqual(clock.sleeps, [5.0, 5.0, 2.0])
        self.assertEqual(len(calls), 4)

    def test_wait_code_zero_timeout_polls_once(self):
        handler, calls = make_handler([{"data": BASE_ACTIVATION}])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False)
        self.addCleanup(mb.close)
        self.assertEqual(mb.wait_code(timeout=0, interval=5, sleep=lambda _: None), "")
        self.assertEqual(len(calls), 1)

    def test_terminal_fail_status_returns_empty_immediately(self):
        for status in ("CANCEL", "CANCELLED", "TIMEOUT", "EXPIRED", "ERROR", "REFUNDED"):
            handler, calls = make_handler([{"data": dict(BASE_ACTIVATION, status=status)}])
            mb = make_mailbox(handler, activation_id=11675484, purchase=False)
            self.addCleanup(mb.close)
            sleeps: list[float] = []
            self.assertEqual(mb.wait_code(timeout=30, interval=5, sleep=sleeps.append), "")
            self.assertEqual(len(calls), 1)
            self.assertEqual(sleeps, [])

    def test_network_error_is_retried_and_tolerated(self):
        handler, calls = make_handler([
            httpx.ConnectError("boom", request=httpx.Request("GET", "https://hero-sms.com")),
            {"data": dict(BASE_ACTIVATION, status="READY", value="code 222333")},
        ])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False, max_retries=1, retry_backoff=0)
        self.addCleanup(mb.close)
        self.assertEqual(mb.wait_code(timeout=0, sleep=lambda _: None), "222333")
        self.assertEqual(len(calls), 2)

    def test_persistent_http_error_returns_empty_from_refresh(self):
        handler, calls = make_handler([(500, {"error": "boom"})])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False, max_retries=1, retry_backoff=0)
        self.addCleanup(mb.close)
        self.assertEqual(mb.refresh(), {})
        self.assertEqual(len(calls), 2)
        self.assertIn("error", mb.last_state)
        self.assertEqual(mb.wait_code(timeout=0, sleep=lambda _: None), "")

    def test_persistent_network_error_returns_empty(self):
        exc = httpx.ConnectError("down", request=httpx.Request("GET", "https://hero-sms.com"))
        handler, _ = make_handler([exc])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False, max_retries=0)
        self.addCleanup(mb.close)
        self.assertEqual(mb.wait_code(timeout=0, sleep=lambda _: None), "")

    def test_list_activations_is_read_only(self):
        handler, calls = make_handler([{"data": [BASE_ACTIVATION], "meta": {"page": 1}}])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False)
        self.addCleanup(mb.close)
        body = mb.list_activations(page=2, size=50)
        self.assertIn("data", body)
        self.assertEqual(len(calls), 1)
        req = calls[0]
        self.assertEqual(req.method, "GET")
        self.assertEqual(req.url.path, "/api/v1/emails")
        self.assertEqual(dict(req.url.params), {"page": "2", "size": "50"})

    def test_custom_base_url(self):
        handler, calls = make_handler([{"data": BASE_ACTIVATION}])
        mb = make_mailbox(handler, activation_id=11675484, purchase=False, base_url="https://example.test/api/v1/")
        self.addCleanup(mb.close)
        mb.refresh()
        self.assertEqual(str(calls[0].url), "https://example.test/api/v1/emails/11675484")


class HeroSmsMaskingTests(unittest.TestCase):
    def test_mask_email(self):
        self.assertEqual(mask_email("azpaniqogom64@gmail.com"), "a***@gmail.com")
        self.assertEqual(mask_email(""), "")

    def test_mask_text(self):
        s = mask_text("mail azpaniqogom64@gmail.com code 123456")
        self.assertIn("a***@gmail.com", s)
        self.assertNotIn("123456", s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
