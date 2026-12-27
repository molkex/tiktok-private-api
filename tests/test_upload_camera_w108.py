"""Offline unit tests for W108 upload camera presets, tracking_events fix,
pure-Python ISO BMFF metadata probing, ImageX x-context, and photo is_pgc."""
from __future__ import annotations

import inspect
import json
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tiktokflow.api.async_endpoints import AsyncUploadAPI
from tiktokflow.api.upload import (
    DEFAULT_VIDEO_FILE_FPS,
    LIVE_PHOTO_ORIGINAL_SHOOT,
    LIVE_PHOTO_ORIGINAL_UPLOAD,
    VOD_SERVICE_IMAGEX,
    LivePhotoSlide,
    UploadAPI,
    _build_vod_request_spec,
    apply_creation_source_overrides,
    build_tracking_events,
    build_video_tracking_events,
    probe_video_metadata,
)
from tiktokflow.errors import InvalidRequest
from tiktokflow.ios.device import IOSDevice


def _box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _make_tkhd(
    width: int,
    height: int,
    *,
    rotation_deg: int = 0,
    version: int = 0,
) -> bytes:
    if rotation_deg == 0:
        matrix = (0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
    elif rotation_deg == 90:
        matrix = (0, 0x00010000, 0, -0x00010000, 0, 0, height << 16, 0, 0x40000000)
    elif rotation_deg == 180:
        matrix = (-0x00010000, 0, 0, 0, -0x00010000, 0, width << 16, height << 16, 0x40000000)
    elif rotation_deg == 270:
        matrix = (0, -0x00010000, 0, 0x00010000, 0, 0, 0, width << 16, 0x40000000)
    else:
        raise ValueError(f"unsupported rotation: {rotation_deg}")
    matrix_bytes = struct.pack(">9i", *matrix)
    dims = struct.pack(">II", width << 16, height << 16)
    if version == 0:
        header = struct.pack(">B3sIIIII8shhhh", 0, b"\x00\x00\x00", 0, 0, 1, 0, 1000, b"\x00" * 8, 0, 0, 0, 0)
    else:
        header = struct.pack(">B3sQQIIQ8shhhh", 1, b"\x00\x00\x00", 0, 0, 1, 0, 1000, b"\x00" * 8, 0, 0, 0, 0)
    return _box(b"tkhd", header + matrix_bytes + dims)


def _make_mdhd(timescale: int, duration: int = 1000, *, version: int = 0) -> bytes:
    if version == 0:
        payload = struct.pack(">B3sIIII", 0, b"\x00\x00\x00", 0, 0, timescale, duration) + b"\x00" * 4
    else:
        payload = struct.pack(">B3sQQIQ", 1, b"\x00\x00\x00", 0, 0, timescale, duration) + b"\x00" * 4
    return _box(b"mdhd", payload)


def _make_hdlr(handler_type: bytes) -> bytes:
    return _box(b"hdlr", struct.pack(">B3sI4s12s", 0, b"\x00\x00\x00", 0, handler_type, b"\x00" * 12))


def _make_stts(entries: list[tuple[int, int]]) -> bytes:
    body = b"".join(struct.pack(">II", count, delta) for count, delta in entries)
    return _box(b"stts", struct.pack(">B3sI", 0, b"\x00\x00\x00", len(entries)) + body)


def _make_synthetic_mp4(
    width: int,
    height: int,
    *,
    timescale: int = 24000,
    stts_entries: list[tuple[int, int]] | None = None,
    rotation_deg: int = 0,
    version: int = 0,
    include_audio_first: bool = False,
    include_hdlr: bool = True,
) -> bytes:
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isommp41")
    tracks: list[bytes] = []
    if include_audio_first:
        audio_mdia = _box(
            b"mdia",
            _make_mdhd(48000, 48000)
            + _make_hdlr(b"soun")
            + _box(b"minf", _box(b"stbl", _make_stts([(47, 1024)]))),
        )
        tracks.append(_box(b"trak", _make_tkhd(0, 0) + audio_mdia))
    mdia_children = [_make_mdhd(timescale, timescale, version=version)]
    if include_hdlr:
        mdia_children.append(_make_hdlr(b"vide"))
    if stts_entries is not None:
        mdia_children.append(_box(b"minf", _box(b"stbl", _make_stts(stts_entries))))
    tracks.append(
        _box(
            b"trak",
            _make_tkhd(width, height, rotation_deg=rotation_deg, version=version)
            + _box(b"mdia", b"".join(mdia_children)),
        )
    )
    mvhd = _box(b"mvhd", struct.pack(">B3sIIII", 0, b"\x00\x00\x00", 0, 0, 1000, 2000) + b"\x00" * 80)
    moov = _box(b"moov", mvhd + b"".join(tracks))
    return ftyp + moov + _box(b"mdat", b"\x00" * 16)


def _authkey() -> dict:
    return {
        "video_config": {
            "videoHostName": "vod.tiktokv.com",
            "authorization2": {
                "space_name": "vod-sp",
                "access_key_id": "ak",
                "secret_access_key": "sk",
                "session_token": "st",
            },
            "live_photo_authorization2": {
                "space_name": "live-sp",
                "access_key_id": "ak",
                "secret_access_key": "sk",
                "session_token": "st",
            },
        },
        "photo_upload_config": {
            "imageHostName": "imagex.tiktokv.com",
            "authorization2": {
                "space_name": "img-sp",
                "access_key_id": "ak",
                "secret_access_key": "sk",
                "session_token": "st",
            },
        },
    }


class TestApplyCreationSourceOverridesFix(unittest.TestCase):
    def test_video_tracking_events_patched_in_place_without_record_result(self) -> None:
        video_te = build_video_tracking_events(
            content_source="upload",
            music_id="m-123",
            prop_selected_from="prop_tab",
            last_group_id="g-42",
            from_item_id="99",
            follow_up_last_item_id="7",
        )
        original = {"tracking_events": video_te, "video_id": "v1"}
        updated = apply_creation_source_overrides(original, content_source="shoot")

        # Original dict is never mutated.
        self.assertEqual(json.loads(original["tracking_events"])["content_source"], "upload")
        parsed = json.loads(updated["tracking_events"])
        self.assertNotIn("record_result", parsed)
        self.assertEqual(parsed["content_source"], "shoot")
        self.assertEqual(parsed["music_id"], "m-123")
        self.assertEqual(parsed["prop_selected_from"], "prop_tab")
        self.assertEqual(parsed["last_group_id"], "g-42")
        self.assertEqual(parsed["from_item_id"], "99")
        self.assertEqual(parsed["follow_up_last_item_id"], "7")

    def test_explicit_record_result_added_while_preserving_video_keys(self) -> None:
        video_te = build_video_tracking_events(content_source="upload", music_id="m-1")
        updated = apply_creation_source_overrides(
            {"tracking_events": video_te},
            content_source="shoot",
            record_result="video",
        )
        parsed = json.loads(updated["tracking_events"])
        self.assertEqual(parsed["record_result"], "video")
        self.assertEqual(parsed["content_source"], "shoot")
        self.assertEqual(parsed["music_id"], "m-1")
        self.assertEqual(parsed["prop_selected_from"], "")
        self.assertEqual(parsed["last_group_id"], "")

    def test_legacy_photo_tracking_events_preserves_record_result_and_order(self) -> None:
        updated = apply_creation_source_overrides(
            {"tracking_events": build_tracking_events(from_item_id="5")},
            content_source="shoot",
        )
        self.assertEqual(
            updated["tracking_events"],
            '{"record_result":"video","content_source":"shoot","from_item_id":"5","follow_up_last_item_id":""}',
        )

    def test_validation_rejects_blank_content_source_or_record_result_on_video_shape(self) -> None:
        video_te = build_video_tracking_events(content_source="upload", music_id="m-1")
        with self.assertRaises(InvalidRequest):
            apply_creation_source_overrides({"tracking_events": video_te}, content_source="  ")
        with self.assertRaises(InvalidRequest):
            apply_creation_source_overrides({"tracking_events": video_te}, record_result="")


class TestProbeVideoMetadata(unittest.TestCase):
    def test_synthetic_mp4_24fps_60fps_and_file_path(self) -> None:
        mp4_24 = _make_synthetic_mp4(1080, 1920, timescale=24000, stts_entries=[(48, 1000)])
        self.assertEqual(probe_video_metadata(mp4_24), (1080, 1920, "24.00"))

        mp4_60 = _make_synthetic_mp4(
            2160, 3840, timescale=60000, stts_entries=[(120, 1000)], version=1,
        )
        self.assertEqual(probe_video_metadata(mp4_60), (2160, 3840, "60.00"))

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "clip.mp4"
            p.write_bytes(mp4_24)
            self.assertEqual(probe_video_metadata(p), (1080, 1920, "24.00"))
            self.assertEqual(probe_video_metadata(str(p)), (1080, 1920, "24.00"))

    def test_rotation_90_and_270_swaps_dimensions(self) -> None:
        mp4_rot90 = _make_synthetic_mp4(
            1920, 1080, timescale=25000, stts_entries=[(50, 1000)], rotation_deg=90,
        )
        self.assertEqual(probe_video_metadata(mp4_rot90), (1080, 1920, "25.00"))

        mp4_rot270 = _make_synthetic_mp4(
            1920, 1080, timescale=30000, stts_entries=[(90, 1000)], rotation_deg=270,
        )
        self.assertEqual(probe_video_metadata(mp4_rot270), (1080, 1920, "30.00"))

        mp4_rot180 = _make_synthetic_mp4(
            1920, 1080, timescale=24000, stts_entries=[(24, 1000)], rotation_deg=180,
        )
        self.assertEqual(probe_video_metadata(mp4_rot180), (1920, 1080, "24.00"))

    def test_skips_audio_track_and_handles_missing_hdlr(self) -> None:
        mp4_av = _make_synthetic_mp4(
            1080, 1920, timescale=24000, stts_entries=[(48, 1000)], include_audio_first=True,
        )
        self.assertEqual(probe_video_metadata(mp4_av), (1080, 1920, "24.00"))

        mp4_no_hdlr = _make_synthetic_mp4(
            720, 1280, timescale=30000, stts_entries=[(60, 1000)], include_hdlr=False,
        )
        self.assertEqual(probe_video_metadata(mp4_no_hdlr), (720, 1280, "30.00"))

    def test_fallbacks_for_non_mp4_missing_stts_and_missing_file(self) -> None:
        self.assertEqual(probe_video_metadata(b"not-an-mp4"), (1080, 1920, DEFAULT_VIDEO_FILE_FPS))
        self.assertEqual(probe_video_metadata(b""), (1080, 1920, DEFAULT_VIDEO_FILE_FPS))
        self.assertEqual(
            probe_video_metadata("/nonexistent/path/video.mp4"),
            (1080, 1920, DEFAULT_VIDEO_FILE_FPS),
        )
        mp4_no_stts = _make_synthetic_mp4(720, 1280, stts_entries=None)
        self.assertEqual(probe_video_metadata(mp4_no_stts), (720, 1280, DEFAULT_VIDEO_FILE_FPS))


class TestSyncUploadCameraW108(unittest.TestCase):
    def test_signature_parity(self) -> None:
        self.assertEqual(
            inspect.signature(UploadAPI.upload_video),
            inspect.signature(AsyncUploadAPI.upload_video),
        )
        self.assertEqual(
            inspect.signature(UploadAPI.upload_photo),
            inspect.signature(AsyncUploadAPI.upload_photo),
        )

    def test_imagex_x_context_configurable(self) -> None:
        transport = SimpleNamespace(
            device=IOSDevice(region="US"),
            base_url="https://api16-normal-c-useast2a.tiktokv.com",
        )
        auth2 = {"space_name": "sp", "access_key_id": "ak", "secret_access_key": "sk", "session_token": "st"}
        _, headers_default = _build_vod_request_spec(
            transport, "ApplyImageUpload", "GET", auth2,
            service=VOD_SERVICE_IMAGEX, file_type="image",
        )
        self.assertIn("x-context", headers_default)

        _, headers_no_ctx = _build_vod_request_spec(
            transport, "ApplyImageUpload", "GET", auth2,
            service=VOD_SERVICE_IMAGEX, file_type="image",
            include_imagex_context=False,
        )
        self.assertNotIn("x-context", headers_no_ctx)
        self.assertIn("x-tt-store-region", headers_no_ctx)
        self.assertIn("x-tt-store-region-src", headers_no_ctx)

    def test_sync_upload_video_presets_and_probed_metadata(self) -> None:
        captured: list[dict] = []

        class _Transport:
            def __init__(self) -> None:
                self.device = SimpleNamespace(device_id="12345", device_platform="android")
                self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"

            def get(self, path: str, **kw):
                return _authkey()

            def post(self, path: str, **kw):
                captured.append(dict(kw["data"]))
                return {"status_code": 0}

        api = UploadAPI(_Transport())
        mp4_rot = _make_synthetic_mp4(
            1920, 1080, timescale=60000, stts_entries=[(120, 1000)], rotation_deg=90,
        )
        with tempfile.TemporaryDirectory() as td:
            vid_dummy = Path(td) / "dummy.mp4"
            vid_dummy.write_bytes(b"vid")
            vid_real = Path(td) / "rot60.mp4"
            vid_real.write_bytes(mp4_rot)
            with patch.object(api, "_vod_upload_file", return_value=("vid-1", {})):
                with self.assertRaises(InvalidRequest):
                    api.upload_video(str(vid_dummy), title="x", creation_source="bogus")

                # Legacy creation_source=None on non-MP4 stays minimal.
                api.upload_video(str(vid_dummy), title="legacy")
                # Camera / shoot without and with music, using real rotated 60fps MP4.
                api.upload_video(str(vid_real), title="cam", creation_source="camera")
                api.upload_video(str(vid_real), title="shoot", creation_source="shoot", music_id="777")
                # Gallery / upload alias.
                api.upload_video(str(vid_real), title="gal", creation_source="upload")
                # Override precedence on top of camera + probed metadata.
                api.upload_video(
                    str(vid_real),
                    title="ovr",
                    creation_source="camera",
                    creation_source_overrides={
                        "content_source": "custom_src",
                        "extra_fields": {"video_width": 540, "file_fps": "29.97"},
                    },
                )

        legacy, cam, shoot, gal, ovr = captured
        for absent in ("shoot_way", "tracking_events", "original", "beautify_used", "file_fps"):
            self.assertNotIn(absent, legacy)

        self.assertEqual(cam["shoot_way"], "direct_shoot")
        self.assertEqual(cam["original"], 1)
        self.assertEqual(cam["beautify_used"], 1)
        self.assertEqual(cam["all_creation_used_functions"], "beautify_used")
        self.assertEqual(cam["now_media_type"], "video")
        self.assertEqual(cam["aigc_info"], '{"aigc_label_type":0}')
        self.assertEqual(cam["video_width"], 1080)
        self.assertEqual(cam["video_height"], 1920)
        self.assertEqual(cam["file_fps"], "60.00")
        cam_te = json.loads(cam["tracking_events"])
        self.assertEqual(cam_te["content_source"], "shoot")
        self.assertNotIn("record_result", cam_te)

        self.assertEqual(shoot["all_creation_used_functions"], "beautify_used,select_music")
        self.assertEqual(json.loads(shoot["tracking_events"])["music_id"], "777")
        self.assertNotIn("high_quality_upload", shoot["all_creation_used_functions"])

        self.assertEqual(json.loads(gal["tracking_events"])["content_source"], "upload")
        self.assertEqual(gal["original"], 0)
        self.assertEqual(gal["beautify_used"], 0)

        ovr_te = json.loads(ovr["tracking_events"])
        self.assertEqual(ovr_te["content_source"], "custom_src")
        self.assertNotIn("record_result", ovr_te)
        self.assertEqual(ovr["video_width"], 540)
        self.assertEqual(ovr["file_fps"], "29.97")

    def test_sync_upload_photo_shoot_live_photo_is_pgc_and_imagex_context(self) -> None:
        captured_posts: list[dict] = []
        vod_calls: list[dict] = []

        class _Transport:
            def __init__(self) -> None:
                self.device = SimpleNamespace(device_id="12345", device_platform="iphone")
                self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"

            def get(self, path: str, **kw):
                return _authkey()

            def post(self, path: str, **kw):
                captured_posts.append(dict(kw["data"]))
                return {"status_code": 0}

        def _fake_vod(data, auth2, **kw):
            vod_calls.append(dict(kw))
            if kw["service"] == VOD_SERVICE_IMAGEX:
                return "img-uri", {"Width": 1080, "Height": 1920}
            return "motion-vid", {"duration": 1.5}

        api = UploadAPI(_Transport())
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "a.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0a")
            mov = Path(td) / "a.mov"
            mov.write_bytes(b"mov")
            default_lp = LivePhotoSlide(still=str(img), motion=str(mov))
            explicit_lp = LivePhotoSlide(still=str(img), motion=str(mov), original=2)

            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                # shoot preset: no record_result, is_pgc=0 (no music), no x-context, LivePhoto original=1
                api.upload_photo([default_lp], title="s", creation_source="shoot")
                # shoot preset with explicit original=2, music, explicit is_pgc=1, explicit x-context=True
                api.upload_photo(
                    [explicit_lp], title="s2", creation_source="camera",
                    music_id="555", include_imagex_context=True,
                )
                # upload alias: gallery defaults, is_pgc=1, x-context enabled by default
                api.upload_photo([default_lp], title="g", creation_source="upload")
                # gallery with explicit is_pgc=0 and include_imagex_context=False
                api.upload_photo(
                    [str(img)], title="g2", creation_source="gallery",
                    is_pgc=0, include_imagex_context=False,
                )

        p_shoot, p_cam_music, p_upload, p_gal_ovr = captured_posts
        te_shoot = json.loads(p_shoot["tracking_events"])
        self.assertEqual(
            te_shoot,
            {
                "content_source": "shoot",
                "music_id": "",
                "prop_selected_from": "",
                "last_group_id": "",
                "from_item_id": "-1",
                "follow_up_last_item_id": "",
            },
        )
        self.assertNotIn("record_result", te_shoot)
        self.assertEqual(p_shoot["is_pgc"], 0)
        self.assertEqual(p_shoot["original"], 1)
        self.assertEqual(p_shoot["beautify_used"], 1)
        self.assertEqual(p_shoot["now_media_type"], "photo")
        self.assertEqual(p_shoot["all_creation_used_functions"], "beautify_used")
        self.assertEqual(p_shoot["countdown_list"], "[0]")
        self.assertEqual(p_shoot["aigc_info"], '{"aigc_label_type":0}')
        self.assertEqual(
            json.loads(p_shoot["image_post_info"])["images"][0]["live_photo"]["original"],
            LIVE_PHOTO_ORIGINAL_SHOOT,
        )

        self.assertEqual(p_cam_music["is_pgc"], 1)
        self.assertEqual(p_cam_music["all_creation_used_functions"], "beautify_used,select_music")
        self.assertEqual(json.loads(p_cam_music["tracking_events"])["music_id"], "555")
        self.assertEqual(
            json.loads(p_cam_music["image_post_info"])["images"][0]["live_photo"]["original"],
            2,
        )

        self.assertEqual(p_upload["is_pgc"], 1)
        self.assertEqual(p_upload["now_media_type"], "post")
        self.assertEqual(
            json.loads(p_upload["image_post_info"])["images"][0]["live_photo"]["original"],
            LIVE_PHOTO_ORIGINAL_UPLOAD,
        )
        self.assertEqual(p_gal_ovr["is_pgc"], 0)

        imagex_calls = [c for c in vod_calls if c["service"] == VOD_SERVICE_IMAGEX]
        self.assertIs(imagex_calls[0].get("include_imagex_context"), False)
        self.assertNotIn("include_imagex_context", imagex_calls[1])
        self.assertNotIn("include_imagex_context", imagex_calls[2])
        self.assertIs(imagex_calls[3].get("include_imagex_context"), False)


