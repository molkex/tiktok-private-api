"""Unit tests for PassportAPI, AsyncPassportAPI, WebClient, web/scraper, and TikTokAPI web wiring fixes."""
from __future__ import annotations

import io
import os
import unittest
from unittest import mock
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlparse

from tiktokflow import TikTokAPI
from tiktokflow.api.async_endpoints import AsyncPassportAPI
from tiktokflow.api.passport import PASSPORT_BASE, PassportAPI, _captcha_retry, _mix, _solve_bdturing_ticket
from tiktokflow.core import bdturing
from tiktokflow.core.geo import GeoProbeResult
from tiktokflow.core.region import resolve_region
from tiktokflow.core.session import SessionBundle
from tiktokflow.errors import AuthError
from tiktokflow.web import RemoteWebSigner, WebClient, WebSignature, scraper


class _StrictTransport:
    """Mock sync transport with strict signature matching MobileTransport (no extra_headers)."""

    def __init__(self, *, proxy_list: list[str] | None = None) -> None:
        self.device = MagicMock()
        self.device.aid = "1233"
        self.device.device_id = "7412345678901234567"
        self.device.passport_csrf_token = "csrf_tok_123"
        self._proxy_list = list(proxy_list or [])
        self.calls: list[dict] = []

    def _next_proxy(self) -> str | None:
        return self._proxy_list[0] if self._proxy_list else None

    def get(self, path: str, *, params=None, headers=None, full_sign=None, skip_app_id=False, **kw):
        if "extra_headers" in kw:
            raise TypeError("unexpected keyword argument 'extra_headers'")
        self.calls.append({"method": "GET", "path": path, "params": params, "headers": headers, "full_sign": full_sign, "skip_app_id": skip_app_id})
        return {"status_code": 0}

    def post(self, path: str, *, data=None, headers=None, raw=False, full_sign=None, skip_app_id=False, sign_mode="", **kw):
        if "extra_headers" in kw:
            raise TypeError("unexpected keyword argument 'extra_headers'")
        self.calls.append({
            "method": "POST",
            "path": path,
            "data": data,
            "headers": headers,
            "raw": raw,
            "full_sign": full_sign,
            "skip_app_id": skip_app_id,
            "sign_mode": sign_mode,
        })
        if raw:
            resp = MagicMock()
            resp.cookies = {"sessionid": "sid_new"}
            resp.status_code = 200
            resp.headers = {}
            resp.content = b'{"status_code":0,"message":"success","data":{"user_id":"101"}}'
            resp.text = resp.content.decode()
            resp.json.return_value = {"status_code": 0, "message": "success", "data": {"user_id": "101"}}
            return resp
        return {"status_code": 0}


