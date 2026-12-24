"""Offline unit tests for managed-read 503 and Web Site Maintenance / empty 200 handling."""
from __future__ import annotations

import json
import tomllib
import unittest
import warnings
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

from tiktokflow import (
    ManagedReadUnavailableError,
    QuotaExceededError,
    ServerError,
    TikTokAPI,
    WebUnavailableError,
    _create_async_client,
)
from tiktokflow.cli import _error_payload
from tiktokflow.core.quota import parse_retry_after, raise_for_signer_error
from tiktokflow.errors import InvalidRequest
from tiktokflow.transport.signer import AsyncRemoteSigner, RemoteSigner
from tiktokflow.web import AsyncWebClient, WebClient
from tiktokflow.web import scraper

SEC = "MS4wLjABAAAA_test_sec_uid"
AWEME = "7665075736742530317"

SITE_MAINTENANCE_HTML = (
    "<!DOCTYPE html><html><head><title>Site Maintenance</title></head>"
    "<body><h1>Site Maintenance</h1><p>We are performing scheduled maintenance. "
    "Please try again later.</p></body></html>"
)


def _sync_signer(handler) -> RemoteSigner:
    signer = RemoteSigner("https://sign.example.test", "sk_test")
    signer._client.close()
    signer._client = httpx.Client(
        transport=httpx.MockTransport(handler),
        headers={"Content-Type": "application/json", "X-API-Key": "sk_test"},
    )
    return signer


def _async_signer(handler) -> AsyncRemoteSigner:
    signer = AsyncRemoteSigner("https://sign.example.test", "sk_test")
    signer._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers={"Content-Type": "application/json", "X-API-Key": "sk_test"},
    )
    return signer