class TestAsyncUploadCameraW108(unittest.IsolatedAsyncioTestCase):
    async def test_async_upload_video_and_photo_w108(self) -> None:
        captured: list[dict] = []
        vod_calls: list[dict] = []

        class _Transport:
            def __init__(self) -> None:
                self.device = SimpleNamespace(device_id="12345", device_platform="iphone")
                self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"

            async def get(self, path: str, **kw):
                return _authkey()

            async def post(self, path: str, **kw):
                captured.append(dict(kw["data"]))
                return {"status_code": 0}

        async def _fake_vod(data, auth2, **kw):
            vod_calls.append(dict(kw))
            if kw["service"] == VOD_SERVICE_IMAGEX:
                return "img-uri", {"Width": 1080, "Height": 1920}
            return "vid-1", {}

        api = AsyncUploadAPI(_Transport())
        mp4 = _make_synthetic_mp4(2160, 3840, timescale=24000, stts_entries=[(72, 1000)])
        with tempfile.TemporaryDirectory() as td:
            vid = Path(td) / "v.mp4"
            vid.write_bytes(mp4)
            img = Path(td) / "p.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0p")
            mov = Path(td) / "p.mov"
            mov.write_bytes(mp4)
            lp = LivePhotoSlide(still=str(img), motion=str(mov))
            with patch.object(api, "_vod_upload_file", new=AsyncMock(side_effect=_fake_vod)):
                await api.upload_video(str(vid), title="av", creation_source="camera")
                await api.upload_photo([lp], title="ap", creation_source="shoot")

        video_post, photo_post = captured
        self.assertEqual(video_post["video_width"], 2160)
        self.assertEqual(video_post["video_height"], 3840)
        self.assertEqual(video_post["file_fps"], "24.00")
        self.assertEqual(video_post["all_creation_used_functions"], "beautify_used")
        self.assertEqual(video_post["original"], 1)
        self.assertEqual(video_post["beautify_used"], 1)
        self.assertNotIn("record_result", json.loads(video_post["tracking_events"]))

        self.assertEqual(photo_post["is_pgc"], 0)
        self.assertEqual(photo_post["now_media_type"], "photo")
        self.assertNotIn("record_result", json.loads(photo_post["tracking_events"]))
        self.assertEqual(
            json.loads(photo_post["image_post_info"])["images"][0]["live_photo"]["original"],
            LIVE_PHOTO_ORIGINAL_SHOOT,
        )
        imagex_calls = [c for c in vod_calls if c["service"] == VOD_SERVICE_IMAGEX]
        self.assertIs(imagex_calls[0].get("include_imagex_context"), False)


if __name__ == "__main__":
    unittest.main()
