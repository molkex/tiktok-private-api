"""Unit tests for UserAPI.profile_other, VideoAPI.public_posts, VideoAPI.detail, and WebClient.user_posts."""
from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx

from tiktokflow import TikTokAPI
from tiktokflow.api import AsyncUserAPI, AsyncVideoAPI, UserAPI, VideoAPI
from tiktokflow.web import WebClient


def _embed_page(*, handle: str = "demo", private: bool = False, videos=None, error: bool = False) -> str:
    if videos is None:
        videos = [
            {
                "id": "42",
                "authorUniqueId": handle,
                "privateItem": False,
                "playCount": 17,
                "desc": "hello",
                "height": 640,
                "width": 360,
            }
        ]
    card = {
        "isError": error,
        "userInfo": {"id": "7", "uniqueId": handle, "privateAccount": private, "code": 200},
        "videoList": videos,
    }
    state = {"source": {"data": {f"/embed/@{handle}": card}}}
    return '<script type="application/json" id="__FRONTITY_CONNECT_STATE__">' + json.dumps(state) + "</script>"


def _universal_user_html(uid: str = "107955", handle: str = "tiktok", sec_uid: str = "MS4w_SEC") -> str:
    payload = {
        "__DEFAULT_SCOPE__": {
            "webapp.user-detail": {
                "userInfo": {
                    "user": {
                        "id": uid,
                        "uniqueId": handle,
                        "nickname": "TikTok",
                        "secUid": sec_uid,
                        "avatarThumb": "https://img.example/a.jpg",
                        "signature": "Official",
                        "verified": True,
                    },
                    "stats": {
                        "followerCount": 98100000,
                        "followingCount": 10,
                        "videoCount": 500,
                        "heartCount": 400000000,
                    },
                }
            }
        }
    }
    return f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{json.dumps(payload)}</script>'


