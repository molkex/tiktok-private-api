"""Unit tests for USDS fallback routing, resilient web fallbacks, and async TOTP headers."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from tiktokflow.android import Device
from tiktokflow.api.async_endpoints import (
    AsyncCommentAPI,
    AsyncEffectAPI,
    AsyncMusicAPI,
    AsyncPassportAPI,
    AsyncSearchAPI,
    AsyncUserAPI,
)
from tiktokflow.api.comment import CommentAPI
from tiktokflow.api.effect import EffectAPI
from tiktokflow.api.music import MusicAPI
from tiktokflow.api.search import SearchAPI
from tiktokflow.api.user import UserAPI
from tiktokflow.core.constants import USDS_BASE
from tiktokflow.core.region import IDC_BASE_URLS, IDC_DOMAIN_SELECTION
from tiktokflow.errors import AuthError, ServerError


class TestPureHttpResilienceSync(unittest.TestCase):
    def test_usds_constants_and_store_region_src(self) -> None:
        self.assertEqual(USDS_BASE, "https://api16-normal-useast5.us.tiktokv.com")
        self.assertEqual(IDC_BASE_URLS["useast5"], USDS_BASE)
        self.assertEqual(IDC_DOMAIN_SELECTION["useast5"]["normal"], USDS_BASE)

        d = Device(region="US", language="en")
        self.assertEqual(d.headers()["x-tt-store-region-src"], "did")
        d.session_id = "sess_123"
        self.assertEqual(d.headers()["x-tt-store-region-src"], "uid")

    def test_search_falls_back_to_usds_on_auth_error(self) -> None:
        t = MagicMock()
        t.get.side_effect = [AuthError("unauthorized"), {"sug_list": [{"content": "nasa"}]}]
        api = SearchAPI(t)
        res = api.suggestions("nasa")
        self.assertEqual(res["sug_list"][0]["content"], "nasa")
        self.assertTrue(t.get.call_args_list[1].args[0].startswith(USDS_BASE))

    def test_music_hot_uses_usds(self) -> None:
        t = MagicMock()
        t.get.return_value = {"cursor": 30, "music_list": []}
        api = MusicAPI(t)
        api.hot()
        self.assertEqual(t.get.call_args.args[0], f"{USDS_BASE}/aweme/v1/hot/music/")

    def test_comment_list_falls_back_when_no_comments_key(self) -> None:
        t = MagicMock()
        t.get.return_value = {"status_code": 5}
        api = CommentAPI(t)
        with patch("tiktokflow.web.scraper.comments_web", return_value={"comments": [{"cid": "1"}]}) as cw:
            res = api.list("123456")
        self.assertEqual(res["_source"], "web_api")
        self.assertEqual(res["comments"][0]["cid"], "1")
        cw.assert_called_once()

    def test_user_resolve_username_falls_back_to_web(self) -> None:
        t = MagicMock()
        t.get.return_value = {"data": []}
        api = UserAPI(t)
        with patch("tiktokflow.web.scraper.user_detail_web", return_value={"user": {"uid": "999"}}) as uw:
            res = api.resolve_username("nasa")
        self.assertEqual(res["_source"], "web_scraping")
        self.assertEqual(res["user"]["uid"], "999")
        uw.assert_called_once_with("nasa")

    def test_effect_detail_falls_back_to_usds_on_502(self) -> None:
        t = MagicMock()
        t.get.side_effect = [ServerError("502"), {"sticker_infos": []}]
        api = EffectAPI(t)
        res = api.detail("1")
        self.assertEqual(res, {"sticker_infos": []})
        self.assertTrue(t.get.call_args_list[1].args[0].startswith(USDS_BASE))

    def test_web_scraper_uses_aid_1988_and_sync_fallbacks(self) -> None:
        from tiktokflow.web import scraper

        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.content = b'{"ok": true}'
        fake_resp.json.return_value = {"ok": True}

        with patch("curl_cffi.requests.get", return_value=fake_resp) as cg:
            scraper.comments_web("111")
            self.assertIn("aid=1988", cg.call_args.args[0])
            scraper.comment_replies_web("111", "222")
            self.assertIn("aid=1988", cg.call_args.args[0])
            scraper.user_followers_web("sec1")
            self.assertIn("aid=1988", cg.call_args.args[0])
            scraper.user_following_web("sec1")
            self.assertIn("aid=1988", cg.call_args.args[0])

        t = MagicMock()
        t.get.side_effect = ServerError("502")
        with patch("tiktokflow.web.scraper.comment_replies_web", return_value={"comments": [{"cid": "r1"}]}):
            rep = CommentAPI(t).replies("111", "222")
        self.assertEqual(rep["_source"], "web_api")

        with patch("tiktokflow.web.scraper.user_followers_web", return_value={"userList": [{"user": {"id": "1"}}]}):
            fl = UserAPI(t).follower_list("123", sec_user_id="sec1")
        self.assertEqual(fl["_source"], "web_api")

        with patch("tiktokflow.web.scraper.user_following_web", return_value={"userList": [{"user": {"id": "2"}}]}):
            fg = UserAPI(t).following_list("123", sec_user_id="sec1")
        self.assertEqual(fg["_source"], "web_api")


class TestPureHttpResilienceAsync(unittest.IsolatedAsyncioTestCase):
    async def test_async_search_music_comment_user_effect_and_totp(self) -> None:
        t = MagicMock()
        t.device = Device(region="US", language="en")
        t.device.passport_csrf_token = "csrf_tok"

        # Search fallback
        t.get = AsyncMock(side_effect=[AuthError("unauthorized"), {"sug_list": []}])
        await AsyncSearchAPI(t).suggestions("nasa")
        self.assertTrue(t.get.call_args_list[1].args[0].startswith(USDS_BASE))

        # Music hot
        t.get = AsyncMock(return_value={"cursor": 0})
        await AsyncMusicAPI(t).hot()
        self.assertEqual(t.get.call_args.args[0], f"{USDS_BASE}/aweme/v1/hot/music/")

        # Comment web fallback on status_code=5
        t.get = AsyncMock(return_value={"status_code": 5})
        with patch("tiktokflow.web.scraper.comments_web", return_value={"comments": [{"cid": "2"}]}):
            res_c = await AsyncCommentAPI(t).list("123456")
        self.assertEqual(res_c["_source"], "web_api")

        # User resolve_username web fallback
        t.get = AsyncMock(return_value={"data": []})
        with patch("tiktokflow.web.scraper.user_detail_web", return_value={"user": {"uid": "777"}}):
            res_u = await AsyncUserAPI(t).resolve_username("nasa")
        self.assertEqual(res_u["_source"], "web_scraping")

        # Effect fallback
        t.get = AsyncMock(side_effect=[ServerError("502"), {"sticker_infos": []}])
        await AsyncEffectAPI(t).detail("1")
        self.assertTrue(t.get.call_args_list[1].args[0].startswith(USDS_BASE))

        # AsyncPassportAPI totp_status uses headers= (not extra_headers=)
        t.get = AsyncMock(return_value={"status_code": 0})
        await AsyncPassportAPI(t).totp_status()
        self.assertIn("headers", t.get.call_args.kwargs)
        self.assertNotIn("extra_headers", t.get.call_args.kwargs)

    async def test_async_transport_supports_async_remote_signer(self) -> None:
        from tiktokflow.transport.async_base import AsyncMobileTransport

        signer = MagicMock()
        signer.sign = AsyncMock(return_value=({"X-Argus": "ok"}, 1700000000))
        tr = AsyncMobileTransport(Device(region="US", language="en"), signer=signer)
        hdrs, ts = await tr._sign_and_guard(
            query_string="aid=1233", body=None, path="/aweme/v2/feed/", method="POST", use_full_sign=True
        )
        self.assertEqual(hdrs, {"X-Argus": "ok"})
        self.assertEqual(ts, 1700000000)
        signer.sign.assert_awaited_once()
        await tr.close()

    async def test_async_comment_replies_and_user_lists_fallback(self) -> None:
        t = MagicMock()
        t.get = AsyncMock(side_effect=ServerError("502"))

        with patch("tiktokflow.web.scraper.comment_replies_web", return_value={"comments": [{"cid": "r2"}]}):
            rep = await AsyncCommentAPI(t).replies("111", "222")
        self.assertEqual(rep["_source"], "web_api")

        with patch("tiktokflow.web.scraper.user_followers_web", return_value={"userList": [{"user": {"id": "3"}}]}):
            fl = await AsyncUserAPI(t).follower_list("123", sec_user_id="sec1")
        self.assertEqual(fl["_source"], "web_api")

        with patch("tiktokflow.web.scraper.user_following_web", return_value={"userList": [{"user": {"id": "4"}}]}):
            fg = await AsyncUserAPI(t).following_list("123", sec_user_id="sec1")
        self.assertEqual(fg["_source"], "web_api")


if __name__ == "__main__":
    unittest.main()
