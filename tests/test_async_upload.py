"""Unit tests for core.media, AsyncUploadAPI VOD/ImageX parity, and async media/iterators."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from tiktokflow.android.device import Device
from tiktokflow.api.async_endpoints import (
    AsyncCommentAPI,
    AsyncFeedAPI,
    AsyncUploadAPI,
    AsyncUserAPI,
    AsyncVideoAPI,
)
from tiktokflow.api.upload import CREATE_AWEME, UPLOAD_AUTHKEY, UploadAPI
from tiktokflow.core.media import validate_video_file
from tiktokflow.errors import InvalidRequest
from tiktokflow.ios.device import IOSDevice
from tiktokflow.transport.async_base import AsyncMobileTransport


class _FakeSigner:
    def sign(self, **kw):
        return {"X-Gorgon": "g1", "x-ss-req-ticket": "1"}, 1700000000

    async def async_sign(self, **kw):
        return {"X-Gorgon": "g1", "x-ss-req-ticket": "1"}, 1700000000


class _ScriptedAsyncTransport:
    def __init__(self, device=None):
        self.device = device or Device(region="US")
        self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"
        self.calls: list[tuple[str, str, dict]] = []
        self.get_handler = None
        self.post_handler = None
        self.request_handler = None

    async def get(self, path: str, **kw):
        self.calls.append(("GET", path, kw))
        if self.get_handler:
            return await self.get_handler(path, kw)
        return {}

    async def post(self, path: str, **kw):
        self.calls.append(("POST", path, kw))
        if self.post_handler:
            return await self.post_handler(path, kw)
        return {}

    async def request(self, method: str, path: str, **kw):
        self.calls.append((method, path, kw))
        if self.request_handler:
            return await self.request_handler(method, path, kw)
        return SimpleNamespace(status_code=200, content=b"{}", headers={})


class TestMediaValidation(unittest.TestCase):
    def test_validate_video_file_checks_size_and_ftyp(self) -> None:
        with self.assertRaises(InvalidRequest):
            validate_video_file(b"")
        with self.assertRaises(InvalidRequest):
            validate_video_file(b"not-a-valid-mp4-header")

        sample = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        meta = validate_video_file(sample)
        self.assertTrue(meta["valid"])
        self.assertEqual(meta["major_brand"], "mp42")
        self.assertEqual(meta["size"], len(sample))

        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "missing.mp4"
            with self.assertRaises(InvalidRequest):
                validate_video_file(missing)

            empty = Path(td) / "empty.mp4"
            empty.write_bytes(b"")
            with self.assertRaises(InvalidRequest):
                validate_video_file(empty)

            valid = Path(td) / "valid.mp4"
            valid.write_bytes(sample)
            with patch("tiktokflow.core.media.shutil.which", return_value=None):
                fmeta = validate_video_file(valid)
            self.assertTrue(fmeta["valid"])
            self.assertEqual(fmeta["major_brand"], "mp42")

    def test_validate_video_file_ffprobe_enrichment_and_rejection(self) -> None:
        sample = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        with tempfile.TemporaryDirectory() as td:
            vid = Path(td) / "clip.mp4"
            vid.write_bytes(sample)

            ok_proc = SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "format": {"duration": "12.5", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
                    "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}],
                }),
                stderr="",
            )
            with (
                patch("tiktokflow.core.media.shutil.which", return_value="/usr/bin/ffprobe"),
                patch("tiktokflow.core.media.subprocess.run", return_value=ok_proc),
            ):
                meta = validate_video_file(vid)
            self.assertTrue(meta["ffprobe"])
            self.assertEqual(meta["width"], 1080)
            self.assertEqual(meta["height"], 1920)
            self.assertEqual(meta["duration"], 12.5)
            self.assertEqual(meta["codec"], "h264")

            audio_only = SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "format": {"duration": "3.0"},
                    "streams": [{"codec_type": "audio", "codec_name": "aac"}],
                }),
                stderr="",
            )
            with (
                patch("tiktokflow.core.media.shutil.which", return_value="/usr/bin/ffprobe"),
                patch("tiktokflow.core.media.subprocess.run", return_value=audio_only),
                self.assertRaises(InvalidRequest),
            ):
                validate_video_file(vid)

            bad_proc = SimpleNamespace(returncode=1, stdout="", stderr="moov atom not found")
            with (
                patch("tiktokflow.core.media.shutil.which", return_value="/usr/bin/ffprobe"),
                patch("tiktokflow.core.media.subprocess.run", return_value=bad_proc),
            ):
                non_strict = validate_video_file(vid)
                self.assertFalse(non_strict["ffprobe"])
                with self.assertRaises(InvalidRequest):
                    validate_video_file(vid, strict_ffprobe=True)

    def test_sync_upload_video_validate_flag_preserves_dummy_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dummy = Path(td) / "dummy.mp4"
            dummy.write_bytes(b"not-mp4-dummy")

            class _FakeSyncTransport:
                device = Device(region="US")
                base_url = "https://api16-normal-c-useast2a.tiktokv.com"

                def __init__(self):
                    self.calls = 0

                def get(self, path, **kw):
                    self.calls += 1
                    return {"video_config": {"authorization2": {"space_name": "sp"}}}

                def post(self, path, **kw):
                    return {"status_code": 0, "video_id": kw["data"]["video_id"]}

            t = _FakeSyncTransport()
            api = UploadAPI(t)
            with patch.object(api, "_vod_upload_file", return_value=("v123", {"Width": 720, "Height": 1280})):
                res = api.upload_video(str(dummy), title="hi")
            self.assertEqual(res["video_id"], "v123")
            self.assertEqual(t.calls, 1)

            with self.assertRaises(InvalidRequest):
                api.upload_video(str(dummy), title="hi", validate=True)
            self.assertEqual(t.calls, 1)

    def test_sync_upload_video_create_endpoint_override_and_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vid = Path(td) / "clip.mp4"
            vid.write_bytes(b"vid-bytes")

            for dev in (Device(region="US"), IOSDevice(region="DE")):
                with self.subTest(device=type(dev).__name__):
                    class _FakeSyncTransport:
                        device = dev
                        base_url = "https://api16-normal-c-useast2a.tiktokv.com"

                        def __init__(self):
                            self.calls: list[tuple[str, str, dict]] = []

                        def get(self, path, **kw):
                            self.calls.append(("GET", path, kw))
                            return {"video_config": {"authorization2": {"space_name": "sp"}}}

                        def post(self, path, **kw):
                            self.calls.append(("POST", path, kw))
                            return {"status_code": 0}

                    t = _FakeSyncTransport()
                    api = UploadAPI(t)
                    with patch.object(api, "_vod_upload_file", return_value=("v1", {"Width": 720, "Height": 1280})):
                        api.upload_video(str(vid), title="hi")
                        post_ep, post_kw = [(c[1], c[2]) for c in t.calls if c[0] == "POST"][-1]
                        self.assertEqual(post_ep, CREATE_AWEME)
                        self.assertTrue(post_kw["write"])
                        self.assertTrue(post_kw["full_sign"])

                        api.upload_video(str(vid), title="hi", create_endpoint="/custom/video/create/")
                        post_ep, post_kw = [(c[1], c[2]) for c in t.calls if c[0] == "POST"][-1]
                        self.assertEqual(post_ep, "/custom/video/create/")
                        self.assertTrue(post_kw["write"])

                        api.upload_video(str(vid), title="hi", create_endpoint="   ")
                        post_ep = [(c[1], c[2]) for c in t.calls if c[0] == "POST"][-1][0]
                        self.assertEqual(post_ep, CREATE_AWEME)


class TestAsyncUploadAndParity(unittest.IsolatedAsyncioTestCase):
    async def test_async_upload_video_vod_flow_and_validate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vid = Path(td) / "clip.mp4"
            vid.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")

            bad = Path(td) / "bad.mp4"
            bad.write_bytes(b"not-mp4")

            t = _ScriptedAsyncTransport()

            async def _get(path, kw):
                if path == UPLOAD_AUTHKEY:
                    return {
                        "video_config": {
                            "authorization2": {
                                "space_name": "tt-space",
                                "access_key_id": "ak",
                                "secret_access_key": "sk",
                                "session_token": "st",
                            }
                        }
                    }
                return {}

            async def _request(method, url, kw):
                if "Action=ApplyUploadInner" in url:
                    return httpx.Response(200, json={
                        "Result": {
                            "InnerUploadAddress": {
                                "UploadNodes": [{
                                    "UploadHost": "up-va.tiktokv.com",
                                    "SessionKey": "sess-1",
                                    "StoreInfos": [{"StoreUri": "tos-v/obj1", "Auth": "tos-auth"}],
                                }]
                            }
                        }
                    })
                if "up-va.tiktokv.com/upload/v1/tos-v/obj1" in url:
                    return httpx.Response(200, json={"code": 2000})
                if "Action=CommitUploadInner" in url:
                    return httpx.Response(200, json={
                        "Result": {
                            "Results": [{"Vid": "vid-999", "VideoMeta": {"Width": 1080, "Height": 1920}}]
                        }
                    })
                raise AssertionError(f"Unexpected request: {method} {url}")

            async def _post(path, kw):
                return {"status_code": 0, "aweme": {"aweme_id": "777"}, "posted": kw["data"]}

            t.get_handler = _get
            t.request_handler = _request
            t.post_handler = _post

            api = AsyncUploadAPI(t)

            with self.assertRaises(InvalidRequest):
                await api.upload_video(str(bad), title="fail", validate=True)
            self.assertEqual(t.calls, [])

            info = await api.creator_info()
            self.assertIn("video_config", info)
            self.assertTrue(t.calls[-1][2].get("bare"))

            with patch("tiktokflow.core.media.shutil.which", return_value=None):
                res = await api.upload_video(
                    str(vid),
                    title="Hello",
                    hashtags=["fyp", "#ai"],
                    music_id="m1",
                    privacy=1,
                    disable_comment=True,
                    cover_ts_ms=1500,
                    validate=True,
                )
            self.assertEqual(res["status_code"], 0)
            post_calls = [c for c in t.calls if c[0] == "POST" and c[1] == CREATE_AWEME]
            self.assertEqual(len(post_calls), 1)
            post_kw = post_calls[0][2]
            self.assertTrue(post_kw["write"])
            self.assertTrue(post_kw["full_sign"])
            self.assertEqual(post_kw["data"]["video_id"], "vid-999")
            self.assertEqual(post_kw["data"]["video_width"], 1080)
            self.assertEqual(post_kw["data"]["is_private"], 1)
            self.assertEqual(post_kw["data"]["item_comment"], 3)
            self.assertEqual(post_kw["data"]["cover_tsp"], 1.5)

    async def test_async_upload_video_with_real_async_transport_no_write_kwarg_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vid = Path(td) / "dummy.mp4"
            vid.write_bytes(b"dummy-bytes")

            def _handler(request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                if UPLOAD_AUTHKEY in url:
                    return httpx.Response(200, json={
                        "video_config": {
                            "authorization2": {
                                "space_name": "sp",
                                "access_key_id": "ak",
                                "secret_access_key": "sk",
                                "session_token": "st",
                            }
                        }
                    })
                if "Action=ApplyUploadInner" in url:
                    return httpx.Response(200, json={
                        "Result": {
                            "InnerUploadAddress": {
                                "UploadNodes": [{
                                    "UploadHost": "up.tiktokv.com",
                                    "SessionKey": "s1",
                                    "StoreInfos": [{"StoreUri": "u1", "Auth": "a1"}],
                                }]
                            }
                        }
                    })
                if "/upload/v1/u1" in url:
                    return httpx.Response(200, json={"code": 2000})
                if "Action=CommitUploadInner" in url:
                    return httpx.Response(200, json={
                        "Result": {"Results": [{"Vid": "vid-real", "VideoMeta": {"Width": 720, "Height": 1280}}]}
                    })
                if CREATE_AWEME in url:
                    return httpx.Response(200, json={"status_code": 0, "aweme_id": "9001"})
                raise AssertionError(f"Unexpected URL: {url}")

            client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
            transport = AsyncMobileTransport(Device(region="US"), signer=_FakeSigner(), client=client)
            try:
                api = AsyncUploadAPI(transport)
                res = await api.upload_video(str(vid), title="real transport")
                self.assertEqual(res["status_code"], 0)
                self.assertEqual(res["aweme_id"], "9001")
            finally:
                await transport.close()

    async def test_async_upload_photo_parallel_preserves_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            files = []
            for idx in range(4):
                p = Path(td) / f"img_{idx}.jpg"
                p.write_bytes(f"img-{idx}".encode())
                files.append(str(p))

            t = _ScriptedAsyncTransport()
            t.get_handler = lambda path, kw: asyncio.sleep(
                0, result={"photo_upload_config": {"authorization2": {"space_name": "img-sp"}}}
            )

            post_calls: list[tuple[str, dict]] = []

            async def _post(path, kw):
                post_calls.append((path, kw))
                return {"status_code": 0, "path": path, "data": kw["data"]}

            t.post_handler = _post
            api = AsyncUploadAPI(t)

            async def _fake_vod(data, auth2, **kw):
                idx = int(data.decode().split("-")[1])
                await asyncio.sleep(0.02 * (3 - idx))
                return f"tos-uri-{idx}", {"ImageWidth": 1080, "ImageHeight": 1920}

            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                res = await api.upload_photo(files, title="carousel", hashtags=["art"], music_id="m5", max_workers=2)

            self.assertEqual(res["path"], CREATE_AWEME)
            self.assertEqual(len(post_calls), 1)
            self.assertTrue(post_calls[0][1]["write"])
            ipc = json.loads(res["data"]["image_post_content"])
            self.assertEqual([img["uri"] for img in ipc["images"]], [f"tos-uri-{i}" for i in range(4)])
            self.assertEqual(res["data"]["music_id"], "m5")
            self.assertEqual(res["data"]["aweme_type"], 150)
            self.assertEqual(res["data"]["photo_mode"], 1)
            self.assertEqual(json.loads(res["data"]["image_post_info"]), ipc)

    async def test_async_upload_create_endpoint_override_and_write_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vid = Path(td) / "clip.mp4"
            vid.write_bytes(b"vid-bytes")
            img = Path(td) / "img.jpg"
            img.write_bytes(b"img-bytes")

            for dev in (Device(region="US"), IOSDevice(region="DE")):
                with self.subTest(device=type(dev).__name__):
                    t = _ScriptedAsyncTransport(dev)

                    async def _get(path, kw, _dev=dev):
                        return {
                            "video_config": {"authorization2": {"space_name": "vod-sp"}},
                            "photo_upload_config": {"authorization2": {"space_name": "img-sp"}},
                        }

                    async def _post(path, kw):
                        return {"status_code": 0, "path": path, "data": kw["data"]}

                    t.get_handler = _get
                    t.post_handler = _post
                    api = AsyncUploadAPI(t)

                    with patch.object(
                        api,
                        "_vod_upload_file",
                        new=AsyncMock(return_value=("ref-1", {"Width": 1080, "Height": 1920})),
                    ):
                        await api.upload_video(str(vid), title="v")
                        post_ep, post_kw = [(c[1], c[2]) for c in t.calls if c[0] == "POST"][-1]
                        self.assertEqual(post_ep, CREATE_AWEME)
                        self.assertTrue(post_kw["write"])
                        self.assertTrue(post_kw["full_sign"])

                        await api.upload_video(str(vid), title="v", create_endpoint="/custom/video/create/")
                        post_ep, post_kw = [(c[1], c[2]) for c in t.calls if c[0] == "POST"][-1]
                        self.assertEqual(post_ep, "/custom/video/create/")
                        self.assertTrue(post_kw["write"])

                        await api.upload_photo([str(img)], title="p", max_workers=1)
                        post_ep, post_kw = [(c[1], c[2]) for c in t.calls if c[0] == "POST"][-1]
                        expected_default = "/aweme/v1/create/photo/" if type(dev).__name__ == "IOSDevice" else CREATE_AWEME
                        self.assertEqual(post_ep, expected_default)
                        self.assertTrue(post_kw["write"])

                        await api.upload_photo(
                            [str(img)], title="p", max_workers=1, create_endpoint="/custom/photo/create/"
                        )
                        post_ep, post_kw = [(c[1], c[2]) for c in t.calls if c[0] == "POST"][-1]
                        self.assertEqual(post_ep, "/custom/photo/create/")
                        self.assertTrue(post_kw["write"])

    async def test_async_transcript_download_and_iterators(self) -> None:
        t = _ScriptedAsyncTransport()
        vtt_en = (
            "WEBVTT\n\n"
            "00:00:00.500 --> 00:00:02.000\nHello world\n\n"
            "00:00:02.200 --> 00:00:04.000\nTikTok transcript\n"
        )
        vtt_es = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nHola mundo\n"

        async def _get(path, kw):
            params = kw.get("params") or {}
            if path == "/aweme/v1/aweme/detail/":
                return {
                    "aweme_detail": {
                        "aweme_id": params["aweme_id"],
                        "video": {
                            "play_addr": {"url_list": ["https://cdn.example/video.mp4"]},
                            "cla_info": {
                                "caption_infos": [
                                    {"lang": "en-US", "language_id": 2, "caption_format": "webvtt", "url": "https://cdn.example/en.vtt"},
                                    {"lang": "es-ES", "language_id": 9, "caption_format": "webvtt", "url": "https://cdn.example/es.vtt"},
                                ]
                            },
                        },
                    }
                }
            if path == "/aweme/v1/aweme/post/":
                c = params.get("max_cursor", 0)
                if c == 0:
                    return {"aweme_list": [{"aweme_id": "a1"}, {"aweme_id": "a2"}], "max_cursor": 1000, "has_more": 1}
                return {"aweme_list": [{"aweme_id": "a3"}], "max_cursor": 500, "has_more": 0}
            if path == "/aweme/v2/comment/list/":
                c = params.get("cursor", 0)
                if c == 0:
                    return {"comments": [{"cid": "c1"}, {"cid": "c2"}], "cursor": 20, "has_more": 1}
                return {"comments": [{"cid": "c3"}], "cursor": 20, "has_more": 0}
            if path == "/aweme/v1/user/follower/list/":
                mt = params.get("max_time", 0)
                if mt == 0:
                    return {"followers": [{"uid": "u1"}], "min_time": 111, "has_more": 1}
                return {"followers": [{"uid": "u2"}], "min_time": 222, "has_more": 0}
            if path == "/aweme/v1/user/following/list/":
                mt = params.get("max_time", 0)
                if mt == 0:
                    return {"userList": [{"uid": "w1"}], "minCursor": 333, "hasMore": True}
                return {"userList": [{"uid": "w2"}], "minCursor": 444, "hasMore": False}
            return {}

        async def _post(path, kw):
            params = kw.get("params") or {}
            if path == "/aweme/v2/feed/":
                if params.get("pull_type") == 0:
                    return {"aweme_list": [{"aweme_id": "f1"}, {"aweme_id": "f2"}], "has_more": 1}
                return {"aweme_list": [{"aweme_id": "f3"}], "has_more": 0}
            return {}

        async def _request(method, url, kw):
            if url == "https://cdn.example/en.vtt":
                return SimpleNamespace(status_code=200, content=vtt_en.encode())
            if url == "https://cdn.example/es.vtt":
                return SimpleNamespace(status_code=200, content=vtt_es.encode())
            if url == "https://cdn.example/video.mp4":
                return SimpleNamespace(status_code=200, content=b"MP4BYTES")
            raise AssertionError(f"Unexpected URL: {url}")

        t.get_handler = _get
        t.post_handler = _post
        t.request_handler = _request

        video_api = AsyncVideoAPI(t)
        tr_es = await video_api.transcript("123", lang="es")
        self.assertEqual(tr_es["language"], "es-ES")
        self.assertEqual(tr_es["text"], "Hola mundo")
        self.assertEqual(len(tr_es["tracks"]), 2)

        tr_en = await video_api.transcript("123")
        self.assertEqual(tr_en["text"], "Hello world TikTok transcript")
        self.assertEqual(tr_en["cues"][1]["start"], "00:00:02.200")

        raw_bytes = await video_api.download("123")
        self.assertEqual(raw_bytes, b"MP4BYTES")
        with tempfile.TemporaryDirectory() as td:
            out_path = await video_api.download("123", dest=Path(td) / "sub" / "out.mp4")
            self.assertEqual(Path(out_path).read_bytes(), b"MP4BYTES")

        posts = [p["aweme_id"] async for p in video_api.iter_my_posts(sec_user_id="MS4w")]
        self.assertEqual(posts, ["a1", "a2", "a3"])
        limited = [p["aweme_id"] async for p in video_api.iter_my_posts(sec_user_id="MS4w", limit=2)]
        self.assertEqual(limited, ["a1", "a2"])

        comments = [c["cid"] async for c in AsyncCommentAPI(t).iter_list("123")]
        self.assertEqual(comments, ["c1", "c2", "c3"])

        feed_ids = [f["aweme_id"] async for f in AsyncFeedAPI(t).iter_for_you(count=2)]
        self.assertEqual(feed_ids, ["f1", "f2", "f3"])

        user_api = AsyncUserAPI(t)
        followers = [u["uid"] async for u in user_api.iter_followers("1")]
        following = [u["uid"] async for u in user_api.iter_following("1")]
        self.assertEqual(followers, ["u1", "u2"])
        self.assertEqual(following, ["w1", "w2"])


if __name__ == "__main__":
    unittest.main()
