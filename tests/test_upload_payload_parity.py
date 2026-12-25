"""Payload parity tests for sync/async video and photo-carousel publication."""
from __future__ import annotations

import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

from tiktokflow.android.device import Device
from tiktokflow.api.async_endpoints import AsyncUploadAPI
from tiktokflow.api.upload import (
    CREATE_AWEME,
    CREATE_PHOTO,
    UPLOAD_AUTHKEY,
    VOD_SERVICE_IMAGEX,
    VOD_SERVICE_VOD,
    UploadAPI,
    _authkey_credentials,
    _authkey_upload_region,
    _build_image_item,
    _build_photo_create_params,
    _build_upload_candidates,
    _build_video_create_params,
    _build_vod_request_spec,
    _cover_tsp_seconds,
    _extract_dimensions,
    _normalize_music_id,
    _parse_put_object_response,
    _resolve_privacy,
    build_video_tracking_events,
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
                    expected_ep = CREATE_PHOTO if dev_cls is IOSDevice else CREATE_AWEME
                    post_kw = _post_call(t, expected_ep)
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
                    expected_ep = CREATE_PHOTO if dev_cls is IOSDevice else CREATE_AWEME
                    post_kw = _post_call(t, expected_ep)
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


    async def test_async_video_parity_and_gzip_options(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]
            dev = IOSDevice(region="US")
            t = _AsyncTransport(dev)
            api = AsyncUploadAPI(t)
            with patch.object(
                api, "_vod_upload_file",
                new=AsyncMock(return_value=("vid-async-parity", {"width": 720, "height": 1280, "duration": 2.0})),
            ):
                res = await api.upload_video(
                    video, title="async parity", video_parity=True,
                    gzip_body=True, video_cover_uri="cover-async",
                )
            self.assertEqual(res["status_code"], 0)
            post_kw = _post_call(t, CREATE_AWEME)
            self.assertTrue(post_kw["write"])
            self.assertTrue(post_kw["full_sign"])
            self.assertTrue(post_kw["gzip_body"])
            data = post_kw["data"]
            self.assertTrue(data["creation_id"].startswith(str(dev.device_id)))
            self.assertEqual(data["duration"], "2.000")
            self.assertEqual(data["video_cover_uri"], "cover-async")
            self.assertEqual(data["shoot_way"], "direct_shoot")
            self.assertEqual(data["video_cnt"], 1)
            self.assertEqual(json.loads(data["tracking_events"]), json.loads(build_video_tracking_events()))


def _authkey_bundle(
    *,
    video_host: str = "",
    image_host: str = "",
    access_key: str = "ak",
    space: str = "sp",
) -> dict:
    auth2 = {
        "space_name": space,
        "access_key_id": access_key,
        "secret_access_key": "sk",
        "session_token": "st",
    }
    return {
        "video_config": {"videoHostName": video_host, "authorization2": dict(auth2)},
        "img_config": {"imageHostName": image_host, "authorization2": dict(auth2)},
        "photo_upload_config": {"authorization2": dict(auth2)},
    }


def _upload_node(host: str = "up.tiktokv.com", uri: str = "tos/obj", key: str = "sess") -> dict:
    return {
        "Result": {
            "InnerUploadAddress": {
                "UploadNodes": [{
                    "UploadHost": host,
                    "SessionKey": key,
                    "StoreInfos": [{"StoreUri": uri, "Auth": "tos-auth"}],
                }]
            }
        }
    }


def _commit_response(vid: str = "", uri: str = "") -> dict:
    return {
        "Result": {
            "Results": [{
                "Vid": vid,
                "VideoMeta": {"Width": 1080, "Height": 1920, "Uri": uri},
            }]
        }
    }


class _VodTransport:
    """Scripted sync transport: authkey GET, VOD requests, create POST."""

    def __init__(self, device, *, authkey, request_handler):
        self.device = device
        self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"
        self._authkey = authkey
        self._request_handler = request_handler
        self.authkey_calls = 0
        self.requests: list[str] = []

    def get(self, path: str, **kw):
        self.assert_authkey(path)
        self.authkey_calls += 1
        return self._authkey(self.authkey_calls)

    def post(self, path: str, **kw):
        return {"status_code": 0, "aweme_id": "42", "posted": kw.get("data")}

    def request(self, method: str, url: str, **kw):
        self.requests.append(url)
        return self._request_handler(method, url, kw)

    @staticmethod
    def assert_authkey(path: str) -> None:
        if path != UPLOAD_AUTHKEY:
            raise AssertionError(f"unexpected GET {path}")


class _AsyncVodTransport(_VodTransport):
    async def get(self, path: str, **kw):
        return super().get(path, **kw)

    async def post(self, path: str, **kw):
        return super().post(path, **kw)

    async def request(self, method: str, url: str, **kw):
        self.requests.append(url)
        return await self._request_handler(method, url, kw)


def _stale_authkey_error(access_key: str = "ak-1") -> dict:
    return {
        "ResponseMetadata": {
            "Error": {
                "Code": "CheckAuthenticationError",
                "Message": f"accessKey {access_key} can not be found",
                "CodeN": 100029,
            }
        }
    }


class TestAuthkeyHostAndRetry(unittest.TestCase):
    def test_authkey_credentials_pick_region_hosts(self) -> None:
        creds = _authkey_bundle(video_host="vod-eu.tiktokv.com", image_host="img-eu.tiktokv.com")
        self.assertEqual(_authkey_credentials(creds, service=VOD_SERVICE_VOD)[1], "vod-eu.tiktokv.com")
        self.assertEqual(_authkey_credentials(creds, service=VOD_SERVICE_IMAGEX)[1], "img-eu.tiktokv.com")
        self.assertEqual(_authkey_credentials({}, service=VOD_SERVICE_VOD), ({}, ""))
        self.assertEqual(_authkey_credentials({}, service=VOD_SERVICE_IMAGEX), ({}, ""))
        # a full URL or host:port in the authkey field is reduced to its hostname
        url_creds = _authkey_bundle(video_host="https://vod-eu.tiktokv.com/base")
        self.assertEqual(_authkey_credentials(url_creds, service=VOD_SERVICE_VOD)[1], "vod-eu.tiktokv.com")
        port_creds = _authkey_bundle(video_host="vod-eu.tiktokv.com:443")
        self.assertEqual(_authkey_credentials(port_creds, service=VOD_SERVICE_VOD)[1], "vod-eu.tiktokv.com")

    def test_sigv4_host_comes_from_authkey_not_transport(self) -> None:
        transport = SimpleNamespace(
            device=IOSDevice(region="DE"),
            base_url="https://api16-normal-c-useast2a.tiktokv.com",
        )
        auth2 = {"space_name": "sp", "access_key_id": "ak", "secret_access_key": "sk", "session_token": "st"}
        signed_hosts: list[str] = []
        from tiktokflow.api import upload as upload_module

        real_sign = upload_module._sigv4_sign

        def _capture(method, host, path, query, body, *args):
            signed_hosts.append(host)
            return real_sign(method, host, path, query, body, *args)

        with patch("tiktokflow.api.upload._sigv4_sign", side_effect=_capture):
            eu_url, _ = _build_vod_request_spec(
                transport, "ApplyUploadInner", "GET", auth2,
                service=VOD_SERVICE_VOD, file_type="video", host="vod-eu.tiktokv.com",
            )
            default_url, _ = _build_vod_request_spec(
                transport, "ApplyUploadInner", "GET", auth2,
                service=VOD_SERVICE_VOD, file_type="video",
            )
        self.assertEqual(urlparse(eu_url).hostname, "vod-eu.tiktokv.com")
        self.assertEqual(urlparse(default_url).hostname, "api16-normal-c-useast2a.tiktokv.com")
        self.assertEqual(signed_hosts, ["vod-eu.tiktokv.com", "api16-normal-c-useast2a.tiktokv.com"])

    def test_upload_video_uses_authkey_host_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]

            def _request(method, url, kw):
                if "Action=ApplyUploadInner" in url:
                    return _upload_node()
                if "/upload/v1/tos/obj" in url:
                    return {"code": 2000}
                if "Action=CommitUploadInner" in url:
                    return _commit_response("vid-eu")
                raise AssertionError(f"unexpected {method} {url}")

            t = _VodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: _authkey_bundle(video_host="vod-eu.tiktokv.com"),
                request_handler=_request,
            )
            res = UploadAPI(t).upload_video(video, title="eu")
            self.assertEqual(res["status_code"], 0)
            apply_url = next(u for u in t.requests if "Action=ApplyUploadInner" in u)
            commit_url = next(u for u in t.requests if "Action=CommitUploadInner" in u)
            self.assertTrue(apply_url.startswith("https://vod-eu.tiktokv.com/top/v1?"))
            self.assertTrue(commit_url.startswith("https://vod-eu.tiktokv.com/top/v1?"))
            self.assertTrue(any(u.startswith("https://up.tiktokv.com/upload/v1/tos/obj") for u in t.requests))

    def test_upload_photo_uses_img_host_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            image = _write_media(td, ["img-0.jpg"])[0]

            def _request(method, url, kw):
                if "Action=ApplyImageUpload" in url:
                    return _upload_node(uri="tos/img", key="sess-img")
                if "/upload/v1/tos/img" in url:
                    return {"code": 2000}
                if "Action=CommitImageUpload" in url:
                    return _commit_response(uri="tos://img")
                raise AssertionError(f"unexpected {method} {url}")

            t = _VodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: _authkey_bundle(image_host="img-eu.tiktokv.com"),
                request_handler=_request,
            )
            res = UploadAPI(t).upload_photo([image], title="eu", max_workers=1)
            self.assertEqual(res["status_code"], 0)
            apply_url = next(u for u in t.requests if "Action=ApplyImageUpload" in u)
            self.assertEqual(urlparse(apply_url).hostname, "img-eu.tiktokv.com")
            self.assertEqual(t.authkey_calls, 1)

    def test_apply_retries_once_with_fresh_authkey_on_100029(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]
            apply_calls = 0
            apply_auth: list[str] = []

            def _request(method, url, kw):
                nonlocal apply_calls
                if "Action=ApplyUploadInner" in url:
                    apply_calls += 1
                    apply_auth.append(kw["headers"]["Authorization"])
                    if apply_calls == 1:
                        return _stale_authkey_error("ak-1")
                    return _upload_node()
                if "/upload/v1/tos/obj" in url:
                    return {"code": 2000}
                if "Action=CommitUploadInner" in url:
                    return _commit_response("vid-retry")
                raise AssertionError(f"unexpected {method} {url}")

            t = _VodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: _authkey_bundle(
                    video_host="vod-eu.tiktokv.com", access_key=f"ak-{n}",
                ),
                request_handler=_request,
            )
            res = UploadAPI(t).upload_video(video, title="retry")
            self.assertEqual(res["status_code"], 0)
            self.assertEqual(t.authkey_calls, 2)
            self.assertEqual(apply_calls, 2)
            self.assertIn("Credential=ak-1/", apply_auth[0])
            self.assertIn("Credential=ak-2/", apply_auth[1])

    def test_apply_does_not_retry_on_unrelated_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]

            def _request(method, url, kw):
                if "Action=ApplyUploadInner" in url:
                    return {"ResponseMetadata": {"Error": {
                        "Code": "InvalidArgument", "Message": "bad space", "CodeN": 100001,
                    }}}
                raise AssertionError(f"unexpected {method} {url}")

            t = _VodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: _authkey_bundle(video_host="vod-eu.tiktokv.com"),
                request_handler=_request,
            )
            with self.assertRaises(InvalidRequest):
                UploadAPI(t).upload_video(video, title="fail")
            self.assertEqual(t.authkey_calls, 1)

    def test_music_id_is_normalized(self) -> None:
        for value in (None, "None", "null", "NONE", " none ", "", "0", False):
            with self.subTest(value=value):
                self.assertEqual(_normalize_music_id(value), "")
        self.assertEqual(_normalize_music_id(" 123 "), "123")
        video = _build_video_create_params("vid", {}, title="t", music_id=None)
        self.assertNotIn("music_id", video)
        photo = _build_photo_create_params(
            SimpleNamespace(device_id="1", device_platform="android"),
            [{"width_px": 1, "height_px": 2, "uri": "u", "alternate_text": "", "subscription_info": {"is_preview": False}}],
            title="t",
            music_id="None",
        )
        self.assertEqual(photo["music_id"], "")