class TestPassportAPIFixes(unittest.TestCase):
    def test_totp_and_2sv_use_headers_not_extra_headers(self) -> None:
        tr = _StrictTransport()
        api = PassportAPI(tr)

        api.totp_status()
        api.totp_register(ticket="t1")
        api.totp_bind_verify("123456", ticket="t2")
        api.totp_enable_2sv()
        api.totp_verify("654321", ticket="t3")
        api.two_step_verification_list()

        self.assertEqual(len(tr.calls), 6)
        for call in tr.calls:
            self.assertEqual(call["headers"], {"x-tt-passport-csrf-token": "csrf_tok_123"})

    def test_captcha_retry_retries_on_401_and_403_auth_error(self) -> None:
        tr = _StrictTransport()
        for status in (401, 403):
            seen: list[str | None] = []

            def fake_call(cap: str | None) -> dict:
                seen.append(cap)
                if cap is None:
                    raise AuthError("challenge", http_status=status)
                return {"status_code": 0, "ok": True}

            with patch("tiktokflow.api.passport._solve_bdturing_ticket", return_value="TICKET_403") as solve_mock, \
                    patch("time.sleep"):
                out = _captcha_retry(tr, fake_call, label="test_auth_retry")
            self.assertEqual(out, {"status_code": 0, "ok": True})
            self.assertEqual(seen, [None, "TICKET_403"])
            solve_mock.assert_called_once()

    def test_captcha_retry_raises_non_captcha_auth_error_and_exhausted_403(self) -> None:
        tr = _StrictTransport()
        with self.assertRaises(AuthError):
            _captcha_retry(tr, lambda _c: (_ for _ in ()).throw(AuthError("bad", http_status=400)), label="400")

        with patch("tiktokflow.api.passport._solve_bdturing_ticket", return_value="T") as solve_mock, \
                patch("time.sleep"):
            with self.assertRaises(AuthError) as ctx:
                _captcha_retry(
                    tr,
                    lambda _c: (_ for _ in ()).throw(AuthError("still blocked", http_status=403)),
                    label="exhausted",
                    max_retries=1,
                )
        self.assertEqual(ctx.exception.http_status, 403)
        self.assertEqual(solve_mock.call_count, 1)

    def test_solve_bdturing_ticket_routes_images_through_proxy(self) -> None:
        import numpy as np
        from PIL import Image

        rng = np.random.default_rng(11)
        canvas = rng.integers(0, 255, (120, 240, 3), dtype=np.uint8)
        patch_img = rng.integers(0, 255, (32, 32, 3), dtype=np.uint8)
        canvas[30:62, 95:127] = patch_img
        buf_bg, buf_piece = io.BytesIO(), io.BytesIO()
        Image.fromarray(canvas).save(buf_bg, format="PNG")
        Image.fromarray(patch_img).save(buf_piece, format="PNG")

        challenge = {"data": {"id": "cid_p", "question": {"url1": "https://img/bg.png", "url2": "https://img/p.png", "tip_y": 0}}}
        tr = _StrictTransport(proxy_list=["http://proxy.local:8888"])

        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = None
        fake_client.get.side_effect = [
            MagicMock(content=buf_bg.getvalue()),
            MagicMock(content=buf_piece.getvalue()),
        ]

        with patch.object(bdturing, "fetch_challenge", return_value=challenge), \
                patch.object(bdturing, "verify", return_value={"data": {"ticket": "PROXY_TICKET"}}), \
                patch("httpx.Client", return_value=fake_client) as client_cls:
            ticket = _solve_bdturing_ticket(tr, detail="blob", challenge_code=1105)

        self.assertEqual(ticket, "PROXY_TICKET")
        client_cls.assert_called_once_with(timeout=30.0, proxy="http://proxy.local:8888")
        self.assertEqual(fake_client.get.call_count, 2)

    def test_ios_483_login_keeps_app_id(self) -> None:
        tr = _StrictTransport()
        tr.device.uses_live_483_wire = True
        api = PassportAPI(tr)

        api.email_login("user@example.com", "pw123")
        self.assertFalse(tr.calls[-1]["skip_app_id"])
        self.assertEqual(tr.calls[-1]["sign_mode"], "login")

        api.username_login("user", "pw123")
        self.assertFalse(tr.calls[-1]["skip_app_id"])

        # Legacy devices keep the historical skip_app_id=True login shape.
        tr.device.uses_live_483_wire = False
        api.username_login("user", "pw123")
        self.assertTrue(tr.calls[-1]["skip_app_id"])

    def test_send_email_code_email_register_and_check_email(self) -> None:
        tr = _StrictTransport()
        api = PassportAPI(tr)

        api.send_email_code("user@example.com", scene="register", auto_captcha=False)
        send_call = tr.calls[-1]
        self.assertEqual(send_call["path"], f"{PASSPORT_BASE}/passport/email/send_code/")
        self.assertTrue(send_call["skip_app_id"])
        self.assertEqual(send_call["sign_mode"], "register")
        # Live 48.2.4 app shape: mixed email + numeric scene/type + account-selection flags.
        self.assertEqual(send_call["data"]["email"], _mix("user@example.com"))
        self.assertEqual(send_call["data"]["mix_mode"], "1")
        self.assertEqual(send_call["data"]["scene"], "3")
        self.assertEqual(send_call["data"]["type"], "3433")
        self.assertEqual(send_call["data"]["use_passport_ticket"], "1")
        self.assertEqual(send_call["data"]["account_sdk_source"], "app")

        api.email_register("user@example.com", "pw123", "654321", auto_captcha=False)
        reg_call = tr.calls[-1]
        self.assertEqual(reg_call["path"], f"{PASSPORT_BASE}/passport/email/register/v2/")
        self.assertTrue(reg_call["skip_app_id"])
        self.assertEqual(reg_call["sign_mode"], "register")
        self.assertEqual(reg_call["data"]["email"], _mix("user@example.com"))
        self.assertEqual(reg_call["data"]["password"], _mix("pw123"))
        self.assertEqual(reg_call["data"]["code"], _mix("654321"))
        self.assertEqual(reg_call["data"]["mix_mode"], "1")
        self.assertEqual(reg_call["data"]["fixed_mix_mode"], "1")
        self.assertEqual(reg_call["data"]["type"], "34")

        api.check_email("user@example.com")
        self.assertEqual(tr.calls[-1]["params"], {"email": "user@example.com"})

        api.check_email("user@example.com", "654321")
        self.assertEqual(tr.calls[-1]["params"], {"email": "user@example.com", "code": "654321"})


