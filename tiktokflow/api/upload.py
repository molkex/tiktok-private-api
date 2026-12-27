"""Video and photo-carousel upload flow for the TikTok mobile API.

Flow:
  1. GET  /aweme/v1/upload/authkey/  — fetch STS credentials for VOD / ImageX.
  2. GET  /top/v1?Action=ApplyUploadInner (or ApplyImageUpload) — allocate upload node (AWS SigV4).
  3. POST https://{UploadHost}/upload/v1/{StoreUri} — upload raw media bytes.
  4. POST /top/v1?Action=CommitUploadInner (or CommitImageUpload) — commit media (AWS SigV4).
  5. POST /aweme/v1/create/photo/ (iOS) or /aweme/v1/create/aweme/ (Android / video) — publish item via signed mobile transport.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import plistlib
import shutil
import struct
import subprocess
import tempfile
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Literal, Mapping, Sequence
from urllib.parse import quote, urlparse

from ..core.media import validate_video_file
from ..core.media_meta import prepare_photo_bytes, strip_mp4_metadata
from ..errors import InvalidRequest, TikTokError
from ..transport.base import MobileTransport

log = logging.getLogger(__name__)

UPLOAD_AUTHKEY = "/aweme/v1/upload/authkey/"
CREATE_AWEME = "/aweme/v1/create/aweme/"
CREATE_PHOTO = "/aweme/v1/create/photo/"

# Verified empty C2PA template shared by the photo builder and the opt-in video
# parity preset (decompiled CreateAweme builder / 48.2.4 capture).
_EMPTY_C2PA_INFO = json.dumps({
    "c2pa_extra_data": '{"aigc_percentage_type":0}',
    "first_aigc_src": "",
    "total_err": 0,
    "total_img": 0,
    "is_tiktok": False,
    "upload_dur": 0,
    "dedup_src": "",
    "first_src": "",
    "last_src": "",
    "dedup_err": "",
    "last_aigc_src": "",
    "total_src": 0,
    "aigc_src": "",
    "is_capcut": False,
    "total_vid": 0,
    "total_audio": 0,
}, separators=(",", ":"))

# Opt-in video parity preset defaults (Android 48.2.4 capture + decompiled
# common CreateAweme builder). Default upload_video payloads stay unchanged.
DEFAULT_VIDEO_SHOOT_WAY = "direct_shoot"
DEFAULT_VIDEO_CONTENT_SOURCE = "upload"
DEFAULT_VIDEO_NOW_MEDIA_TYPE = "video"
DEFAULT_VIDEO_FILE_FPS = "30.00"

# Verified Live Photo constants (TikTok ImagePostData / LivePhotoStruct / PhotoPostContentKt).
LIVE_PHOTO_TYPE_STATIC = 0
LIVE_PHOTO_TYPE_LIVE = 1
LIVE_PHOTO_TYPE_LOOP = 2
LIVE_PHOTO_ORIGINAL_UPLOAD = 0
LIVE_PHOTO_ORIGINAL_SHOOT = 1
_LIVE_PHOTO_TYPES = frozenset({LIVE_PHOTO_TYPE_STATIC, LIVE_PHOTO_TYPE_LIVE, LIVE_PHOTO_TYPE_LOOP})
_LIVE_PHOTO_ORIGINALS = frozenset({LIVE_PHOTO_ORIGINAL_UPLOAD, LIVE_PHOTO_ORIGINAL_SHOOT, 2})
_PVT_STILL_EXTS = (".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp")
_PVT_MOTION_EXTS = (".mov", ".mp4", ".m4v")
_HEIC_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis"})

# VOD/ImageX control-plane — the TikTok TOP gateway (Frida-captured + verified).
VOD_HOST = "api-va.tiktokv.com"
VOD_PATH = "/top/v1"
VOD_REGION = "sdwdmwlll"          # fixed ByteDance internal region (NOT geographic)
VOD_SERVICE_VOD = "vod"
VOD_SERVICE_IMAGEX = "imagex"     # ImageX actions sign against the imagex service
VOD_VERSION = "2020-11-19"        # default (VOD service)
VOD_VERSION_BY_SERVICE = {
    VOD_SERVICE_VOD: "2020-11-19",
    VOD_SERVICE_IMAGEX: "2018-08-01",  # ImageX ApplyImageUpload API version (volcengine)
}
VOD_STORE_REGION = "US"
VOD_REQ_REGION = "US"
UPLOAD_EXPIRES = "31536000"

# Chunk sizes kept for backward import compatibility (async_endpoints.py). The
# verified VOD flow uploads the whole file in one POST; these are unused here.
CHUNK = 10 * 1024 * 1024
MIN_SINGLE_CHUNK = 5 * 1024 * 1024

# --- Legacy/deprecated symbols kept ONLY for backward import compatibility
# with tiktokflow/android/async_endpoints.py (AsyncAndroidClient), which still
# implements the old, now-confirmed-wrong "POST upload/video/ -> chunked PUT to
# a returned upload_url" flow. That module needs the same authkey/VOD rewrite
# this file just got, tracked separately.
UPLOAD_VIDEO_INIT = "/aweme/v1/upload/video/"  # confirmed NOT a real endpoint
UPLOAD_IMAGE_INIT = "/aweme/v1/upload/image/"  # unconfirmed, same guess pattern
_UPLOAD_URL_KEYS = ("upload_url", "video_upload_url", "url")
_UPLOAD_ID_KEYS = ("upload_id", "video_id", "vid")


def _extract(data: dict[str, Any], keys: tuple[str, ...]) -> str:
    for k in keys:
        v = data.get(k)
        if v:
            return str(v)
    return ""


def _chunking(size: int) -> tuple[int, int]:
    """Legacy helper (async_endpoints.py). Returns (chunk_size, total_chunks);
    files < 5MB go in a single chunk. Unused by the verified VOD flow."""
    if size <= MIN_SINGLE_CHUNK:
        return size, 1
    total = size // CHUNK
    return CHUNK, max(1, total)


# authkey advertises the VOD/ImageX cluster that serves the account's region.
# Apply/commit against a different cluster fails the commit with 30413
# "video not found" (seen on region=DE, ams2a vs cdg3a).
_AUTHKEY_VIDEO_HOST_KEYS = ("videoHostName", "VideoHostName", "video_host_name")
_AUTHKEY_IMAGE_HOST_KEYS = ("imageHostName", "ImageHostName", "image_host_name")
_AUTHKEY_REGION_KEYS = ("uploadRegion", "UploadRegion", "upload_region")
_STALE_AUTHKEY_CODES = frozenset({"100029"})
_VIDEO_NOT_FOUND_CODES = frozenset({"30413"})
_COMMIT_NOT_FOUND_RETRY_DELAY = 0.25


def _normalize_host(value: Any) -> str:
    """Accept 'host', 'host:443' or a full URL and return the bare hostname."""
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "//" + text
    return urlparse(text).hostname or ""


def _authkey_credentials(creds: dict[str, Any], *, service: str) -> tuple[dict[str, Any], str]:
    """Return ``(authorization2, upload_host)`` from an upload/authkey response.

    ``upload_host`` is the region-aware cluster advertised as
    ``videoHostName`` (``video_config``) or ``imageHostName`` (``img_config``).
    It is empty when the response does not carry one, so callers fall back to
    the transport ``base_url`` / ``VOD_HOST``.
    """
    if service == VOD_SERVICE_IMAGEX:
        cfg = creds.get("img_config") or creds.get("photo_upload_config") or {}
        auth_src = creds.get("photo_upload_config") or cfg
        host = _normalize_host(
            _extract(cfg, _AUTHKEY_IMAGE_HOST_KEYS) or _extract(auth_src, _AUTHKEY_IMAGE_HOST_KEYS)
        )
        auth2 = auth_src.get("authorization2") or cfg.get("authorization2") or {}
    else:
        cfg = creds.get("video_config") or {}
        auth2 = cfg.get("authorization2") or {}
        host = _normalize_host(_extract(cfg, _AUTHKEY_VIDEO_HOST_KEYS))
    return auth2, host


def _authkey_live_photo_credentials(creds: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Return ``(live_photo_authorization2, upload_host)`` for Live Photo motion video.

    Decompiled ``UploadVideoConfig`` exposes ``live_photo_authorization2`` inside
    ``video_config``; falls back to ``video_config.authorization2`` when absent.
    """
    cfg = creds.get("video_config") or {}
    host = _normalize_host(_extract(cfg, _AUTHKEY_VIDEO_HOST_KEYS))
    auth2 = cfg.get("live_photo_authorization2") or cfg.get("authorization2") or {}
    return auth2, host


def _photo_create_endpoint(dev: Any, create_endpoint: str | None = None) -> str:
    """Resolve the publish endpoint for photo/Live Photo carousels.

    Explicit ``create_endpoint`` always wins. Otherwise iOS devices default to
    ``/aweme/v1/create/photo/`` (the working path on imported sessions) while
    Android stays on ``/aweme/v1/create/aweme/``.
    """
    if create_endpoint:
        ep = str(create_endpoint).strip()
        if ep:
            return ep
    platform = str(getattr(dev, "device_platform", "") or "").strip().lower()
    if platform == "iphone":
        return CREATE_PHOTO
    return CREATE_AWEME


def _video_create_endpoint(create_endpoint: str | None = None) -> str:
    """Resolve the publish endpoint for video posts.

    Explicit ``create_endpoint`` always wins. Otherwise both iOS and Android
    stay on ``/aweme/v1/create/aweme/`` (current default behavior).
    """
    if create_endpoint:
        ep = str(create_endpoint).strip()
        if ep:
            return ep
    return CREATE_AWEME


@dataclass(frozen=True)
class LivePhotoSlide:
    """A single carousel slide backed by a still image and companion motion video."""

    still: str
    motion: str
    duration: float | None = None
    live_photo_type: int = LIVE_PHOTO_TYPE_LIVE
    original: int = LIVE_PHOTO_ORIGINAL_UPLOAD
    alt_text: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_pvt(
        cls,
        pvt_path: str | os.PathLike[str],
        *,
        live_photo_type: int = LIVE_PHOTO_TYPE_LIVE,
        original: int = LIVE_PHOTO_ORIGINAL_UPLOAD,
        alt_text: str = "",
    ) -> "LivePhotoSlide":
        """Load a :class:`LivePhotoSlide` from an Apple ``.pvt`` Live Photo bundle."""
        return parse_pvt_bundle(
            pvt_path,
            live_photo_type=live_photo_type,
            original=original,
            alt_text=alt_text,
        )


def parse_pvt_bundle(
    pvt_path: str | os.PathLike[str],
    *,
    live_photo_type: int = LIVE_PHOTO_TYPE_LIVE,
    original: int = LIVE_PHOTO_ORIGINAL_UPLOAD,
    alt_text: str = "",
) -> LivePhotoSlide:
    """Parse an Apple ``.pvt`` Live Photo bundle directory.

    Locates the still frame (``.heic``/``.heif``/``.jpg``/``.jpeg``/``.png``/``.webp``),
    companion motion video (``.mov``/``.mp4``/``.m4v``), and optional ``metadata.plist``.
    """
    root = os.fspath(pvt_path)
    if not os.path.isdir(root):
        raise InvalidRequest(f"live photo .pvt bundle is not a directory: {root}")
    if live_photo_type not in _LIVE_PHOTO_TYPES:
        raise InvalidRequest(f"unsupported live_photo_type: {live_photo_type!r}")
    if original not in _LIVE_PHOTO_ORIGINALS:
        raise InvalidRequest(f"unsupported live_photo original flag: {original!r}")

    entries = sorted(
        name for name in os.listdir(root)
        if not name.startswith(".") and os.path.isfile(os.path.join(root, name))
    )

    still_path = ""
    for ext in _PVT_STILL_EXTS:
        for name in entries:
            if name.lower().endswith(ext):
                still_path = os.path.join(root, name)
                break
        if still_path:
            break

    motion_path = ""
    for ext in _PVT_MOTION_EXTS:
        for name in entries:
            if name.lower().endswith(ext):
                motion_path = os.path.join(root, name)
                break
        if motion_path:
            break

    if not still_path:
        raise InvalidRequest(f"live photo .pvt bundle missing still image: {root}")
    if not motion_path:
        raise InvalidRequest(f"live photo .pvt bundle missing motion video: {root}")

    metadata: dict[str, Any] = {}
    for name in entries:
        if name.lower() == "metadata.plist":
            plist_path = os.path.join(root, name)
            try:
                with open(plist_path, "rb") as fh:
                    parsed = plistlib.load(fh)
                if isinstance(parsed, dict):
                    metadata = parsed
            except Exception as exc:
                log.warning("Could not parse %s: %s", plist_path, exc)
            break

    return LivePhotoSlide(
        still=still_path,
        motion=motion_path,
        duration=None,
        live_photo_type=live_photo_type,
        original=original,
        alt_text=alt_text,
        metadata=metadata,
    )


