"""Offline unit tests for pure-Python JPEG EXIF / APP1 metadata helpers and upload_photo hooks."""
from __future__ import annotations

import builtins
import inspect
import io
import struct
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tiktokflow.api.async_endpoints import AsyncUploadAPI
from tiktokflow.api.upload import UploadAPI
from tiktokflow.core.media_meta import (
    EXIF_PREFIX,
    XMP_PREFIX,
    align_jpeg_exif,
    device_exif_identity,
    inspect_jpeg_markers,
    is_jpeg,
    prepare_photo_bytes,
    strip_jpeg_exif,
)
from tiktokflow.errors import InvalidRequest
from tiktokflow.ios.device import IOSDevice


def _segment(code: int, payload: bytes) -> bytes:
    return bytes([0xFF, code]) + struct.pack(">H", len(payload) + 2) + payload


def _build_tiff_exif(
    *,
    make: str = "",
    model: str = "",
    software: str = "",
    datetime_original: str = "",
    include_gps: bool = False,
    big_endian: bool = True,
) -> bytes:
    """Build a valid synthetic Exif APP1 payload (pure Python, II or MM)."""
    endian = ">" if big_endian else "<"
    order = b"MM" if big_endian else b"II"

    ifd0_entries: list[tuple[int, int, int, bytes]] = []
    extra_parts: list[bytes] = []

    # Reserve space for header (8 bytes) + IFD0 (we patch offsets after counting).
    def _ascii_item(tag: int, text: str) -> tuple[int, str]:
        return tag, text

    ascii_ifd0: list[tuple[int, str]] = []
    if make:
        ascii_ifd0.append(_ascii_item(0x010F, make))
    if model:
        ascii_ifd0.append(_ascii_item(0x0110, model))
    if software:
        ascii_ifd0.append(_ascii_item(0x0131, software))

    n_ifd0 = len(ascii_ifd0) + (1 if datetime_original else 0) + (1 if include_gps else 0)
    ifd0_offset = 8
    cursor = ifd0_offset + 2 + n_ifd0 * 12 + 4

    def _pack_ascii(tag: int, text: str) -> tuple[int, int, int, bytes]:
        nonlocal cursor
        raw = text.encode("ascii") + b"\x00"
        if len(raw) <= 4:
            return tag, 2, len(raw), raw.ljust(4, b"\x00")
        off = cursor
        extra_parts.append(raw)
        cursor += len(raw)
        return tag, 2, len(raw), struct.pack(f"{endian}I", off)

    for tag, text in ascii_ifd0:
        ifd0_entries.append(_pack_ascii(tag, text))

    if datetime_original:
        exif_ifd_off = cursor
        raw_dt = datetime_original.encode("ascii") + b"\x00"
        # 1 entry ExifIFD: 2 + 12 + 4 = 18 bytes, followed by DateTimeOriginal string
        dt_val_off = exif_ifd_off + 18
        exif_ifd = (
            struct.pack(f"{endian}H", 1)
            + struct.pack(f"{endian}HHII", 0x9003, 2, len(raw_dt), dt_val_off)
            + struct.pack(f"{endian}I", 0)
            + raw_dt
        )
        extra_parts.append(exif_ifd)
        cursor += len(exif_ifd)
        ifd0_entries.append((0x8769, 4, 1, struct.pack(f"{endian}I", exif_ifd_off)))

    if include_gps:
        gps_ifd_off = cursor
        # Minimal valid GPSInfo IFD with GPSVersionID = (2, 3, 0, 0)
        gps_ifd = (
            struct.pack(f"{endian}H", 1)
            + struct.pack(f"{endian}HHI", 0x0000, 1, 4)
            + b"\x02\x03\x00\x00"
            + struct.pack(f"{endian}I", 0)
        )
        extra_parts.append(gps_ifd)
        cursor += len(gps_ifd)
        ifd0_entries.append((0x8825, 4, 1, struct.pack(f"{endian}I", gps_ifd_off)))

    ifd0_entries.sort(key=lambda e: e[0])
    header = order + struct.pack(f"{endian}HI", 42, ifd0_offset)
    ifd0_buf = struct.pack(f"{endian}H", len(ifd0_entries))
    for tag, ftype, count, val4 in ifd0_entries:
        ifd0_buf += struct.pack(f"{endian}HHI", tag, ftype, count) + val4
    ifd0_buf += struct.pack(f"{endian}I", 0)
    return EXIF_PREFIX + header + ifd0_buf + b"".join(extra_parts)