class TestAsyncPassportAPISync(unittest.IsolatedAsyncioTestCase):
    async def test_async_passport_matches_sync_contract(self) -> None:
        tr = MagicMock()
        tr.device = MagicMock()
        tr.device.aid = "1233"
        tr.device.device_id = "7412345678901234567"
        tr.device.passport_csrf_token = "csrf_async"

        raw_resp = MagicMock()
        raw_resp.cookies = {"sessionid": "async_sid"}
        raw_resp.status_code = 200
        raw_resp.headers = {}
        raw_resp.content = b'{"status_code":0,"message":"success","data":{"user_id":"202"}}'
        raw_resp.text = raw_resp.content.decode()
        raw_resp.json.return_value = {"status_code": 0, "message": "success", "data": {"user_id": "202"}}

        async def _post(path, **kw):
            return raw_resp if kw.get("raw") else {"status_code": 0}

        tr.post = AsyncMock(side_effect=_post)
        tr.get = AsyncMock(return_value={"status_code": 0})
        api = AsyncPassportAPI(tr)

        await api.email_login("u@example.com", "secret")
        path, kw = tr.post.call_args.args[0], tr.post.call_args.kwargs
        self.assertEqual(path, f"{PASSPORT_BASE}/passport/email/login/")
        self.assertTrue(kw["skip_app_id"])
        self.assertEqual(kw["sign_mode"], "login")
        self.assertEqual(kw["data"]["mix_mode"], "1")
        self.assertEqual(kw["data"]["password"], _mix("secret"))
        tr.device.update_session.assert_called()

        await api.send_sms_code("+15550001111", scene="register", captcha="cap_1")
        path, kw = tr.post.call_args.args[0], tr.post.call_args.kwargs
        self.assertEqual(path, f"{PASSPORT_BASE}/passport/mobile/send_code/v1/")
        self.assertEqual(kw["sign_mode"], "register")
        self.assertEqual(kw["data"]["mobile"], _mix("+15550001111"))
        self.assertEqual(kw["data"]["type"], _mix("24"))
        self.assertEqual(kw["data"]["unbind_exist"], _mix("0"))
        self.assertEqual(kw["data"]["mix_mode"], "1")
        self.assertEqual(kw["data"]["check_register"], "1")
        self.assertEqual(kw["data"]["captcha"], "cap_1")

        await api.send_email_code("u@example.com", scene="register", captcha="cap_2")
        path, kw = tr.post.call_args.args[0], tr.post.call_args.kwargs
        self.assertEqual(path, f"{PASSPORT_BASE}/passport/email/send_code/")
        self.assertTrue(kw["skip_app_id"])
        self.assertEqual(kw["sign_mode"], "register")
        self.assertEqual(kw["data"]["captcha"], "cap_2")

        await api.email_register("u@example.com", "pw", "123456")
        path, kw = tr.post.call_args.args[0], tr.post.call_args.kwargs
        self.assertEqual(path, f"{PASSPORT_BASE}/passport/email/register/v2/")
        self.assertTrue(kw["skip_app_id"])
        self.assertEqual(kw["sign_mode"], "register")
        self.assertTrue(kw["raw"])
        self.assertEqual(kw["data"]["email"], _mix("u@example.com"))
        self.assertEqual(kw["data"]["password"], _mix("pw"))
        self.assertEqual(kw["data"]["code"], _mix("123456"))
        self.assertEqual(kw["data"]["mix_mode"], "1")
        self.assertEqual(kw["data"]["fixed_mix_mode"], "1")
        self.assertEqual(kw["data"]["type"], "34")

        await api.check_email("u@example.com", "999888")
        self.assertEqual(tr.get.call_args.kwargs["params"], {"email": "u@example.com", "code": "999888"})

        await api.user_settings()
        self.assertEqual(tr.get.call_args.args[0], "/passport/user/setting/")

        await api.totp_verify("112233")
        self.assertEqual(tr.post.call_args.kwargs["headers"], {"x-tt-passport-csrf-token": "csrf_async"})


class _DummyWebSigner:
    def sign(self, url: str, *, body: str = "", user_agent: str = "", timestamp=None, canvas_value: int = 0) -> WebSignature:
        sep = "&" if "?" in url else "?"
        return WebSignature(signed_url=f"{url}{sep}X-Bogus=XB&X-Gnarly=XG", x_bogus="XB", x_gnarly="XG")


