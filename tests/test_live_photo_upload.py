"""Offline unit tests for iOS Live Photo carousel uploads and CREATE_PHOTO routing."""
from __future__ import annotations

import json
import plistlib
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tiktokflow.android.device import Device
from tiktokflow.api import (
    CREATE_PHOTO,
    LIVE_PHOTO_ORIGINAL_UPLOAD,
    LIVE_PHOTO_TYPE_LIVE,
    LIVE_PHOTO_TYPE_LOOP,
    AsyncUploadAPI,
    LivePhotoSlide,
    UploadAPI,
    inspect_live_photo_aweme,
    parse_pvt_bundle,
    verify_live_photo_slide,
)
from tiktokflow.api.upload import (
    CREATE_AWEME,
    VOD_SERVICE_IMAGEX,
    VOD_SERVICE_VOD,
    _authkey_live_photo_credentials,
    _extract_iso_bmff_duration_seconds,
    _is_heic_bytes,
    _photo_create_endpoint,
)
from tiktokflow.errors import InvalidRequest
from tiktokflow.ios.device import IOSDevice

ROOT = Path(__file__).resolve().parents[1]


def _make_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _make_synthetic_mov(*, duration_sec: float = 2.5, timescale: int = 600, version: int = 0) -> bytes:
    ftyp = _make_box(b"ftyp", b"qt  \x00\x00\x00\x00qt  ")
    if version == 0:
        dur_units = int(round(duration_sec * timescale))
        mvhd_payload = struct.pack(">B3sIIII", 0, b"\x00\x00\x00", 0, 0, timescale, dur_units) + bytes(80)
    elif version == 1:
        dur_units = int(round(duration_sec * timescale))
        mvhd_payload = struct.pack(">B3sQQIQ", 1, b"\x00\x00\x00", 0, 0, timescale, dur_units) + bytes(80)
    else:
        raise ValueError(version)
    moov = _make_box(b"moov", _make_box(b"mvhd", mvhd_payload))
    return ftyp + moov


def _make_fake_heic() -> bytes:
    return _make_box(b"ftyp", b"heic\x00\x00\x00\x00mif1heic") + b"\x00" * 16


def _make_pvt(root: Path, *, still_name: str = "frame.heic", motion_name: str = "frame.mov", duration_sec: float = 2.4) -> Path:
    pvt = root / "clip.pvt"
    pvt.mkdir()
    if still_name:
        still_bytes = _make_fake_heic() if still_name.endswith(".heic") else b"\xff\xd8\xff\xe0static"
        (pvt / still_name).write_bytes(still_bytes)
    if motion_name:
        (pvt / motion_name).write_bytes(_make_synthetic_mov(duration_sec=duration_sec))
    plist_data = {"PFVideoComplementMetadataVersionKey": "1", "AssetIdentifier": "TEST-UUID-1234"}
    (pvt / "metadata.plist").write_bytes(plistlib.dumps(plist_data))
    return pvt


