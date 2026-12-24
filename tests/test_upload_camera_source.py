"""Offline unit tests for creation-source helpers and backward-compatible upload defaults."""
from __future__ import annotations

import inspect
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tiktokflow.android import upload as android_upload
from tiktokflow.api import async_endpoints
from tiktokflow.api.async_endpoints import AsyncUploadAPI
from tiktokflow.api.upload import (
    DEFAULT_PHOTO_CONTENT_SOURCE,
    DEFAULT_PHOTO_RECORD_RESULT,
    DEFAULT_PHOTO_SHOOT_WAY,
    UploadAPI,
    VOD_SERVICE_IMAGEX,
    apply_creation_source_overrides,
    build_tracking_events,
    _build_photo_create_params,
    _build_video_create_params,
    _build_vod_request_spec,
)
from tiktokflow.errors import InvalidRequest
from tiktokflow.ios.device import IOSDevice


class TestUploadCameraSourceHelpers(unittest.TestCase):
    def test_defaults_match_existing_photo_and_video_wire_payloads(self) -> None:
        self.assertEqual(DEFAULT_PHOTO_SHOOT_WAY, "direct_shoot")
        self.assertEqual(DEFAULT_PHOTO_CONTENT_SOURCE, "upload")
        self.assertEqual(DEFAULT_PHOTO_RECORD_RESULT, "video")

        video = _build_video_create_params("vid-1", {"Width": 1080, "Height": 1920}, title="hi")
        for absent in ("shoot_way", "tracking_events", "content_source", "is_record", "camera_type"):
            self.assertNotIn(absent, video)

        dev = SimpleNamespace(device_id="12345", device_platform="android")
        photo = _build_photo_create_params(
            dev,
            [{"width_px": 1080, "height_px": 1920, "uri": "u1", "alternate_text": "", "subscription_info": {"is_preview": False}}],
            title="hi",
        )
        self.assertEqual(photo["shoot_way"], "direct_shoot")
        self.assertEqual(
            photo["tracking_events"],
            '{"record_result":"video","content_source":"upload","from_item_id":"-1","follow_up_last_item_id":""}',
        )
        self.assertNotIn("is_record", photo)
        self.assertNotIn("camera_type", photo)

        transport = SimpleNamespace(
            device=IOSDevice(region="US"),
            base_url="https://api16-normal-c-useast2a.tiktokv.com",
        )
        auth2 = {"space_name": "sp", "access_key_id": "ak", "secret_access_key": "sk", "session_token": "st"}
        _, headers = _build_vod_request_spec(
            transport, "ApplyImageUpload", "GET", auth2,
            service=VOD_SERVICE_IMAGEX, file_type="image",
        )
        self.assertEqual(json.loads(headers["x-context"])["shoot_way"], "direct_shoot")

    def test_android_shim_reexports_helpers_and_constants(self) -> None:
        self.assertIs(android_upload.build_tracking_events, build_tracking_events)
        self.assertIs(android_upload.apply_creation_source_overrides, apply_creation_source_overrides)
        self.assertEqual(android_upload.DEFAULT_PHOTO_SHOOT_WAY, DEFAULT_PHOTO_SHOOT_WAY)
        self.assertEqual(android_upload.DEFAULT_PHOTO_CONTENT_SOURCE, DEFAULT_PHOTO_CONTENT_SOURCE)
        self.assertEqual(android_upload.DEFAULT_PHOTO_RECORD_RESULT, DEFAULT_PHOTO_RECORD_RESULT)

    def test_async_endpoints_reexports_and_signature_parity(self) -> None:
        self.assertIs(async_endpoints.build_tracking_events, build_tracking_events)
        self.assertIs(async_endpoints.apply_creation_source_overrides, apply_creation_source_overrides)
        self.assertEqual(async_endpoints.DEFAULT_PHOTO_SHOOT_WAY, DEFAULT_PHOTO_SHOOT_WAY)
        self.assertEqual(async_endpoints.DEFAULT_PHOTO_CONTENT_SOURCE, DEFAULT_PHOTO_CONTENT_SOURCE)
        self.assertEqual(async_endpoints.DEFAULT_PHOTO_RECORD_RESULT, DEFAULT_PHOTO_RECORD_RESULT)
        self.assertEqual(
            inspect.signature(UploadAPI.upload_video),
            inspect.signature(AsyncUploadAPI.upload_video),
        )
        self.assertEqual(
            inspect.signature(UploadAPI.upload_photo),
            inspect.signature(AsyncUploadAPI.upload_photo),
        )

    def test_build_tracking_events_preserves_key_order_and_validates(self) -> None:
        self.assertEqual(
            build_tracking_events(),
            '{"record_result":"video","content_source":"upload","from_item_id":"-1","follow_up_last_item_id":""}',
        )
        custom = build_tracking_events(
            content_source=" custom_src ",
            record_result=" custom_res ",
            from_item_id="99",
            follow_up_last_item_id="100",
        )
        self.assertEqual(
            custom,
            '{"record_result":"custom_res","content_source":"custom_src","from_item_id":"99","follow_up_last_item_id":"100"}',
        )
        for bad in ("", "   ", None):
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidRequest):
                    build_tracking_events(content_source=bad)  # type: ignore[arg-type]
                with self.assertRaises(InvalidRequest):
                    build_tracking_events(record_result=bad)  # type: ignore[arg-type]

    def test_apply_creation_source_overrides_non_mutating_and_extensible(self) -> None:
        original = {
            "shoot_way": "direct_shoot",
            "tracking_events": build_tracking_events(from_item_id="42", follow_up_last_item_id="7"),
            "new_sdk": 1,
        }
        snapshot = dict(original)

        noop = apply_creation_source_overrides(original)
        self.assertEqual(noop, original)
        self.assertIsNot(noop, original)

        updated = apply_creation_source_overrides(
            original,
            shoot_way="test_way",
            content_source="test_source",
            record_result="test_result",
            extra_fields={"is_record": 1, "camera_type": 2},
        )
        self.assertEqual(original, snapshot)
        self.assertEqual(updated["shoot_way"], "test_way")
        self.assertEqual(updated["is_record"], 1)
        self.assertEqual(updated["camera_type"], 2)
        self.assertEqual(
            json.loads(updated["tracking_events"]),
            {
                "record_result": "test_result",
                "content_source": "test_source",
                "from_item_id": "42",
                "follow_up_last_item_id": "7",
            },
        )

    def test_apply_creation_source_overrides_creates_tracking_events_when_absent(self) -> None:
        video = _build_video_create_params("vid-2", {}, title="clip")
        updated = apply_creation_source_overrides(video, content_source="custom_camera")
        self.assertNotIn("tracking_events", video)
        self.assertEqual(
            json.loads(updated["tracking_events"]),
            {
                "record_result": "video",
                "content_source": "custom_camera",
                "from_item_id": "-1",
                "follow_up_last_item_id": "",
            },
        )

    def test_apply_creation_source_overrides_validation(self) -> None:
        with self.assertRaises(InvalidRequest):
            apply_creation_source_overrides({}, shoot_way=" ")
        with self.assertRaises(InvalidRequest):
            apply_creation_source_overrides({}, content_source="")
        with self.assertRaises(InvalidRequest):
            apply_creation_source_overrides({}, record_result="")
        with self.assertRaises(InvalidRequest):
            apply_creation_source_overrides({"tracking_events": "{bad"}, content_source="x")
        with self.assertRaises(InvalidRequest):
            apply_creation_source_overrides({"tracking_events": "[]"}, content_source="x")
        with self.assertRaises(InvalidRequest):
            apply_creation_source_overrides({"tracking_events": 123}, content_source="x")
        with self.assertRaises(InvalidRequest):
            apply_creation_source_overrides({}, extra_fields=["not", "a", "mapping"])  # type: ignore[arg-type]


