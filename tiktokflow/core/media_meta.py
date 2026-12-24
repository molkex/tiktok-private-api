"""Pure-Python JPEG EXIF / APP1 metadata inspection, stripping, and alignment.

Zero required third-party dependencies:
- ``inspect_jpeg_markers`` parses JPEG segment boundaries and reads basic TIFF/EXIF
  fields (``Make``, ``Model``, ``Software``, ``DateTimeOriginal``, ``GPSInfo``)
  using only the Python standard library.
- ``strip_jpeg_exif`` removes ``APP1``/EXIF (and optionally XMP / ``COM``) segments
  without re-encoding image pixel data.
- ``align_jpeg_exif`` strips legacy metadata and, when optional ``Pillow`` is
  installed, writes a clean ``APP1`` EXIF block with ``Make``/``Model`` derived
  from ``device`` and ``DateTimeOriginal`` — splicing it losslessly into the
  original JPEG segment stream. Without ``Pillow``, it cleanly falls back to
  pure-Python ``APP1``/EXIF stripping.
"""
from __future__ import annotations

import struct
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from ..errors import InvalidRequest

JPEG_SOI = b"\xff\xd8"
EXIF_PREFIX = b"Exif\x00\x00"
XMP_PREFIX = b"http://ns.adobe.com/xap/1.0/\x00"
XMP_EXT_PREFIX = b"http://ns.adobe.com/xmp/extension/\x00"

_MARKER_APP0 = 0xE0
_MARKER_APP1 = 0xE1
_MARKER_SOS = 0xDA
_MARKER_SOI = 0xD8
_MARKER_EOI = 0xD9
_MARKER_TEM = 0x01
_MARKER_COM = 0xFE
_MAX_EXIF_PAYLOAD = 65533  # 65535 - 2 length bytes

# TIFF / EXIF tag IDs
_TAG_MAKE = 0x010F
_TAG_MODEL = 0x0110
_TAG_SOFTWARE = 0x0131
_TAG_DATETIME = 0x0132
_TAG_EXIF_IFD = 0x8769
_TAG_GPS_IFD = 0x8825
_TAG_DATETIME_ORIGINAL = 0x9003
_TAG_DATETIME_DIGITIZED = 0x9004

_TIFF_TYPE_ASCII = 2
_TIFF_TYPE_LONG = 4
_MAX_IFD_ENTRIES = 512

_MARKER_NAMES: dict[int, str] = {
    0xC0: "SOF0",
    0xC1: "SOF1",
    0xC2: "SOF2",
    0xC3: "SOF3",
    0xC4: "DHT",
    0xC8: "JPG",
    0xCC: "DAC",
    0xD8: "SOI",
    0xD9: "EOI",
    0xDA: "SOS",
    0xDB: "DQT",
    0xDC: "DNL",
    0xDD: "DRI",
    0xFE: "COM",
}

_BRAND_CANONICAL: dict[str, str] = {
    "apple": "Apple",
    "samsung": "Samsung",
    "google": "Google",
    "pixel": "Google",
    "xiaomi": "Xiaomi",
    "redmi": "Xiaomi",
    "poco": "Xiaomi",
    "oneplus": "OnePlus",
    "oppo": "Oppo",
    "vivo": "Vivo",
    "huawei": "Huawei",
    "honor": "Honor",
    "motorola": "Motorola",
    "sony": "Sony",
    "nothing": "Nothing",
    "realme": "Realme",
    "asus": "Asus",
    "lg": "LG",
    "nokia": "Nokia",
}


def is_jpeg(data: bytes | bytearray) -> bool:
    """Return True if ``data`` starts with the JPEG SOI magic (``FF D8``)."""
    return len(data) >= 2 and bytes(data[:2]) == JPEG_SOI


def _marker_name(code: int) -> str:
    if code in _MARKER_NAMES:
        return _MARKER_NAMES[code]
    if 0xE0 <= code <= 0xEF:
        return f"APP{code - 0xE0}"
    if 0xD0 <= code <= 0xD7:
        return f"RST{code - 0xD0}"
    return f"0x{code:02X}"