def _video_not_found_error() -> dict:
    return {
        "ResponseMetadata": {
            "Error": {
                "Code": "",
                "Message": "video not found",
                "CodeN": 30413,
            }
        }
    }


def _eu_two_cluster_nodes() -> dict:
    return {
        "Result": {
            "InnerUploadAddress": {
                "UploadNodes": [
                    {
                        "Cluster": "lhr4a",
                        "UploadHost": "tos-quic-lhr4a.tiktokcdn-eu.com",
                        "SessionKey": "sess-lhr4a",
                        "StoreInfos": [{"StoreUri": "tos-lhr/obj", "Auth": "auth-lhr"}],
                    },
                    {
                        "Cluster": "fra4a",
                        "UploadHost": "tos-quic-fra4a.tiktokcdn-eu.com",
                        "SessionKey": "sess-fra4a",
                        "StoreInfos": [{"StoreUri": "tos-fra/obj", "Auth": "auth-fra"}],
                    },
                ]
            }
        }
    }


class TestVodCommit30413AndCandidates(unittest.TestCase):
    def test_authkey_upload_region_propagates_to_vod_query(self) -> None:
        creds = _authkey_bundle(video_host="api19-core-no1a.tiktokv.eu")
        creds["video_config"]["uploadRegion"] = "de"
        self.assertEqual(_authkey_upload_region(creds, service=VOD_SERVICE_VOD), "DE")
        transport = SimpleNamespace(
            device=IOSDevice(region="US"),
            base_url="https://api16-normal-c-useast2a.tiktokv.com",
        )
        auth2 = creds["video_config"]["authorization2"]
        url, _ = _build_vod_request_spec(
            transport, "ApplyUploadInner", "GET", auth2,
            service=VOD_SERVICE_VOD, file_type="video",
            host="api19-core-no1a.tiktokv.eu",
            upload_region="DE",
        )
        qs = parse_qs(urlparse(url).query)
        self.assertEqual(qs["Region"], ["DE"])
        self.assertEqual(qs["StoreRegion"], ["DE"])
        self.assertEqual(qs["carrier_region"], ["DE"])

    def test_build_upload_candidates_prefers_non_quic_and_preserves_order(self) -> None:
        resp = {
            "Result": {
                "InnerUploadAddress": {
                    "UploadNodes": [
                        {
                            "Cluster": "lhr4a",
                            "UploadHost": "tos-quic-lhr4a.tiktokcdn-eu.com",
                            "SessionKey": "sess-lhr4a",
                            "StoreInfos": [{"StoreUri": "u-lhr", "Auth": "a-lhr"}],
                        },
                        {
                            "Cluster": "fra4a",
                            "UploadHost": "tos-fra4a.tiktokcdn-eu.com",
                            "SessionKey": "sess-fra4a",
                            "StoreInfos": [{"StoreUri": "u-fra", "Auth": "a-fra"}],
                        },
                    ]
                }
            }
        }
        cands = _build_upload_candidates(resp, "ApplyUploadInner")
        self.assertEqual(
            [(h, sk, lbl) for h, sk, _si, lbl in cands],
            [
                ("tos-fra4a.tiktokcdn-eu.com", "sess-fra4a", "fra4a:tos-fra4a.tiktokcdn-eu.com"),
                ("tos-quic-lhr4a.tiktokcdn-eu.com", "sess-lhr4a", "lhr4a:tos-quic-lhr4a.tiktokcdn-eu.com"),
            ],
        )

    def test_build_upload_candidates_expands_legacy_upload_hosts(self) -> None:
        resp = {
            "Result": {
                "UploadAddress": {
                    "UploadHosts": ["tos-quic-lhr4a.tiktokcdn-eu.com", "tos-fra4a.tiktokcdn-eu.com"],
                    "SessionKey": "sess-legacy",
                    "StoreInfos": [{"StoreUri": "u1", "Auth": "a1"}],
                }
            }
        }
        cands = _build_upload_candidates(resp, "ApplyImageUpload")
        self.assertEqual(
            [h for h, _sk, _si, _lbl in cands],
            ["tos-fra4a.tiktokcdn-eu.com", "tos-quic-lhr4a.tiktokcdn-eu.com"],
        )

    def test_parse_put_object_response_rejects_missing_code_without_success_message(self) -> None:
        _parse_put_object_response({"code": 2000})
        _parse_put_object_response({"code": "0"})
        _parse_put_object_response({"message": "Success"})
        for bad in ({}, {"error": "forbidden"}, {"message": "bad crc"}, {"code": 4001}):
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidRequest):
                    _parse_put_object_response(bad)

    def test_upload_video_falls_back_to_second_cluster_on_30413(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]
            commits: list[str] = []

            def _request(method, url, kw):
                if "Action=ApplyUploadInner" in url:
                    return _eu_two_cluster_nodes()
                if "/upload/v1/tos-lhr/obj" in url or "/upload/v1/tos-fra/obj" in url:
                    return {"code": 2000, "message": "Success"}
                if "Action=CommitUploadInner" in url:
                    sk = json.loads(kw["content"])["SessionKey"]
                    commits.append(sk)
                    if sk == "sess-lhr4a":
                        return _video_not_found_error()
                    return _commit_response("vid-fra4a")
                raise AssertionError(f"unexpected {method} {url}")

            t = _VodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: {
                    "video_config": {
                        "uploadRegion": "DE",
                        "videoHostName": "api19-core-no1a.tiktokv.eu",
                        "authorization2": {
                            "space_name": "tiktok",
                            "access_key_id": "ak",
                            "secret_access_key": "sk",
                            "session_token": "st",
                        },
                    }
                },
                request_handler=_request,
            )
            with patch("tiktokflow.api.upload._COMMIT_NOT_FOUND_RETRY_DELAY", 0):
                res = UploadAPI(t).upload_video(video, title="de")
            self.assertEqual(res["status_code"], 0)
            self.assertEqual(res["posted"]["video_id"], "vid-fra4a")
            self.assertEqual(commits, ["sess-lhr4a", "sess-lhr4a", "sess-fra4a"])

    def test_upload_video_retries_transient_30413_on_same_cluster(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]
            commits = 0

            def _request(method, url, kw):
                nonlocal commits
                if "Action=ApplyUploadInner" in url:
                    return _eu_two_cluster_nodes()
                if "/upload/v1/tos-lhr/obj" in url:
                    return {"code": 2000}
                if "Action=CommitUploadInner" in url:
                    commits += 1
                    if commits == 1:
                        return _video_not_found_error()
                    return _commit_response("vid-lhr-ok")
                raise AssertionError(f"unexpected {method} {url}")

            t = _VodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: _authkey_bundle(video_host="api19-core-no1a.tiktokv.eu"),
                request_handler=_request,
            )
            with patch("tiktokflow.api.upload._COMMIT_NOT_FOUND_RETRY_DELAY", 0):
                res = UploadAPI(t).upload_video(video, title="de")
            self.assertEqual(res["posted"]["video_id"], "vid-lhr-ok")
            self.assertEqual(commits, 2)

    def test_upload_video_all_nodes_30413_preserves_code_and_lists_hosts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]

            def _request(method, url, kw):
                if "Action=ApplyUploadInner" in url:
                    return _eu_two_cluster_nodes()
                if "/upload/v1/" in url:
                    return {"code": 2000}
                if "Action=CommitUploadInner" in url:
                    return _video_not_found_error()
                raise AssertionError(f"unexpected {method} {url}")

            t = _VodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: _authkey_bundle(video_host="api19-core-no1a.tiktokv.eu"),
                request_handler=_request,
            )
            with patch("tiktokflow.api.upload._COMMIT_NOT_FOUND_RETRY_DELAY", 0):
                with self.assertRaises(InvalidRequest) as ctx:
                    UploadAPI(t).upload_video(video, title="de")
            self.assertEqual(ctx.exception.code, "30413")
            self.assertIn("lhr4a:tos-quic-lhr4a.tiktokcdn-eu.com", str(ctx.exception))
            self.assertIn("fra4a:tos-quic-fra4a.tiktokcdn-eu.com", str(ctx.exception))

    def test_upload_video_does_not_retry_commit_on_non_30413_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]
            commits = 0

            def _request(method, url, kw):
                nonlocal commits
                if "Action=ApplyUploadInner" in url:
                    return _eu_two_cluster_nodes()
                if "/upload/v1/" in url:
                    return {"code": 2000}
                if "Action=CommitUploadInner" in url:
                    commits += 1
                    return {"ResponseMetadata": {"Error": {
                        "Code": "InvalidParameter", "Message": "bad session", "CodeN": 100001,
                    }}}
                raise AssertionError(f"unexpected {method} {url}")

            t = _VodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: _authkey_bundle(video_host="api19-core-no1a.tiktokv.eu"),
                request_handler=_request,
            )
            with self.assertRaises(InvalidRequest):
                UploadAPI(t).upload_video(video, title="de")
            self.assertEqual(commits, 1)


