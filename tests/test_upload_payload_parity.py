"""Payload parity tests for sync/async video and photo-carousel publication."""
from __future__ import annotations

import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tiktokflow.android.device import Device
from tiktokflow.api.async_endpoints import AsyncUploadAPI
from tiktokflow.api.upload import (
    CREATE_AWEME,
    UploadAPI,
    _build_image_item,
    _build_photo_create_params,
    _cover_tsp_seconds,
    _extract_dimensions,
    _resolve_privacy,
)
from tiktokflow.errors import InvalidRequest
from tiktokflow.ios.device import IOSDevice


class _SyncTransport:
    def __init__(self, device):
        self.device = device
        self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"
        self.calls: list[tuple[str, str, dict]] = []

    def get(self, path: str, **kw):
        self.calls.append(("GET", path, kw))
        return {
            "video_config": {"authorization2": {"space_name": "vod-space"}},
            "photo_upload_config": {"authorization2": {"space_name": "img-space"}},
        }

    def post(self, path: str, **kw):
        self.calls.append(("POST", path, kw))
        return {"status_code": 0, "aweme_id": "1"}


class _AsyncTransport:
    def __init__(self, device):
        self.device = device
        self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"
        self.calls: list[tuple[str, str, dict]] = []

    async def get(self, path: str, **kw):
        self.calls.append(("GET", path, kw))
        return {
            "video_config": {"authorization2": {"space_name": "vod-space"}},
            "photo_upload_config": {"authorization2": {"space_name": "img-space"}},
        }

    async def post(self, path: str, **kw):
        self.calls.append(("POST", path, kw))
        return {"status_code": 0, "aweme_id": "2"}


def _write_media(td: str, names: list[str]) -> list[str]:
    out = []
    for name in names:
        p = Path(td) / name
        p.write_bytes(b"video-bytes" if name.endswith(".mp4") else name.encode())
        out.append(str(p))
    return out


def _post_call(t, path: str) -> dict:
    posts = [c for c in t.calls if c[0] == "POST" and c[1] == path]
    if len(posts) != 1:
        raise AssertionError(f"expected one POST {path}, got {posts!r}")
    return posts[0][2]