class TestManagedRead503Classification(unittest.TestCase):
    def test_parse_retry_after_defensive(self) -> None:
        self.assertEqual(parse_retry_after({"Retry-After": "12"}), 12.0)
        self.assertEqual(parse_retry_after({"retry-after": "2.5"}), 2.5)
        self.assertIsNone(parse_retry_after({"Retry-After": "-1"}))
        self.assertIsNone(parse_retry_after({"Retry-After": "not-a-number"}))
        self.assertIsNone(parse_retry_after({}))
        self.assertIsNone(parse_retry_after(MagicMock()))

    def test_raise_for_signer_error_503_and_502(self) -> None:
        resp_503 = httpx.Response(
            503,
            json={
                "error": "managed_read_unavailable",
                "detail": "managed read upstream is unavailable",
            },
            headers={"Retry-After": "15"},
        )
        with self.assertRaises(ManagedReadUnavailableError) as ctx:
            raise_for_signer_error(resp_503)
        exc = ctx.exception
        self.assertIsInstance(exc, ServerError)
        self.assertNotIsInstance(exc, QuotaExceededError)
        self.assertEqual(exc.http_status, 503)
        self.assertEqual(exc.code, "managed_read_unavailable")
        self.assertEqual(exc.retry_after, 15.0)
        self.assertFalse(exc.charged)
        self.assertIn("managed read upstream is unavailable", str(exc))

        resp_502 = httpx.Response(
            502,
            json={"error": "bad_gateway", "detail": "upstream reset"},
            headers={"Retry-After": "3"},
        )
        with self.assertRaises(ServerError) as ctx502:
            raise_for_signer_error(resp_502)
        self.assertNotIsInstance(ctx502.exception, ManagedReadUnavailableError)
        self.assertEqual(ctx502.exception.http_status, 502)
        self.assertEqual(ctx502.exception.code, "bad_gateway")
        self.assertEqual(ctx502.exception.retry_after, 3.0)

    def test_all_managed_reads_raise_typed_503_without_retry_or_quota_warning(self) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            return httpx.Response(
                503,
                json={
                    "error": "managed_read_unavailable",
                    "detail": "managed read upstream is unavailable",
                },
                headers={
                    "Retry-After": "30",
                    "X-Plan": "free",
                    "X-Quota-Limit": "100",
                    "X-Quota-Remaining": "10",
                },
            )

        signer = _sync_signer(handler)
        try:
            cases = [
                ("creator_posts", lambda: signer.creator_posts(SEC)),
                ("user_profile", lambda: signer.user_profile("@nasa")),
                ("comments", lambda: signer.comments(AWEME)),
                ("video_detail", lambda: signer.video_detail(AWEME)),
                ("transcript", lambda: signer.transcript(AWEME)),
            ]
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                for endpoint, fn in cases:
                    calls.clear()
                    with self.assertRaises(ManagedReadUnavailableError) as ctx:
                        fn()
                    exc = ctx.exception
                    self.assertEqual(len(calls), 1, f"{endpoint} must not retry 503")
                    self.assertEqual(exc.endpoint, endpoint)
                    self.assertEqual(exc.http_status, 503)
                    self.assertEqual(exc.code, "managed_read_unavailable")
                    self.assertEqual(exc.retry_after, 30.0)
                    self.assertFalse(exc.charged)
            self.assertEqual(caught, [], "503 response must not emit low-quota warning")
        finally:
            signer.close()

    def test_body_retry_after_fallback_and_no_quota_headers(self) -> None:
        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                503,
                json={
                    "error": "managed_read_unavailable",
                    "detail": "pool empty",
                    "retry_after": 7.5,
                },
            )

        signer = _sync_signer(handler)
        try:
            with self.assertRaises(ManagedReadUnavailableError) as ctx:
                signer.creator_posts(SEC)
            self.assertEqual(ctx.exception.retry_after, 7.5)
            self.assertFalse(ctx.exception.charged)
            self.assertIsNone(signer.last_quota)
        finally:
            signer.close()

    def test_iter_creator_posts_stops_immediately_on_503(self) -> None:
        attempts = 0

        def handler(_req: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(
                503,
                json={"error": "managed_read_unavailable", "detail": "upstream down"},
            )

        signer = _sync_signer(handler)
        try:
            with self.assertRaises(ManagedReadUnavailableError):
                list(signer.iter_creator_posts(SEC, max_pages=5))
            self.assertEqual(attempts, 1)
        finally:
            signer.close()

    def test_social_generic_503_remains_plain_server_error(self) -> None:
        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                503,
                json={"error": "worker_unavailable", "detail": "no worker attached"},
                headers={"Retry-After": "10"},
            )

        signer = _sync_signer(handler)
        try:
            with self.assertRaises(ServerError) as ctx:
                signer.social_follow(user_id="123")
            self.assertNotIsInstance(ctx.exception, ManagedReadUnavailableError)
            self.assertEqual(ctx.exception.http_status, 503)
            self.assertEqual(ctx.exception.code, "worker_unavailable")
            self.assertEqual(ctx.exception.retry_after, 10.0)
        finally:
            signer.close()

    def test_cli_error_payload_includes_managed_read_metadata(self) -> None:
        err = ManagedReadUnavailableError(
            "signing server: creator_posts unavailable (HTTP 503)",
            endpoint="creator_posts",
            code="managed_read_unavailable",
            retry_after=15.0,
            charged=False,
            http_status=503,
        )
        payload = _error_payload(err)
        self.assertEqual(payload["error"], "ServerError")
        self.assertEqual(payload["http_status"], 503)
        self.assertEqual(payload["code"], "managed_read_unavailable")
        self.assertEqual(payload["endpoint"], "creator_posts")
        self.assertEqual(payload["retry_after"], 15.0)
        self.assertIs(payload["charged"], False)

        plain = _error_payload(ServerError("boom", http_status=500))
        self.assertEqual(plain["error"], "ServerError")
        self.assertEqual(plain["http_status"], 500)
        self.assertNotIn("charged", plain)


