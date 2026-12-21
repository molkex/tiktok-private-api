"""Unit tests for Track 1: expanded WebClient reads/media, AsyncWebClient, iter_public_posts, and SearchAPI web fallback."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from tiktokflow.api.search import SearchAPI
from tiktokflow.api.video import VideoAPI
from tiktokflow.core.session import SessionBundle
from tiktokflow.errors import InvalidRequest
from tiktokflow.web import AsyncWebClient, WebClient, WebSignature


class _DummyWebSigner:
    def sign(self, url: str, *, body: str = "", user_agent: str = "", timestamp=None, canvas_value: int = 0) -> WebSignature:
        sep = "&" if "?" in url else "?"
        return WebSignature(signed_url=f"{url}{sep}X-Bogus=XB&X-Gnarly=XG", x_bogus="XB", x_gnarly="XG")


class TestWebClientExpandedReadsAndMedia(unittest.TestCase):
    def test_web_client_read_helpers_forward_proxy(self) -> None:
        wc = WebClient(proxy="http://proxy.test:8080", web_signer=_DummyWebSigner())

        with patch("tiktokflow.web.client.comments_web", return_value={"comments": [{"cid": "c1"}]}) as m_comments, \
                patch("tiktokflow.web.client.comment_replies_web", return_value={"comments": [{"cid": "r1"}]}) as m_replies, \
                patch("tiktokflow.web.client.user_followers_web", return_value={"userList": [{"id": "f1"}]}) as m_followers, \
                patch("tiktokflow.web.client.user_following_web", return_value={"userList": [{"id": "g1"}]}) as m_following, \
                patch("tiktokflow.web.client.music_detail_web", return_value={"music": {"id": "m1", "title": "Track"}}) as m_music:
            self.assertEqual(wc.comments("111", cursor=5, count=10)["comments"][0]["cid"], "c1")
            m_comments.assert_called_once_with("111", cursor=5, count=10, proxy="http://proxy.test:8080")

            self.assertEqual(wc.comment_replies("111", "c1", cursor=2, count=5)["comments"][0]["cid"], "r1")
            m_replies.assert_called_once_with("111", "c1", cursor=2, count=5, proxy="http://proxy.test:8080")

            self.assertEqual(wc.followers("sec_u", count=15, min_cursor=7)["userList"][0]["id"], "f1")
            m_followers.assert_called_once_with("sec_u", min_cursor=7, max_cursor=7, count=15, proxy="http://proxy.test:8080")

            self.assertEqual(wc.following("sec_u", count=12, min_cursor=3)["userList"][0]["id"], "g1")
            m_following.assert_called_once_with("sec_u", min_cursor=3, max_cursor=3, count=12, proxy="http://proxy.test:8080")

            mi = wc.music_info("m1")
            self.assertEqual(mi["_source"], "web_scraping")
            self.assertEqual(mi["music_info"]["music"]["title"], "Track")
            m_music.assert_called_once_with("m1", proxy="http://proxy.test:8080")
        wc.close()

    def test_web_client_search_videos_and_hashtag_info(self) -> None:
        session = SessionBundle(cookies={"sessionid": "s1", "tt_csrf_token": "csrf_1"})
        wc = WebClient(session=session, web_signer=_DummyWebSigner())

        seen: list[tuple[str, str, dict | None]] = []

        def fake_send(method: str, url: str, *, headers=None, data=None):
            seen.append((method, url, headers))
            if "/tag/python" in url:
                scope = {
                    "__DEFAULT_SCOPE__": {
                        "webapp.challenge-detail": {
                            "challengeInfo": {
                                "challenge": {"id": "777", "title": "python", "desc": "py clips"},
                                "stats": {"videoCount": 42, "viewCount": 1000},
                            }
                        }
                    }
                }
                return 200, {}, f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(scope)}</script>'
            return 200, {}, '{"item_list":[{"id":"v1"}]}'

        wc._send_raw = fake_send  # type: ignore[method-assign]

        sr = wc.search_videos("python", count=15, offset=5)
        self.assertEqual(sr["item_list"][0]["id"], "v1")
        qs = parse_qs(urlparse(seen[0][1]).query)
        self.assertEqual(qs["aid"], ["1988"])
        self.assertEqual(qs["keyword"], ["python"])
        self.assertIn("X-Bogus", qs)

        ht = wc.hashtag_info("#python")
        self.assertEqual(ht["ch_info"]["cid"], "777")
        self.assertEqual(ht["ch_info"]["user_count"], 42)
        self.assertEqual(ht["_source"], "web_scraping")
        wc.close()

    def test_web_client_transcript_download_and_iter_user_posts(self) -> None:
        wc = WebClient()
        scope = {
            "__DEFAULT_SCOPE__": {
                "webapp.video-detail": {
                    "itemInfo": {
                        "itemStruct": {
                            "id": "900",
                            "desc": "demo",
                            "video": {
                                "playAddr": "https://cdn.test/play.mp4",
                                "downloadAddr": "https://cdn.test/dl.mp4",
                                "subtitleInfos": [
                                    {"LanguageCodeName": "eng-US", "Url": "https://cdn.test/en.vtt", "Format": "webvtt"},
                                ],
                            },
                            "author": {"id": "1", "uniqueId": "bob"},
                            "stats": {},
                            "music": {},
                        }
                    }
                },
                "webapp.user-detail": {
                    "userInfo": {"user": {"id": "1", "uniqueId": "bob", "secUid": "sec_bob"}, "stats": {}}
                },
            }
        }
        html = f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(scope)}</script>'
        vtt = "WEBVTT\n\n00:00:00.000 --> 00:00:01.200\nHi there\n"

        def fake_send(method: str, url: str, *, headers=None, data=None):
            if url.endswith("en.vtt"):
                return 200, {}, vtt
            return 200, {}, html

        wc._send_raw = fake_send  # type: ignore[method-assign]

        tr_res = wc.transcript("900", lang="eng-US")
        self.assertEqual(tr_res["text"], "Hi there")
        self.assertEqual(tr_res["language"], "eng-US")
        self.assertEqual(len(tr_res["cues"]), 1)

        fake_resp = MagicMock(status_code=200, content=b"VIDEO_BYTES")
        with patch("curl_cffi.requests.get", return_value=fake_resp):
            data = wc.download_video("900")
            self.assertEqual(data, b"VIDEO_BYTES")
            with tempfile.TemporaryDirectory() as tmpdir:
                out_file = Path(tmpdir) / "out.mp4"
                res_path = wc.download_video("900", dest=out_file)
                self.assertEqual(res_path, out_file)
                self.assertEqual(out_file.read_bytes(), b"VIDEO_BYTES")

        pages = [
            {"itemList": [{"id": "a1", "video": {}, "author": {}, "stats": {}, "music": {}}], "cursor": 1, "hasMore": True},
            {"itemList": [{"id": "a2", "video": {}, "author": {}, "stats": {}, "music": {}}], "cursor": 2, "hasMore": False},
        ]
        with patch("tiktokflow.web.client.user_posts_web", side_effect=pages):
            posts = list(wc.iter_user_posts("@bob", count=1, max_pages=5))
        self.assertEqual([p["aweme_id"] for p in posts], ["a1", "a2"])
        wc.close()


class TestAsyncWebClient(unittest.IsolatedAsyncioTestCase):
    async def test_async_web_client_wraps_sync_methods_and_context_manager(self) -> None:
        async with AsyncWebClient(web_signer=_DummyWebSigner()) as awc:
            with patch.object(awc._sync, "comments", return_value={"comments": [{"cid": "c1"}]}), \
                    patch.object(awc._sync, "comment_replies", return_value={"comments": [{"cid": "r1"}]}), \
                    patch.object(awc._sync, "followers", return_value={"userList": [{"id": "u1"}]}), \
                    patch.object(awc._sync, "following", return_value={"userList": [{"id": "u2"}]}), \
                    patch.object(awc._sync, "search_videos", return_value={"item_list": [{"id": "v1"}]}), \
                    patch.object(awc._sync, "hashtag_info", return_value={"ch_info": {"cid": "10"}}), \
                    patch.object(awc._sync, "music_info", return_value={"music_info": {"id": "20"}}), \
                    patch.object(awc._sync, "transcript", return_value={"text": "ok", "cues": []}), \
                    patch.object(awc._sync, "download_video", return_value=b"MP4"), \
                    patch.object(awc._sync, "like_video", return_value={"status_code": 0}), \
                    patch.object(awc._sync, "iter_user_posts", return_value=iter([{"aweme_id": "p1"}, {"aweme_id": "p2"}])):
                self.assertEqual((await awc.comments("1"))["comments"][0]["cid"], "c1")
                self.assertEqual((await awc.comment_replies("1", "c1"))["comments"][0]["cid"], "r1")
                self.assertEqual((await awc.followers("sec"))["userList"][0]["id"], "u1")
                self.assertEqual((await awc.following("sec"))["userList"][0]["id"], "u2")
                self.assertEqual((await awc.search_videos("ai"))["item_list"][0]["id"], "v1")
                self.assertEqual((await awc.hashtag_info("ai"))["ch_info"]["cid"], "10")
                self.assertEqual((await awc.music_info("20"))["music_info"]["id"], "20")
                self.assertEqual((await awc.transcript("1"))["text"], "ok")
                self.assertEqual(await awc.download_video("1"), b"MP4")
                self.assertEqual((await awc.like_video("1"))["status_code"], 0)
                collected = [p["aweme_id"] async for p in awc.iter_user_posts("bob")]
                self.assertEqual(collected, ["p1", "p2"])


class TestVideoIterPublicPostsAndSearchFallback(unittest.TestCase):
    def test_video_iter_public_posts_auth_and_anon(self) -> None:
        tr = MagicMock()
        tr.device.is_authenticated = True
        tr.get.side_effect = [
            {"aweme_list": [{"aweme_id": "m1"}], "max_cursor": 1, "has_more": 1},
            {"aweme_list": [{"aweme_id": "m2"}], "max_cursor": 2, "has_more": 0},
        ]
        auth_items = list(VideoAPI(tr).iter_public_posts(sec_user_id="sec1", count=1))
        self.assertEqual([x["aweme_id"] for x in auth_items], ["m1", "m2"])

        tr_anon = MagicMock()
        tr_anon.device.is_authenticated = False
        with patch(
            "tiktokflow.api.video._public_posts_web",
            return_value={"aweme_list": [{"aweme_id": "w1"}, {"aweme_id": "w2"}], "_partial": True},
        ):
            anon_items = list(VideoAPI(tr_anon).iter_public_posts("alice", limit=1))
        self.assertEqual([x["aweme_id"] for x in anon_items], ["w1"])

        with self.assertRaises(ValueError):
            list(VideoAPI(tr_anon).iter_public_posts())

    def test_search_videos_and_hashtags_web_fallback(self) -> None:
        tr = MagicMock()
        tr.get.side_effect = InvalidRequest("blocked")
        api = SearchAPI(tr)

        with patch("tiktokflow.web.scraper._get_json", return_value={"item_list": [{"id": "s1"}]}) as m_json:
            res = api.videos("cats", count=5, offset=0)
        self.assertEqual(res["_source"], "web_api")
        self.assertEqual(res["item_list"][0]["id"], "s1")
        self.assertIn("aid=1988", m_json.call_args.args[0])

        with self.assertRaises(InvalidRequest):
            api.videos("cats", web_fallback=False)

        scope = {
            "__DEFAULT_SCOPE__": {
                "webapp.challenge-detail": {
                    "challengeInfo": {
                        "challenge": {"id": "88", "title": "cats", "desc": "kitty"},
                        "stats": {"videoCount": 12, "viewCount": 345},
                    }
                }
            }
        }
        html = f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(scope)}</script>'
        with patch("tiktokflow.web.scraper._get_page", return_value=html):
            hres = api.hashtags("#cats")
        self.assertEqual(hres["_source"], "web_scraping")
        self.assertEqual(hres["challenge_list"][0]["challenge_info"]["cid"], "88")

        with self.assertRaises(InvalidRequest):
            api.hashtags("#cats", web_fallback=False)


if __name__ == "__main__":
    unittest.main()