def _classify_segment(code: int, payload: bytes) -> str:
    if code == _MARKER_APP0:
        if payload.startswith(b"JFIF\x00"):
            return "jfif"
        if payload.startswith(b"JFXX\x00"):
            return "jfxx"
        return "app0"
    if code == _MARKER_APP1:
        if payload.startswith(EXIF_PREFIX):
            return "exif"
        if payload.startswith(XMP_PREFIX) or payload.startswith(XMP_EXT_PREFIX):
            return "xmp"
        return "app1"
    if code == _MARKER_COM:
        return "comment"
    if code == _MARKER_SOS:
        return "sos"
    return _marker_name(code).lower()


def _iter_jpeg_segments(
    buf: bytes,
) -> tuple[list[tuple[int, int, bytes, bytes]], bytes, str | None]:
    """Parse JPEG segments up to SOS/EOI.

    Returns ``(segments, tail, error)`` where each segment tuple is
    ``(code, offset, raw_bytes, payload_bytes)`` and ``tail`` is the verbatim
    remainder starting at ``SOS`` (or ``EOI``). On malformed structure,
    returns ``error`` describing the problem.
    """
    n = len(buf)
    if n < 2 or buf[:2] != JPEG_SOI:
        return [], buf, "missing JPEG SOI marker"

    segments: list[tuple[int, int, bytes, bytes]] = []
    pos = 2
    while pos < n:
        marker_start = pos
        if buf[pos] != 0xFF:
            return segments, buf[marker_start:], f"expected 0xFF marker prefix at offset {pos}"
        while pos < n and buf[pos] == 0xFF:
            pos += 1
        if pos >= n:
            return segments, buf[marker_start:], "truncated JPEG marker"

        code = buf[pos]
        pos += 1
        if code == 0x00:
            return segments, buf[marker_start:], f"unexpected stuffed 0xFF00 byte at offset {marker_start}"

        if code == _MARKER_EOI:
            return segments, buf[marker_start:], None

        if code == _MARKER_TEM or code == _MARKER_SOI or (0xD0 <= code <= 0xD7):
            segments.append((code, marker_start, buf[marker_start:pos], b""))
            continue

        if pos + 2 > n:
            return segments, buf[marker_start:], f"truncated length for {_marker_name(code)} at offset {marker_start}"

        seg_len = struct.unpack_from(">H", buf, pos)[0]
        if seg_len < 2:
            return segments, buf[marker_start:], f"invalid length {seg_len} for {_marker_name(code)} at offset {marker_start}"

        seg_end = pos + seg_len
        if seg_end > n:
            return segments, buf[marker_start:], f"segment {_marker_name(code)} extends past EOF at offset {marker_start}"

        if code == _MARKER_SOS:
            segments.append((code, marker_start, buf[marker_start:seg_end], buf[pos + 2 : seg_end]))
            return segments, buf[marker_start:], None

        segments.append((code, marker_start, buf[marker_start:seg_end], buf[pos + 2 : seg_end]))
        pos = seg_end

    return segments, b"", "missing JPEG SOS/EOI marker"


def _read_ifd(tiff: bytes, offset: int, endian: str) -> dict[int, tuple[int, int, bytes]]:
    tlen = len(tiff)
    if offset < 0 or offset + 2 > tlen:
        return {}
    count = struct.unpack_from(f"{endian}H", tiff, offset)[0]
    count = min(count, _MAX_IFD_ENTRIES)
    entries: dict[int, tuple[int, int, bytes]] = {}
    base = offset + 2
    for i in range(count):
        eoff = base + i * 12
        if eoff + 12 > tlen:
            break
        tag, field_type, value_count = struct.unpack_from(f"{endian}HHI", tiff, eoff)
        raw_val = tiff[eoff + 8 : eoff + 12]
        entries[tag] = (field_type, value_count, raw_val)
    return entries


def _decode_tiff_ascii(tiff: bytes, field_type: int, value_count: int, raw_val: bytes, endian: str) -> str | None:
    if field_type != _TIFF_TYPE_ASCII or value_count == 0:
        return None
    if value_count <= 4:
        chunk = raw_val[:value_count]
    else:
        val_off = struct.unpack(f"{endian}I", raw_val)[0]
        if val_off + value_count > len(tiff):
            return None
        chunk = tiff[val_off : val_off + value_count]
    text = chunk.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
    return text or None