class TestAsyncAuthkeyHostAndRetry(unittest.IsolatedAsyncioTestCase):
    async def test_async_upload_video_falls_back_to_second_cluster_on_30413(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]
            commits: list[str] = []

            async def _request(method, url, kw):
                if "Action=ApplyUploadInner" in url:
                    return _eu_two_cluster_nodes()
                if "/upload/v1/" in url:
                    return {"code": 2000}
                if "Action=CommitUploadInner" in url:
                    sk = json.loads(kw["content"])["SessionKey"]
                    commits.append(sk)
                    if sk == "sess-lhr4a":
                        return _video_not_found_error()
                    return _commit_response("vid-async-fra4a")
                raise AssertionError(f"unexpected {method} {url}")

            t = _AsyncVodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: {
                    "video_config": {
                        "uploadRegion": "DE",
                        "videoHostName": "api19-core-no1a.tiktokv.eu",
                        "authorization2": {
                            "space_name": "tiktok",
                            "access_key_id": "ak",
                            "secret_access_key": "sk",
                            "session_token": "st",
                        },
                    }
                },
                request_handler=_request,
            )
            with patch("tiktokflow.api.async_endpoints._COMMIT_NOT_FOUND_RETRY_DELAY", 0):
                res = await AsyncUploadAPI(t).upload_video(video, title="de")
            self.assertEqual(res["posted"]["video_id"], "vid-async-fra4a")
            self.assertEqual(commits, ["sess-lhr4a", "sess-lhr4a", "sess-fra4a"])

    async def test_async_apply_retries_with_fresh_authkey(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]
            apply_calls = 0

            async def _request(method, url, kw):
                nonlocal apply_calls
                if "Action=ApplyUploadInner" in url:
                    apply_calls += 1
                    if apply_calls == 1:
                        return _stale_authkey_error("ak-1")
                    return _upload_node()
                if "/upload/v1/tos/obj" in url:
                    return {"code": 2000}
                if "Action=CommitUploadInner" in url:
                    return _commit_response("vid-async")
                raise AssertionError(f"unexpected {method} {url}")

            t = _AsyncVodTransport(
                IOSDevice(region="DE"),
                authkey=lambda n: _authkey_bundle(
                    video_host="vod-eu.tiktokv.com", access_key=f"ak-{n}",
                ),
                request_handler=_request,
            )
            res = await AsyncUploadAPI(t).upload_video(video, title="retry")
            self.assertEqual(res["status_code"], 0)
            self.assertEqual(t.authkey_calls, 2)
            self.assertEqual(apply_calls, 2)
            apply_urls = [u for u in t.requests if "Action=ApplyUploadInner" in u]
            self.assertTrue(all(u.startswith("https://vod-eu.tiktokv.com/") for u in apply_urls))