def _make_synthetic_jpeg(
    *,
    exif_payload: bytes | None = None,
    xmp_payload: bytes | None = None,
    extra_app1: bytes | None = None,
    icc_payload: bytes | None = None,
    comment: bytes | None = None,
    use_pillow_pixels: bool = False,
) -> bytes:
    """Build a valid JPEG stream with optional metadata segments."""
    if use_pillow_pixels:
        from PIL import Image

        buf = io.BytesIO()
        img = Image.new("RGB", (8, 8), color=(120, 45, 200))
        img.save(buf, format="JPEG", quality=95)
        base = buf.getvalue()
        # Strip base APP0/other prefix cleanly to insert our exact segments before DQT/SOF
        sos_pos = base.find(b"\xff\xdb")
        tail = base[sos_pos:]
    else:
        # Minimal syntactically valid JPEG skeleton (SOI + APP0 + DQT + SOF0 + SOS + EOI)
        dqt = _segment(0xDB, b"\x00" + bytes(64))
        sof0 = _segment(0xC0, struct.pack(">BHHB", 8, 2, 2, 1) + b"\x01\x11\x00")
        sos = _segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x12\x34\x56\xff\xd9"
        tail = dqt + sof0 + sos

    app0 = _segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    parts = [b"\xff\xd8", app0]
    if exif_payload is not None:
        parts.append(_segment(0xE1, exif_payload))
    if xmp_payload is not None:
        parts.append(_segment(0xE1, xmp_payload))
    if extra_app1 is not None:
        parts.append(_segment(0xE1, extra_app1))
    if icc_payload is not None:
        parts.append(_segment(0xE2, icc_payload))
    if comment is not None:
        parts.append(_segment(0xFE, comment))
    parts.append(tail)
    return b"".join(parts)


