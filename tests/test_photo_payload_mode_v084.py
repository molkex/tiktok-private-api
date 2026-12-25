"""Offline tests for opt-in v0.8.4 photo create payload shape (sync & async)."""
from __future__ import annotations

import inspect
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tiktokflow.android.device import Device
from tiktokflow.api.async_endpoints import AsyncUploadAPI
from tiktokflow.api.upload import (
    CREATE_AWEME,
    CREATE_PHOTO,
    PHOTO_PAYLOAD_MODES,
    VOD_SERVICE_IMAGEX,
    VOD_SERVICE_VOD,
    UploadAPI,
    _build_photo_create_params,
)
from tiktokflow.errors import InvalidRequest
from tiktokflow.ios.device import IOSDevice

V084_REMOVED_FIELDS = ("image_post_info", "photo_mode")


def _make_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _make_synthetic_mov(duration_sec: float = 2.5) -> bytes:
    timescale = 600
    dur_units = int(round(duration_sec * timescale))
    ftyp = _make_box(b"ftyp", b"qt  \x00\x00\x00\x00qt  ")
    mvhd = struct.pack(">B3sIIII", 0, b"\x00\x00\x00", 0, 0, timescale, dur_units) + bytes(80)
    return ftyp + _make_box(b"moov", _make_box(b"mvhd", mvhd))


def _authkey() -> dict:
    return {
        "video_config": {
            "videoHostName": "vod-eu.tiktokv.com",
            "uploadRegion": "DE",
            "authorization2": {
                "space_name": "regular-vod",
                "access_key_id": "ak-regular",
                "secret_access_key": "sk-regular",
                "session_token": "st-regular",
            },
            "live_photo_authorization2": {
                "space_name": "live-photo-vod",
                "access_key_id": "ak-live",
                "secret_access_key": "sk-live",
                "session_token": "st-live",
            },
        },
        "photo_upload_config": {
            "imageHostName": "imagex-eu.tiktokv.com",
            "uploadRegion": "DE",
            "authorization2": {
                "space_name": "img-space",
                "access_key_id": "ak-img",
                "secret_access_key": "sk-img",
                "session_token": "st-img",
            },
        },
    }


class _SyncTransport:
    def __init__(self, device):
        self.device = device
        self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"
        self.calls: list[tuple[str, str, dict]] = []

    def get(self, path: str, **kw):
        self.calls.append(("GET", path, kw))
        return _authkey()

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
        return _authkey()

    async def post(self, path: str, **kw):
        self.calls.append(("POST", path, kw))
        return {"status_code": 0, "aweme_id": "2"}


def _write_images(td: str) -> list[str]:
    paths = []
    for idx in range(2):
        p = Path(td) / f"img-{idx}.jpg"
        p.write_bytes(f"\xff\xd8\xff\xe0img-{idx}".encode())
        paths.append(str(p))
    return paths


def _post_data(t, path: str) -> dict:
    posts = [c for c in t.calls if c[0] == "POST" and c[1] == path]
    if len(posts) != 1:
        raise AssertionError(f"expected one POST {path}, got {posts!r}")
    return posts[0][2]["data"]


def _fake_vod_sync(data, auth2, **kw):
    if kw["service"] == VOD_SERVICE_VOD:
        return "vid-live", {}
    return f"uri-{len(data)}", {"ImageWidth": 1080, "ImageHeight": 1350}