class TestAsyncUploadCameraSourceParity(unittest.IsolatedAsyncioTestCase):
    async def test_async_upload_photo_and_video_match_default_source_fields(self) -> None:
        captured: dict[str, dict] = {}

        class _Transport:
            def __init__(self) -> None:
                self.device = SimpleNamespace(device_id="12345", device_platform="android")
                self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"

            async def get(self, path: str, **kw):
                return {
                    "video_config": {"authorization2": {"space_name": "vod-sp"}},
                    "photo_upload_config": {"authorization2": {"space_name": "img-sp"}},
                }

            async def post(self, path: str, **kw):
                key = "photo" if kw["data"].get("aweme_type") == 150 else "video"
                captured[key] = dict(kw["data"])
                return {"status_code": 0}

        api = AsyncUploadAPI(_Transport())
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "img.jpg"
            img.write_bytes(b"img")
            vid = Path(td) / "vid.mp4"
            vid.write_bytes(b"vid")
            with patch.object(
                api,
                "_vod_upload_file",
                new=AsyncMock(return_value=("ref-1", {"Width": 1080, "Height": 1920})),
            ):
                await api.upload_photo([str(img)], title="p")
                await api.upload_video(str(vid), title="v")

        self.assertEqual(captured["photo"]["shoot_way"], DEFAULT_PHOTO_SHOOT_WAY)
        self.assertEqual(captured["photo"]["tracking_events"], build_tracking_events())
        for absent in ("shoot_way", "tracking_events", "content_source", "is_record", "camera_type"):
            self.assertNotIn(absent, captured["video"])

    async def test_async_upload_creation_source_overrides_and_validation(self) -> None:
        captured: dict[str, dict] = {}
        authkey_calls = 0

        class _Transport:
            def __init__(self) -> None:
                self.device = SimpleNamespace(device_id="12345", device_platform="android")
                self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"

            async def get(self, path: str, **kw):
                nonlocal authkey_calls
                authkey_calls += 1
                return {
                    "video_config": {"authorization2": {"space_name": "vod-sp"}},
                    "photo_upload_config": {"authorization2": {"space_name": "img-sp"}},
                }

            async def post(self, path: str, **kw):
                key = "photo" if kw["data"].get("aweme_type") == 150 else "video"
                captured[key] = dict(kw["data"])
                return {"status_code": 0}

        api = AsyncUploadAPI(_Transport())
        overrides = {
            "shoot_way": "custom_shoot",
            "content_source": "custom_src",
            "record_result": "custom_res",
            "extra_fields": {"is_record": 1, "camera_type": 2},
        }
        snapshot = json.loads(json.dumps(overrides))

        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "img.jpg"
            img.write_bytes(b"img")
            vid = Path(td) / "vid.mp4"
            vid.write_bytes(b"vid")
            with patch.object(
                api,
                "_vod_upload_file",
                new=AsyncMock(return_value=("ref-1", {"Width": 1080, "Height": 1920})),
            ):
                for bad in (
                    ["not-a-dict"],
                    {"unknown_key": "x"},
                    {"shoot_way": " "},
                    {"extra_fields": ["bad"]},
                ):
                    with self.subTest(bad=bad):
                        with self.assertRaises(InvalidRequest):
                            await api.upload_video(str(vid), title="v", creation_source_overrides=bad)  # type: ignore[arg-type]
                        with self.assertRaises(InvalidRequest):
                            await api.upload_photo([str(img)], title="p", creation_source_overrides=bad)  # type: ignore[arg-type]
                self.assertEqual(authkey_calls, 0)

                await api.upload_video(str(vid), title="v", creation_source_overrides={})
                for absent in ("shoot_way", "tracking_events", "is_record", "camera_type"):
                    self.assertNotIn(absent, captured["video"])

                await api.upload_video(str(vid), title="v", creation_source_overrides=overrides)
                await api.upload_photo([str(img)], title="p", creation_source_overrides=overrides)

        self.assertEqual(overrides, snapshot)
        for kind in ("video", "photo"):
            self.assertEqual(captured[kind]["shoot_way"], "custom_shoot")
            self.assertEqual(captured[kind]["is_record"], 1)
            self.assertEqual(captured[kind]["camera_type"], 2)
            self.assertEqual(
                json.loads(captured[kind]["tracking_events"]),
                {
                    "record_result": "custom_res",
                    "content_source": "custom_src",
                    "from_item_id": "-1",
                    "follow_up_last_item_id": "",
                },
            )