def _authkey_with_live_photo(*, include_live_auth: bool = True) -> dict:
    video_cfg: dict = {
        "videoHostName": "vod-eu.tiktokv.com",
        "uploadRegion": "DE",
        "authorization2": {
            "space_name": "regular-vod",
            "access_key_id": "ak-regular",
            "secret_access_key": "sk-regular",
            "session_token": "st-regular",
        },
    }
    if include_live_auth:
        video_cfg["live_photo_authorization2"] = {
            "space_name": "live-photo-vod",
            "access_key_id": "ak-live",
            "secret_access_key": "sk-live",
            "session_token": "st-live",
        }
    return {
        "video_config": video_cfg,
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


class _SyncFakeTransport:
    def __init__(self, device, creds_fn):
        self.device = device
        self._creds_fn = creds_fn
        self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"
        self.calls: list[tuple[str, str, dict]] = []
        self._auth_n = 0

    def get(self, path: str, **kw):
        self.calls.append(("GET", path, kw))
        self._auth_n += 1
        return self._creds_fn(self._auth_n)

    def post(self, path: str, **kw):
        self.calls.append(("POST", path, kw))
        return {"status_code": 0, "aweme_id": "7700000000000000001"}


class _AsyncFakeTransport:
    def __init__(self, device, creds_fn):
        self.device = device
        self._creds_fn = creds_fn
        self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"
        self.calls: list[tuple[str, str, dict]] = []
        self._auth_n = 0

    async def get(self, path: str, **kw):
        self.calls.append(("GET", path, kw))
        self._auth_n += 1
        return self._creds_fn(self._auth_n)

    async def post(self, path: str, **kw):
        self.calls.append(("POST", path, kw))
        return {"status_code": 0, "aweme_id": "7700000000000000002"}


class TestLivePhotoHelpers(unittest.TestCase):
    def test_create_photo_endpoint_routing(self) -> None:
        self.assertEqual(CREATE_PHOTO, "/aweme/v1/create/photo/")
        self.assertNotEqual(CREATE_PHOTO, CREATE_AWEME)
        self.assertEqual(_photo_create_endpoint(IOSDevice(region="DE")), CREATE_PHOTO)
        self.assertEqual(_photo_create_endpoint(Device(region="US")), CREATE_AWEME)
        self.assertEqual(
            _photo_create_endpoint(IOSDevice(region="DE"), "/custom/create/"),
            "/custom/create/",
        )

    def test_iso_bmff_duration_v0_and_v1(self) -> None:
        self.assertAlmostEqual(_extract_iso_bmff_duration_seconds(_make_synthetic_mov(duration_sec=2.5, version=0)), 2.5, places=3)
        self.assertAlmostEqual(_extract_iso_bmff_duration_seconds(_make_synthetic_mov(duration_sec=3.125, version=1)), 3.125, places=3)
        self.assertEqual(_extract_iso_bmff_duration_seconds(b"not-a-mov"), 0.0)

    def test_heic_detection(self) -> None:
        self.assertTrue(_is_heic_bytes(_make_fake_heic()))
        self.assertFalse(_is_heic_bytes(b"\xff\xd8\xff\xe0jpeg"))
        self.assertFalse(_is_heic_bytes(b""))

    def test_authkey_live_photo_credentials_prefers_live_photo_auth2(self) -> None:
        auth2, host = _authkey_live_photo_credentials(_authkey_with_live_photo(include_live_auth=True))
        self.assertEqual(auth2["space_name"], "live-photo-vod")
        self.assertEqual(host, "vod-eu.tiktokv.com")

        fallback_auth2, fallback_host = _authkey_live_photo_credentials(_authkey_with_live_photo(include_live_auth=False))
        self.assertEqual(fallback_auth2["space_name"], "regular-vod")
        self.assertEqual(fallback_host, "vod-eu.tiktokv.com")

    def test_parse_pvt_bundle_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pvt = _make_pvt(root)
            slide = parse_pvt_bundle(pvt, live_photo_type=LIVE_PHOTO_TYPE_LOOP, alt_text="live alt")
            self.assertEqual(Path(slide.still).name, "frame.heic")
            self.assertEqual(Path(slide.motion).name, "frame.mov")
            self.assertEqual(slide.live_photo_type, LIVE_PHOTO_TYPE_LOOP)
            self.assertEqual(slide.original, LIVE_PHOTO_ORIGINAL_UPLOAD)
            self.assertEqual(slide.alt_text, "live alt")
            self.assertEqual(slide.metadata["AssetIdentifier"], "TEST-UUID-1234")

            missing_motion = _make_pvt(root / "nm", motion_name="") if False else (root / "no_motion")
            missing_motion.mkdir()
            (missing_motion / "frame.heic").write_bytes(_make_fake_heic())
            with self.assertRaises(InvalidRequest):
                parse_pvt_bundle(missing_motion)

            missing_still = root / "no_still"
            missing_still.mkdir()
            (missing_still / "frame.mov").write_bytes(_make_synthetic_mov())
            with self.assertRaises(InvalidRequest):
                parse_pvt_bundle(missing_still)

            with self.assertRaises(InvalidRequest):
                LivePhotoSlide.from_pvt(root / "does_not_exist.pvt")

    def test_verify_live_photo_slide(self) -> None:
        aweme_payload = {
            "aweme_detail": {
                "image_post_info": {
                    "images": [
                        {"uri": "tos-0"},
                        {"uri": "tos-1"},
                        {
                            "uri": "tos-2",
                            "live_photo_info": {
                                "is_live_photo": True,
                                "live_photo_type": 1,
                                "live_photo_vid": "v12345",
                                "live_photo": {"play_addr": {"url_list": ["https://cdn.example/live.mp4"]}},
                            },
                        },
                    ],
                }
            }
        }
        slides = inspect_live_photo_aweme(aweme_payload)
        self.assertEqual(len(slides), 3)
        ok_static, _ = verify_live_photo_slide(aweme_payload, slide_index=0)
        self.assertFalse(ok_static)
        ok_live, info = verify_live_photo_slide(aweme_payload, slide_index=2)
        self.assertTrue(ok_live)
        self.assertEqual(info["video_id"], "v12345")
        self.assertEqual(info["live_photo_type"], 1)
        self.assertEqual(info["motion_url_count"], 1)
        ok_oob, oob_info = verify_live_photo_slide(aweme_payload, slide_index=5)
        self.assertFalse(ok_oob)
        self.assertEqual(oob_info["error"], "slide_index_out_of_range")


class TestSyncLivePhotoUpload(unittest.TestCase):
    def test_mixed_carousel_2_static_plus_pvt_uses_create_photo_and_preserves_music(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            s1 = root / "s1.jpg"
            s2 = root / "s2.jpg"
            s1.write_bytes(b"\xff\xd8\xff\xe0slide1")
            s2.write_bytes(b"\xff\xd8\xff\xe0slide2")
            pvt = _make_pvt(root, still_name="s3.jpg", duration_sec=2.75)

            t = _SyncFakeTransport(IOSDevice(region="DE", app_version="48.2.0"), lambda _n: _authkey_with_live_photo())
            api = UploadAPI(t)
            vod_calls: list[dict] = []

            def _fake_vod(data, auth2, **kw):
                vod_calls.append({"auth_space": auth2["space_name"], "service": kw["service"], "file_type": kw["file_type"], "prefer_lp": kw.get("prefer_live_photo", False)})
                if kw["service"] == VOD_SERVICE_VOD:
                    return "vid-live-3", {}
                return f"tos-img-{len(vod_calls)}", {"ImageWidth": 1080, "ImageHeight": 1440}

            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                res = api.upload_photo(
                    [str(s1), str(s2), str(pvt)],
                    title="mixed carousel",
                    hashtags=["livephoto"],
                    music_id="7123456789",
                    privacy=1,
                    cover_index=0,
                    max_workers=1,
                )

            self.assertEqual(res["status_code"], 0)
            posts = [c for c in t.calls if c[0] == "POST"]
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0][1], CREATE_PHOTO)
            data = posts[0][2]["data"]
            self.assertEqual(data["music_id"], "7123456789")
            self.assertEqual(data["music_volume"], 50)
            self.assertEqual(data["image_cnt"], 3)
            self.assertEqual(data["pic_cnt"], 3)
            self.assertEqual(data["aweme_type"], 150)

            ipc = json.loads(data["image_post_content"])
            self.assertEqual(json.loads(data["image_post_info"]), ipc)
            self.assertNotIn("live_photo", ipc["images"][0])
            self.assertNotIn("live_photo", ipc["images"][1])
            self.assertEqual(
                ipc["images"][2]["live_photo"],
                {"video_id": "vid-live-3", "duration": 2.75, "original": 0, "live_photo_type": 1},
            )
            self.assertNotIn("live_photo", ipc["cover"])

            vod_video_calls = [c for c in vod_calls if c["service"] == VOD_SERVICE_VOD]
            self.assertEqual(len(vod_video_calls), 1)
            self.assertEqual(vod_video_calls[0]["auth_space"], "live-photo-vod")
            self.assertTrue(vod_video_calls[0]["prefer_lp"])

    def test_pair_tuple_and_cover_live_photo_omits_type_on_cover(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            still = root / "still.jpg"
            motion = root / "motion.mov"
            still.write_bytes(b"\xff\xd8\xff\xe0still")
            motion.write_bytes(_make_synthetic_mov(duration_sec=1.5))

            t = _SyncFakeTransport(
                IOSDevice(region="DE"),
                lambda _n: _authkey_with_live_photo(include_live_auth=False),
            )
            api = UploadAPI(t)
            used_spaces: list[str] = []

            def _fake_vod(data, auth2, **kw):
                used_spaces.append(auth2["space_name"])
                if kw["service"] == VOD_SERVICE_VOD:
                    return "vid-cover", {"VideoMeta": {"Duration": 1.8}}
                return "tos-cover", {"Width": 1080, "Height": 1920}

            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                api.upload_photo([(str(still), str(motion))], title="cover lp", cover_index=0, max_workers=1)

            data = [c for c in t.calls if c[0] == "POST"][0][2]["data"]
            ipc = json.loads(data["image_post_content"])
            self.assertEqual(ipc["images"][0]["live_photo"]["live_photo_type"], 1)
            self.assertEqual(ipc["images"][0]["live_photo"]["duration"], 1.8)
            self.assertNotIn("live_photo_type", ipc["cover"]["live_photo"])
            self.assertEqual(ipc["cover"]["live_photo"]["video_id"], "vid-cover")
            self.assertEqual(used_spaces, ["img-space", "regular-vod"])

    def test_stale_authkey_retry_keeps_live_photo_auth2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            still = root / "still.jpg"
            motion = root / "motion.mov"
            still.write_bytes(b"\xff\xd8\xff\xe0still")
            motion.write_bytes(_make_synthetic_mov(duration_sec=2.0))

            creds_n = 0

            def _creds(_n: int) -> dict:
                nonlocal creds_n
                creds_n += 1
                b = _authkey_with_live_photo(include_live_auth=True)
                b["video_config"]["live_photo_authorization2"]["access_key_id"] = f"ak-live-{creds_n}"
                b["video_config"]["authorization2"]["access_key_id"] = f"ak-reg-{creds_n}"
                return b

            t = _SyncFakeTransport(IOSDevice(region="DE"), _creds)
            api = UploadAPI(t)
            apply_aks: list[str] = []

            def _fake_vod_call(action, method, auth2, **kw):
                if action == "ApplyUploadInner":
                    apply_aks.append(auth2["access_key_id"])
                    if len(apply_aks) == 1:
                        raise InvalidRequest("CheckAuthenticationError", code="100029")
                    return {
                        "Result": {
                            "InnerUploadAddress": {
                                "UploadNodes": [{
                                    "UploadHost": "tos-eu.tiktokv.com",
                                    "SessionKey": "sk-1",
                                    "StoreInfos": [{"StoreUri": "tos/v1", "Auth": "a1"}],
                                }]
                            }
                        }
                    }
                if action == "CommitUploadInner":
                    return {"Result": {"Results": [{"Vid": "vid-retried", "VideoMeta": {"Duration": 2.1}}]}}
                if action == "ApplyImageUpload":
                    return {
                        "Result": {
                            "UploadAddress": {
                                "UploadHost": "tos-img.tiktokv.com",
                                "SessionKey": "sk-img",
                                "StoreInfos": [{"StoreUri": "tos/i1", "Auth": "ai1"}],
                            }
                        }
                    }
                return {"Result": {"Results": [{"Uri": "uri-1", "ImageMeta": {"Width": 1080, "Height": 1920}}]}}

            with patch.object(api, "_vod_call", side_effect=_fake_vod_call), patch.object(api, "_put_object"):
                api.upload_photo([(str(still), str(motion))], title="retry lp", max_workers=1)

            self.assertEqual(apply_aks, ["ak-live-1", "ak-live-2"])

    def test_static_upload_photo_unchanged_no_live_photo_or_vod(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "plain.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0plain")
            t = _SyncFakeTransport(IOSDevice(region="DE"), lambda _n: _authkey_with_live_photo())
            api = UploadAPI(t)
            services: list[str] = []

            def _fake_vod(data, auth2, **kw):
                services.append(kw["service"])
                return "uri-plain", {"ImageWidth": 1080, "ImageHeight": 1920}

            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                api.upload_photo([str(img)], title="plain", max_workers=1)

            self.assertEqual(services, [VOD_SERVICE_IMAGEX])
            post_ep, post_kw = [(c[1], c[2]) for c in t.calls if c[0] == "POST"][0]
            self.assertEqual(post_ep, CREATE_PHOTO)
            ipc = json.loads(post_kw["data"]["image_post_content"])
            self.assertNotIn("live_photo", ipc["images"][0])


class TestAsyncLivePhotoUpload(unittest.IsolatedAsyncioTestCase):
    async def test_async_mixed_carousel_and_endpoint_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            s1 = root / "s1.jpg"
            s2 = root / "s2.jpg"
            s1.write_bytes(b"\xff\xd8\xff\xe0s1")
            s2.write_bytes(b"\xff\xd8\xff\xe0s2")
            still3 = root / "s3.jpg"
            mov3 = root / "s3.mov"
            still3.write_bytes(b"\xff\xd8\xff\xe0s3")
            mov3.write_bytes(_make_synthetic_mov(duration_sec=2.25))

            t = _AsyncFakeTransport(IOSDevice(region="DE"), lambda _n: _authkey_with_live_photo())
            api = AsyncUploadAPI(t)

            async def _fake_vod(data, auth2, **kw):
                if kw["service"] == VOD_SERVICE_VOD:
                    return "vid-async-lp", {}
                return "tos-async-img", {"ImageWidth": 1080, "ImageHeight": 1920}

            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                await api.upload_photo(
                    [
                        str(s1),
                        str(s2),
                        {"still": str(still3), "motion": str(mov3), "alt_text": "motion slide"},
                    ],
                    title="async mixed",
                    music_id="999888",
                    max_workers=2,
                )

            post_ep, post_kw = [(c[1], c[2]) for c in t.calls if c[0] == "POST"][0]
            self.assertEqual(post_ep, CREATE_PHOTO)
            ipc = json.loads(post_kw["data"]["image_post_content"])
            self.assertNotIn("live_photo", ipc["images"][0])
            self.assertNotIn("live_photo", ipc["images"][1])
            self.assertEqual(ipc["images"][2]["alternate_text"], "motion slide")
            self.assertEqual(
                ipc["images"][2]["live_photo"],
                {"video_id": "vid-async-lp", "duration": 2.25, "original": 0, "live_photo_type": 1},
            )
            self.assertEqual(post_kw["data"]["music_id"], "999888")

    def test_example_dry_run_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            s1 = root / "s1.jpg"
            s2 = root / "s2.jpg"
            s1.write_bytes(b"\xff\xd8\xff\xe0s1")
            s2.write_bytes(b"\xff\xd8\xff\xe0s2")
            pvt = _make_pvt(root, still_name="s3.jpg", duration_sec=2.5)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "examples" / "ios_live_photo_carousel.py"),
                    "--static", str(s1),
                    "--static", str(s2),
                    "--live-pvt", str(pvt),
                    "--title", "Demo",
                    "--music-id", "7123456789",
                    "--dry-run",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["dry_run"])
            self.assertEqual(payload["endpoint"], CREATE_PHOTO)
            self.assertFalse(payload["requires_enroll"])
            self.assertFalse(payload["requires_device_guard"])
            self.assertEqual(payload["slide_count"], 3)
            self.assertEqual(payload["verify_slide_index"], 2)
            self.assertEqual(payload["music_id"], "7123456789")
            self.assertEqual(payload["slides"][2]["kind"], "live_photo")


if __name__ == "__main__":
    unittest.main()