def _decode_tiff_long(field_type: int, value_count: int, raw_val: bytes, endian: str) -> int | None:
    if field_type != _TIFF_TYPE_LONG or value_count != 1:
        return None
    return struct.unpack(f"{endian}I", raw_val)[0]


def _parse_exif_summary(payload: bytes) -> dict[str, Any]:
    """Best-effort pure-Python summary of an Exif APP1 payload."""
    info: dict[str, Any] = {
        "has_gps": False,
        "make": None,
        "model": None,
        "software": None,
        "datetime_original": None,
    }
    if not payload.startswith(EXIF_PREFIX):
        return info
    tiff = payload[len(EXIF_PREFIX) :]
    if len(tiff) < 8:
        return info
    order = tiff[:2]
    if order == b"II":
        endian = "<"
    elif order == b"MM":
        endian = ">"
    else:
        return info
    magic = struct.unpack_from(f"{endian}H", tiff, 2)[0]
    if magic != 42:
        return info
    ifd0_off = struct.unpack_from(f"{endian}I", tiff, 4)[0]
    ifd0 = _read_ifd(tiff, ifd0_off, endian)
    if _TAG_GPS_IFD in ifd0:
        info["has_gps"] = True
    if _TAG_MAKE in ifd0:
        info["make"] = _decode_tiff_ascii(tiff, *ifd0[_TAG_MAKE], endian)
    if _TAG_MODEL in ifd0:
        info["model"] = _decode_tiff_ascii(tiff, *ifd0[_TAG_MODEL], endian)
    if _TAG_SOFTWARE in ifd0:
        info["software"] = _decode_tiff_ascii(tiff, *ifd0[_TAG_SOFTWARE], endian)
    if _TAG_EXIF_IFD in ifd0:
        exif_off = _decode_tiff_long(*ifd0[_TAG_EXIF_IFD], endian)
        if exif_off is not None:
            exif_ifd = _read_ifd(tiff, exif_off, endian)
            if _TAG_DATETIME_ORIGINAL in exif_ifd:
                info["datetime_original"] = _decode_tiff_ascii(
                    tiff, *exif_ifd[_TAG_DATETIME_ORIGINAL], endian
                )
    return info


def inspect_jpeg_markers(data: bytes | bytearray) -> dict[str, Any]:
    """Inspect JPEG markers and basic EXIF tags without modifying ``data``."""
    buf = bytes(data)
    result: dict[str, Any] = {
        "is_jpeg": is_jpeg(buf),
        "valid": False,
        "markers": [],
        "segments": [],
        "has_app1": False,
        "has_exif": False,
        "has_xmp": False,
        "has_gps": False,
        "make": None,
        "model": None,
        "software": None,
        "datetime_original": None,
        "error": None,
    }
    if not result["is_jpeg"]:
        result["error"] = "not a JPEG stream"
        return result

    segments, _tail, error = _iter_jpeg_segments(buf)
    result["markers"] = ["SOI"]
    for code, offset, raw, payload in segments:
        name = _marker_name(code)
        kind = _classify_segment(code, payload)
        result["markers"].append(name)
        result["segments"].append({
            "marker": name,
            "code": code,
            "offset": offset,
            "length": len(raw),
            "kind": kind,
        })
        if code == _MARKER_APP1:
            result["has_app1"] = True
            if kind == "exif":
                result["has_exif"] = True
                summary = _parse_exif_summary(payload)
                if summary["has_gps"]:
                    result["has_gps"] = True
                for key in ("make", "model", "software", "datetime_original"):
                    if result[key] is None and summary[key] is not None:
                        result[key] = summary[key]
            elif kind == "xmp":
                result["has_xmp"] = True

    result["valid"] = error is None
    result["error"] = error
    return result