class TestSyncUploadCreationSourceOverrides(unittest.TestCase):
    def test_sync_upload_default_none_empty_and_overrides(self) -> None:
        captured: dict[str, dict] = {}
        authkey_calls = 0

        class _Transport:
            def __init__(self) -> None:
                self.device = SimpleNamespace(device_id="12345", device_platform="android")
                self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"

            def get(self, path: str, **kw):
                nonlocal authkey_calls
                authkey_calls += 1
                return {
                    "video_config": {"authorization2": {"space_name": "vod-sp"}},
                    "photo_upload_config": {"authorization2": {"space_name": "img-sp"}},
                }

            def post(self, path: str, **kw):
                key = "photo" if kw["data"].get("aweme_type") == 150 else "video"
                captured[key] = dict(kw["data"])
                return {"status_code": 0}

        api = UploadAPI(_Transport())
        overrides = {
            "shoot_way": "custom_shoot",
            "content_source": "custom_src",
            "record_result": "custom_res",
            "extra_fields": {"is_record": 1, "camera_type": 2},
        }
        snapshot = json.loads(json.dumps(overrides))

        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "img.jpg"
            img.write_bytes(b"img")
            vid = Path(td) / "vid.mp4"
            vid.write_bytes(b"vid")
            with patch.object(
                api,
                "_vod_upload_file",
                return_value=("ref-1", {"Width": 1080, "Height": 1920}),
            ):
                for bad in (
                    "not-a-dict",
                    {"bad_key": 1},
                    {"content_source": ""},
                    {"record_result": "   "},
                    {"extra_fields": "bad"},
                ):
                    with self.subTest(bad=bad):
                        with self.assertRaises(InvalidRequest):
                            api.upload_video(str(vid), title="v", creation_source_overrides=bad)  # type: ignore[arg-type]
                        with self.assertRaises(InvalidRequest):
                            api.upload_photo([str(img)], title="p", creation_source_overrides=bad)  # type: ignore[arg-type]
                self.assertEqual(authkey_calls, 0)

                api.upload_video(str(vid), title="v", creation_source_overrides=None)
                api.upload_photo([str(img)], title="p", creation_source_overrides=None)
                self.assertEqual(captured["photo"]["shoot_way"], DEFAULT_PHOTO_SHOOT_WAY)
                self.assertEqual(captured["photo"]["tracking_events"], build_tracking_events())
                for absent in ("shoot_way", "tracking_events", "is_record", "camera_type"):
                    self.assertNotIn(absent, captured["video"])

                api.upload_video(str(vid), title="v", creation_source_overrides=overrides)
                api.upload_photo([str(img)], title="p", creation_source_overrides=overrides)

        self.assertEqual(overrides, snapshot)
        for kind in ("video", "photo"):
            self.assertEqual(captured[kind]["shoot_way"], "custom_shoot")
            self.assertEqual(captured[kind]["is_record"], 1)
            self.assertEqual(captured[kind]["camera_type"], 2)
            self.assertEqual(
                json.loads(captured[kind]["tracking_events"]),
                {
                    "record_result": "custom_res",
                    "content_source": "custom_src",
                    "from_item_id": "-1",
                    "follow_up_last_item_id": "",
                },
            )


if __name__ == "__main__":
    unittest.main()