def _normalize_photo_slide(entry: Any) -> str | LivePhotoSlide:
    """Validate and normalize one ``upload_photo`` entry into a path or :class:`LivePhotoSlide`."""
    if isinstance(entry, LivePhotoSlide):
        slide = entry
    elif isinstance(entry, (str, os.PathLike)):
        path = os.fspath(entry)
        if os.path.isdir(path):
            slide = parse_pvt_bundle(path)
        elif os.path.isfile(path):
            return path
        else:
            raise InvalidRequest(f"no such file: {path}")
    elif isinstance(entry, tuple) and len(entry) == 2:
        still, motion = entry
        slide = LivePhotoSlide(still=os.fspath(still), motion=os.fspath(motion))
    elif isinstance(entry, Mapping):
        if "still" not in entry or "motion" not in entry:
            raise InvalidRequest("live photo slide mapping must contain 'still' and 'motion' keys")
        raw_dur = entry.get("duration")
        dur: float | None = None
        if raw_dur is not None:
            try:
                dur = float(raw_dur)
            except (TypeError, ValueError) as exc:
                raise InvalidRequest(f"invalid live photo duration: {raw_dur!r}") from exc
        raw_meta = entry.get("metadata")
        slide = LivePhotoSlide(
            still=os.fspath(entry["still"]),
            motion=os.fspath(entry["motion"]),
            duration=dur,
            live_photo_type=int(entry.get("live_photo_type", LIVE_PHOTO_TYPE_LIVE)),
            original=int(entry.get("original", LIVE_PHOTO_ORIGINAL_UPLOAD)),
            alt_text=str(entry.get("alt_text", "") or ""),
            metadata=dict(raw_meta) if isinstance(raw_meta, Mapping) else {},
        )
    else:
        raise InvalidRequest(f"unsupported upload_photo slide entry: {entry!r}")

    if not os.path.isfile(slide.still):
        raise InvalidRequest(f"no such live photo still file: {slide.still}")
    if not os.path.isfile(slide.motion):
        raise InvalidRequest(f"no such live photo motion file: {slide.motion}")
    if slide.live_photo_type not in _LIVE_PHOTO_TYPES:
        raise InvalidRequest(f"unsupported live_photo_type: {slide.live_photo_type!r}")
    if slide.original not in _LIVE_PHOTO_ORIGINALS:
        raise InvalidRequest(f"unsupported live_photo original flag: {slide.original!r}")
    return slide


def _is_heic_bytes(data: bytes) -> bool:
    """Return True if ``data`` begins with an ISO BMFF HEIC/HEIF ``ftyp`` header."""
    if len(data) < 12 or data[4:8] != b"ftyp":
        return False
    box_size = struct.unpack_from(">I", data, 0)[0]
    if data[8:12] in _HEIC_BRANDS:
        return True
    end = min(len(data), box_size if box_size >= 16 else len(data), 64)
    for pos in range(16, end - 3, 4):
        if data[pos:pos + 4] in _HEIC_BRANDS:
            return True
    return False


def _prepare_still_image_bytes(data: bytes, path: str = "") -> bytes:
    """Best-effort transcode HEIC/HEIF still bytes to JPEG for ImageX compatibility.

    Non-HEIC payloads pass through unchanged. Tries ``pillow_heif`` + ``Pillow``,
    then macOS ``sips``, then ``ffmpeg``; if no converter is available, logs a
    warning and returns raw bytes unchanged.
    """
    if not _is_heic_bytes(data):
        return data

    # 1. pillow_heif + Pillow
    try:
        import pillow_heif  # type: ignore[import-not-found]
        from PIL import Image  # type: ignore[import-not-found]

        pillow_heif.register_heif_opener()
        with Image.open(io.BytesIO(data)) as img:
            out = io.BytesIO()
            img.convert("RGB").save(out, format="JPEG", quality=92)
            return out.getvalue()
    except Exception:
        pass

    # 2. macOS sips
    sips = shutil.which("sips")
    if sips:
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "in.heic")
            dst = os.path.join(td, "out.jpg")
            with open(src, "wb") as fh:
                fh.write(data)
            try:
                proc = subprocess.run(
                    [sips, "-s", "format", "jpeg", src, "--out", dst],
                    capture_output=True,
                    timeout=30,
                )
                if proc.returncode == 0 and os.path.isfile(dst):
                    with open(dst, "rb") as fh:
                        converted = fh.read()
                    if converted.startswith(b"\xff\xd8"):
                        return converted
            except Exception:
                pass

    # 3. ffmpeg
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "in.heic")
            dst = os.path.join(td, "out.jpg")
            with open(src, "wb") as fh:
                fh.write(data)
            try:
                proc = subprocess.run(
                    [ffmpeg, "-y", "-i", src, "-frames:v", "1", "-q:v", "2", dst],
                    capture_output=True,
                    timeout=30,
                )
                if proc.returncode == 0 and os.path.isfile(dst):
                    with open(dst, "rb") as fh:
                        converted = fh.read()
                    if converted.startswith(b"\xff\xd8"):
                        return converted
            except Exception:
                pass

    log.warning(
        "HEIC/HEIF still image%s could not be transcoded to JPEG (no pillow_heif/sips/ffmpeg); sending raw bytes",
        f" ({os.path.basename(path)})" if path else "",
    )
    return data


def _iter_bmff_boxes(data: bytes | bytearray | memoryview, start: int, end: int) -> Iterable[tuple[bytes, int, int]]:
    """Yield ``(box_type, payload_start, box_end)`` tuples inside ``data[start:end]``."""
    pos = start
    limit = min(end, len(data))
    while pos + 8 <= limit:
        size = struct.unpack_from(">I", data, pos)[0]
        box_type = bytes(data[pos + 4:pos + 8])
        hdr = 8
        if size == 1:
            if pos + 16 > limit:
                break
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            hdr = 16
        elif size == 0:
            size = limit - pos
        if size < hdr or pos + size > limit:
            break
        yield box_type, pos + hdr, pos + size
        pos += size


def _read_moov_bytes(path_or_bytes: str | os.PathLike[str] | bytes | bytearray | memoryview) -> bytes:
    """Return the raw payload bytes of the top-level ISO BMFF ``moov`` box, or ``b""``."""
    if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
        buf = bytes(path_or_bytes)
        for box_type, payload_start, box_end in _iter_bmff_boxes(buf, 0, len(buf)):
            if box_type == b"moov":
                return buf[payload_start:box_end]
        return b""
    path = os.fspath(path_or_bytes)
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            total = fh.tell()
            pos = 0
            while pos + 8 <= total:
                fh.seek(pos)
                header = fh.read(8)
                if len(header) < 8:
                    break
                size = struct.unpack_from(">I", header, 0)[0]
                box_type = header[4:8]
                hdr = 8
                if size == 1:
                    ext = fh.read(8)
                    if len(ext) < 8:
                        break
                    size = struct.unpack_from(">Q", ext, 0)[0]
                    hdr = 16
                elif size == 0:
                    size = total - pos
                if size < hdr or pos + size > total:
                    break
                if box_type == b"moov":
                    fh.seek(pos + hdr)
                    return fh.read(size - hdr)
                pos += size
    except OSError:
        return b""
    return b""


def _parse_tkhd_dimensions(payload: bytes) -> tuple[int, int]:
    """Parse display ``(width, height)`` from a ``tkhd`` box, honoring 90/270° rotation."""
    n = len(payload)
    if n < 84:
        return 0, 0
    version = payload[0]
    if version == 0:
        matrix_off = 40
        dim_off = 76
    elif version == 1 and n >= 96:
        matrix_off = 52
        dim_off = 88
    else:
        return 0, 0
    a, b, _u, c, d, _v, _x, _y, _w = struct.unpack_from(">9i", payload, matrix_off)
    raw_w, raw_h = struct.unpack_from(">II", payload, dim_off)
    width = int(round(raw_w / 65536.0))
    height = int(round(raw_h / 65536.0))
    if width <= 0 or height <= 0:
        return 0, 0
    # 90° / 270° rotation matrices swap the axes: |a| < |b| and |d| < |c|.
    if abs(a) < abs(b) and abs(d) < abs(c):
        width, height = height, width
    return width, height


def _parse_mdhd_timescale(payload: bytes) -> int:
    """Parse ``timescale`` from an ``mdhd`` box (v0/v1)."""
    n = len(payload)
    if n < 20:
        return 0
    version = payload[0]
    if version == 0:
        return int(struct.unpack_from(">I", payload, 12)[0])
    if version == 1 and n >= 32:
        return int(struct.unpack_from(">I", payload, 20)[0])
    return 0


