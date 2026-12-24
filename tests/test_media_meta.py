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
from tiktokflow.core import (
    inspect_mp4_metadata as core_inspect_mp4_metadata,
    is_mp4 as core_is_mp4,
    strip_mp4_metadata as core_strip_mp4_metadata,
)
from tiktokflow.core.media_meta import (
    EXIF_PREFIX,
    XMP_PREFIX,
    align_jpeg_exif,
    device_exif_identity,
    inspect_jpeg_markers,
    inspect_mp4_metadata,
    is_jpeg,
    is_mp4,
    prepare_photo_bytes,
    strip_jpeg_exif,
    strip_mp4_metadata,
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


_XMP_UUID = bytes.fromhex("be7acfcb97a942e89c71999491e3afac")


def _mp4_box(box_type: str | bytes, payload: bytes, *, ext64: bool = False) -> bytes:
    btype = box_type.encode("latin-1") if isinstance(box_type, str) else box_type
    if ext64:
        return struct.pack(">I4sQ", 1, btype, 16 + len(payload)) + payload
    return struct.pack(">I4s", 8 + len(payload), btype) + payload


def _mp4_qt_text(box_type: str, text: str, lang: int = 0x15C7) -> bytes:
    raw = text.encode("utf-8")
    return _mp4_box(box_type, struct.pack(">HH", len(raw), lang) + raw)


def _mp4_data_box(text: str, data_type: int = 1) -> bytes:
    return _mp4_box("data", struct.pack(">II", data_type, 0) + text.encode("utf-8"))


def _mp4_freeform(mean: str, name: str, value: str) -> bytes:
    return _mp4_box(
        "----",
        _mp4_box("mean", b"\x00\x00\x00\x00" + mean.encode("utf-8"))
        + _mp4_box("name", b"\x00\x00\x00\x00" + name.encode("utf-8"))
        + _mp4_data_box(value),
    )


def _mp4_keys_box(entries: list[str]) -> bytes:
    parts = [b"\x00\x00\x00\x00", struct.pack(">I", len(entries))]
    for entry in entries:
        raw = entry.encode("utf-8")
        parts.append(struct.pack(">I4s", 8 + len(raw), b"mdta") + raw)
    return _mp4_box("keys", b"".join(parts))


def _make_synthetic_mp4(
    *,
    major_brand: str = "isom",
    compatible: tuple[str, ...] = ("isom", "iso2", "avc1", "mp41"),
    udta_children: bytes = b"",
    moov_extra: bytes = b"",
    top_extra: bytes = b"",
    mdat_payload: bytes = b"\x00\x00\x00\x01VIDEOSTREAMDATA",
    include_stco: bool = True,
    ext64_udta: bool = False,
) -> tuple[bytes, int]:
    """Return ``(mp4_bytes, mdat_payload_offset)`` with a valid ``stco`` pointing into ``mdat``."""
    ftyp = _mp4_box(
        "ftyp",
        major_brand.encode("latin-1")
        + struct.pack(">I", 512)
        + b"".join(b.encode("latin-1") for b in compatible),
    )
    udta = _mp4_box("udta", udta_children, ext64=ext64_udta) if udta_children else b""
    mvhd = _mp4_box("mvhd", b"\x00" * 24)

    def _build_moov(chunk_offset: int) -> bytes:
        trak = b""
        if include_stco:
            stco = _mp4_box("stco", struct.pack(">III", 0, 1, chunk_offset))
            trak = _mp4_box("trak", stco)
        return _mp4_box("moov", mvhd + trak + moov_extra + udta)

    moov0 = _build_moov(0)
    mdat_payload_offset = len(ftyp) + len(moov0) + len(top_extra) + 8
    moov = _build_moov(mdat_payload_offset)
    mdat = _mp4_box("mdat", mdat_payload)
    return ftyp + moov + top_extra + mdat, mdat_payload_offset


class TestMP4MediaMeta(unittest.TestCase):
    def test_core_reexports(self) -> None:
        self.assertIs(core_is_mp4, is_mp4)
        self.assertIs(core_inspect_mp4_metadata, inspect_mp4_metadata)
        self.assertIs(core_strip_mp4_metadata, strip_mp4_metadata)

    def test_is_mp4_and_invalid_inputs(self) -> None:
        self.assertFalse(is_mp4(b""))
        self.assertFalse(is_mp4(b"\xff\xd8\xff\xe0" + b"\x00" * 16))
        self.assertFalse(is_mp4(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16))

        info = inspect_mp4_metadata(b"\x89PNG\r\n\x1a\n1234")
        self.assertFalse(info["is_mp4"])
        self.assertFalse(info["valid"])
        self.assertEqual(info["error"], "not an MP4/MOV stream")

        for bad in (
            _mp4_box("ftyp", b"isom\x00\x00\x02\x00") + b"\x00\x00\x00",         # truncated box header
            _mp4_box("ftyp", b"isom\x00\x00\x02\x00") + struct.pack(">I4s", 4, b"moov"),  # size < 8
            _mp4_box("ftyp", b"isom\x00\x00\x02\x00") + struct.pack(">I4s", 64, b"moov") + b"hi",  # past EOF
            _mp4_box("ftyp", b"isom\x00\x00\x02\x00") + struct.pack(">I4sQ", 1, b"moov", 8),  # ext64 < 16
        ):
            with self.subTest(bad=bad):
                res = inspect_mp4_metadata(bad)
                self.assertTrue(res["is_mp4"])
                self.assertFalse(res["valid"])
                self.assertIsNotNone(res["error"])

    def test_inspect_detects_udta_gps_encoder_and_meta_ilst(self) -> None:
        hdlr = _mp4_box("hdlr", b"\x00" * 24)
        ilst = _mp4_box(
            "ilst",
            _mp4_box("©enc", _mp4_data_box("FFmpeg 6.1"))
            + _mp4_box("©mak", _mp4_data_box("Apple"))
            + _mp4_box("©mod", _mp4_data_box("iPhone15,2"))
            + _mp4_freeform("com.apple.iTunes", "encoder", "libx264"),
        )
        meta = _mp4_box("meta", b"\x00\x00\x00\x00" + hdlr + ilst)
        udta_children = (
            _mp4_qt_text("©xyz", "+37.7749-122.4194+010.000/")
            + _mp4_qt_text("©too", "Lavf60.16.100")
            + meta
        )
        mp4, _mdat_off = _make_synthetic_mp4(
            udta_children=udta_children,
            mdat_payload=b"REAL_VIDEO_BYTES_Lavf_\xa9xyz_DO_NOT_TOUCH",
        )

        self.assertTrue(is_mp4(mp4))
        info = inspect_mp4_metadata(mp4)
        self.assertTrue(info["is_mp4"])
        self.assertTrue(info["valid"])
        self.assertEqual(info["major_brand"], "isom")
        self.assertEqual(info["compatible_brands"], ["isom", "iso2", "avc1", "mp41"])
        self.assertEqual(info["top_level_boxes"], ["ftyp", "moov", "mdat"])
        self.assertTrue(info["has_moov"])
        self.assertTrue(info["has_udta"])
        self.assertTrue(info["has_meta"])
        self.assertTrue(info["has_gps"])
        self.assertEqual(info["gps_tags"]["©xyz"], "+37.7749-122.4194+010.000/")
        self.assertTrue(info["has_encoder_tag"])
        self.assertIn("lavf", info["encoder_tags"])
        self.assertIn("ffmpeg", info["encoder_tags"])
        self.assertIn("libx264", info["encoder_tags"])
        self.assertEqual(info["software"], "Lavf60.16.100")
        self.assertEqual(info["make"], "Apple")
        self.assertEqual(info["model"], "iPhone15,2")
        self.assertEqual(info["tags"]["com.apple.iTunes:encoder"], "libx264")
        self.assertGreaterEqual(len(info["metadata_boxes"]), 2)

    def test_inspect_quicktime_keys_meta_without_fullbox_header(self) -> None:
        keys = _mp4_keys_box([
            "com.apple.quicktime.location.ISO6709",
            "com.apple.quicktime.software",
            "com.apple.quicktime.make",
            "com.apple.quicktime.model",
        ])
        ilst = _mp4_box(
            "ilst",
            _mp4_box(struct.pack(">I", 1), _mp4_data_box("+40.7128-074.0060/"))
            + _mp4_box(struct.pack(">I", 2), _mp4_data_box("HandBrake 1.8.0"))
            + _mp4_box(struct.pack(">I", 3), _mp4_data_box("Apple"))
            + _mp4_box(struct.pack(">I", 4), _mp4_data_box("iPhone16,1")),
        )
        # Headerless QuickTime meta box directly under moov
        qt_meta = _mp4_box("meta", _mp4_box("hdlr", b"\x00" * 24) + keys + ilst)
        mp4, _ = _make_synthetic_mp4(major_brand="qt  ", compatible=("qt  ",), moov_extra=qt_meta)

        info = inspect_mp4_metadata(mp4)
        self.assertTrue(info["valid"])
        self.assertEqual(info["major_brand"], "qt  ")
        self.assertFalse(info["has_udta"])
        self.assertTrue(info["has_meta"])
        self.assertTrue(info["has_gps"])
        self.assertEqual(
            info["gps_tags"]["com.apple.quicktime.location.ISO6709"],
            "+40.7128-074.0060/",
        )
        self.assertTrue(info["has_encoder_tag"])
        self.assertIn("handbrake", info["encoder_tags"])
        self.assertEqual(info["software"], "HandBrake 1.8.0")
        self.assertEqual(info["make"], "Apple")
        self.assertEqual(info["model"], "iPhone16,1")

    def test_strip_mp4_metadata_preserves_size_stco_and_mdat(self) -> None:
        xmp_uuid = _mp4_box("uuid", _XMP_UUID + b"<x:xmpmeta>Lavf</x:xmpmeta>")
        loci_payload = (
            b"\x00\x00\x00\x00\x15\xc7"
            + b"Paris\x00"
            + b"\x00"
            + struct.pack(">iii", int(2.3522 * 65536), int(48.8566 * 65536), int(35.0 * 65536))
        )
        udta_children = (
            _mp4_qt_text("©xyz", "+48.8566+002.3522/")
            + _mp4_qt_text("©too", "Lavf60.16.100")
            + _mp4_box("loci", loci_payload)
            + _mp4_box("meta", b"\x00\x00\x00\x00" + _mp4_box("ilst", _mp4_box("©enc", _mp4_data_box("FFmpeg"))))
        )
        video_bytes = b"\x00\x00\x00\x01H264_PAYLOAD_Lavf_+48.8566"
        mp4, mdat_off = _make_synthetic_mp4(
            udta_children=udta_children,
            top_extra=xmp_uuid,
            mdat_payload=video_bytes,
            ext64_udta=True,
        )

        before = inspect_mp4_metadata(mp4)
        self.assertTrue(before["has_udta"])
        self.assertTrue(before["has_meta"])
        self.assertTrue(before["has_gps"])
        self.assertTrue(before["has_encoder_tag"])
        self.assertTrue(before["has_xmp"])

        cleaned = strip_mp4_metadata(mp4)
        self.assertEqual(len(cleaned), len(mp4))
        # mdat payload stays at the exact same offset and is untouched byte-for-byte
        self.assertEqual(cleaned[mdat_off : mdat_off + len(video_bytes)], video_bytes)
        # stco chunk offset still equals mdat_off
        stco_pos = cleaned.index(b"stco")
        stored_offset = struct.unpack_from(">I", cleaned, stco_pos + 12)[0]
        self.assertEqual(stored_offset, mdat_off)
        # Metadata strings are scrubbed outside mdat
        self.assertNotIn(b"Lavf60.16.100", cleaned[:mdat_off])
        self.assertNotIn(b"FFmpeg", cleaned[:mdat_off])
        self.assertNotIn(b"Paris", cleaned[:mdat_off])
        self.assertNotIn(b"x:xmpmeta", cleaned[:mdat_off])

        after = inspect_mp4_metadata(cleaned)
        self.assertTrue(after["valid"])
        self.assertFalse(after["has_udta"])
        self.assertFalse(after["has_meta"])
        self.assertFalse(after["has_gps"])
        self.assertFalse(after["has_encoder_tag"])
        self.assertFalse(after["has_xmp"])
        self.assertEqual(after["encoder_tags"], [])
        self.assertIsNone(after["software"])
        self.assertIn("free", after["top_level_boxes"])

    def test_strip_mp4_metadata_selective_and_noop_and_strict(self) -> None:
        meta = _mp4_box("meta", b"\x00\x00\x00\x00" + _mp4_box("ilst", _mp4_box("©too", _mp4_data_box("FFmpeg"))))
        mp4, mdat_off = _make_synthetic_mp4(
            udta_children=_mp4_qt_text("©xyz", "+35.6762+139.6503/") + meta,
        )
        # Keep udta (©xyz) while scrubbing nested meta (FFmpeg)
        partial = strip_mp4_metadata(mp4, strip_udta=False, strip_meta=True)
        self.assertEqual(len(partial), len(mp4))
        pinfo = inspect_mp4_metadata(partial)
        self.assertTrue(pinfo["valid"])
        self.assertTrue(pinfo["has_udta"])
        self.assertFalse(pinfo["has_meta"])
        self.assertTrue(pinfo["has_gps"])
        self.assertFalse(pinfo["has_encoder_tag"])
        self.assertNotIn(b"FFmpeg", partial[:mdat_off])

        clean_mp4, _ = _make_synthetic_mp4()
        self.assertEqual(strip_mp4_metadata(clean_mp4), clean_mp4)
        cinfo = inspect_mp4_metadata(clean_mp4)
        self.assertTrue(cinfo["valid"])
        self.assertFalse(cinfo["has_gps"])
        self.assertFalse(cinfo["has_encoder_tag"])

        png = b"\x89PNG\r\n\x1a\n1234"
        self.assertEqual(strip_mp4_metadata(png), png)
        with self.assertRaises(InvalidRequest):
            strip_mp4_metadata(png, strict=True)

        bad = _mp4_box("ftyp", b"isom\x00\x00\x02\x00") + struct.pack(">I4s", 64, b"moov")
        self.assertEqual(strip_mp4_metadata(bad), bad)
        with self.assertRaises(InvalidRequest):
            strip_mp4_metadata(bad, strict=True)


class TestUploadVideoStripMetadataIntegration(unittest.IsolatedAsyncioTestCase):
    def _build_dirty_mp4(self) -> tuple[bytes, int, bytes]:
        xmp_uuid = _mp4_box("uuid", _XMP_UUID + b"<x:xmpmeta>Lavf</x:xmpmeta>")
        meta = _mp4_box(
            "meta",
            b"\x00\x00\x00\x00" + _mp4_box("ilst", _mp4_box("©enc", _mp4_data_box("FFmpeg 6.1"))),
        )
        udta_children = (
            _mp4_qt_text("©xyz", "+48.8566+002.3522/")
            + _mp4_qt_text("©too", "Lavf60.16.100")
            + meta
        )
        video_bytes = b"\x00\x00\x00\x01H264_PAYLOAD_Lavf_+48.8566"
        mp4, mdat_off = _make_synthetic_mp4(
            udta_children=udta_children,
            top_extra=xmp_uuid,
            mdat_payload=video_bytes,
        )
        return mp4, mdat_off, video_bytes

    def test_sync_and_async_upload_video_signature_parity(self) -> None:
        self.assertEqual(
            inspect.signature(UploadAPI.upload_video),
            inspect.signature(AsyncUploadAPI.upload_video),
        )
        sig = inspect.signature(UploadAPI.upload_video)
        self.assertIs(sig.parameters["strip_metadata"].default, False)

    def test_sync_upload_video_strip_metadata_flag(self) -> None:
        mp4, mdat_off, video_bytes = self._build_dirty_mp4()
        non_mp4 = b"NOT_AN_MP4_STREAM_PAYLOAD"
        captured_bytes: list[bytes] = []

        class _Transport:
            def __init__(self) -> None:
                self.device = IOSDevice(region="US", device_type="iPhone15,2")
                self.base_url = "https://api16-normal-c-useast2a.tiktokv.com"

            def get(self, path: str, **kw):
                return {"video_config": {"authorization2": {"space_name": "vod-sp"}}}

            def post(self, path: str, **kw):
                return {"status_code": 0}

        api = UploadAPI(_Transport())

        def _fake_vod(data: bytes, *args, **kwargs):
            captured_bytes.append(data)
            return "vid-1", {"Width": 1080, "Height": 1920}

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "clip.mp4"
            p.write_bytes(mp4)
            other = Path(td) / "raw.bin"
            other.write_bytes(non_mp4)
            with patch.object(api, "_vod_upload_file", side_effect=_fake_vod):
                api.upload_video(str(p), title="orig")
                api.upload_video(str(p), title="clean", strip_metadata=True)
                api.upload_video(str(other), title="non_mp4", strip_metadata=True)

        self.assertEqual(len(captured_bytes), 3)
        self.assertEqual(captured_bytes[0], mp4)  # 100% unchanged when strip_metadata=False

        cleaned = captured_bytes[1]
        self.assertEqual(len(cleaned), len(mp4))
        self.assertEqual(cleaned[mdat_off : mdat_off + len(video_bytes)], video_bytes)
        stco_pos = cleaned.index(b"stco")
        self.assertEqual(struct.unpack_from(">I", cleaned, stco_pos + 12)[0], mdat_off)
        self.assertNotIn(b"Lavf60.16.100", cleaned[:mdat_off])
        self.assertNotIn(b"FFmpeg", cleaned[:mdat_off])
        self.assertNotIn(b"x:xmpmeta", cleaned[:mdat_off])

        info = inspect_mp4_metadata(cleaned)
        self.assertTrue(info["valid"])
        self.assertFalse(info["has_udta"])
        self.assertFalse(info["has_meta"])
        self.assertFalse(info["has_gps"])
        self.assertFalse(info["has_encoder_tag"])
        self.assertFalse(info["has_xmp"])

        # Non-MP4 bytes pass through unchanged even when strip_metadata=True
        self.assertEqual(captured_bytes[2], non_mp4)

    async def test_async_upload_video_strip_metadata_flag(self) -> None:
        mp4, mdat_off, video_bytes = self._build_dirty_mp4()
        non_mp4 = b"NOT_AN_MP4_ASYNC_PAYLOAD"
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
                return {"video_config": {"authorization2": {"space_name": "vod-sp"}}}

            async def post(self, path: str, **kw):
                return {"status_code": 0}

        api = AsyncUploadAPI(_Transport())

        async def _fake_vod(data: bytes, *args, **kwargs):
            captured_bytes.append(data)
            return "vid-1", {"Width": 1080, "Height": 1920}

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "clip.mp4"
            p.write_bytes(mp4)
            other = Path(td) / "raw.bin"
            other.write_bytes(non_mp4)
            with patch.object(api, "_vod_upload_file", new=AsyncMock(side_effect=_fake_vod)):
                await api.upload_video(str(p), title="orig")
                await api.upload_video(str(p), title="clean", strip_metadata=True)
                await api.upload_video(str(other), title="non_mp4", strip_metadata=True)

        self.assertEqual(len(captured_bytes), 3)
        self.assertEqual(captured_bytes[0], mp4)

        cleaned = captured_bytes[1]
        self.assertEqual(len(cleaned), len(mp4))
        self.assertEqual(cleaned[mdat_off : mdat_off + len(video_bytes)], video_bytes)
        stco_pos = cleaned.index(b"stco")
        self.assertEqual(struct.unpack_from(">I", cleaned, stco_pos + 12)[0], mdat_off)
        self.assertNotIn(b"Lavf60.16.100", cleaned[:mdat_off])
        self.assertNotIn(b"FFmpeg", cleaned[:mdat_off])
        self.assertNotIn(b"x:xmpmeta", cleaned[:mdat_off])

        info = inspect_mp4_metadata(cleaned)
        self.assertTrue(info["valid"])
        self.assertFalse(info["has_udta"])
        self.assertFalse(info["has_meta"])
        self.assertFalse(info["has_gps"])
        self.assertFalse(info["has_encoder_tag"])
        self.assertFalse(info["has_xmp"])

        self.assertEqual(captured_bytes[2], non_mp4)


if __name__ == "__main__":
    unittest.main()