def _should_strip_segment(
    code: int,
    payload: bytes,
    *,
    strip_all_app1: bool,
    strip_xmp: bool,
    strip_com: bool,
) -> bool:
    if code == _MARKER_APP1:
        if strip_all_app1:
            return True
        if payload.startswith(EXIF_PREFIX):
            return True
        if strip_xmp and (payload.startswith(XMP_PREFIX) or payload.startswith(XMP_EXT_PREFIX)):
            return True
    if strip_com and code == _MARKER_COM:
        return True
    return False


def strip_jpeg_exif(
    data: bytes | bytearray,
    *,
    strip_all_app1: bool = False,
    strip_xmp: bool = True,
    strip_com: bool = False,
    strict: bool = False,
) -> bytes:
    """Losslessly strip EXIF ``APP1`` (and optional XMP / ``COM``) segments from JPEG bytes.

    Non-JPEG inputs and malformed JPEG streams are returned unchanged unless
    ``strict=True``, in which case ``InvalidRequest`` is raised.
    """
    buf = bytes(data)
    if not is_jpeg(buf):
        if strict:
            raise InvalidRequest("expected JPEG bytes (missing FF D8 SOI marker)")
        return buf

    segments, tail, error = _iter_jpeg_segments(buf)
    if error is not None:
        if strict:
            raise InvalidRequest(f"invalid JPEG stream: {error}")
        return buf

    parts: list[bytes] = [JPEG_SOI]
    for code, _offset, raw, payload in segments:
        if code == _MARKER_SOS:
            continue
        if _should_strip_segment(
            code,
            payload,
            strip_all_app1=strip_all_app1,
            strip_xmp=strip_xmp,
            strip_com=strip_com,
        ):
            continue
        parts.append(raw)
    parts.append(tail)
    return b"".join(parts)


def device_exif_identity(device: Any) -> tuple[str, str]:
    """Extract normalized ``(make, model)`` strings from an SDK device object or dict."""
    if device is None:
        return "", ""

    def _get(*keys: str) -> str:
        for k in keys:
            val = device.get(k) if isinstance(device, Mapping) else getattr(device, k, None)
            if val is not None:
                text = str(val).strip()
                if text:
                    return text
        return ""

    raw_make = _get("device_brand", "manufacturer", "brand")
    model = _get("device_type", "model", "device_model")
    make = _BRAND_CANONICAL.get(raw_make.lower(), raw_make) if raw_make else ""
    return make, model


def _format_exif_datetime(captured_at: datetime | str | None) -> str:
    if isinstance(captured_at, str) and captured_at.strip():
        return captured_at.strip()
    dt = captured_at if isinstance(captured_at, datetime) else datetime.now(timezone.utc)
    return dt.strftime("%Y:%m:%d %H:%M:%S")


def _build_pillow_exif_bytes(
    *,
    existing_exif_payload: bytes | None,
    make: str,
    model: str,
    dt_str: str,
    strip_gps: bool,
) -> bytes | None:
    """Build a fresh EXIF ``APP1`` payload via optional ``Pillow``.

    Returns ``None`` if ``Pillow`` is not installed or serialization fails /
    exceeds the JPEG segment size limit.
    """
    try:
        from PIL import Image
    except ImportError:
        return None

    try:
        exif = Image.Exif()
        if not strip_gps and existing_exif_payload:
            try:
                exif.load(existing_exif_payload)
            except Exception:
                exif = Image.Exif()

        # Remove software tags that leak editing tools / ffmpeg / Pillow.
        exif.pop(_TAG_SOFTWARE, None)
        if strip_gps:
            exif.pop(_TAG_GPS_IFD, None)

        if make:
            exif[_TAG_MAKE] = make
        if model:
            exif[_TAG_MODEL] = model
        exif[_TAG_DATETIME] = dt_str

        exif_ifd = exif.get_ifd(_TAG_EXIF_IFD)
        exif_ifd[_TAG_DATETIME_ORIGINAL] = dt_str
        exif_ifd[_TAG_DATETIME_DIGITIZED] = dt_str
        exif[_TAG_EXIF_IFD] = exif_ifd

        raw = exif.tobytes()
        if not raw.startswith(EXIF_PREFIX):
            raw = EXIF_PREFIX + raw
        if len(raw) > _MAX_EXIF_PAYLOAD:
            return None
        return raw
    except Exception:
        return None