class TestUploadHelpers(unittest.TestCase):
    def test_privacy_mapping_matches_decompiled_create_builder(self) -> None:
        expected = {
            0: (0, "public"),
            1: (1, "private"),
            2: (2, "friend"),
            4: (4, "only_subscriber"),
            "public": (0, "public"),
            "friends": (2, "friend"),
            "only_subscriber": (4, "only_subscriber"),
            "2": (2, "friend"),
            3: (1, "private"),  # legacy non-zero values stay private
        }
        for value, result in expected.items():
            with self.subTest(value=value):
                self.assertEqual(_resolve_privacy(value), result)
        with self.assertRaises(InvalidRequest):
            _resolve_privacy("not-a-mode")
        with self.assertRaises(InvalidRequest):
            _resolve_privacy(object())

    def test_cover_tsp_seconds_units_and_rounding(self) -> None:
        self.assertEqual(_cover_tsp_seconds(1500), 1.5)
        self.assertEqual(_cover_tsp_seconds(1234), 1.234)
        self.assertEqual(_cover_tsp_seconds(0), 0.0)
        self.assertEqual(_cover_tsp_seconds(None), 0.0)
        self.assertEqual(_cover_tsp_seconds(-10), 0.0)
        with self.assertRaises(InvalidRequest):
            _cover_tsp_seconds("bad")

    def test_dimension_extraction_handles_variants_and_nested_meta(self) -> None:
        self.assertEqual(_extract_dimensions({"Width": 1080, "Height": 1920}), (1080, 1920))
        self.assertEqual(_extract_dimensions({"width": 720, "height": 1280}), (720, 1280))
        self.assertEqual(_extract_dimensions({"ImageMeta": {"width": 640, "height": 480}}), (640, 480))
        self.assertEqual(_extract_dimensions({"video_meta": {"Width": 540, "Height": 960}}), (540, 960))
        self.assertEqual(_extract_dimensions({"ImageWidth": 999, "imageheight": 777}), (999, 777))
        self.assertEqual(_extract_dimensions({}), (0, 0))
        self.assertEqual(_extract_dimensions(None), (0, 0))

    def test_image_item_uses_decompiled_image_post_data_keys(self) -> None:
        item = _build_image_item("tos://img", {"ImageMeta": {"width": 640, "height": 480}})
        self.assertEqual(item, {
            "height_px": 480,
            "width_px": 640,
            "alternate_text": "",
            "uri": "tos://img",
            "subscription_info": {"is_preview": False},
        })
        fallback = _build_image_item("tos://fallback", {})
        self.assertEqual(fallback["width_px"], 1080)
        self.assertEqual(fallback["height_px"], 1920)

    def test_photo_builder_fallback_dims_and_android_creation_id(self) -> None:
        dev = SimpleNamespace(device_id="123", device_platform="android")
        data = _build_photo_create_params(
            dev,
            [{"width_px": 0, "height_px": 0, "uri": "u", "alternate_text": "", "subscription_info": {"is_preview": False}}],
            title="x",
        )
        self.assertEqual(data["video_width"], 1080)
        self.assertEqual(data["video_height"], 1920)
        self.assertEqual(data["is_private"], 0)
        self.assertEqual(data["initial_privacy_status"], "public")
        self.assertEqual(data["cover_tsp"], 0.0)
        self.assertEqual(data["aweme_type"], 150)
        self.assertEqual(data["photo_mode"], 1)
        self.assertEqual(data["music_id"], "")
        self.assertEqual(json.loads(data["image_post_info"]), json.loads(data["image_post_content"]))
        self.assertEqual(str(uuid.UUID(data["creation_id"])), data["creation_id"])
        self.assertNotIn("visibility_type", data)

    def test_photo_create_fields_parity_ios_4800_android_4804(self) -> None:
        items = [
            {"width_px": 1080, "height_px": 1350, "uri": "uri-0", "alternate_text": "", "subscription_info": {"is_preview": False}},
            {"width_px": 720, "height_px": 1280, "uri": "uri-1", "alternate_text": "", "subscription_info": {"is_preview": False}},
        ]
        ios = _build_photo_create_params(
            IOSDevice(region="US", app_version="48.0.0"), items,
            title="case", hashtags=["art"], music_id="music-1", privacy=2, cover_index=1,
        )
        android = _build_photo_create_params(
            Device(region="US", app_version="48.0.4"), items,
            title="case", hashtags=["art"], music_id="music-1", privacy=2, cover_index=1,
        )
        for field in (
            "aweme_type", "image_post_info", "photo_mode", "is_private",
            "initial_privacy_status", "music_id",
        ):
            with self.subTest(field=field):
                self.assertEqual(ios[field], android[field])
        self.assertEqual(ios["aweme_type"], 150)
        self.assertEqual(ios["photo_mode"], 1)
        self.assertEqual(ios["is_private"], 2)
        self.assertEqual(ios["initial_privacy_status"], "friend")
        self.assertEqual(ios["music_id"], "music-1")