class TestAsyncManagedRead503(unittest.IsolatedAsyncioTestCase):
    async def test_async_creator_posts_503_typed_and_no_retry(self) -> None:
        calls = 0

        def handler(_req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(
                503,
                json={"error": "managed_read_unavailable", "detail": "upstream unavailable"},
                headers={"Retry-After": "20"},
            )

        signer = _async_signer(handler)
        try:
            with self.assertRaises(ManagedReadUnavailableError) as ctx:
                await signer.creator_posts(SEC)
            self.assertEqual(calls, 1)
            self.assertEqual(ctx.exception.endpoint, "creator_posts")
            self.assertEqual(ctx.exception.code, "managed_read_unavailable")
            self.assertEqual(ctx.exception.retry_after, 20.0)
            self.assertFalse(ctx.exception.charged)
            self.assertIsNone(signer.last_quota)
        finally:
            await signer.aclose()


class TestWebScraperMaintenanceAndEmpty200(unittest.TestCase):
    def test_is_maintenance_html(self) -> None:
        self.assertTrue(scraper.is_maintenance_html(SITE_MAINTENANCE_HTML))
        self.assertTrue(scraper.is_maintenance_html("<html><body><p>Under maintenance</p></body></html>"))
        self.assertFalse(scraper.is_maintenance_html(""))
        self.assertFalse(scraper.is_maintenance_html("<html><body>Hello TikTok</body></html>"))
        real_page = (
            '<html><head><title>Site Maintenance</title></head>'
            '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{}</script></html>'
        )
        self.assertFalse(scraper.is_maintenance_html(real_page))

    def test_get_page_and_video_detail_web_on_maintenance(self) -> None:
        fake_resp = MagicMock(status_code=200, text=SITE_MAINTENANCE_HTML, content=SITE_MAINTENANCE_HTML.encode())
        with patch.object(scraper, "_http_get", return_value=fake_resp):
            with self.assertLogs("tiktokflow.web.scraper", level="WARNING") as logs:
                self.assertEqual(scraper._get_page("https://www.tiktok.com/@_/video/123"), "")
                self.assertIsNone(scraper.video_detail_web("123"))
                self.assertIsNone(scraper.user_detail_web("tiktok"))
            self.assertTrue(any("Site Maintenance" in line for line in logs.output))

    def test_get_json_empty_200_and_maintenance_html(self) -> None:
        empty_resp = MagicMock(status_code=200, content=b"", text="")
        with patch.object(scraper, "_http_get", return_value=empty_resp):
            with self.assertLogs("tiktokflow.web.scraper", level="WARNING") as logs:
                self.assertIsNone(scraper._get_json("https://www.tiktok.com/api/search/item/full/"))
            self.assertTrue(any("empty HTTP 200" in line for line in logs.output))

        maint_resp = MagicMock(
            status_code=200,
            content=SITE_MAINTENANCE_HTML.encode(),
            text=SITE_MAINTENANCE_HTML,
        )
        maint_resp.json.side_effect = ValueError("No JSON object")
        with patch.object(scraper, "_http_get", return_value=maint_resp):
            with self.assertLogs("tiktokflow.web.scraper", level="WARNING") as logs:
                self.assertIsNone(scraper._get_json("https://www.tiktok.com/api/search/item/full/"))
                self.assertIsNone(scraper.oembed("123"))
            self.assertTrue(any("Site Maintenance" in line for line in logs.output))

    def test_creator_posts_web_on_maintenance(self) -> None:
        fake_resp = MagicMock(status_code=200, text=SITE_MAINTENANCE_HTML)
        with patch("tiktokflow.web.scraper.httpx.get", return_value=fake_resp):
            with self.assertLogs("tiktokflow.web.scraper", level="WARNING"):
                self.assertIsNone(scraper.creator_posts_web("nasa"))


class TestWebClientMaintenanceAndEmpty200(unittest.TestCase):
    def test_video_detail_maintenance_default_and_raise_on_block(self) -> None:
        wc = WebClient()
        wc._send_raw = lambda *_a, **_kw: (200, {}, SITE_MAINTENANCE_HTML)  # type: ignore[method-assign]
        with self.assertLogs("tiktokflow.web.client", level="WARNING"):
            self.assertIsNone(wc.video_detail(AWEME))
        self.assertEqual(wc.last_block_reason, "site_maintenance")

        # download_video reports WebUnavailableError instead of InvalidRequest
        with self.assertRaises(WebUnavailableError) as dl_ctx:
            wc.download_video(AWEME)
        self.assertEqual(dl_ctx.exception.reason, "site_maintenance")
        self.assertEqual(dl_ctx.exception.http_status, 200)

        # transcript flags blocked reason when detail was maintenance HTML
        tr = wc.transcript(AWEME)
        self.assertEqual(tr["cues"], [])
        self.assertIs(tr["_blocked"], True)
        self.assertEqual(tr["_reason"], "site_maintenance")

        # With raise_on_block=True, WebUnavailableError is raised directly
        wc_strict = WebClient(raise_on_block=True)
        wc_strict._send_raw = lambda *_a, **_kw: (200, {}, SITE_MAINTENANCE_HTML)  # type: ignore[method-assign]
        with self.assertRaises(WebUnavailableError) as ctx:
            wc_strict.video_detail(AWEME)
        self.assertIsInstance(ctx.exception, ServerError)
        self.assertEqual(ctx.exception.code, "site_maintenance")
        self.assertEqual(ctx.exception.http_status, 200)
        self.assertIn(AWEME, ctx.exception.url)
        wc.close()
        wc_strict.close()

    def test_search_videos_empty_200_and_maintenance_and_recovery(self) -> None:
        wc = WebClient()
        wc._send_raw = lambda *_a, **_kw: (200, {}, "")  # type: ignore[method-assign]
        with self.assertLogs("tiktokflow.web.client", level="WARNING"):
            res_empty = wc.search_videos("cats")
        self.assertIs(res_empty["_empty"], True)
        self.assertIs(res_empty["_blocked"], True)
        self.assertEqual(res_empty["_reason"], "empty_response")
        self.assertEqual(wc.last_block_reason, "empty_response")

        wc._send_raw = lambda *_a, **_kw: (200, {}, SITE_MAINTENANCE_HTML)  # type: ignore[method-assign]
        with self.assertLogs("tiktokflow.web.client", level="WARNING"):
            res_maint = wc.search_videos("cats")
        self.assertIs(res_maint["_maintenance"], True)
        self.assertIs(res_maint["_blocked"], True)
        self.assertEqual(res_maint["_reason"], "site_maintenance")
        self.assertEqual(wc.last_block_reason, "site_maintenance")

        # Recovery resets last_block_reason
        wc._send_raw = lambda *_a, **_kw: (200, {}, json.dumps({"item_list": []}))  # type: ignore[method-assign]
        res_ok = wc.search_videos("cats")
        self.assertEqual(res_ok, {"item_list": []})
        self.assertIsNone(wc.last_block_reason)

        # Strict mode raises WebUnavailableError on empty 200 and maintenance
        wc_strict = WebClient(raise_on_block=True)
        wc_strict._send_raw = lambda *_a, **_kw: (200, {}, "")  # type: ignore[method-assign]
        with self.assertRaises(WebUnavailableError) as e_ctx:
            wc_strict.search_videos("cats")
        self.assertEqual(e_ctx.exception.reason, "empty_response")
        self.assertEqual(e_ctx.exception.code, "empty_response")
        self.assertEqual(e_ctx.exception.http_status, 200)

        wc_strict._send_raw = lambda *_a, **_kw: (200, {}, SITE_MAINTENANCE_HTML)  # type: ignore[method-assign]
        with self.assertRaises(WebUnavailableError) as m_ctx:
            wc_strict.search_videos("cats")
        self.assertEqual(m_ctx.exception.reason, "site_maintenance")
        wc.close()
        wc_strict.close()

    def test_download_video_keeps_invalid_request_when_not_blocked(self) -> None:
        wc = WebClient()
        scope = {
            "__DEFAULT_SCOPE__": {
                "webapp.video-detail": {
                    "itemInfo": {
                        "itemStruct": {
                            "id": AWEME,
                            "desc": "no url",
                            "video": {},
                            "author": {},
                            "stats": {},
                            "music": {},
                        }
                    }
                }
            }
        }
        html = f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(scope)}</script>'
        wc._send_raw = lambda *_a, **_kw: (200, {}, html)  # type: ignore[method-assign]
        with self.assertRaises(InvalidRequest):
            wc.download_video(AWEME)
        self.assertIsNone(wc.last_block_reason)
        wc.close()

    def test_tiktok_api_web_forwards_raise_on_block(self) -> None:
        default_wc = TikTokAPI(platform="web")
        try:
            self.assertFalse(default_wc.raise_on_block)
        finally:
            default_wc.close()

        for plat in ("web", "web_desktop", "web_ios", "web_android"):
            wc = TikTokAPI(platform=plat, raise_on_block=True)
            try:
                self.assertTrue(wc.raise_on_block, f"{plat} must forward raise_on_block")
                wc._send_raw = lambda *_a, **_kw: (200, {}, SITE_MAINTENANCE_HTML)  # type: ignore[method-assign]
                with self.assertRaises(WebUnavailableError) as ctx:
                    wc.video_detail(AWEME)
                self.assertEqual(ctx.exception.reason, "site_maintenance")
            finally:
                wc.close()

    def test_sdist_only_include_contains_changelog(self) -> None:
        pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        only_include = data["tool"]["hatch"]["build"]["targets"]["sdist"]["only-include"]
        self.assertIn("CHANGELOG.md", only_include)