class TestVideoParityPayload(unittest.TestCase):
    def test_default_video_payload_stays_legacy_minimal_both_platforms(self) -> None:
        for dev in (None, IOSDevice(region="US"), Device(region="US")):
            with self.subTest(device=type(dev).__name__ if dev else "none"):
                data = _build_video_create_params(
                    "vid-1", {"Width": 1080, "Height": 1920}, title="hello",
                    music_id="m1", dev=dev,
                )
                for absent in (
                    "shoot_way", "tracking_events", "duration", "video_cnt",
                    "pic_cnt", "is_multi_content", "is_draft", "retry_type",
                    "mixed_type", "aigc_info", "c2pa_info",
                    "all_creation_used_functions", "now_media_type",
                    "file_fps", "video_cover_uri", "content_type", "aweme_type",
                ):
                    self.assertNotIn(absent, data)
                self.assertEqual(str(uuid.UUID(data["creation_id"])), data["creation_id"])
                self.assertEqual(data["text"], "hello")
                self.assertEqual(data["video_width"], 1080)

    def test_video_tracking_events_48_2_4_shape_and_validation(self) -> None:
        self.assertEqual(
            build_video_tracking_events(),
            '{"content_source":"upload","music_id":"","prop_selected_from":"",'
            '"last_group_id":"","from_item_id":"-1","follow_up_last_item_id":""}',
        )
        custom = build_video_tracking_events(
            content_source=" shoot ", music_id="m9", prop_selected_from="prop",
            last_group_id="g1", from_item_id="42", follow_up_last_item_id="7",
        )
        parsed = json.loads(custom)
        self.assertEqual(list(parsed), [
            "content_source", "music_id", "prop_selected_from",
            "last_group_id", "from_item_id", "follow_up_last_item_id",
        ])
        self.assertEqual(parsed["content_source"], "shoot")
        self.assertNotIn("record_result", parsed)
        for bad in ("", "   ", None):
            with self.subTest(bad=bad), self.assertRaises(InvalidRequest):
                build_video_tracking_events(content_source=bad)  # type: ignore[arg-type]

    def test_video_parity_preset_ios_and_android(self) -> None:
        ios_dev = IOSDevice(region="US")
        ios = _build_video_create_params(
            "vid-ios", {"Width": 720, "Height": 1280, "duration": 4.25},
            title="parity", hashtags=["fyp"], music_id="music-1",
            privacy=2, cover_ts_ms=1500, dev=ios_dev, video_parity=True,
            video_cover_uri="cover-uri",
        )
        self.assertTrue(ios["creation_id"].startswith(str(ios_dev.device_id)))
        suffix = ios["creation_id"][len(str(ios_dev.device_id)):]
        self.assertEqual(len(suffix), 14)
        self.assertTrue(suffix.isdigit())
        self.assertEqual(ios["shoot_way"], "direct_shoot")
        self.assertEqual(ios["tracking_events"], build_video_tracking_events(music_id="music-1"))
        self.assertEqual(ios["duration"], "4.250")
        self.assertEqual(ios["video_cnt"], 1)
        self.assertEqual(ios["pic_cnt"], 0)
        self.assertEqual(ios["is_multi_content"], 0)
        self.assertEqual(ios["is_draft"], 0)
        self.assertEqual(ios["retry_type"], 0)
        self.assertEqual(ios["mixed_type"], 0)
        self.assertEqual(ios["aigc_info"], '{"aigc_label_type":0}')
        self.assertEqual(json.loads(ios["c2pa_info"])["aigc_src"], "")
        self.assertEqual(ios["all_creation_used_functions"], "select_music,high_quality_upload")
        self.assertEqual(ios["all_editor_pro_used_functions"], "")
        self.assertEqual(ios["now_media_type"], "video")
        self.assertEqual(ios["file_fps"], "30.00")
        self.assertEqual(ios["video_cover_uri"], "cover-uri")
        self.assertEqual(ios["music_id"], "music-1")
        self.assertEqual(ios["is_private"], 2)
        self.assertEqual(ios["initial_privacy_status"], "friend")
        # unverified values are not guessed
        self.assertNotIn("content_type", ios)
        self.assertNotIn("aweme_type", ios)

        android_dev = Device(region="US")
        android = _build_video_create_params(
            "vid-android", {}, title="parity", dev=android_dev, video_parity=True,
        )
        self.assertEqual(str(uuid.UUID(android["creation_id"])), android["creation_id"])
        self.assertEqual(android["video_cover_uri"], "null")
        self.assertEqual(android["music_id"], "")
        self.assertEqual(android["tracking_events"], build_video_tracking_events())
        self.assertEqual(android["duration"], "0.000")
        self.assertEqual(android["all_creation_used_functions"], "high_quality_upload")

    def test_video_parity_explicit_creation_id_and_extra_fields(self) -> None:
        data = _build_video_create_params(
            "vid-2", {}, title="x", video_parity=True,
            creation_id="283093586729535944820261225120000",
            extra_fields={"content_type": "video", "aweme_type": 0},
        )
        self.assertEqual(data["creation_id"], "283093586729535944820261225120000")
        self.assertEqual(data["content_type"], "video")
        self.assertEqual(data["aweme_type"], 0)
        with self.assertRaises(InvalidRequest):
            _build_video_create_params("vid-2", {}, title="x", creation_id="   ")
        with self.assertRaises(InvalidRequest):
            _build_video_create_params(
                "vid-2", {}, title="x", video_parity=True, extra_fields=["bad"],  # type: ignore[arg-type]
            )

    def test_sync_upload_video_parity_and_gzip_options(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = _write_media(td, ["clip.mp4"])[0]
            dev = IOSDevice(region="US")
            t = _SyncTransport(dev)
            api = UploadAPI(t)
            with patch.object(
                api, "_vod_upload_file",
                return_value=("vid-sync", {"Width": 1080, "Height": 1920, "duration": 3.5}),
            ):
                res = api.upload_video(
                    video, title="sync parity", video_parity=True,
                    gzip_body=True, video_cover_uri="cover-sync",
                )
            self.assertEqual(res["status_code"], 0)
            post_kw = _post_call(t, CREATE_AWEME)
            self.assertTrue(post_kw["write"])
            self.assertTrue(post_kw["full_sign"])
            self.assertTrue(post_kw["gzip_body"])
            data = post_kw["data"]
            self.assertTrue(data["creation_id"].startswith(str(dev.device_id)))
            self.assertEqual(data["duration"], "3.500")
            self.assertEqual(data["video_cover_uri"], "cover-sync")
            self.assertEqual(data["video_cnt"], 1)
            self.assertEqual(json.loads(data["tracking_events"])["content_source"], "upload")

            # default call keeps legacy kwargs (no gzip_body passed)
            t.calls.clear()
            with patch.object(api, "_vod_upload_file", return_value=("vid-legacy", {})):
                api.upload_video(video, title="legacy")
            legacy_kw = _post_call(t, CREATE_AWEME)
            self.assertNotIn("gzip_body", legacy_kw)
            self.assertNotIn("shoot_way", legacy_kw["data"])


if __name__ == "__main__":
    unittest.main()