class TestSyncUploadPayloads(unittest.TestCase):
    def test_video_payload_public_private_friends_both_platforms(self) -> None:
        for dev_cls in (IOSDevice, Device):
            for privacy, expected_status in ((0, "public"), (1, "private"), (2, "friend"), (4, "only_subscriber")):
                with self.subTest(platform=dev_cls.__name__, privacy=privacy), tempfile.TemporaryDirectory() as td:
                    video = _write_media(td, ["clip.mp4"])[0]
                    dev = dev_cls(region="US")
                    t = _SyncTransport(dev)
                    api = UploadAPI(t)
                    with patch.object(api, "_vod_upload_file", return_value=("vid-1", {"Width": 1080, "Height": 1920})):
                        res = api.upload_video(
                            video,
                            title="hello",
                            hashtags=(h for h in ["fyp", "#art"]),
                            music_id="music-123",
                            privacy=privacy,
                            cover_ts_ms=1500,
                        )
                    self.assertEqual(res["status_code"], 0)
                    post_kw = _post_call(t, CREATE_AWEME)
                    self.assertTrue(post_kw["write"])
                    self.assertTrue(post_kw["full_sign"])
                    data = post_kw["data"]
                    self.assertEqual(data["is_private"], privacy)
                    self.assertEqual(data["initial_privacy_status"], expected_status)
                    self.assertEqual(data["cover_tsp"], 1.5)
                    self.assertEqual(data["video_width"], 1080)
                    self.assertEqual(data["video_height"], 1920)
                    self.assertEqual(data["music_id"], "music-123")
                    self.assertEqual(data["text"], "hello #fyp #art")
                    self.assertEqual(data["markup_text"], 'hello <h id="130">#fyp</h> <h id="131">#art</h>')
                    entities = json.loads(data["text_extra"])
                    self.assertEqual([e["hashtag_name"] for e in entities], ["fyp", "art"])
                    self.assertEqual((entities[0]["start"], entities[0]["end"]), (6, 10))
                    self.assertEqual(data["is_hash_tag"], 1)
                    self.assertNotIn("visibility_type", data)

    def test_video_lowercase_meta_and_zero_cover_ts(self) -> None:
        for dev_cls in (IOSDevice, Device):
            with self.subTest(platform=dev_cls.__name__), tempfile.TemporaryDirectory() as td:
                video = _write_media(td, ["clip.mp4"])[0]
                dev = dev_cls(region="US")
                t = _SyncTransport(dev)
                api = UploadAPI(t)
                with patch.object(api, "_vod_upload_file", return_value=("vid-2", {"video_meta": {"width": 720, "height": 1280}})):
                    api.upload_video(video, title="plain", privacy="public")
                data = _post_call(t, CREATE_AWEME)["data"]
                self.assertEqual(data["video_width"], 720)
                self.assertEqual(data["video_height"], 1280)
                self.assertEqual(data["cover_tsp"], 0.0)
                self.assertEqual(data["markup_text"], "plain")
                self.assertEqual(data["text_extra"], "[]")
                self.assertEqual(data["is_hash_tag"], 0)
                self.assertEqual(data["is_private"], 0)
                self.assertEqual(data["initial_privacy_status"], "public")

    def test_photo_payload_public_private_friends_both_platforms(self) -> None:
        metas = [{"ImageWidth": 1080, "ImageHeight": 1350}, {"Width": 720, "Height": 1280}]
        for dev_cls in (IOSDevice, Device):
            for privacy, expected_status in ((0, "public"), (1, "private"), (2, "friend"), (4, "only_subscriber")):
                with self.subTest(platform=dev_cls.__name__, privacy=privacy), tempfile.TemporaryDirectory() as td:
                    paths = _write_media(td, ["img-0.jpg", "img-1.jpg"])
                    dev = dev_cls(region="US")
                    t = _SyncTransport(dev)
                    api = UploadAPI(t)

                    def _fake_vod(data, auth2, **kw):
                        idx = int(data.decode().split("-")[1].split(".")[0])
                        return f"uri-{idx}", dict(metas[idx])

                    with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                        res = api.upload_photo(
                            paths,
                            title="carousel",
                            hashtags=["art"],
                            music_id="music-photo",
                            privacy=privacy,
                            cover_index=1,
                            disable_comment=True,
                            max_workers=1,
                        )
                    self.assertEqual(res["status_code"], 0)
                    post_kw = _post_call(t, CREATE_AWEME)
                    self.assertTrue(post_kw["write"])
                    self.assertTrue(post_kw["full_sign"])
                    data = post_kw["data"]
                    self.assertEqual(data["aweme_type"], 150)
                    self.assertEqual(data["photo_mode"], 1)
                    self.assertEqual(data["is_private"], privacy)
                    self.assertEqual(data["initial_privacy_status"], expected_status)
                    self.assertEqual(data["cover_tsp"], 0.0)
                    self.assertEqual(data["video_width"], 720)
                    self.assertEqual(data["video_height"], 1280)
                    self.assertEqual(data["music_id"], "music-photo")
                    self.assertEqual(data["music_volume"], 50)
                    self.assertEqual(data["item_comment"], 3)
                    self.assertEqual(data["markup_text"], 'carousel <h id="130">#art</h>')
                    entities = json.loads(data["text_extra"])
                    self.assertEqual(entities[0]["hashtag_name"], "art")
                    ipc = json.loads(data["image_post_content"])
                    self.assertEqual(ipc["cover"]["uri"], "uri-1")
                    self.assertEqual([img["uri"] for img in ipc["images"]], ["uri-0", "uri-1"])
                    self.assertEqual(ipc["images"][0]["width_px"], 1080)
                    self.assertEqual(ipc["images"][0]["height_px"], 1350)
                    self.assertEqual(ipc["images"][1]["width_px"], 720)
                    self.assertEqual(ipc["images"][1]["height_px"], 1280)
                    self.assertEqual(json.loads(data["image_post_info"]), ipc)
                    for key in ("uri", "width_px", "height_px", "alternate_text", "subscription_info"):
                        self.assertIn(key, ipc["images"][0])
                    if dev_cls is IOSDevice:
                        self.assertEqual(data["creation_id"], f"{dev.device_id}{data['creation_id'][len(str(dev.device_id)):]}")
                        self.assertTrue(data["creation_id"].startswith(str(dev.device_id)))
                        self.assertTrue(data["creation_id"][len(str(dev.device_id)):].isdigit())
                    else:
                        self.assertEqual(str(uuid.UUID(data["creation_id"])), data["creation_id"])
                    self.assertNotIn("visibility_type", data)
                    self.assertNotIn("text", data)