class TestAsyncWebClientBlockHandling(unittest.IsolatedAsyncioTestCase):
    async def test_async_web_client_forwards_raise_on_block_and_exposes_reason(self) -> None:
        async with AsyncWebClient(raise_on_block=True) as awc:
            self.assertTrue(awc.raise_on_block)
            awc._sync._send_raw = lambda *_a, **_kw: (200, {}, SITE_MAINTENANCE_HTML)  # type: ignore[method-assign]
            with self.assertRaises(WebUnavailableError) as ctx:
                await awc.video_detail(AWEME)
            self.assertEqual(ctx.exception.reason, "site_maintenance")
            self.assertEqual(awc.last_block_reason, "site_maintenance")

    async def test_async_web_client_property_setter_client_wrap_and_static_helper(self) -> None:
        wc = WebClient(raise_on_block=True)
        async with AsyncWebClient(client=wc) as awc:
            self.assertTrue(awc.raise_on_block)
            awc.raise_on_block = False
            self.assertFalse(awc.raise_on_block)
            self.assertFalse(wc.raise_on_block)
            awc.raise_on_block = True
            self.assertTrue(wc.raise_on_block)

            scope = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"ok": True}}}
            html = f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(scope)}</script>'
            self.assertEqual(
                AsyncWebClient.extract_universal_data(html),
                WebClient.extract_universal_data(html),
            )

    async def test_async_web_client_parity_across_block_modes_and_recovery(self) -> None:
        async with AsyncWebClient() as awc:
            self.assertFalse(awc.raise_on_block)
            awc._sync._send_raw = lambda *_a, **_kw: (200, {}, SITE_MAINTENANCE_HTML)  # type: ignore[method-assign]

            with self.assertLogs("tiktokflow.web.client", level="WARNING"):
                self.assertEqual(await awc.fetch_page("https://www.tiktok.com/@tiktok"), "")
                self.assertEqual(awc.last_block_reason, "site_maintenance")
                self.assertIsNone(await awc.user_profile("@tiktok"))
                self.assertEqual(awc.last_block_reason, "site_maintenance")
                self.assertIsNone(await awc.user_posts("@tiktok"))
                self.assertEqual(awc.last_block_reason, "site_maintenance")
                self.assertIsNone(await awc.hashtag_info("#python"))
                self.assertEqual(awc.last_block_reason, "site_maintenance")
                self.assertEqual([p async for p in awc.iter_user_posts("@tiktok")], [])
                self.assertEqual(awc.last_block_reason, "site_maintenance")

                tr = await awc.transcript(AWEME)
                self.assertIs(tr["_blocked"], True)
                self.assertEqual(tr["_reason"], "site_maintenance")

                with self.assertRaises(WebUnavailableError) as dl_ctx:
                    await awc.download_video(AWEME)
                self.assertEqual(dl_ctx.exception.reason, "site_maintenance")

                for fn in (
                    lambda: awc.search_videos("cats"),
                    lambda: awc.user_self(),
                    lambda: awc.like_video(AWEME),
                    lambda: awc.follow_user("123", "sec"),
                    lambda: awc.publish_comment(AWEME, "hi"),
                    lambda: awc.ri_report({}),
                    lambda: awc.store_region(),
                    lambda: awc.qr_get(),
                    lambda: awc.qr_check("tok"),
                ):
                    res = await fn()
                    self.assertIs(res["_blocked"], True)
                    self.assertIs(res["_maintenance"], True)
                    self.assertEqual(res["_reason"], "site_maintenance")
                    self.assertEqual(awc.last_block_reason, "site_maintenance")

            # Empty 200 parity
            awc._sync._send_raw = lambda *_a, **_kw: (200, {}, "")  # type: ignore[method-assign]
            with self.assertLogs("tiktokflow.web.client", level="WARNING"):
                res_empty = await awc.search_videos("cats")
                self.assertIs(res_empty["_empty"], True)
                self.assertIs(res_empty["_blocked"], True)
                self.assertEqual(res_empty["_reason"], "empty_response")
                self.assertEqual(awc.last_block_reason, "empty_response")

                self.assertEqual(await awc.fetch_page("https://www.tiktok.com/@tiktok"), "")
                self.assertEqual(awc.last_block_reason, "empty_response")

                with self.assertRaises(WebUnavailableError) as dl_empty:
                    await awc.download_video(AWEME)
                self.assertEqual(dl_empty.exception.reason, "empty_response")

                tr_empty = await awc.transcript(AWEME)
                self.assertIs(tr_empty["_blocked"], True)
                self.assertEqual(tr_empty["_reason"], "empty_response")

            # Toggle raise_on_block=True on the live async instance
            awc.raise_on_block = True
            with self.assertLogs("tiktokflow.web.client", level="WARNING"):
                for fn in (
                    lambda: awc.fetch_page("https://www.tiktok.com/@tiktok"),
                    lambda: awc.video_detail(AWEME),
                    lambda: awc.user_profile("@tiktok"),
                    lambda: awc.user_posts("@tiktok"),
                    lambda: awc.hashtag_info("#python"),
                    lambda: awc.search_videos("cats"),
                    lambda: awc.user_self(),
                    lambda: awc.like_video(AWEME),
                    lambda: awc.follow_user("123", "sec"),
                    lambda: awc.publish_comment(AWEME, "hi"),
                    lambda: awc.transcript(AWEME),
                    lambda: awc.download_video(AWEME),
                    lambda: awc.ri_report({}),
                    lambda: awc.store_region(),
                    lambda: awc.qr_get(),
                    lambda: awc.qr_check("tok"),
                ):
                    with self.assertRaises(WebUnavailableError) as ctx:
                        await fn()
                    self.assertEqual(ctx.exception.reason, "empty_response")

                with self.assertRaises(WebUnavailableError) as it_ctx:
                    _ = [p async for p in awc.iter_user_posts("@tiktok")]
                self.assertEqual(it_ctx.exception.reason, "empty_response")

            # Recovery clears last_block_reason
            awc._sync._send_raw = lambda *_a, **_kw: (200, {}, json.dumps({"ok": True}))  # type: ignore[method-assign]
            self.assertEqual(await awc.search_videos("cats"), {"ok": True})
            self.assertIsNone(awc.last_block_reason)

    async def test_create_async_client_web_forwards_raise_on_block(self) -> None:
        async with _create_async_client(platform="web") as awc_default:
            self.assertFalse(awc_default.raise_on_block)

        for plat in ("web", "web_desktop", "web_ios", "web_android"):
            async with _create_async_client(platform=plat, raise_on_block=True) as awc:
                self.assertTrue(awc.raise_on_block, f"{plat} must forward raise_on_block")
                awc._sync._send_raw = lambda *_a, **_kw: (200, {}, SITE_MAINTENANCE_HTML)  # type: ignore[method-assign]
                with self.assertRaises(WebUnavailableError) as ctx:
                    await awc.video_detail(AWEME)
                self.assertEqual(ctx.exception.reason, "site_maintenance")


if __name__ == "__main__":
    unittest.main()