def _parse_stts_totals(payload: bytes) -> tuple[int, int]:
    """Return ``(total_samples, total_delta)`` from an ``stts`` box."""
    n = len(payload)
    if n < 8:
        return 0, 0
    entry_count = struct.unpack_from(">I", payload, 4)[0]
    total_samples = 0
    total_delta = 0
    off = 8
    max_entries = min(entry_count, (n - 8) // 8)
    for _ in range(max_entries):
        count, delta = struct.unpack_from(">II", payload, off)
        total_samples += count
        total_delta += count * delta
        off += 8
    return total_samples, total_delta


def _probe_video_metadata_raw(
    path_or_bytes: str | os.PathLike[str] | bytes | bytearray | memoryview,
) -> tuple[int, int, str]:
    """Best-effort pure-Python ISO BMFF probe returning ``(width, height, fps_str)``.

    Missing components are returned as ``0`` / ``""``. Prefers tracks with
    ``hdlr`` handler type ``b"vide"``; falls back to the first track carrying
    video dimensions or timing if no ``hdlr`` box is present.
    """
    moov = _read_moov_bytes(path_or_bytes)
    if not moov:
        return 0, 0, ""

    fallback: tuple[int, int, str] | None = None
    for box_type, trak_start, trak_end in _iter_bmff_boxes(moov, 0, len(moov)):
        if box_type != b"trak":
            continue
        width = 0
        height = 0
        handler_type: bytes | None = None
        timescale = 0
        total_samples = 0
        total_delta = 0

        for child_type, c_start, c_end in _iter_bmff_boxes(moov, trak_start, trak_end):
            if child_type == b"tkhd":
                width, height = _parse_tkhd_dimensions(moov[c_start:c_end])
            elif child_type == b"mdia":
                for m_type, m_start, m_end in _iter_bmff_boxes(moov, c_start, c_end):
                    if m_type == b"hdlr" and (m_end - m_start) >= 12:
                        handler_type = moov[m_start + 8:m_start + 12]
                    elif m_type == b"mdhd":
                        timescale = _parse_mdhd_timescale(moov[m_start:m_end])
                    elif m_type == b"minf":
                        for i_type, i_start, i_end in _iter_bmff_boxes(moov, m_start, m_end):
                            if i_type != b"stbl":
                                continue
                            for s_type, s_start, s_end in _iter_bmff_boxes(moov, i_start, i_end):
                                if s_type == b"stts":
                                    total_samples, total_delta = _parse_stts_totals(moov[s_start:s_end])

        if handler_type is not None and handler_type != b"vide":
            continue

        fps_str = ""
        if timescale > 0 and total_samples > 0 and total_delta > 0:
            fps_val = (total_samples * timescale) / total_delta
            if 0 < fps_val <= 1000:
                fps_str = f"{fps_val:.2f}"

        candidate = (width, height, fps_str)
        if handler_type == b"vide":
            if width > 0 or height > 0 or fps_str:
                return candidate
        elif fallback is None and (width > 0 or height > 0 or fps_str):
            fallback = candidate

    return fallback if fallback is not None else (0, 0, "")


def probe_video_metadata(
    path_or_bytes: str | os.PathLike[str] | bytes | bytearray | memoryview,
) -> tuple[int, int, str]:
    """Probe MP4/MOV display ``(width, height, fps)`` using pure-Python ISO BMFF parsing.

    Reads the video track's ``tkhd`` (honoring 90/270-degree rotation matrices),
    ``mdhd`` timescale, and ``stts`` sample counts/deltas. ``fps`` is formatted
    with two decimals (e.g. ``"24.00"``, ``"25.00"``, ``"60.00"``).

    Falls back cleanly to ``(1080, 1920, DEFAULT_VIDEO_FILE_FPS)`` when boxes
    are missing, unreadable, or the input is not an MP4/MOV stream.
    """
    width, height, fps_str = _probe_video_metadata_raw(path_or_bytes)
    return (
        width if width > 0 else 1080,
        height if height > 0 else 1920,
        fps_str if fps_str else DEFAULT_VIDEO_FILE_FPS,
    )


def _extract_iso_bmff_duration_seconds(data: bytes) -> float:
    """Walk ISO BMFF ``moov`` -> ``mvhd`` (v0/v1) boxes and return duration in seconds."""
    for box_type, moov_start, moov_end in _iter_bmff_boxes(data, 0, len(data)):
        if box_type != b"moov":
            continue
        for ctype, payload_start, payload_end in _iter_bmff_boxes(data, moov_start, moov_end):
            if ctype != b"mvhd":
                continue
            payload_len = payload_end - payload_start
            if payload_len >= 20:
                version = data[payload_start]
                if version == 0:
                    timescale, duration = struct.unpack_from(">II", data, payload_start + 12)
                elif version == 1 and payload_len >= 32:
                    timescale, duration = struct.unpack_from(">IQ", data, payload_start + 20)
                else:
                    timescale, duration = 0, 0
                if timescale > 0 and duration > 0:
                    return round(duration / timescale, 3)
            return 0.0
        return 0.0
    return 0.0


def _extract_video_duration_seconds(meta: Any, fallback_bytes: bytes = b"") -> float:
    """Return video duration in seconds from VOD commit metadata or ISO BMFF fallback."""
    if isinstance(meta, dict) and meta:
        layers: list[dict[str, Any]] = [meta]
        for key in ("VideoMeta", "video_meta", "meta"):
            nested = meta.get(key)
            if isinstance(nested, dict):
                layers.append(nested)
        for layer in layers:
            lowered = {str(k).lower(): v for k, v in layer.items()}
            for key in ("duration", "video_duration"):
                val = lowered.get(key)
                if val is not None and not isinstance(val, bool):
                    try:
                        dur = float(val)
                    except (TypeError, ValueError):
                        dur = 0.0
                    if dur > 0:
                        return round(dur, 3)
    if fallback_bytes:
        return _extract_iso_bmff_duration_seconds(fallback_bytes)
    return 0.0


def _extract_motion_urls(video_obj: Any) -> list[str]:
    if not isinstance(video_obj, dict):
        return []
    urls: list[str] = []
    for addr_key in ("play_addr", "download_addr"):
        addr = video_obj.get(addr_key)
        if isinstance(addr, dict):
            for u in addr.get("url_list") or []:
                if isinstance(u, str) and u and u not in urls:
                    urls.append(u)
    for u in video_obj.get("url_list") or []:
        if isinstance(u, str) and u and u not in urls:
            urls.append(u)
    return urls


def inspect_live_photo_aweme(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Inspect slides in a ``create/photo`` or ``video.detail()`` response for Live Photo metadata."""
    if not isinstance(payload, dict):
        return []
    aweme = payload.get("aweme_detail") or payload.get("aweme") or payload
    if not isinstance(aweme, dict):
        return []
    img_info = aweme.get("image_post_info") or aweme.get("photo_mode_image_info") or aweme
    if not isinstance(img_info, dict):
        return []
    images = img_info.get("images") or img_info.get("image_list") or []
    if not isinstance(images, list):
        return []

    out: list[dict[str, Any]] = []
    for idx, img in enumerate(images):
        if not isinstance(img, dict):
            continue
        lp = img.get("live_photo_info") or img.get("live_photo_struct") or img.get("live_photo") or {}
        if not isinstance(lp, dict):
            lp = {}
        vid = str(lp.get("live_photo_vid") or lp.get("video_id") or "")
        raw_type = lp.get("live_photo_type")
        lp_type: int | None = None
        if isinstance(raw_type, int) and not isinstance(raw_type, bool):
            lp_type = raw_type
        elif isinstance(raw_type, str) and raw_type.isdigit():
            lp_type = int(raw_type)
        video_obj = lp.get("live_photo") or lp.get("video") or lp.get("video_model") or {}
        motion_urls = _extract_motion_urls(video_obj)
        is_lp_flag = bool(lp.get("is_live_photo"))
        is_live_photo = bool(
            is_lp_flag or (lp_type in (LIVE_PHOTO_TYPE_LIVE, LIVE_PHOTO_TYPE_LOOP) and (vid or motion_urls))
        )
        has_motion = bool(is_live_photo and (vid or motion_urls))
        display_img = img.get("display_image") if isinstance(img.get("display_image"), dict) else {}
        out.append({
            "index": idx,
            "is_live_photo": is_live_photo,
            "has_motion": has_motion,
            "live_photo_type": lp_type,
            "video_id": vid,
            "motion_url_count": len(motion_urls),
            "uri": str(img.get("uri") or display_img.get("uri") or ""),
        })
    return out


def verify_live_photo_slide(payload: dict[str, Any], slide_index: int = 2) -> tuple[bool, dict[str, Any]]:
    """Verify that slide ``slide_index`` (0-based, default 2 = 3rd slide) is a Live Photo with motion."""
    slides = inspect_live_photo_aweme(payload)
    if slide_index < 0 or slide_index >= len(slides):
        return False, {
            "index": slide_index,
            "error": "slide_index_out_of_range",
            "slide_count": len(slides),
        }
    slide = slides[slide_index]
    ok = bool(slide["is_live_photo"] and slide["has_motion"])
    return ok, slide


def _authkey_upload_region(creds: dict[str, Any], *, service: str) -> str:
    """Return optional ``uploadRegion`` advertised by upload/authkey."""
    if service == VOD_SERVICE_IMAGEX:
        cfg = creds.get("img_config") or creds.get("photo_upload_config") or {}
        auth_src = creds.get("photo_upload_config") or cfg
        region = _extract(cfg, _AUTHKEY_REGION_KEYS) or _extract(auth_src, _AUTHKEY_REGION_KEYS)
    else:
        cfg = creds.get("video_config") or {}
        region = _extract(cfg, _AUTHKEY_REGION_KEYS)
    return region.strip().upper()


def _is_stale_authkey_error(exc: Any) -> bool:
    """True when ApplyUpload* rejected expired/unknown STS credentials.

    The TOP gateway answers ``CheckAuthenticationError`` / ``100029`` with
    "accessKey ... can not be found"; retrying with a fresh authkey succeeds.
    """
    if str(getattr(exc, "code", "") or "") in _STALE_AUTHKEY_CODES:
        return True
    text = str(exc).lower()
    if "checkauthenticationerror" in text:
        return True
    return "accesskey" in text and "can not be found" in text


def _is_video_not_found_error(exc: Any) -> bool:
    """True when CommitUpload* returned ``30413`` / ``video not found``."""
    if str(getattr(exc, "code", "") or "") in _VIDEO_NOT_FOUND_CODES:
        return True
    return "video not found" in str(exc).lower()


def _is_quic_upload_host(host: str) -> bool:
    """True for QUIC-only TOS upload hostnames (e.g. ``tos-quic-lhr4a.*``)."""
    hostname = _normalize_host(host).lower()
    return hostname.startswith("tos-quic-") or ".quic." in hostname


def _annotate_upload_error(exc: TikTokError, attempted: list[str]) -> InvalidRequest:
    """Attach attempted upload hosts/clusters while preserving error code."""
    code = getattr(exc, "code", None)
    if not attempted:
        return exc if isinstance(exc, InvalidRequest) else InvalidRequest(str(exc), code=code)
    return InvalidRequest(f"{exc} (tried upload hosts: {', '.join(attempted)})", code=code)


class UploadAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    def creator_info(self) -> "dict[str, Any]":
        """Mobile equivalent of the official /v2/post/publish/creator_info/query/.

        The official Content-Posting API uses that call to tell an unreviewed app
        it may only post SELF_ONLY. The mobile client has no such gate — it posts
        at any privacy level (PUBLIC / FRIENDS / SELF_ONLY) directly in
        create/aweme. This returns the upload/posting configuration the app fetches
        before composing (audio/image/sticker configs, size limits), which is the
        closest real endpoint. Privacy is chosen per-post via the create call.
        """
        return self._t.get("/aweme/v1/upload/authkey/", bare=True)

    # ------------------------------------------------------------------
    # Public flow
    # ------------------------------------------------------------------

    def upload_video(
        self,
        path: str,
        *,
        title: str,
        hashtags: Iterable[str] = (),
        music_id: str = "",
        privacy: int | str = 0,
        disable_comment: bool = False,
        disable_duet: bool = False,
        disable_stitch: bool = False,
        cover_ts_ms: int = 0,
        validate: bool = False,
        creation_source: str | None = None,
        creation_source_overrides: dict[str, Any] | None = None,
        strip_metadata: bool = False,
        create_endpoint: str | None = None,
        video_parity: bool = False,
        gzip_body: bool = False,
        video_cover_uri: str = "",
    ) -> dict[str, Any]:
        """Full flow: authkey -> VOD ApplyUploadInner -> POST bytes to TOS ->
        VOD CommitUploadInner -> POST /aweme/v1/create/aweme/.

        The VOD upload half (apply/put/commit) is verified end-to-end. The
        create/aweme half uses the app's normal signed transport; the exact
        winning field set is still being pinned down, so a create failure
        surfaces the upstream message rather than a signing error.

        Pass ``creation_source`` (``None``, ``"camera"``/``"shoot"``, or
        ``"gallery"``/``"upload"``) to apply the corresponding video creation
        preset. ``None`` preserves existing legacy defaults verbatim.

        Pass ``creation_source_overrides`` (keys: ``shoot_way``,
        ``content_source``, ``record_result``, ``extra_fields``) to apply
        explicit overrides via ``apply_creation_source_overrides(...)`` to the
        ``create/aweme`` payload; explicit overrides layer on top of
        ``creation_source``. ``None`` preserves existing defaults verbatim.

        Pass ``strip_metadata=True`` to losslessly scrub ``udta``, ``meta``,
        GPS, encoder, and XMP boxes via ``strip_mp4_metadata`` before upload
        (replacing them in-place with zero-filled ``free`` boxes so
        ``stco``/``co64`` offsets and ``mdat`` stay untouched; non-MP4 or
        malformed streams pass through unchanged). ``False`` (default) uploads
        file bytes unchanged.

        Pass ``create_endpoint`` to explicitly override the publish endpoint
        (defaults to ``/aweme/v1/create/aweme/`` on both iOS and Android).

        Pass ``video_parity=True`` to opt into the 48.2.4 skeleton parity preset
        for the create/aweme payload: ``shoot_way``, 48.2.4-format
        ``tracking_events`` (no ``record_result``), ``duration`` (``%.3f``),
        ``video_cnt=1`` / ``pic_cnt=0`` / ``is_multi_content=0``, ``is_draft`` /
        ``retry_type`` / ``mixed_type``, ``aigc_info``, ``c2pa_info``,
        ``all_creation_used_functions``, ``all_editor_pro_used_functions``,
        ``now_media_type``, ``file_fps``, ``video_cover_uri``, always-present
        ``music_id``, and on iPhone the iOS ``creation_id = {did}{ts}`` format.
        Unverified values (``content_type`` / ``aweme_type``) are NOT guessed;
        pass them via ``creation_source_overrides["extra_fields"]``.

        Pass ``gzip_body=True`` to send the form body gzip-compressed with
        ``Content-Encoding: gzip``, ``x-bd-content-encoding: gzip`` and
        ``Content-Type: application/x-www-form-urlencoded; charset=UTF-8``;
        signing still uses the plain body (matching the wire ``X-SS-STUB``).
        ``False`` (default) keeps the legacy plain body."""
        if not os.path.isfile(path):
            raise InvalidRequest(f"no such file: {path}")
        if validate:
            validate_video_file(path)
        source = _normalize_creation_source(creation_source, allow_none=True)
        if creation_source_overrides is not None:
            _apply_optional_source_overrides({}, creation_source_overrides)

        creds = self._authkey()
        auth2, host = _authkey_credentials(creds, service=VOD_SERVICE_VOD)
        upload_region = _authkey_upload_region(creds, service=VOD_SERVICE_VOD)
        if not auth2:
            raise InvalidRequest(f"upload/authkey response missing video_config.authorization2: {creds}")

        with open(path, "rb") as f:
            data = f.read()
        if strip_metadata:
            data = strip_mp4_metadata(data)
        probed_w, probed_h, probed_fps = _probe_video_metadata_raw(data)

        vid, meta = self._vod_upload_file(
            data, auth2, service=VOD_SERVICE_VOD, file_type="video",
            host=host, upload_region=upload_region, refresh_auth=self._authkey,
        )
        data_params = _build_video_create_params(
            vid,
            meta,
            title=title,
            hashtags=hashtags,
            music_id=music_id,
            privacy=privacy,
            disable_comment=disable_comment,
            disable_duet=disable_duet,
            disable_stitch=disable_stitch,
            cover_ts_ms=cover_ts_ms,
            dev=self._t.device if video_parity else None,
            video_parity=video_parity,
            duration=(
                _extract_video_duration_seconds(meta, fallback_bytes=data)
                if video_parity else None
            ),
            video_cover_uri=video_cover_uri,
            probed_width=probed_w,
            probed_height=probed_h,
            file_fps=probed_fps or (DEFAULT_VIDEO_FILE_FPS if (video_parity or source is not None) else None),
        )
        data_params = _apply_video_creation_source(
            data_params,
            creation_source=source,
            music_id=music_id,
            creation_source_overrides=creation_source_overrides,
        )
        endpoint = _video_create_endpoint(create_endpoint)
        if gzip_body:
            return self._t.post(
                endpoint, data=data_params, write=True, full_sign=True, gzip_body=True,
            )
        return self._t.post(endpoint, data=data_params, write=True, full_sign=True)

    def upload_photo(
        self,
        paths: Sequence[str | os.PathLike[str] | LivePhotoSlide | tuple[str, str] | Mapping[str, Any]],
        *,
        title: str,
        hashtags: Iterable[str] = (),
        music_id: str = "",
        privacy: int | str = 0,
        cover_index: int = 0,
        disable_comment: bool = False,
        max_workers: int = 4,
        creation_source: Literal["gallery", "camera", "upload", "shoot"] = "gallery",
        creation_source_overrides: dict[str, Any] | None = None,
        align_exif: bool = False,
        strip_gps: bool = True,
        create_endpoint: str | None = None,
        photo_payload_mode: Literal["default", "v084"] = "default",
        gzip_body: bool = False,
        include_imagex_context: bool | None = None,
        is_pgc: int | None = None,
    ) -> dict[str, Any]:
        """Photo & iOS Live Photo carousel: authkey -> ImageX ApplyImageUpload ->
        POST bytes -> ImageX CommitImageUpload per still (plus VOD upload per
        companion motion video), then POST ``/aweme/v1/create/photo/`` (iOS) or
        ``/aweme/v1/create/aweme/`` (Android).

        Each element of ``paths`` may be:
          * a regular image path (static slide),
          * a ``.pvt`` Live Photo bundle directory,
          * a :class:`LivePhotoSlide`,
          * a ``(still_path, motion_path)`` 2-tuple, or
          * a mapping with ``"still"`` and ``"motion"`` keys.

        Does not require ``enroll()`` or ``refresh_device_guard()``; works on
        imported pure-HTTP sessions.

        Pass ``creation_source="camera"`` to apply the verified Pixel 4
        (TikTok 48.2.4) camera-vs-gallery photo fields from
        ``docs/upload_camera_capture_diff.md`` via
        ``build_camera_creation_overrides(...)`` (``shoot_way="direct_shoot"``,
        ``tracking_events.content_source="shoot"``, ``original=1``,
        ``beautify_used=1``, ``all_creation_used_functions="beautify_used[,select_music]"``,
        ``now_media_type="photo"``, ``countdown_list="[0]"``,
        ``aigc_info='{"aigc_label_type":0}'``). ``"gallery"`` (default)
        preserves existing payloads verbatim.

        Pass ``creation_source_overrides`` (keys: ``shoot_way``,
        ``content_source``, ``record_result``, ``extra_fields``) to apply
        explicit overrides via ``apply_creation_source_overrides(...)`` to the
        create payload; explicit overrides take precedence over the
        ``creation_source`` preset. ``None`` leaves preset/default values untouched.

        Pass ``align_exif=True`` to sanitize JPEG metadata before upload via
        ``prepare_photo_bytes`` (strips ``APP1``/EXIF & GPS when
        ``strip_gps=True``, and writes ``Make``/``Model``/``DateTimeOriginal``
        from ``device`` when optional ``Pillow`` is installed). ``False``
        (default) uploads file bytes unchanged.

        Pass ``create_endpoint`` to explicitly override the publish endpoint
        (defaults to ``/aweme/v1/create/photo/`` on iOS and
        ``/aweme/v1/create/aweme/`` on Android).

        Pass ``photo_payload_mode="v084"`` to opt into the pre-v0.8.5 photo
        create payload shape: it omits ``image_post_info``, ``photo_mode`` and
        an empty ``music_id`` key from the create request (all other fields,
        including Live Photo metadata and carousel fields, are unchanged).
        ``"default"`` keeps the current payload verbatim.

        Pass ``gzip_body=True`` to gzip-compress the create form body. On
        iOS 48.3.0 this matches the genuine wire shape (``x-bd-content-encoding:
        gzip``, no ``Content-Encoding`` header) while signing still uses the
        plain form body (``X-SS-STUB = MD5(plain)``). ``False`` (default)
        keeps the legacy plain body."""
        if not paths:
            raise InvalidRequest("upload_photo requires at least one path")
        slides = [_normalize_photo_slide(entry) for entry in paths]
        has_live_photo = any(isinstance(s, LivePhotoSlide) for s in slides)
        source = _validate_creation_source(creation_source)
        effective_imagex_context = (
            bool(include_imagex_context)
            if include_imagex_context is not None
            else (source != "camera")
        )
        payload_mode = _validate_photo_payload_mode(photo_payload_mode)
        if creation_source_overrides is not None:
            _apply_optional_source_overrides({}, creation_source_overrides)

        creds = self._authkey()
        auth2, host = _authkey_credentials(creds, service=VOD_SERVICE_IMAGEX)
        upload_region = _authkey_upload_region(creds, service=VOD_SERVICE_IMAGEX)
        if not auth2:
            raise InvalidRequest(f"upload/authkey response missing photo_upload_config.authorization2: {creds}")

        live_auth2: dict[str, Any] = {}
        live_host = ""
        live_region = ""
        if has_live_photo:
            live_auth2, live_host = _authkey_live_photo_credentials(creds)
            live_region = _authkey_upload_region(creds, service=VOD_SERVICE_VOD)
            if not live_auth2:
                raise InvalidRequest(
                    f"upload/authkey response missing video_config.live_photo_authorization2 / authorization2: {creds}"
                )

        def _upload_one(slide: str | LivePhotoSlide) -> dict[str, Any]:
            still_path = slide.still if isinstance(slide, LivePhotoSlide) else slide
            with open(still_path, "rb") as f:
                data = f.read()
            data = _prepare_still_image_bytes(data, path=still_path)
            if align_exif:
                data = prepare_photo_bytes(
                    data,
                    device=self._t.device,
                    align_exif=True,
                    strip_gps=strip_gps,
                )
            imagex_kw: dict[str, Any] = {}
            if not effective_imagex_context:
                imagex_kw["include_imagex_context"] = False
            ref, meta = self._vod_upload_file(
                data, auth2, service=VOD_SERVICE_IMAGEX, file_type="image",
                apply_action="ApplyImageUpload", commit_action="CommitImageUpload",
                host=host, upload_region=upload_region, refresh_auth=self._authkey,
                **imagex_kw,
            )
            if not isinstance(slide, LivePhotoSlide):
                return _build_image_item(ref, meta)

            with open(slide.motion, "rb") as f:
                motion_data = f.read()
            vid, motion_meta = self._vod_upload_file(
                motion_data, live_auth2, service=VOD_SERVICE_VOD, file_type="video",
                apply_action="ApplyUploadInner", commit_action="CommitUploadInner",
                host=live_host, upload_region=live_region, refresh_auth=self._authkey,
                prefer_live_photo=True,
            )
            dur = (
                round(float(slide.duration), 3)
                if slide.duration is not None and slide.duration > 0
                else _extract_video_duration_seconds(motion_meta, fallback_bytes=motion_data)
            )
            live_original = (
                LIVE_PHOTO_ORIGINAL_SHOOT
                if source == "camera" and slide.original == LIVE_PHOTO_ORIGINAL_UPLOAD
                else slide.original
            )
            live_photo_obj = {
                "video_id": vid,
                "duration": dur,
                "original": live_original,
                "live_photo_type": slide.live_photo_type,
            }
            return _build_image_item(ref, meta, alt_text=slide.alt_text, live_photo=live_photo_obj)

        workers = max(1, min(int(max_workers or 1), len(slides)))
        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                image_items = list(pool.map(_upload_one, slides))
        else:
            image_items = [_upload_one(s) for s in slides]

        data_params = _build_photo_create_params(
            self._t.device,
            image_items,
            title=title,
            hashtags=hashtags,
            music_id=music_id,
            privacy=privacy,
            cover_index=cover_index,
            disable_comment=disable_comment,
            photo_payload_mode=payload_mode,
        )
        data_params = _apply_photo_creation_source(
            data_params,
            creation_source=source,
            music_id=music_id,
            creation_source_overrides=creation_source_overrides,
            is_pgc=is_pgc,
        )
        endpoint = _photo_create_endpoint(self._t.device, create_endpoint)
        if gzip_body:
            return self._t.post(
                endpoint, data=data_params, write=True, full_sign=True, gzip_body=True,
            )
        return self._t.post(endpoint, data=data_params, write=True, full_sign=True)

    # ------------------------------------------------------------------
    # authkey
    # ------------------------------------------------------------------

    def _authkey(self) -> dict[str, Any]:
        """GET /aweme/v1/upload/authkey/ — confirmed real endpoint, returns
        STS credential bundles for VOD/ImageX upload."""
        return self._t.get(UPLOAD_AUTHKEY, params={}, bare=True)

    # ------------------------------------------------------------------
    # VOD/ImageX control-plane + data-plane (verified)
    # ------------------------------------------------------------------

    def _vod_upload_file(
        self,
        data: bytes,
        auth2: dict[str, Any],
        *,
        service: str,
        file_type: str,
        apply_action: str = "ApplyUploadInner",
        commit_action: str = "CommitUploadInner",
        host: str = "",
        upload_region: str = "",
        refresh_auth: Callable[[], dict[str, Any]] | None = None,
        prefer_live_photo: bool = False,
        include_imagex_context: bool = True,
    ) -> tuple[str, dict[str, Any]]:
        """apply -> POST bytes -> commit. Returns (committed Vid/Uri, VideoMeta)."""
        space = auth2.get("space_name", "")

        try:
            apply_resp = self._vod_call(
                apply_action, "GET", auth2, service=service, file_type=file_type,
                host=host, upload_region=upload_region,
                include_imagex_context=include_imagex_context,
            )
        except InvalidRequest as exc:
            # STS keys rotate per region/cluster; a stale one fails Apply with
            # CheckAuthenticationError/100029. Fetch a fresh authkey once and retry.
            if not (refresh_auth and _is_stale_authkey_error(exc)):
                raise
            fresh_creds = refresh_auth()
            if prefer_live_photo and service == VOD_SERVICE_VOD:
                auth2, host = _authkey_live_photo_credentials(fresh_creds)
            else:
                auth2, host = _authkey_credentials(fresh_creds, service=service)
            upload_region = _authkey_upload_region(fresh_creds, service=service) or upload_region
            if not auth2:
                raise
            space = auth2.get("space_name", "") or space
            apply_resp = self._vod_call(
                apply_action, "GET", auth2, service=service, file_type=file_type,
                host=host, upload_region=upload_region,
                include_imagex_context=include_imagex_context,
            )

        candidates = _build_upload_candidates(apply_resp, apply_action)
        attempted: list[str] = []
        last_exc: TikTokError | None = None
        commit_resp: dict[str, Any] | None = None

        for upload_host, session_key, store_info, label in candidates:
            attempted.append(label)
            try:
                self._put_object(data, store_info, upload_host, space=space, file_type=file_type)
            except TikTokError as exc:
                last_exc = exc
                continue

            commit_body = _build_commit_body(session_key, service)
            for attempt in range(2):
                try:
                    commit_resp = self._vod_call(
                        commit_action, "POST", auth2, service=service, file_type=file_type,
                        body=commit_body, host=host, upload_region=upload_region,
                        include_imagex_context=include_imagex_context,
                    )
                    break
                except InvalidRequest as exc:
                    if not _is_video_not_found_error(exc):
                        raise
                    last_exc = exc
                    if attempt == 0 and _COMMIT_NOT_FOUND_RETRY_DELAY > 0:
                        time.sleep(_COMMIT_NOT_FOUND_RETRY_DELAY)
            if commit_resp is not None:
                break

        if commit_resp is None:
            raise _annotate_upload_error(
                last_exc or InvalidRequest(f"{commit_action} failed"),
                attempted,
            )
        vid, uri, meta = _extract_vod_ref(commit_resp)
        if not vid and not uri:
            raise InvalidRequest(f"{commit_action} did not return a Vid/Uri: {json.dumps(commit_resp)[:400]}")
        return vid or uri, meta

    def _vod_call(
        self,
        action: str,
        method: str,
        auth2: dict[str, Any],
        *,
        service: str,
        file_type: str,
        body: bytes = b"",
        host: str = "",
        upload_region: str = "",
        include_imagex_context: bool = True,
    ) -> dict[str, Any]:
        """AWS-SigV4-signed call to the TOP gateway VOD/ImageX control-plane."""
        full_url, headers = _build_vod_request_spec(
            self._t, action, method, auth2, service=service, file_type=file_type,
            body=body, host=host, upload_region=upload_region,
            include_imagex_context=include_imagex_context,
        )
        try:
            raw = self._t.request(
                method, full_url, bare=True, raw=True,
                content=body if body else None, headers=headers,
            )
        except TikTokError as e:
            raise InvalidRequest(f"VOD {action} failed: {e}", code=getattr(e, "code", None)) from e
        return _parse_vod_response(raw, action)

    def _put_object(
        self,
        data: bytes,
        store_info: dict[str, Any],
        upload_host: str,
        *,
        space: str,
        file_type: str,
    ) -> None:
        """POST raw bytes to the TOS data-plane using the pre-authorized `Auth`
        token from the apply step (used verbatim). Single POST of the whole
        file to https://{UploadHost}/upload/v1/{StoreUri}."""
        url, headers = _build_put_object_spec(
            data, store_info, upload_host, space=space, file_type=file_type,
        )
        resp = self._t.request("POST", url, content=data, bare=True, raw=True, headers=headers)
        _parse_put_object_response(resp)


# ------------------------------------------------------------------
# shared pure payload / request builders (used by UploadAPI & AsyncUploadAPI)
# ------------------------------------------------------------------

_PRIVACY_ALIASES: dict[str, int] = {
    "public": 0, "everyone": 0, "0": 0,
    "private": 1, "self": 1, "self_only": 1, "1": 1,
    "friends": 2, "friend": 2, "mutual_follow_friends": 2, "2": 2,
    "only_subscriber": 4, "subscriber": 4, "subscribers": 4, "4": 4,
}
# Decompiled Android 46.7.3 create builder (X.C0ljZ.LIZ): the privacy setting
# enum is sent as-is in `is_private` and mapped to `initial_privacy_status`:
# 0=public, 1=private/self, 2=friends, 4=only_subscriber. Any other non-zero
# value stays private for backward compatibility with the old binary mapping.
_PRIVACY_STATUS: dict[int, str] = {
    0: "public", 1: "private", 2: "friend", 4: "only_subscriber",
}


def _resolve_privacy(privacy: Any) -> tuple[int, str]:
    """Return ``(is_private, initial_privacy_status)`` for the create APIs.

    Accepts the legacy ints (0 public, 1 private, 2 friends, 4 subscribers),
    string aliases (``"public"``, ``"private"``, ``"friends"``), and numeric
    strings. Unknown non-zero ints keep the historical meaning "private".
    """
    if isinstance(privacy, bool):
        mode = int(privacy)
    elif isinstance(privacy, str):
        key = privacy.strip().lower()
        if key in _PRIVACY_ALIASES:
            mode = _PRIVACY_ALIASES[key]
        else:
            try:
                mode = int(key)
            except ValueError as exc:
                raise InvalidRequest(f"unsupported privacy mode: {privacy!r}") from exc
    else:
        try:
            mode = int(privacy)
        except (TypeError, ValueError) as exc:
            raise InvalidRequest(f"unsupported privacy mode: {privacy!r}") from exc
    if mode not in _PRIVACY_STATUS:
        mode = 0 if mode == 0 else 1
    return mode, _PRIVACY_STATUS[mode]


def _cover_tsp_seconds(cover_ts_ms: Any) -> float:
    """Convert the public millisecond offset to the float-seconds wire value."""
    try:
        ms = float(cover_ts_ms or 0)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"invalid cover_ts_ms: {cover_ts_ms!r}") from exc
    if ms < 0:
        ms = 0.0
    return round(ms / 1000.0, 3)


def _normalize_music_id(music_id: Any) -> str:
    """Normalize music_id; never emit 'None'/'null'/junk to create APIs."""
    if music_id is None:
        return ""
    if isinstance(music_id, bool):
        return ""
    value = str(music_id).strip()
    if not value or value.lower() in {"none", "null", "0"}:
        return ""
    return value


def _extract_dimensions(meta: Any) -> tuple[int, int]:
    """Best-effort width/height from VOD/ImageX commit metadata.

    Different commit response shapes use ``Width``/``Height``, lowercase
    ``width``/``height``, ``ImageWidth``/``ImageHeight`` or nest them under
    ``VideoMeta``/``ImageMeta``. Missing/invalid values return 0.
    """
    if not isinstance(meta, dict) or not meta:
        return 0, 0
    layers: list[dict[str, Any]] = [meta]
    for key in ("VideoMeta", "video_meta", "ImageMeta", "image_meta", "meta"):
        nested = meta.get(key)
        if isinstance(nested, dict):
            layers.append(nested)
    width = 0
    height = 0
    width_keys = ("width", "imagewidth", "image_width", "videowidth", "video_width", "width_px")
    height_keys = ("height", "imageheight", "image_height", "videoheight", "video_height", "height_px")
    for layer in layers:
        lowered = {str(k).lower(): v for k, v in layer.items()}
        if not width:
            for key in width_keys:
                try:
                    value = int(lowered.get(key) or 0)
                except (TypeError, ValueError):
                    value = 0
                if value > 0:
                    width = value
                    break
        if not height:
            for key in height_keys:
                try:
                    value = int(lowered.get(key) or 0)
                except (TypeError, ValueError):
                    value = 0
                if value > 0:
                    height = value
                    break
        if width and height:
            break
    return width, height


def _build_caption_entities(title: str, hashtags: Iterable[str]) -> tuple[str, list[dict[str, Any]], str]:
    """Build caption, text_extra hashtag entities and rich markup_text.

    The decompiled app uses the same ``markup_text`` + ``text_extra`` builder
    for both video and photo carousels (create/aweme), so both
    SDK paths share this helper. Materialising ``hashtags`` first also keeps
    generator inputs from being consumed twice.
    """
    tags = [str(h) for h in hashtags if str(h).strip()]
    caption = _build_text(title, tags)
    text_extra: list[dict[str, Any]] = []
    markup_parts: list[str] = []
    search_from = 0
    for idx, tag in enumerate(tags):
        clean_tag = str(tag).lstrip("#").strip()
        if not clean_tag:
            continue
        token = f"#{clean_tag}"
        pos = caption.find(token, search_from)
        if pos == -1:
            continue
        tag_id = str(130 + idx)
        markup_parts.append(caption[search_from:pos])
        markup_parts.append(f'<h id="{tag_id}">{token}</h>')
        text_extra.append({
            "sub_type": 0,
            "start": pos,
            "end": pos + len(token),
            "hashtag_name": clean_tag,
            "type": 1,
            "line_idx": 0,
            "should_append_emoji": False,
            "is_commerce": False,
            "tag_id": tag_id,
            "extra_id": tag_id,
            "product_id": 0,
            "isVoiceEffectHashtag": False,
            "is_third_party_highlight": False,
            "group_id": 0,
            "isPreset": False,
            "is_verified_tako": 0,
            "comment_id": 0,
            "is_tako_user": False,
            "isBlackTitle": False,
        })
        search_from = pos + len(token)
    markup_parts.append(caption[search_from:])
    return caption, text_extra, "".join(markup_parts)


def _build_image_item(
    ref: str,
    meta: dict[str, Any],
    *,
    alt_text: str = "",
    live_photo: dict[str, Any] | None = None,
) -> dict[str, Any]:
    w, h = _extract_dimensions(meta)
    w = w or 1080
    h = h or 1920
    item: dict[str, Any] = {
        "height_px": h,
        "width_px": w,
        "alternate_text": alt_text,
        "uri": ref,
        "subscription_info": {"is_preview": False},
    }
    if live_photo is not None:
        item["live_photo"] = dict(live_photo)
    return item


# Photo-carousel creation source defaults and verified camera-vs-gallery
# constants (paired Pixel 4, Android 13, TikTok 48.2.4 capture — see
# docs/upload_camera_capture_diff.md). Default upload_photo payloads remain
# unchanged (creation_source="gallery") for 100% backward compatibility.
DEFAULT_PHOTO_SHOOT_WAY = "direct_shoot"
DEFAULT_PHOTO_CONTENT_SOURCE = "upload"
DEFAULT_PHOTO_RECORD_RESULT = "video"
CREATION_SOURCES = ("gallery", "camera")
_CREATION_SOURCE_ALIASES: dict[str, str] = {
    "gallery": "gallery",
    "upload": "gallery",
    "camera": "camera",
    "shoot": "camera",
}
PHOTO_PAYLOAD_MODES = ("default", "v084")
CAMERA_PHOTO_CONTENT_SOURCE = "shoot"
CAMERA_PHOTO_NOW_MEDIA_TYPE = "photo"
GALLERY_PHOTO_NOW_MEDIA_TYPE = "post"


def _normalize_creation_source(
    creation_source: str | None,
    *,
    allow_none: bool = False,
) -> str | None:
    """Normalize ``creation_source`` aliases to ``"gallery"``, ``"camera"``, or ``None``."""
    if creation_source is None:
        if allow_none:
            return None
        raise InvalidRequest(
            f"invalid creation_source: {creation_source!r}; "
            f"expected one of {', '.join(repr(s) for s in CREATION_SOURCES)}"
        )
    if not isinstance(creation_source, str) or creation_source not in _CREATION_SOURCE_ALIASES:
        raise InvalidRequest(
            f"invalid creation_source: {creation_source!r}; "
            f"expected one of {', '.join(repr(s) for s in _CREATION_SOURCE_ALIASES)}"
        )
    return _CREATION_SOURCE_ALIASES[creation_source]


def _validate_creation_source(creation_source: str) -> str:
    """Validate ``creation_source`` (``"gallery"``/``"upload"`` or ``"camera"``/``"shoot"``)."""
    resolved = _normalize_creation_source(creation_source, allow_none=False)
    assert resolved is not None
    return resolved


def _validate_photo_payload_mode(photo_payload_mode: str) -> str:
    """Validate ``photo_payload_mode`` (``"default"`` or ``"v084"``)."""
    if (
        not isinstance(photo_payload_mode, str)
        or photo_payload_mode not in PHOTO_PAYLOAD_MODES
    ):
        raise InvalidRequest(
            f"invalid photo_payload_mode: {photo_payload_mode!r}; "
            f"expected one of {', '.join(repr(m) for m in PHOTO_PAYLOAD_MODES)}"
        )
    return photo_payload_mode


def build_camera_creation_overrides(*, music_id: str = "") -> dict[str, Any]:
    """Build ``creation_source_overrides`` for a photo captured with the camera.

    Reflects the confirmed Pixel 4 (Android 13, TikTok 48.2.4) diff in
    ``docs/upload_camera_capture_diff.md``:

    - ``shoot_way="direct_shoot"``
    - ``tracking_events.content_source="shoot"`` (no top-level ``content_source``)
    - ``original=1``, ``beautify_used=1``, ``now_media_type="photo"``
    - ``all_creation_used_functions="beautify_used,select_music"`` (or
      ``"beautify_used"`` when no ``music_id`` is supplied)
    - ``countdown_list="[0]"``, ``aigc_info='{"aigc_label_type":0}'``

    ``beautify_info`` is intentionally omitted because only its summary shape
    (17 presets) was recorded in the capture doc; callers can pass it via
    ``creation_source_overrides={"extra_fields": {"beautify_info": ...}}``.
    ``is_record`` and ``camera_type`` are absent in the 48.2.4 photo capture
    and are not added here.
    """
    has_music = bool(_normalize_music_id(music_id))
    used_functions = "beautify_used,select_music" if has_music else "beautify_used"
    return {
        "shoot_way": DEFAULT_PHOTO_SHOOT_WAY,
        "content_source": CAMERA_PHOTO_CONTENT_SOURCE,
        "extra_fields": {
            "original": 1,
            "beautify_used": 1,
            "all_creation_used_functions": used_functions,
            "now_media_type": CAMERA_PHOTO_NOW_MEDIA_TYPE,
            "countdown_list": "[0]",
            "aigc_info": '{"aigc_label_type":0}',
        },
    }


def _apply_video_creation_source(
    params: dict[str, Any],
    *,
    creation_source: str | None = None,
    music_id: str = "",
    creation_source_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply the video ``creation_source`` preset, then explicit ``creation_source_overrides``.

    ``None`` leaves ``params`` unchanged before applying any explicit overrides.
    ``"camera"``/``"shoot"`` sets video-shaped ``tracking_events`` (no
    ``record_result``) with ``content_source="shoot"``, ``shoot_way="direct_shoot"``,
    ``original=1``, ``beautify_used=1``, ``all_creation_used_functions`` without
    ``"high_quality_upload"``, ``now_media_type="video"``, and ``aigc_info``.
    ``"gallery"``/``"upload"`` sets ``content_source="upload"``, ``original=0``,
    and ``beautify_used=0``.
    """
    source = _normalize_creation_source(creation_source, allow_none=True)
    out = dict(params)
    norm_music_id = _normalize_music_id(music_id)
    if source == "camera":
        used_functions = "beautify_used,select_music" if norm_music_id else "beautify_used"
        out["tracking_events"] = build_video_tracking_events(
            content_source=CAMERA_PHOTO_CONTENT_SOURCE,
            music_id=norm_music_id,
        )
        out["shoot_way"] = DEFAULT_VIDEO_SHOOT_WAY
        out["original"] = 1
        out["beautify_used"] = 1
        out["all_creation_used_functions"] = used_functions
        out["now_media_type"] = DEFAULT_VIDEO_NOW_MEDIA_TYPE
        out["aigc_info"] = '{"aigc_label_type":0}'
    elif source == "gallery":
        out["tracking_events"] = build_video_tracking_events(
            content_source=DEFAULT_VIDEO_CONTENT_SOURCE,
            music_id=norm_music_id,
        )
        out["original"] = 0
        out["beautify_used"] = 0
    return _apply_optional_source_overrides(out, creation_source_overrides)


def _apply_photo_creation_source(
    params: dict[str, Any],
    *,
    creation_source: str = "gallery",
    music_id: str = "",
    creation_source_overrides: Mapping[str, Any] | None = None,
    is_pgc: int | None = None,
) -> dict[str, Any]:
    """Apply the ``creation_source`` preset, then explicit ``creation_source_overrides``.

    ``"gallery"``/``"upload"`` leaves legacy gallery defaults intact before
    applying any explicit overrides. ``"camera"``/``"shoot"`` switches
    ``tracking_events`` to the video shape (no ``record_result``) with
    ``content_source="shoot"`` and applies ``build_camera_creation_overrides``.
    Explicit ``creation_source_overrides`` always take precedence.
    """
    source = _validate_creation_source(creation_source)
    norm_music_id = _normalize_music_id(music_id)
    out = dict(params)
    if source == "camera":
        out["tracking_events"] = build_video_tracking_events(
            content_source=CAMERA_PHOTO_CONTENT_SOURCE,
            music_id=norm_music_id,
        )
        out = _apply_optional_source_overrides(
            out,
            build_camera_creation_overrides(music_id=music_id),
        )
        if is_pgc is not None:
            out["is_pgc"] = int(is_pgc)
        elif not norm_music_id:
            out["is_pgc"] = 0
    elif is_pgc is not None:
        out["is_pgc"] = int(is_pgc)
    return _apply_optional_source_overrides(out, creation_source_overrides)


def build_tracking_events(
    *,
    content_source: str = DEFAULT_PHOTO_CONTENT_SOURCE,
    record_result: str = DEFAULT_PHOTO_RECORD_RESULT,
    from_item_id: str = "-1",
    follow_up_last_item_id: str = "",
) -> str:
    """Serialize the ``tracking_events`` JSON field used by ``create/aweme``.

    Preserves the exact key order emitted by ``_build_photo_create_params``.
    Does not guess unverified camera values; callers supply explicit strings.
    """
    if not isinstance(content_source, str) or not content_source.strip():
        raise InvalidRequest(f"invalid content_source: {content_source!r}")
    if not isinstance(record_result, str) or not record_result.strip():
        raise InvalidRequest(f"invalid record_result: {record_result!r}")
    return json.dumps({
        "record_result": record_result.strip(),
        "content_source": content_source.strip(),
        "from_item_id": str(from_item_id),
        "follow_up_last_item_id": str(follow_up_last_item_id),
    }, separators=(",", ":"))


def build_video_tracking_events(
    *,
    content_source: str = DEFAULT_VIDEO_CONTENT_SOURCE,
    music_id: str = "",
    prop_selected_from: str = "",
    last_group_id: str = "",
    from_item_id: str = "-1",
    follow_up_last_item_id: str = "",
) -> str:
    """Serialize the 48.2.4 ``tracking_events`` JSON shape for video posts.

    Matches the live Android 48.2.4 ``create/aweme`` capture: no
    ``record_result`` key; keys are ``content_source``, ``music_id``,
    ``prop_selected_from``, ``last_group_id``, ``from_item_id``,
    ``follow_up_last_item_id``.
    """
    if not isinstance(content_source, str) or not content_source.strip():
        raise InvalidRequest(f"invalid content_source: {content_source!r}")
    return json.dumps({
        "content_source": content_source.strip(),
        "music_id": str(music_id or ""),
        "prop_selected_from": str(prop_selected_from or ""),
        "last_group_id": str(last_group_id or ""),
        "from_item_id": str(from_item_id),
        "follow_up_last_item_id": str(follow_up_last_item_id),
    }, separators=(",", ":"))


def apply_creation_source_overrides(
    params: Mapping[str, Any],
    *,
    shoot_way: str | None = None,
    content_source: str | None = None,
    record_result: str | None = None,
    extra_fields: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a copy of ``create/aweme`` params with explicit source overrides.

    This is an extensible hook for future verified camera-vs-gallery presets.
    It never mutates ``params`` and never invents unverified wire values.
    """
    out = dict(params)
    if shoot_way is not None:
        if not isinstance(shoot_way, str) or not shoot_way.strip():
            raise InvalidRequest(f"invalid shoot_way: {shoot_way!r}")
        out["shoot_way"] = shoot_way.strip()
    if content_source is not None or record_result is not None:
        if content_source is not None and (not isinstance(content_source, str) or not content_source.strip()):
            raise InvalidRequest(f"invalid content_source: {content_source!r}")
        if record_result is not None and (not isinstance(record_result, str) or not record_result.strip()):
            raise InvalidRequest(f"invalid record_result: {record_result!r}")
        existing_raw = out.get("tracking_events")
        if existing_raw is None:
            existing: dict[str, Any] = {
                "record_result": DEFAULT_PHOTO_RECORD_RESULT,
                "content_source": DEFAULT_PHOTO_CONTENT_SOURCE,
                "from_item_id": "-1",
                "follow_up_last_item_id": "",
            }
        elif isinstance(existing_raw, Mapping):
            existing = dict(existing_raw)
        elif isinstance(existing_raw, str):
            try:
                parsed = json.loads(existing_raw)
            except ValueError as exc:
                raise InvalidRequest(f"invalid tracking_events JSON: {existing_raw!r}") from exc
            if not isinstance(parsed, dict):
                raise InvalidRequest("tracking_events JSON must be an object")
            existing = parsed
        else:
            raise InvalidRequest(f"unsupported tracking_events type: {type(existing_raw).__name__}")
        legacy_keys = {"record_result", "content_source", "from_item_id", "follow_up_last_item_id"}
        if "record_result" not in existing and record_result is None:
            if content_source is not None:
                existing["content_source"] = content_source.strip()
            out["tracking_events"] = json.dumps(existing, separators=(",", ":"))
        elif existing_raw is None or set(existing.keys()) <= legacy_keys:
            out["tracking_events"] = build_tracking_events(
                content_source=content_source if content_source is not None else str(existing.get("content_source", DEFAULT_PHOTO_CONTENT_SOURCE)),
                record_result=record_result if record_result is not None else str(existing.get("record_result", DEFAULT_PHOTO_RECORD_RESULT)),
                from_item_id=str(existing.get("from_item_id", "-1")),
                follow_up_last_item_id=str(existing.get("follow_up_last_item_id", "")),
            )
        else:
            if content_source is not None:
                existing["content_source"] = content_source.strip()
            if record_result is not None:
                existing["record_result"] = record_result.strip()
            out["tracking_events"] = json.dumps(existing, separators=(",", ":"))
    if extra_fields is not None:
        if not isinstance(extra_fields, Mapping):
            raise InvalidRequest("extra_fields must be a mapping")
        out.update(extra_fields)
    return out


_CREATION_SOURCE_OVERRIDE_KEYS = frozenset({
    "shoot_way",
    "content_source",
    "record_result",
    "extra_fields",
})


def _apply_optional_source_overrides(
    params: dict[str, Any],
    creation_source_overrides: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Validate and forward optional ``creation_source_overrides`` to ``apply_creation_source_overrides``.

    Returns ``params`` unchanged when ``creation_source_overrides`` is ``None``.
    """
    if creation_source_overrides is None:
        return params
    if not isinstance(creation_source_overrides, Mapping):
        raise InvalidRequest("creation_source_overrides must be a mapping")
    unknown = sorted(set(creation_source_overrides) - _CREATION_SOURCE_OVERRIDE_KEYS)
    if unknown:
        raise InvalidRequest(
            f"unknown creation_source_overrides keys: {', '.join(str(k) for k in unknown)}; "
            f"expected subset of {sorted(_CREATION_SOURCE_OVERRIDE_KEYS)}"
        )
    return apply_creation_source_overrides(
        params,
        shoot_way=creation_source_overrides.get("shoot_way"),
        content_source=creation_source_overrides.get("content_source"),
        record_result=creation_source_overrides.get("record_result"),
        extra_fields=creation_source_overrides.get("extra_fields"),
    )


def _video_creation_id(
    dev: Any | None,
    *,
    ios_format: bool = False,
    explicit: str | None = None,
) -> str:
    """Return ``creation_id``: explicit override, iOS ``{did}{ts}``, or uuid4."""
    if explicit is not None:
        value = str(explicit).strip()
        if not value:
            raise InvalidRequest("creation_id must be non-empty")
        return value
    if ios_format and dev is not None:
        did = str(getattr(dev, "device_id", "") or "")
        platform = str(getattr(dev, "device_platform", "") or "").strip().lower()
        if platform == "iphone" and did.isdigit():
            return f"{did}{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    return str(uuid.uuid4())


def _build_video_create_params(
    vid: str,
    meta: dict[str, Any],
    *,
    title: str,
    hashtags: Iterable[str] = (),
    music_id: str = "",
    privacy: int = 0,
    disable_comment: bool = False,
    disable_duet: bool = False,
    disable_stitch: bool = False,
    cover_ts_ms: int = 0,
    dev: Any | None = None,
    video_parity: bool = False,
    creation_id: str | None = None,
    duration: float | None = None,
    video_cover_uri: str = "",
    content_source: str = DEFAULT_VIDEO_CONTENT_SOURCE,
    extra_fields: Mapping[str, Any] | None = None,
    probed_width: int = 0,
    probed_height: int = 0,
    file_fps: str | None = None,
) -> dict[str, Any]:
    # Field names verified against decompiled CreateAwemeApi (v46.4.3):
    # POST /aweme/v1/create/aweme/ form-urlencoded @FieldMap. item_* are
    # ENABLE flags (inverse of the disable_* args); is_private carries the
    # privacy enum (0=public, 1=private, 2=friends, 4=subscribers) and
    # cover_tsp is float seconds. Android 46.7.3 create builder (X.C18Fg)
    # always sends cover_tsp and initial_privacy_status too.
    #
    # video_parity=True is opt-in and adds the 48.2.4 skeleton superset from
    # docs/upload_camera_capture_diff.md / decompiled C1HPK: shoot_way,
    # 48.2.4 tracking_events, duration, video_cnt/pic_cnt/is_multi_content,
    # is_draft/retry_type/mixed_type, aigc_info, c2pa_info,
    # all_creation_used_functions, now_media_type, file_fps, video_cover_uri
    # and (on iPhone) the iOS {did}{ts} creation_id format. Unverified
    # content_type/aweme_type values are intentionally not guessed and can be
    # supplied via ``extra_fields`` (or creation_source_overrides).
    caption, text_extra, markup_text = _build_caption_entities(title, hashtags)
    is_private, initial_privacy_status = _resolve_privacy(privacy)
    music_id = _normalize_music_id(music_id)
    text_extra_json = (
        json.dumps(text_extra, ensure_ascii=False, separators=(",", ":"))
        if text_extra else "[]"
    )
    data_params: dict[str, Any] = {
        "video_id": vid,
        "markup_text": markup_text,   # verified field name (decompiled CreateAwemeApi)
        "text": caption,          # sent alongside for robustness
        "text_extra": text_extra_json,
        "is_hash_tag": 1 if text_extra else 0,
        "is_private": is_private,
        "initial_privacy_status": initial_privacy_status,
        "item_comment": 3 if disable_comment else 0,
        "item_duet": int(not disable_duet),
        "item_stitch": int(not disable_stitch),
        "item_react": 1,
        "creation_id": _video_creation_id(
            dev, ios_format=video_parity, explicit=creation_id,
        ),
        "new_sdk": 1,
        "cover_tsp": _cover_tsp_seconds(cover_ts_ms),
    }
    meta_w, meta_h = _extract_dimensions(meta)
    width = probed_width or meta_w
    height = probed_height or meta_h
    if width:
        data_params["video_width"] = width
    if height:
        data_params["video_height"] = height
    if music_id:
        data_params["music_id"] = music_id
    if file_fps:
        data_params["file_fps"] = file_fps
    if video_parity:
        dur = duration if duration is not None else _extract_video_duration_seconds(meta)
        try:
            dur_val = max(float(dur or 0.0), 0.0)
        except (TypeError, ValueError) as exc:
            raise InvalidRequest(f"invalid video duration: {dur!r}") from exc
        has_music = bool(music_id)
        data_params.update({
            "all_creation_used_functions": (
                "select_music,high_quality_upload" if has_music else "high_quality_upload"
            ),
            "all_editor_pro_used_functions": "",
            "aigc_info": '{"aigc_label_type":0}',
            "c2pa_info": _EMPTY_C2PA_INFO,
            "duration": f"{dur_val:.3f}",
            "file_fps": file_fps or DEFAULT_VIDEO_FILE_FPS,
            "is_draft": 0,
            "is_multi_content": 0,
            "mixed_type": 0,
            "music_id": music_id,
            "now_media_type": DEFAULT_VIDEO_NOW_MEDIA_TYPE,
            "pic_cnt": 0,
            "retry_type": 0,
            "shoot_way": DEFAULT_VIDEO_SHOOT_WAY,
            "tracking_events": build_video_tracking_events(
                content_source=content_source,
                music_id=music_id,
            ),
            "video_cnt": 1,
            "video_cover_uri": video_cover_uri or "null",
        })
    if extra_fields is not None:
        if not isinstance(extra_fields, Mapping):
            raise InvalidRequest("extra_fields must be a mapping")
        data_params.update(dict(extra_fields))
    return data_params

def _build_photo_create_params(
    dev: Any,
    image_items: list[dict[str, Any]],
    *,
    title: str,
    hashtags: Iterable[str] = (),
    music_id: str = "",
    privacy: int = 0,
    cover_index: int = 0,
    disable_comment: bool = False,
    photo_payload_mode: str = "default",
) -> dict[str, Any]:
    payload_mode = _validate_photo_payload_mode(photo_payload_mode)
    cover_idx = min(max(int(cover_index), 0), len(image_items) - 1)
    cover_payload = dict(image_items[cover_idx])
    if isinstance(cover_payload.get("live_photo"), dict):
        # Match decompiled C1HPK.java:261: cover LivePhotoStruct omits live_photo_type.
        cover_lp = dict(cover_payload["live_photo"])
        cover_lp.pop("live_photo_type", None)
        cover_payload["live_photo"] = cover_lp
    image_post_info = {
        "music_volume": 0.5,
        "title": "",
        "images": image_items,
        "cover": cover_payload,
    }
    image_post_info_json = json.dumps(
        image_post_info, ensure_ascii=False, separators=(",", ":"),
    )

    did = str(getattr(dev, "device_id", "") or "")
    platform = getattr(dev, "device_platform", "android") or "android"
    creation_id = (
        f"{did}{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
        if platform == "iphone" and did.isdigit()
        else str(uuid.uuid4())
    )

    caption, text_extra, markup_text = _build_caption_entities(title, hashtags)
    is_priv, initial_privacy_status = _resolve_privacy(privacy)
    music_id = _normalize_music_id(music_id)
    cover_item = image_items[cover_idx]
    video_width = int(cover_item.get("width_px") or image_items[0].get("width_px") or 0) or 1080
    video_height = int(cover_item.get("height_px") or image_items[0].get("height_px") or 0) or 1920
    c2pa_info = _EMPTY_C2PA_INFO
    tracking_events = build_tracking_events()
    data_params: dict[str, Any] = {
        "add_yours_info": "{}",
        "ai_style_info": '{"task_id":""}',
        "aigc_info": '{"aigc_label_type":0}',
        "all_creation_used_functions": "select_music,high_quality_upload" if music_id else "high_quality_upload",
        "allow_adding_to_story": 1,
        "allow_create_sticker": 1,
        "anchors": "[]",
        "aweme_type": 150,
        "beautify_used": 0,
        "brand_organic_type": 0,
        "branded_content_type": 0,
        "c2pa_info": c2pa_info,
        "caption_word_cnt": len(caption),
        "channel_id": 0,
        "content_reuse_permission": 1,
        "content_type": "multi_photo",
        "cover_tsp": _cover_tsp_seconds(0),
        "create_template": 0,
        "creation_id": creation_id,
        "duration": "0.5",
        "effect_states": "[]",
        "enable_visual_search_entry": 1,
        "file_fps": "30.00",
        "filter_value": 1,
        "follow_up_publish_from_id": -1,
        "has_original_audio": 0,
        "has_original_vframe": 1,
        "has_text": 0,
        "image_cnt": len(image_items),
        "image_content_type": 4,
        "image_post_content": image_post_info_json,
        "image_post_info": image_post_info_json,
        "initial_privacy_status": initial_privacy_status,
        "is_composer": 0,
        "is_draft": 0,
        "is_hash_tag": 1 if text_extra else 0,
        "is_long_video": 0,
        "is_multi_content": 1 if len(image_items) > 1 else 0,
        "is_original_filter": 1,
        "is_pgc": 1,
        "is_private": is_priv,
        "is_tiktok_story": 0,
        "item_comment": 3 if disable_comment else 0,
        "item_download": 0,
        "item_duet": 0,
        "item_react": 0,
        "item_stitch": 0,
        "long_video": 0,
        "low_light_opt": 1,
        "markup_text": markup_text,
        "mix_type": "photo",
        "music_id": music_id,
        "new_sdk": 1,
        "now_media_type": "post",
        "origin_volume": 0,
        "original": 0,
        "panel_sticker_detail": "{}",
        "photo_mode": 1,
        "pic_cnt": len(image_items),
        "reference_voice_filter_ids": "[]",
        "retry_type": 0,
        "segment_count": 1,
        "segment_durations": "0.500",
        "shoot_way": DEFAULT_PHOTO_SHOOT_WAY,
        "story_type": 1,
        "tab_name": "photo",
        "text_added": 0,
        "text_extra": json.dumps(text_extra, ensure_ascii=False, separators=(",", ":")),
        "tone_list": "default",
        "tracking_events": tracking_events,
        "tts_voice_attr": "[]",
        "vc_filter_attr": "[]",
        "video_cnt": 0,
        "video_height": video_height,
        "video_type": 0,
        "video_width": video_width,
        "voice_filter_ids": "[]",
    }
    if music_id:
        data_params.update({
            "music_volume": 50,
            "music_selected_from": "edit_page_search",
            "music_begin_time": 0,
            "music_end_time": 500,
            "is_upload_audio_track": 1,
        })
    if payload_mode == "v084":
        # Pre-v0.8.5 wire shape: these three fields were added in v0.8.5
        # (c1d12a9) and are the only create/photo body diff vs v0.8.4.
        data_params.pop("image_post_info", None)
        data_params.pop("photo_mode", None)
        if not music_id:
            data_params.pop("music_id", None)
    return data_params


def _build_upload_candidates(
    apply_resp: dict[str, Any],
    apply_action: str,
) -> list[tuple[str, str, dict[str, Any], str]]:
    """Return ordered ``(upload_host, session_key, store_info, label)`` tuples.

    Supports both ``Result.InnerUploadAddress.UploadNodes`` (VOD, often with
    multiple regional clusters such as ``lhr4a`` / ``fra4a``) and the legacy
    ``Result.UploadAddress`` shape. Non-QUIC upload hosts are tried before
    ``tos-quic-*`` entries while preserving server order within each group.
    """
    result = apply_resp.get("Result") or {}
    inner = result.get("InnerUploadAddress") or {}
    raw_nodes = inner.get("UploadNodes") or []
    raw_entries: list[tuple[str, str, dict[str, Any], str]] = []

    def _append_node_entries(node: dict[str, Any]) -> None:
        session_key = str(node.get("SessionKey", "") or "")
        store_infos = node.get("StoreInfos") or []
        if not store_infos:
            return
        cluster = str(node.get("Cluster", "") or "").strip()
        hosts: list[str] = []
        primary = _normalize_host(node.get("UploadHost", ""))
        if primary:
            hosts.append(primary)
        for extra in node.get("UploadHosts") or []:
            norm = _normalize_host(extra)
            if norm and norm not in hosts:
                hosts.append(norm)
        for upload_host in hosts:
            label = f"{cluster}:{upload_host}" if cluster else upload_host
            for store_info in store_infos:
                if isinstance(store_info, dict):
                    raw_entries.append((upload_host, session_key, store_info, label))

    for node in raw_nodes:
        if isinstance(node, dict):
            _append_node_entries(node)

    if not raw_entries:
        addr = result.get("UploadAddress") or {}
        if isinstance(addr, dict) and addr.get("StoreInfos"):
            _append_node_entries(addr)

    if not raw_entries:
        first = _first_upload_node(apply_resp)
        if not first:
            raise InvalidRequest(f"{apply_action} returned no UploadNodes: {json.dumps(apply_resp)[:400]}")
        raise InvalidRequest(f"{apply_action} node missing UploadHost/StoreInfos: {json.dumps(first)[:400]}")

    seen: set[tuple[str, str, str]] = set()
    candidates: list[tuple[str, str, dict[str, Any], str]] = []
    for entry in raw_entries:
        upload_host, session_key, store_info, _label = entry
        key = (upload_host, session_key, str(store_info.get("StoreUri", "") or ""))
        if key in seen:
            continue
        seen.add(key)
        candidates.append(entry)

    candidates.sort(key=lambda item: 1 if _is_quic_upload_host(item[0]) else 0)
    return candidates


def _extract_apply_upload_node(apply_resp: dict[str, Any], apply_action: str) -> tuple[str, str, dict[str, Any]]:
    upload_host, session_key, first_store, _label = _build_upload_candidates(apply_resp, apply_action)[0]
    return upload_host, session_key, first_store


def _build_commit_body(session_key: str, service: str) -> bytes:
    commit_payload: dict[str, Any] = {"SessionKey": session_key}
    if service != VOD_SERVICE_IMAGEX:
        commit_payload["Functions"] = []
    return json.dumps(commit_payload).encode()


def _build_vod_request_spec(
    transport: Any,
    action: str,
    method: str,
    auth2: dict[str, Any],
    *,
    service: str,
    file_type: str,
    body: bytes = b"",
    host: str = "",
    upload_region: str = "",
    include_imagex_context: bool = True,
) -> tuple[str, dict[str, str]]:
    dev = transport.device
    space = auth2.get("space_name", "")
    did = str(getattr(dev, "device_id", "") or "0")
    platform = getattr(dev, "device_platform", "android") or "android"
    region = (
        upload_region
        or getattr(dev, "region", "")
        or getattr(dev, "store_country_code", "")
        or "US"
    ).strip().upper()
    app_ver = getattr(dev, "app_version", "46.7.3")
    build_num = getattr(dev, "build_number", None) or getattr(dev, "manifest_version_code", "2024607030")
    # Prefer the region-aware cluster advertised by authkey; fall back to the
    # transport's own host, then the verified default TOP gateway.
    host = (
        _normalize_host(host)
        or urlparse(getattr(transport, "base_url", "") or "").hostname
        or VOD_HOST
    )
    if service == VOD_SERVICE_IMAGEX:
        path = "/top/v1" if host == VOD_HOST else "/top/photo/v1"
        query = {
            "Action": action,
            "Version": VOD_VERSION_BY_SERVICE.get(service, VOD_VERSION),
            "ServiceId": space,
            "FileType": file_type,
            "aid": "1233",
            "appid": "1233",
            "device_platform": platform,
            "did": did,
            "net_type": "wifi",
            "region": region,
            "version_code": app_ver if platform == "iphone" else str(build_num),
            "update_version_code": str(build_num),
        }
        if action == "ApplyImageUpload":
            query["UploadNum"] = "1"
    else:
        path = VOD_PATH
        query = {
            "Action": action,
            "Version": VOD_VERSION_BY_SERVICE.get(service, VOD_VERSION),
            "Region": region,
            "SpaceName": space,
            "StoreRegion": region,
            "UseQuic": "false",
            "aid": "1233",
            "appid": "1233",
            "device_platform": platform,
            "did": did,
            "net_type": "wifi",
            "version_code": app_ver if platform == "iphone" else str(build_num),
            "update_version_code": str(build_num),
            "carrier_region": region,
        }
    headers = _sigv4_sign(
        method, host, path, query, body,
        auth2.get("access_key_id", ""), auth2.get("secret_access_key", ""),
        auth2.get("session_token", ""), VOD_REGION, service,
    )
    headers.update({
        "User-Agent": "BDFileUpload(0)",
        "x-ttnet-scene-type": "upload",
        "X-TT-Vod-File-Type": file_type,
        "X-TT-Vod-Space-Name": space,
    })
    if service == VOD_SERVICE_IMAGEX:
        if include_imagex_context:
            headers["x-context"] = json.dumps({
                "aweme_type": 150,
                "shoot_way": DEFAULT_PHOTO_SHOOT_WAY,
                "is_story": 0,
                "privacy_type": 0,
                "is_retry": 0,
                "content_type": "multi_photo",
            }, separators=(",", ":"))
        headers.update({
            "x-tt-store-region": region.lower(),
            "x-tt-store-region-src": "uid",
        })
    if body:
        headers["Content-Type"] = "application/json"
    cqs = _canonical_query(query)
    return f"https://{host}{path}?{cqs}", headers


def _parse_vod_response(raw: Any, action: str) -> dict[str, Any]:
    parsed = _as_json(raw, action)
    err = (parsed.get("ResponseMetadata") or {}).get("Error")
    if err:
        raise InvalidRequest(
            f"VOD {action} error {err.get('Code')}: {err.get('Message')}",
            code=str(err.get("CodeN", "")),
        )
    return parsed


def _build_put_object_spec(
    data: bytes,
    store_info: dict[str, Any],
    upload_host: str,
    *,
    space: str,
    file_type: str,
) -> tuple[str, dict[str, str]]:
    store_uri = store_info.get("StoreUri", "")
    auth = store_info.get("Auth", "")
    if not store_uri or not auth:
        raise InvalidRequest(f"StoreInfo missing StoreUri/Auth: {json.dumps(store_info)[:300]}")
    crc = format(zlib.crc32(data) & 0xFFFFFFFF, "08x")
    url = f"https://{upload_host}/upload/v1/{store_uri.lstrip('/')}"
    headers = {
        "Authorization": auth,
        "Content-Type": "application/octet-stream",
        "Content-CRC32": crc,
        "X-Upload-Content-CRC32": crc,
        "X-TT-Vod-File-Type": file_type,
        "X-TT-Vod-Space-Name": space,
        "User-Agent": "BDFileUpload(0)",
    }
    return url, headers


def _parse_put_object_response(resp: Any) -> None:
    parsed = _as_json(resp, "upload")
    code = parsed.get("code")
    if code is None:
        if parsed.get("error") or str(parsed.get("message", "")).lower() not in ("success", "ok"):
            raise InvalidRequest(f"data-plane upload failed: {json.dumps(parsed)[:300]}")
        return
    if code not in (2000, "2000", 0, "0"):
        raise InvalidRequest(f"data-plane upload failed: {json.dumps(parsed)[:300]}")


# ------------------------------------------------------------------
# helpers
# ------------------------------------------------------------------

def _as_json(raw: Any, action: str) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    # httpx.Response (iOS transport returns the raw response object)
    content = getattr(raw, "content", None)
    if content is not None and not isinstance(raw, (bytes, bytearray, str)):
        try:
            return json.loads(content)
        except ValueError:
            raise InvalidRequest(f"{action}: non-JSON response: {bytes(content)[:300]!r}")
    if isinstance(raw, (bytes, bytearray)):
        try:
            return json.loads(raw)
        except ValueError:
            raise InvalidRequest(f"{action}: non-JSON response: {bytes(raw)[:300]!r}")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            raise InvalidRequest(f"{action}: non-JSON response: {raw[:300]!r}")
    raise InvalidRequest(f"{action}: unexpected response type {type(raw)}")


def _first_upload_node(apply_resp: dict[str, Any]) -> dict[str, Any] | None:
    """Result.InnerUploadAddress.UploadNodes[0] (VOD) — falls back to the
    legacy Result.UploadAddress shape if present."""
    result = apply_resp.get("Result") or {}
    inner = result.get("InnerUploadAddress") or {}
    nodes = inner.get("UploadNodes") or []
    if nodes:
        return nodes[0]
    # ImageX / legacy shape
    addr = result.get("UploadAddress") or {}
    if addr.get("StoreInfos"):
        # normalize to the node shape
        return {
            "UploadHost": (addr.get("UploadHosts") or [""])[0],
            "SessionKey": addr.get("SessionKey", ""),
            "StoreInfos": addr.get("StoreInfos"),
        }
    return None


def _extract_vod_ref(commit_result: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Pull Vid/Uri/VideoMeta out of a CommitUploadInner/CommitImageUpload
    response. Shape: Result.Results[0].{Vid, VideoMeta.{Uri,Width,Height}}."""
    result = commit_result.get("Result") or commit_result
    results = result.get("Results") or []
    if results and isinstance(results, list):
        first = results[0]
        vid = str(first.get("Vid", "") or "")
        meta = first.get("VideoMeta") or first.get("ImageMeta") or {}
        if not meta:
            plugin_results = result.get("PluginResult") or []
            if plugin_results and isinstance(plugin_results, list) and isinstance(plugin_results[0], dict):
                meta = plugin_results[0]
        uri = str(first.get("Uri", "") or meta.get("Uri", "") or "")
        return vid, uri, meta
    return str(result.get("Vid", "") or ""), str(result.get("Uri", "") or ""), {}


def _build_text(title: str, hashtags: Iterable[str]) -> str:
    tags = " ".join(f"#{h.lstrip('#')}" for h in hashtags if h)
    return f"{title} {tags}".strip() if tags else title


# ------------------------------------------------------------------
# AWS SigV4 (AWS4-HMAC-SHA256) — exactly as the TikTok app signs the TOP
# gateway VOD/ImageX control-plane. Credential scope region is the fixed
# ByteDance string `sdwdmwlll`; only x-amz-date and x-amz-security-token are
# signed. Verified against a live capture + live 200 responses.
# ------------------------------------------------------------------

def _canonical_query(params: dict[str, str]) -> str:
    return "&".join(
        quote(k, safe="-_.~") + "=" + quote(str(params[k]), safe="-_.~")
        for k in sorted(params.keys())
    )


def _sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_sign(
    method: str,
    host: str,
    path: str,
    query: dict[str, str],
    body: bytes,
    access_key: str,
    secret_key: str,
    session_token: str,
    region: str,
    service: str,
) -> dict[str, str]:
    """Returns request headers including a valid AWS4-HMAC-SHA256 Authorization."""
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = amz_date[:8]

    signed_headers = "x-amz-date;x-amz-security-token"
    canonical_headers = f"x-amz-date:{amz_date}\nx-amz-security-token:{session_token}\n"
    canonical_request = "\n".join([
        method,
        path,
        _canonical_query(query),
        canonical_headers,
        signed_headers,
        _sha256_hex(body),
    ])

    scope = f"{datestamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256",
        amz_date,
        scope,
        _sha256_hex(canonical_request.encode("utf-8")),
    ])

    k_date = _hmac(("AWS4" + secret_key).encode("utf-8"), datestamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    k_signing = _hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope},"
        f"SignedHeaders={signed_headers},Signature={signature}"
    )
    return {
        "Authorization": authorization,
        "X-Amz-Date": amz_date,
        "X-Amz-Security-Token": session_token,
        "X-Amz-Expires": UPLOAD_EXPIRES,
    }