class TestPhotoPayloadModeHelpers(unittest.TestCase):
    def test_modes_and_signature_parity(self) -> None:
        self.assertEqual(PHOTO_PAYLOAD_MODES, ("default", "v084"))
        self.assertEqual(
            inspect.signature(UploadAPI.upload_photo),
            inspect.signature(AsyncUploadAPI.upload_photo),
        )
        sig = inspect.signature(UploadAPI.upload_photo)
        self.assertEqual(sig.parameters["photo_payload_mode"].default, "default")

    def test_builder_default_keeps_three_fields(self) -> None:
        items = [{
            "width_px": 1080, "height_px": 1350, "uri": "u",
            "alternate_text": "", "subscription_info": {"is_preview": False},
        }]
        data = _build_photo_create_params(
            IOSDevice(region="US", app_version="48.0.0"), items, title="t",
        )
        self.assertEqual(data["photo_mode"], 1)
        self.assertEqual(data["music_id"], "")
        self.assertEqual(json.loads(data["image_post_info"]), json.loads(data["image_post_content"]))

    def test_builder_v084_removes_only_new_fields(self) -> None:
        items = [{
            "width_px": 1080, "height_px": 1350, "uri": "u",
            "alternate_text": "", "subscription_info": {"is_preview": False},
        }]
        dev = IOSDevice(region="US", app_version="48.0.0")
        default = _build_photo_create_params(dev, items, title="t")
        legacy = _build_photo_create_params(dev, items, title="t", photo_payload_mode="v084")
        for field in V084_REMOVED_FIELDS + ("music_id",):
            self.assertNotIn(field, legacy)
        for key in default:
            if key in V084_REMOVED_FIELDS + ("music_id",):
                continue
            self.assertEqual(legacy[key], default[key])
        self.assertEqual(set(default) - set(legacy), {"image_post_info", "photo_mode", "music_id"})

    def test_builder_v084_keeps_non_empty_music_id_and_music_fields(self) -> None:
        items = [{
            "width_px": 1080, "height_px": 1350, "uri": "u",
            "alternate_text": "", "subscription_info": {"is_preview": False},
        }]
        data = _build_photo_create_params(
            IOSDevice(region="US"), items, title="t", music_id="7123456789",
            photo_payload_mode="v084",
        )
        self.assertEqual(data["music_id"], "7123456789")
        self.assertEqual(data["music_volume"], 50)
        self.assertEqual(data["music_selected_from"], "edit_page_search")
        self.assertEqual(data["all_creation_used_functions"], "select_music,high_quality_upload")
        self.assertNotIn("image_post_info", data)
        self.assertNotIn("photo_mode", data)

    def test_invalid_mode_raises(self) -> None:
        items = [{
            "width_px": 1080, "height_px": 1350, "uri": "u",
            "alternate_text": "", "subscription_info": {"is_preview": False},
        }]
        for bad in ("v085", "", None, 1):
            with self.subTest(bad=bad), self.assertRaises(InvalidRequest):
                _build_photo_create_params(
                    IOSDevice(region="US"), items, title="t", photo_payload_mode=bad,  # type: ignore[arg-type]
                )