class TestMediaMetaPurePython(unittest.TestCase):
    def test_is_jpeg_and_inspect_non_jpeg_and_malformed(self) -> None:
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        self.assertFalse(is_jpeg(png))
        self.assertFalse(is_jpeg(b""))
        info = inspect_jpeg_markers(png)
        self.assertFalse(info["is_jpeg"])
        self.assertFalse(info["valid"])
        self.assertEqual(info["error"], "not a JPEG stream")

        for bad in (
            b"\xff\xd8\xff",                       # truncated marker
            b"\xff\xd8\xff\xe1\x00",               # truncated length
            b"\xff\xd8\xff\xe1\x00\x01",           # length < 2
            b"\xff\xd8\xff\xe1\x01\x00abcd",       # extends past EOF
            b"\xff\xd8\xff\xe0\x00\x04hi",         # missing SOS/EOI
        ):
            with self.subTest(bad=bad):
                res = inspect_jpeg_markers(bad)
                self.assertTrue(res["is_jpeg"])
                self.assertFalse(res["valid"])
                self.assertIsNotNone(res["error"])

    def test_inspect_reads_both_big_and_little_endian_exif(self) -> None:
        for be in (True, False):
            with self.subTest(big_endian=be):
                exif = _build_tiff_exif(
                    make="Canon",
                    model="EOS R6",
                    software="Adobe Photoshop 26.0",
                    datetime_original="2025:06:15 09:30:00",
                    include_gps=True,
                    big_endian=be,
                )
                xmp = XMP_PREFIX + b"<x:xmpmeta/>"
                jpg = _make_synthetic_jpeg(
                    exif_payload=exif,
                    xmp_payload=xmp,
                    icc_payload=b"ICC_PROFILE\x00\x01\x01data",
                    comment=b"Created with ffmpeg",
                )
                info = inspect_jpeg_markers(jpg)
                self.assertTrue(info["is_jpeg"])
                self.assertTrue(info["valid"])
                self.assertTrue(info["has_app1"])
                self.assertTrue(info["has_exif"])
                self.assertTrue(info["has_xmp"])
                self.assertTrue(info["has_gps"])
                self.assertEqual(info["make"], "Canon")
                self.assertEqual(info["model"], "EOS R6")
                self.assertEqual(info["software"], "Adobe Photoshop 26.0")
                self.assertEqual(info["datetime_original"], "2025:06:15 09:30:00")
                self.assertIn("APP0", info["markers"])
                self.assertIn("APP1", info["markers"])
                self.assertIn("APP2", info["markers"])
                self.assertIn("COM", info["markers"])
                self.assertIn("SOS", info["markers"])

    def test_strip_jpeg_exif_lossless_and_selective(self) -> None:
        exif = _build_tiff_exif(
            make="Sony",
            model="A7 IV",
            software="GIMP 2.10",
            datetime_original="2024:01:02 03:04:05",
            include_gps=True,
        )
        xmp = XMP_PREFIX + b"<x:xmpmeta/>"
        custom_app1 = b"CUSTOM\x00payload"
        icc = b"ICC_PROFILE\x00\x01\x01abc"
        jpg = _make_synthetic_jpeg(
            exif_payload=exif,
            xmp_payload=xmp,
            extra_app1=custom_app1,
            icc_payload=icc,
            comment=b"lavc",
        )
        sos_tail = jpg[jpg.index(b"\xff\xda") :]

        stripped = strip_jpeg_exif(jpg)
        info = inspect_jpeg_markers(stripped)
        self.assertTrue(info["valid"])
        self.assertFalse(info["has_exif"])
        self.assertFalse(info["has_xmp"])
        self.assertFalse(info["has_gps"])
        self.assertIsNone(info["software"])
        self.assertTrue(info["has_app1"])       # custom non-EXIF APP1 preserved
        self.assertIn("APP0", info["markers"])
        self.assertIn("APP2", info["markers"])  # ICC profile preserved
        self.assertIn("COM", info["markers"])   # COM preserved by default
        self.assertTrue(stripped.endswith(sos_tail))

        keep_xmp = strip_jpeg_exif(jpg, strip_xmp=False)
        info_xmp = inspect_jpeg_markers(keep_xmp)
        self.assertFalse(info_xmp["has_exif"])
        self.assertTrue(info_xmp["has_xmp"])

        all_clean = strip_jpeg_exif(jpg, strip_all_app1=True, strip_com=True)
        info_all = inspect_jpeg_markers(all_clean)
        self.assertFalse(info_all["has_app1"])
        self.assertNotIn("COM", info_all["markers"])
        self.assertIn("APP2", info_all["markers"])
        self.assertTrue(all_clean.endswith(sos_tail))

    def test_strip_jpeg_exif_non_jpeg_and_strict(self) -> None:
        png = b"\x89PNG\r\n\x1a\n1234"
        self.assertEqual(strip_jpeg_exif(png), png)
        with self.assertRaises(InvalidRequest):
            strip_jpeg_exif(png, strict=True)

        bad = b"\xff\xd8\xff\xe1\x00\x01"
        self.assertEqual(strip_jpeg_exif(bad), bad)
        with self.assertRaises(InvalidRequest):
            strip_jpeg_exif(bad, strict=True)

    def test_device_exif_identity(self) -> None:
        ios = IOSDevice(region="US", device_type="iPhone15,2")
        self.assertEqual(device_exif_identity(ios), ("Apple", "iPhone15,2"))
        self.assertEqual(
            device_exif_identity(SimpleNamespace(device_brand="samsung", device_type="SM-S918B")),
            ("Samsung", "SM-S918B"),
        )
        self.assertEqual(
            device_exif_identity({"brand": "google", "model": "Pixel 8 Pro"}),
            ("Google", "Pixel 8 Pro"),
        )
        self.assertEqual(device_exif_identity(None), ("", ""))

    def test_align_jpeg_exif_without_pillow_falls_back_to_strip(self) -> None:
        exif = _build_tiff_exif(
            make="Canon",
            model="EOS R5",
            software="Adobe Lightroom",
            datetime_original="2024:05:06 07:08:09",
            include_gps=True,
        )
        jpg = _make_synthetic_jpeg(exif_payload=exif, xmp_payload=XMP_PREFIX + b"<x/>")
        real_import = builtins.__import__

        def _no_pil(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError("mocked no Pillow")
            return real_import(name, globals, locals, fromlist, level)

        with patch("builtins.__import__", side_effect=_no_pil):
            out = align_jpeg_exif(
                jpg,
                device=IOSDevice(region="US", device_type="iPhone16,1"),
                captured_at="2026:12:24 12:34:56",
            )

        info = inspect_jpeg_markers(out)
        self.assertTrue(info["valid"])
        self.assertFalse(info["has_exif"])
        self.assertFalse(info["has_xmp"])
        self.assertFalse(info["has_gps"])
        self.assertIsNone(info["software"])
        self.assertEqual(out[out.index(b"\xff\xda") :], jpg[jpg.index(b"\xff\xda") :])

    def test_align_jpeg_exif_with_pillow_preserves_pixels_and_sets_tags(self) -> None:
        from PIL import Image

        exif = _build_tiff_exif(
            make="Canon",
            model="EOS R5",
            software="Adobe Photoshop",
            datetime_original="2021:01:01 00:00:00",
            include_gps=True,
        )
        jpg = _make_synthetic_jpeg(
            exif_payload=exif,
            xmp_payload=XMP_PREFIX + b"<x:xmpmeta/>",
            icc_payload=b"ICC_PROFILE\x00\x01\x01data",
            comment=b"ffmpeg",
            use_pillow_pixels=True,
        )
        sos_tail = jpg[jpg.index(b"\xff\xda") :]
        dev = IOSDevice(region="US", device_type="iPhone15,2")
        ts = datetime(2026, 12, 24, 15, 30, 45, tzinfo=timezone.utc)

        aligned = align_jpeg_exif(jpg, device=dev, strip_gps=True, captured_at=ts)
        info = inspect_jpeg_markers(aligned)
        self.assertTrue(info["valid"])
        self.assertTrue(info["has_exif"])
        self.assertFalse(info["has_xmp"])
        self.assertFalse(info["has_gps"])
        self.assertIsNone(info["software"])
        self.assertEqual(info["make"], "Apple")
        self.assertEqual(info["model"], "iPhone15,2")
        self.assertEqual(info["datetime_original"], "2026:12:24 15:30:45")
        self.assertNotIn("COM", info["markers"])
        self.assertIn("APP2", info["markers"])
        self.assertTrue(aligned.endswith(sos_tail))

        # Pixel data decodes identically
        with Image.open(io.BytesIO(jpg)) as orig_im, Image.open(io.BytesIO(aligned)) as new_im:
            self.assertEqual(orig_im.size, new_im.size)
            self.assertEqual(orig_im.tobytes(), new_im.tobytes())

        # strip_gps=False preserves GPSInfo while still updating Make/Model and stripping Software
        kept = align_jpeg_exif(jpg, device=dev, strip_gps=False, captured_at=ts)
        kept_info = inspect_jpeg_markers(kept)
        self.assertTrue(kept_info["valid"])
        self.assertTrue(kept_info["has_gps"])
        self.assertIsNone(kept_info["software"])
        self.assertEqual(kept_info["make"], "Apple")
        self.assertEqual(kept_info["model"], "iPhone15,2")
        self.assertEqual(kept_info["datetime_original"], "2026:12:24 15:30:45")
        self.assertTrue(kept.endswith(sos_tail))

    def test_prepare_photo_bytes_noop_when_disabled(self) -> None:
        exif = _build_tiff_exif(make="Nikon", model="Z6", software="PS", include_gps=True)
        jpg = _make_synthetic_jpeg(exif_payload=exif)
        self.assertEqual(prepare_photo_bytes(jpg, align_exif=False), jpg)
        self.assertEqual(prepare_photo_bytes(jpg), jpg)

        png = b"\x89PNG\r\n\x1a\nxyz"
        self.assertEqual(prepare_photo_bytes(png, align_exif=True), png)


class TestUploadPhotoExifIntegration(unittest.IsolatedAsyncioTestCase):
    def test_sync_and_async_upload_photo_signature_parity(self) -> None:
        self.assertEqual(
            inspect.signature(UploadAPI.upload_photo),
            inspect.signature(AsyncUploadAPI.upload_photo),
        )
        sig = inspect.signature(UploadAPI.upload_photo)
        self.assertIs(sig.parameters["align_exif"].default, False)
        self.assertIs(sig.parameters["strip_gps"].default, True)

    def test_sync_upload_photo_align_exif_flag(self) -> None:
        exif = _build_tiff_exif(
            make="Canon",
            model="EOS R6",
            software="Adobe Photoshop",
            datetime_original="2020:01:01 00:00:00",
            include_gps=True,
        )
        jpg = _make_synthetic_jpeg(exif_payload=exif, use_pillow_pixels=True)
        captured_bytes: list[bytes] = []

        class _Transport:
            def __init__(self) -> None:
                self.device = IOSDevice(region="US", device_type="iPhone15,2")
                self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"

            def get(self, path: str, **kw):
                return {"photo_upload_config": {"authorization2": {"space_name": "img-sp"}}}

            def post(self, path: str, **kw):
                return {"status_code": 0}

        api = UploadAPI(_Transport())

        def _fake_vod(data: bytes, *args, **kwargs):
            captured_bytes.append(data)
            return "uri-1", {"Width": 8, "Height": 8}

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "photo.jpg"
            p.write_bytes(jpg)
            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                api.upload_photo([str(p)], title="orig")
                api.upload_photo([str(p)], title="clean", align_exif=True, strip_gps=True)
                api.upload_photo([str(p)], title="keep_gps", align_exif=True, strip_gps=False)

        self.assertEqual(len(captured_bytes), 3)
        self.assertEqual(captured_bytes[0], jpg)  # 100% unchanged when align_exif=False

        clean_info = inspect_jpeg_markers(captured_bytes[1])
        self.assertTrue(clean_info["valid"])
        self.assertFalse(clean_info["has_gps"])
        self.assertIsNone(clean_info["software"])
        self.assertEqual(clean_info["make"], "Apple")
        self.assertEqual(clean_info["model"], "iPhone15,2")
        self.assertIsNotNone(clean_info["datetime_original"])

        keep_info = inspect_jpeg_markers(captured_bytes[2])
        self.assertTrue(keep_info["valid"])
        self.assertTrue(keep_info["has_gps"])
        self.assertIsNone(keep_info["software"])
        self.assertEqual(keep_info["make"], "Apple")
        self.assertEqual(keep_info["model"], "iPhone15,2")

    async def test_async_upload_photo_align_exif_flag(self) -> None:
        exif = _build_tiff_exif(
            make="Sony",
            model="A7C",
            software="ffmpeg",
            include_gps=True,
        )
        jpg = _make_synthetic_jpeg(exif_payload=exif, use_pillow_pixels=True)
        captured_bytes: list[bytes] = []

        class _Transport:
            def __init__(self) -> None:
                self.device = SimpleNamespace(
                    device_id="12345",
                    device_platform="android",
                    device_brand="samsung",
                    device_type="SM-S918B",
                )
                self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"

            async def get(self, path: str, **kw):
                return {"photo_upload_config": {"authorization2": {"space_name": "img-sp"}}}

            async def post(self, path: str, **kw):
                return {"status_code": 0}

        api = AsyncUploadAPI(_Transport())

        async def _fake_vod(data: bytes, *args, **kwargs):
            captured_bytes.append(data)
            return "uri-1", {"Width": 8, "Height": 8}

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "photo.jpg"
            p.write_bytes(jpg)
            with patch.object(api, "_vod_upload_file", new=AsyncMock(side_effect=_fake_vod)):
                await api.upload_photo([str(p)], title="orig")
                await api.upload_photo([str(p)], title="clean", align_exif=True, strip_gps=True)

        self.assertEqual(captured_bytes[0], jpg)
        clean_info = inspect_jpeg_markers(captured_bytes[1])
        self.assertTrue(clean_info["valid"])
        self.assertFalse(clean_info["has_gps"])
        self.assertIsNone(clean_info["software"])
        self.assertEqual(clean_info["make"], "Samsung")
        self.assertEqual(clean_info["model"], "SM-S918B")


if __name__ == "__main__":
    unittest.main()