def _insert_app1_segment(
    segments: list[tuple[int, int, bytes, bytes]],
    tail: bytes,
    exif_payload: bytes,
    *,
    strip_xmp: bool,
    strip_com: bool,
) -> bytes:
    """Rebuild JPEG bytes with ``exif_payload`` placed right after SOI / leading APP0."""
    new_seg = b"\xff\xe1" + struct.pack(">H", len(exif_payload) + 2) + exif_payload
    parts: list[bytes] = [JPEG_SOI]
    inserted = False
    for code, _offset, raw, payload in segments:
        if code == _MARKER_SOS:
            continue
        if _should_strip_segment(
            code,
            payload,
            strip_all_app1=False,
            strip_xmp=strip_xmp,
            strip_com=strip_com,
        ):
            continue
        if not inserted and code == _MARKER_APP0:
            parts.append(raw)
            parts.append(new_seg)
            inserted = True
            continue
        if not inserted:
            parts.append(new_seg)
            inserted = True
        parts.append(raw)
    if not inserted:
        parts.append(new_seg)
    parts.append(tail)
    return b"".join(parts)


def align_jpeg_exif(
    data: bytes | bytearray,
    *,
    device: Any = None,
    make: str | None = None,
    model: str | None = None,
    captured_at: datetime | str | None = None,
    strip_gps: bool = True,
    strip_xmp: bool = True,
    strip_com: bool = True,
    use_pillow: bool = True,
) -> bytes:
    """Sanitize and align JPEG EXIF metadata without re-encoding pixels.

    - Non-JPEG or malformed JPEG streams are returned unchanged.
    - Existing EXIF ``APP1`` (and optional XMP / ``COM``) segments are stripped.
    - When optional ``Pillow`` is available (and ``use_pillow=True``), a clean
      ``APP1`` EXIF block containing ``Make``/``Model`` (from ``device`` or
      explicit args) and ``DateTimeOriginal`` is spliced losslessly into the
      JPEG header. ``GPSInfo`` is removed when ``strip_gps=True`` and
      ``Software`` is always omitted.
    - When ``Pillow`` is unavailable (or ``use_pillow=False``), cleanly falls
      back to pure-Python ``APP1``/EXIF stripping.
    """
    buf = bytes(data)
    if not is_jpeg(buf):
        return buf

    segments, tail, error = _iter_jpeg_segments(buf)
    if error is not None:
        return buf

    if use_pillow:
        existing_exif: bytes | None = None
        for code, _offset, _raw, payload in segments:
            if code == _MARKER_APP1 and payload.startswith(EXIF_PREFIX):
                existing_exif = payload
                break

        dev_make, dev_model = device_exif_identity(device)
        final_make = dev_make if make is None else make.strip()
        final_model = dev_model if model is None else model.strip()
        dt_str = _format_exif_datetime(captured_at)

        exif_payload = _build_pillow_exif_bytes(
            existing_exif_payload=existing_exif,
            make=final_make,
            model=final_model,
            dt_str=dt_str,
            strip_gps=strip_gps,
        )
        if exif_payload is not None:
            return _insert_app1_segment(
                segments,
                tail,
                exif_payload,
                strip_xmp=strip_xmp,
                strip_com=strip_com,
            )

    return strip_jpeg_exif(buf, strip_xmp=strip_xmp, strip_com=strip_com)


def prepare_photo_bytes(
    data: bytes | bytearray,
    *,
    device: Any = None,
    align_exif: bool = False,
    strip_gps: bool = True,
    captured_at: datetime | str | None = None,
) -> bytes:
    """Prepare photo bytes for upload.

    When ``align_exif=False`` (the default), returns ``bytes(data)`` unchanged
    for 100% backward compatibility.
    """
    buf = bytes(data)
    if not align_exif:
        return buf
    return align_jpeg_exif(
        buf,
        device=device,
        strip_gps=strip_gps,
        captured_at=captured_at,
    )


__all__ = [
    "align_jpeg_exif",
    "device_exif_identity",
    "inspect_jpeg_markers",
    "is_jpeg",
    "prepare_photo_bytes",
    "strip_jpeg_exif",
]