class TestWebClientAndScraperFixes(unittest.TestCase):
    def test_engagement_endpoints_use_aid_1988_headers_and_cnn_block(self) -> None:
        session = SessionBundle(cookies={"sessionid": "s1", "tt_csrf_token": "csrf_web_1"})
        wc = WebClient(variant="desktop", region="US", session=session, web_signer=_DummyWebSigner())

        recorded: list[tuple[str, str, dict | None]] = []

        def fake_send(method: str, url: str, *, headers=None, data=None):
            recorded.append((method, url, headers))
            return 200, {}, '{"status_code":0,"ok":true}'

        wc._send_raw = fake_send  # type: ignore[method-assign]

        wc.like_video("7300000000000000001")
        wc.follow_user("12345", "sec_123")
        wc.publish_comment("7300000000000000001", "hello")

        for _m, url, hdrs in recorded:
            qs = parse_qs(urlparse(url).query)
            self.assertEqual(qs["aid"], ["1988"])
            self.assertEqual(hdrs["Origin"], "https://www.tiktok.com")
            self.assertTrue(hdrs["Referer"].startswith("https://www.tiktok.com/"))
            self.assertEqual(hdrs["x-secsdk-csrf-token"], "csrf_web_1")

        # Strict @cnn guard matches api/social.py
        with self.assertRaises(ValueError) as ctx:
            wc.follow_user("6971822573634978822", "sec_cnn")
        self.assertIn("6971822573634978822", str(ctx.exception))
        with self.assertRaises(ValueError):
            wc.follow_user(" 6971822573634978822 ", "sec_cnn", unfollow=True)
        self.assertEqual(len(recorded), 3)
        wc.close()

    def test_web_client_auto_geo_default_with_proxy(self) -> None:
        de_prof = resolve_region("DE", tz_name="Europe/Berlin")
        de_probe = GeoProbeResult(
            ip="5.6.7.8",
            country_code="DE",
            tz_name="Europe/Berlin",
            tz_offset=de_prof.tz_offset,
            region_profile=de_prof,
        )
        with patch("tiktokflow.core.geo.detect_geo_from_proxy", return_value=de_probe) as probe_mock:
            wc = TikTokAPI(platform="web", proxy="http://proxy.de:8080")
            self.assertEqual(wc.region, "DE")
            self.assertEqual(wc.geo_probe, de_probe)
            probe_mock.assert_called_once_with("http://proxy.de:8080")

            probe_mock.reset_mock()
            wc_disabled = TikTokAPI(platform="web", proxy="http://proxy.de:8080", auto_geo=False)
            self.assertEqual(wc_disabled.region, "US")
            probe_mock.assert_not_called()

    def test_web_scraper_proxy_forwarding(self) -> None:
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.content = b'{"comments":[]}'
        fake_resp.text = '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{}</script>'
        fake_resp.json.return_value = {"comments": []}

        with patch("curl_cffi.requests.get", return_value=fake_resp) as cg:
            scraper.comments_web("111", proxy="http://p:8080")
            self.assertEqual(cg.call_args.kwargs["proxies"], {"http": "http://p:8080", "https": "http://p:8080"})
            scraper.comment_replies_web("111", "222", proxy="http://p:8080")
            self.assertEqual(cg.call_args.kwargs["proxies"], {"http": "http://p:8080", "https": "http://p:8080"})
            scraper.user_posts_web("sec", proxy="http://p:8080")
            self.assertEqual(cg.call_args.kwargs["proxies"], {"http": "http://p:8080", "https": "http://p:8080"})
            scraper.user_followers_web("sec", proxy="http://p:8080")
            self.assertEqual(cg.call_args.kwargs["proxies"], {"http": "http://p:8080", "https": "http://p:8080"})
            scraper.user_following_web("sec", proxy="http://p:8080")
            self.assertEqual(cg.call_args.kwargs["proxies"], {"http": "http://p:8080", "https": "http://p:8080"})
            scraper.user_favorites_web("sec", proxy="http://p:8080")
            self.assertEqual(cg.call_args.kwargs["proxies"], {"http": "http://p:8080", "https": "http://p:8080"})
            scraper.oembed("111", proxy="http://p:8080")
            self.assertEqual(cg.call_args.kwargs["proxies"], {"http": "http://p:8080", "https": "http://p:8080"})
            scraper.video_detail_web("111", proxy="http://p:8080")
            self.assertEqual(cg.call_args.kwargs["proxies"], {"http": "http://p:8080", "https": "http://p:8080"})

    def test_tiktokapi_web_signer_wiring_offline_safe(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TIKTOKFLOW_WEB_SIGNING", None)
            os.environ.pop("TIKTOKFLOW_SIGNING_SERVER", None)

            wc_offline = TikTokAPI(platform="web")
            self.assertIsNone(wc_offline.web_signer)
            wc_offline.close()

            wc_keyed = TikTokAPI("sk_web_123", platform="web")
            self.assertIsInstance(wc_keyed.web_signer, RemoteWebSigner)
            wc_keyed.close()

            wc_srv = TikTokAPI(platform="web", signing_server="https://sign.example.test")
            self.assertIsInstance(wc_srv.web_signer, RemoteWebSigner)
            wc_srv.close()

        with patch.dict(os.environ, {"TIKTOKFLOW_WEB_SIGNING": "0"}, clear=False):
            wc_disabled = TikTokAPI("sk_web_123", platform="web")
            self.assertIsNone(wc_disabled.web_signer)
            wc_disabled.close()


if __name__ == "__main__":
    unittest.main()