class TestSyncPhotoPayloadModeV084(unittest.TestCase):
    def test_upload_photo_default_vs_v084_static(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _write_images(td)
            dev = IOSDevice(region="DE")
            t = _SyncTransport(dev)
            api = UploadAPI(t)
            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod_sync):
                api.upload_photo(paths, title="plain", max_workers=1)
            default = _post_data(t, CREATE_PHOTO)
            self.assertEqual(default["photo_mode"], 1)
            self.assertEqual(default["music_id"], "")
            self.assertEqual(json.loads(default["image_post_info"]), json.loads(default["image_post_content"]))

            t2 = _SyncTransport(dev)
            api2 = UploadAPI(t2)
            with patch.object(api2, "_vod_upload_file", side_effect=_fake_vod_sync):
                api2.upload_photo(
                    paths, title="plain", max_workers=1, photo_payload_mode="v084",
                )
            legacy = _post_data(t2, CREATE_PHOTO)
            for field in V084_REMOVED_FIELDS + ("music_id",):
                self.assertNotIn(field, legacy)
            self.assertEqual(set(default) - set(legacy), {"image_post_info", "photo_mode", "music_id"})
            for key in legacy:
                self.assertEqual(legacy[key], default[key])

    def test_upload_photo_v084_with_music_keeps_music_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _write_images(td)
            t = _SyncTransport(IOSDevice(region="DE"))
            api = UploadAPI(t)
            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod_sync):
                api.upload_photo(
                    paths, title="music", music_id="7123456789", max_workers=1,
                    photo_payload_mode="v084",
                )
            data = _post_data(t, CREATE_PHOTO)
            self.assertEqual(data["music_id"], "7123456789")
            self.assertEqual(data["music_volume"], 50)
            self.assertNotIn("image_post_info", data)
            self.assertNotIn("photo_mode", data)

    def test_upload_photo_v084_live_photo_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            still = root / "still.jpg"
            motion = root / "motion.mov"
            still.write_bytes(b"\xff\xd8\xff\xe0still")
            motion.write_bytes(_make_synthetic_mov(duration_sec=1.5))
            t = _SyncTransport(IOSDevice(region="DE"))
            api = UploadAPI(t)
            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod_sync):
                api.upload_photo(
                    [(str(still), str(motion))], title="live", max_workers=1,
                    photo_payload_mode="v084",
                )
            data = _post_data(t, CREATE_PHOTO)
            self.assertNotIn("image_post_info", data)
            self.assertNotIn("photo_mode", data)
            self.assertNotIn("music_id", data)
            ipc = json.loads(data["image_post_content"])
            self.assertEqual(
                ipc["images"][0]["live_photo"],
                {"video_id": "vid-live", "duration": 1.5, "original": 0, "live_photo_type": 1},
            )
            self.assertNotIn("live_photo_type", ipc["cover"]["live_photo"])
            self.assertEqual(ipc["cover"]["live_photo"]["video_id"], "vid-live")

    def test_upload_photo_v084_validation_before_network(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _write_images(td)
            t = _SyncTransport(IOSDevice(region="DE"))
            with self.assertRaises(InvalidRequest):
                UploadAPI(t).upload_photo(
                    paths, title="bad", photo_payload_mode="nope",  # type: ignore[arg-type]
                )
            self.assertEqual(t.calls, [])


class TestAsyncPhotoPayloadModeV084(unittest.IsolatedAsyncioTestCase):
    async def _fake_vod(self, data, auth2, **kw):
        return _fake_vod_sync(data, auth2, **kw)

    async def test_async_upload_photo_default_vs_v084_static(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _write_images(td)
            dev = IOSDevice(region="DE")
            t = _AsyncTransport(dev)
            api = AsyncUploadAPI(t)
            with patch.object(api, "_vod_upload_file", side_effect=self._fake_vod):
                await api.upload_photo(paths, title="plain", max_workers=1)
            default = _post_data(t, CREATE_PHOTO)
            self.assertEqual(default["photo_mode"], 1)
            self.assertEqual(default["music_id"], "")
            self.assertEqual(json.loads(default["image_post_info"]), json.loads(default["image_post_content"]))

            t2 = _AsyncTransport(dev)
            api2 = AsyncUploadAPI(t2)
            with patch.object(api2, "_vod_upload_file", side_effect=self._fake_vod):
                await api2.upload_photo(
                    paths, title="plain", max_workers=1, photo_payload_mode="v084",
                )
            legacy = _post_data(t2, CREATE_PHOTO)
            for field in V084_REMOVED_FIELDS + ("music_id",):
                self.assertNotIn(field, legacy)
            self.assertEqual(set(default) - set(legacy), {"image_post_info", "photo_mode", "music_id"})
            for key in legacy:
                self.assertEqual(legacy[key], default[key])

    async def test_async_upload_photo_v084_with_music_keeps_music_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _write_images(td)
            t = _AsyncTransport(IOSDevice(region="DE"))
            api = AsyncUploadAPI(t)
            with patch.object(api, "_vod_upload_file", side_effect=self._fake_vod):
                await api.upload_photo(
                    paths, title="music", music_id="999888", max_workers=1,
                    photo_payload_mode="v084",
                )
            data = _post_data(t, CREATE_PHOTO)
            self.assertEqual(data["music_id"], "999888")
            self.assertNotIn("image_post_info", data)
            self.assertNotIn("photo_mode", data)

    async def test_async_upload_photo_v084_live_photo_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            still = root / "still.jpg"
            motion = root / "motion.mov"
            still.write_bytes(b"\xff\xd8\xff\xe0still")
            motion.write_bytes(_make_synthetic_mov(duration_sec=2.25))
            t = _AsyncTransport(IOSDevice(region="DE"))
            api = AsyncUploadAPI(t)
            with patch.object(api, "_vod_upload_file", side_effect=self._fake_vod):
                await api.upload_photo(
                    [(str(still), str(motion))], title="live", max_workers=1,
                    photo_payload_mode="v084",
                )
            data = _post_data(t, CREATE_PHOTO)
            self.assertNotIn("image_post_info", data)
            self.assertNotIn("photo_mode", data)
            self.assertNotIn("music_id", data)
            ipc = json.loads(data["image_post_content"])
            self.assertEqual(
                ipc["images"][0]["live_photo"],
                {"video_id": "vid-live", "duration": 2.25, "original": 0, "live_photo_type": 1},
            )
            self.assertNotIn("live_photo_type", ipc["cover"]["live_photo"])

    async def test_async_upload_photo_v084_validation_before_network(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _write_images(td)
            t = _AsyncTransport(IOSDevice(region="DE"))
            with self.assertRaises(InvalidRequest):
                await AsyncUploadAPI(t).upload_photo(
                    paths, title="bad", photo_payload_mode="nope",  # type: ignore[arg-type]
                )
            self.assertEqual(t.calls, [])

    async def test_async_android_endpoint_unchanged_in_v084(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _write_images(td)
            t = _AsyncTransport(Device(region="US"))
            api = AsyncUploadAPI(t)
            with patch.object(api, "_vod_upload_file", side_effect=self._fake_vod):
                await api.upload_photo(
                    paths, title="android", max_workers=1, photo_payload_mode="v084",
                )
            data = _post_data(t, CREATE_AWEME)
            self.assertNotIn("image_post_info", data)
            self.assertNotIn("photo_mode", data)
            self.assertNotIn("music_id", data)


if __name__ == "__main__":
    unittest.main()