class TestAsyncUploadPayloads(unittest.IsolatedAsyncioTestCase):
    async def test_async_video_payload_public_private_friends_both_platforms(self) -> None:
        for dev_cls in (IOSDevice, Device):
            for privacy, expected_status in ((0, "public"), (1, "private"), (2, "friend"), (4, "only_subscriber")):
                with self.subTest(platform=dev_cls.__name__, privacy=privacy), tempfile.TemporaryDirectory() as td:
                    video = _write_media(td, ["clip.mp4"])[0]
                    dev = dev_cls(region="US")
                    t = _AsyncTransport(dev)
                    api = AsyncUploadAPI(t)
                    with patch.object(
                        api, "_vod_upload_file",
                        new=AsyncMock(return_value=("vid-async", {"width": 720, "height": 1280})),
                    ):
                        res = await api.upload_video(
                            video,
                            title="async video",
                            hashtags=["tag"],
                            music_id="music-async",
                            privacy=privacy,
                            cover_ts_ms=2500,
                        )
                    self.assertEqual(res["status_code"], 0)
                    post_kw = _post_call(t, CREATE_AWEME)
                    self.assertTrue(post_kw["full_sign"])
                    data = post_kw["data"]
                    self.assertEqual(data["is_private"], privacy)
                    self.assertEqual(data["initial_privacy_status"], expected_status)
                    self.assertEqual(data["cover_tsp"], 2.5)
                    self.assertEqual(data["video_width"], 720)
                    self.assertEqual(data["video_height"], 1280)
                    self.assertEqual(data["music_id"], "music-async")
                    self.assertEqual(data["markup_text"], 'async video <h id="130">#tag</h>')
                    self.assertEqual(json.loads(data["text_extra"])[0]["hashtag_name"], "tag")

    async def test_async_photo_payload_public_private_friends_both_platforms(self) -> None:
        metas = [{"ImageWidth": 1080, "ImageHeight": 1920}, {"ImageMeta": {"width": 800, "height": 600}}]
        for dev_cls in (IOSDevice, Device):
            for privacy, expected_status in ((0, "public"), (1, "private"), (2, "friend"), (4, "only_subscriber")):
                with self.subTest(platform=dev_cls.__name__, privacy=privacy), tempfile.TemporaryDirectory() as td:
                    paths = _write_media(td, ["img-0.jpg", "img-1.jpg"])
                    dev = dev_cls(region="US")
                    t = _AsyncTransport(dev)
                    api = AsyncUploadAPI(t)

                    async def _fake_vod(data, auth2, **kw):
                        idx = int(data.decode().split("-")[1].split(".")[0])
                        return f"uri-{idx}", dict(metas[idx])

                    with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                        res = await api.upload_photo(
                            paths,
                            title="async carousel",
                            hashtags=["art"],
                            music_id="music-photo-async",
                            privacy=privacy,
                            cover_index=0,
                            max_workers=1,
                        )
                    self.assertEqual(res["status_code"], 0)
                    post_kw = _post_call(t, CREATE_AWEME)
                    self.assertTrue(post_kw["full_sign"])
                    data = post_kw["data"]
                    self.assertEqual(data["aweme_type"], 150)
                    self.assertEqual(data["photo_mode"], 1)
                    self.assertEqual(data["is_private"], privacy)
                    self.assertEqual(data["initial_privacy_status"], expected_status)
                    self.assertEqual(data["cover_tsp"], 0.0)
                    self.assertEqual(data["video_width"], 1080)
                    self.assertEqual(data["video_height"], 1920)
                    self.assertEqual(data["music_id"], "music-photo-async")
                    self.assertEqual(data["markup_text"], 'async carousel <h id="130">#art</h>')
                    ipc = json.loads(data["image_post_content"])
                    self.assertEqual(ipc["cover"]["uri"], "uri-0")
                    self.assertEqual(ipc["images"][1]["width_px"], 800)
                    self.assertEqual(ipc["images"][1]["height_px"], 600)
                    self.assertEqual(ipc["images"][1]["uri"], "uri-1")
                    self.assertEqual(json.loads(data["image_post_info"]), ipc)
                    self.assertNotIn("visibility_type", data)


if __name__ == "__main__":
    unittest.main()