class TestPublicPostsAndEmbed(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.get = self.enterContext(patch("httpx.get", return_value=httpx.Response(200, text=_embed_page())))
        self.transport = Mock()
        self.transport._next_proxy.return_value = None
        self.transport.device = SimpleNamespace(is_authenticated=False)

    async def test_mobile_sync_async_same_partial_result(self) -> None:
        result = VideoAPI(self.transport).public_posts("@Demo")
        self.assertEqual(await AsyncVideoAPI(self.transport).public_posts("demo"), result)
        assert result is not None
        self.assertTrue(result["_partial"])
        self.assertEqual(result["_source"], "creator_embed")
        video, = result["aweme_list"]
        self.assertEqual(video["aweme_id"], "42")
        self.assertEqual(video["author"]["uid"], "7")
        self.assertEqual(video["statistics"], {"play_count": 17})
        self.transport.get.assert_not_called()
        self.transport.post.assert_not_called()
        self.assertEqual(self.get.call_args.args[0], "https://www.tiktok.com/embed/@demo")

    def test_public_posts_respects_count_and_authenticated_mobile_path(self) -> None:
        two_vids = [
            {"id": "101", "authorUniqueId": "demo", "privateItem": False, "playCount": 10},
            {"id": "102", "authorUniqueId": "demo", "privateItem": False, "playCount": 20},
        ]
        self.get.return_value = httpx.Response(200, text=_embed_page(videos=two_vids))
        limited = VideoAPI(self.transport).public_posts("demo", count=1)
        assert limited is not None
        self.assertEqual([v["aweme_id"] for v in limited["aweme_list"]], ["101"])

        # Authenticated session with sec_user_id tries mobile my_posts first
        auth_t = MagicMock()
        auth_t.device = SimpleNamespace(is_authenticated=True)
        auth_t.get.return_value = {"aweme_list": [{"aweme_id": "m1"}], "status_code": 0}
        res = VideoAPI(auth_t).public_posts(sec_user_id="MS4w_SEC", count=5)
        assert res is not None
        self.assertEqual(res["aweme_list"][0]["aweme_id"], "m1")
        auth_t.get.assert_called_once()

        # If authenticated mobile returns empty, falls back to user_posts_web / creator embed
        auth_t.get.return_value = {"_empty": True}
        with patch("tiktokflow.web.scraper.user_posts_web", return_value={"aweme_list": [{"aweme_id": "w1"}]}):
            res2 = VideoAPI(auth_t).public_posts(sec_user_id="MS4w_SEC", count=5)
        assert res2 is not None
        self.assertEqual(res2["_source"], "web_api")

        # Anonymous sec_user_id resolves handle via user_detail_by_sec_uid_web -> creator_posts_web
        with patch("tiktokflow.web.scraper.user_posts_web", return_value=None), \
                patch("tiktokflow.web.scraper.user_detail_by_sec_uid_web", return_value={"user": {"unique_id": "demo"}}):
            res3 = VideoAPI(self.transport).public_posts(sec_user_id="MS4w_SEC", count=5)
        assert res3 is not None
        self.assertEqual(res3["_source"], "creator_embed")

    def test_mobile_honors_proxy_without_forwarding_session(self) -> None:
        with TikTokAPI(api_key="sk_test", platform="ios", region="US", proxy="http://localhost:9000") as tt:
            res = tt.video.public_posts("demo")
            self.assertTrue(res and res["aweme_list"])
        self.assertEqual(self.get.call_args.kwargs["proxy"], "http://localhost:9000")
        for key in ("cookies", "auth", "headers"):
            self.assertNotIn(key, self.get.call_args.kwargs)

    def test_empty_private_wrong_or_malformed_embed_is_unavailable(self) -> None:
        invalid = [
            "",
            "not a card",
            _embed_page(handle="other"),
            _embed_page(private=True),
            _embed_page(error=True),
            _embed_page(videos=[]),
            _embed_page(videos=[{"id": "42", "authorUniqueId": "other", "privateItem": False}]),
            _embed_page(videos=[{"id": "42", "authorUniqueId": "demo", "privateItem": True}]),
            _embed_page(videos=[None, {"id": "0", "authorUniqueId": "demo", "privateItem": False}]),
        ]
        for i, body in enumerate(invalid):
            with self.subTest(case=i):
                self.get.return_value = httpx.Response(200, text=body)
                self.assertIsNone(VideoAPI(self.transport).public_posts("demo"))
        self.get.return_value = httpx.Response(403, text=_embed_page())
        self.assertIsNone(VideoAPI(self.transport).public_posts("demo"))

    def test_unsafe_handles_do_not_issue_a_request(self) -> None:
        for handle in ("", "@", "a?b", "a/b", "a#b", "@@demo", "https://example.test"):
            with self.subTest(handle=handle), self.assertRaises(ValueError):
                VideoAPI(self.transport).public_posts(handle)
        self.get.assert_not_called()

    def test_web_preserves_profile_items_and_uses_card_for_missing_items(self) -> None:
        with WebClient() as web, patch.object(web, "fetch_page", return_value="html"), \
                patch.object(web, "extract_universal_data") as scope:
            profile = {"userInfo": {"user": {"uniqueId": "demo", "id": "7", "privateAccount": False}}}
            scope.return_value = {"webapp.user-detail": profile}
            profile["itemList"] = [{"id": "101"}]
            self.assertEqual(web.user_posts("demo")["aweme_list"][0]["aweme_id"], "101")
            self.get.assert_not_called()
            profile.pop("itemList")
            self.assertEqual(web.user_posts("@demo")["_source"], "creator_embed")
            profile["userInfo"]["user"]["id"] = "8"
            self.assertIsNone(web.user_posts("demo"))
            profile["userInfo"]["user"]["privateAccount"] = True
            self.assertIsNone(web.user_posts("demo"))
            self.assertEqual(self.get.call_count, 2)


class TestProfileOtherWebFallbacks(unittest.IsolatedAsyncioTestCase):
    def test_scraper_by_sec_uid_and_uid(self) -> None:
        from tiktokflow.web import scraper

        html = _universal_user_html(uid="107955", handle="tiktok", sec_uid="MS4w_SEC")
        with patch("tiktokflow.web.scraper._get_page", return_value=html) as gp:
            u1 = scraper.user_detail_by_sec_uid_web("MS4w_SEC")
            self.assertEqual(gp.call_args.args[0], "https://www.tiktok.com/@MS4w_SEC")
            u2 = scraper.user_detail_by_uid_web("107955")
            self.assertEqual(gp.call_args.args[0], "https://www.tiktok.com/share/user/107955")
        assert u1 and u2
        self.assertEqual(u1["user"]["uid"], "107955")
        self.assertEqual(u2["user"]["unique_id"], "tiktok")
        self.assertIsNone(scraper.user_detail_by_sec_uid_web("bad/id"))
        self.assertIsNone(scraper.user_detail_by_uid_web("not_digits"))

    async def test_sync_and_async_profile_other_fall_back_on_empty_200_for_sec_uid_uid_and_username(self) -> None:
        for empty_body in ({}, {"_empty": True, "status_code": -1}, {"_http_status": 200, "_headers": {}}):
            t_sync = MagicMock()
            t_sync._proxy_list = []
            t_sync.get.return_value = empty_body
            api_sync = UserAPI(t_sync)

            t_async = MagicMock()
            t_async._proxy_list = []
            t_async.get = AsyncMock(return_value=empty_body)
            api_async = AsyncUserAPI(t_async)

            with patch("tiktokflow.web.scraper.user_detail_by_sec_uid_web", return_value={"user": {"uid": "107955", "unique_id": "tiktok"}}) as f_sec:
                r1 = api_sync.profile_other(sec_user_id="MS4w_SEC")
                r2 = await api_async.profile_other(sec_user_id="MS4w_SEC")
                self.assertEqual(r1["user"]["uid"], "107955")
                self.assertEqual(r1["_source"], "web_scraping")
                self.assertEqual(r2, r1)
                self.assertEqual(f_sec.call_count, 2)

            with patch("tiktokflow.web.scraper.user_detail_by_uid_web", return_value={"user": {"uid": "107955", "unique_id": "tiktok"}}) as f_uid:
                r3 = api_sync.profile_other(user_id="107955")
                r4 = await api_async.profile_other(user_id="107955")
                self.assertEqual(r3["user"]["unique_id"], "tiktok")
                self.assertEqual(r3["_source"], "web_scraping")
                self.assertEqual(r4, r3)
                self.assertEqual(f_uid.call_count, 2)

            with patch("tiktokflow.web.scraper.user_detail_web", return_value={"user": {"uid": "107955", "unique_id": "tiktok"}}):
                r5 = api_sync.info(username="tiktok")
                r6 = await api_async.info(username="tiktok")
                self.assertEqual(r5["user"]["uid"], "107955")
                self.assertEqual(r6["user"]["uid"], "107955")


if __name__ == "__main__":
    unittest.main()
