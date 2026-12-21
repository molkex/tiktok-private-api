"""OS-agnostic media validation and caption/subtitle helpers."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from ..errors import InvalidRequest

_ISO_BMFF_MIN_HEADER = 12
_WEBP_OR_VTT_TS_RE = re.compile(
    r"^(?:(\d{1,3}):)?(\d{2}):(\d{2})[.,](\d{3})\s+-->\s+(?:(\d{1,3}):)?(\d{2}):(\d{2})[.,](\d{3})(?:\s.*)?$"
)


def _read_header(path: Path, size: int = 64) -> bytes:
    with path.open("rb") as fh:
        return fh.read(size)


def _probe_with_ffprobe(path: Path) -> dict[str, Any]:
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        return {}
    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration,format_name:stream=codec_type,codec_name,width,height",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        return {
            "ffprobe": False,
            "ffprobe_error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip(),
        }
    try:
        parsed = json.loads(proc.stdout or "{}")
    except ValueError:
        return {"ffprobe": False, "ffprobe_error": "invalid ffprobe JSON output"}

    streams = parsed.get("streams") or []
    video_streams = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"]
    if streams and not video_streams:
        raise InvalidRequest("video file contains no video stream")

    fmt = parsed.get("format") or {}
    info: dict[str, Any] = {"ffprobe": True}
    if fmt.get("format_name"):
        info["format_name"] = str(fmt["format_name"])
    if fmt.get("duration") is not None:
        try:
            info["duration"] = float(fmt["duration"])
        except (TypeError, ValueError):
            pass
    if video_streams:
        vs = video_streams[0]
        if vs.get("codec_name"):
            info["codec"] = str(vs["codec_name"])
        if vs.get("width") is not None:
            info["width"] = int(vs["width"])
        if vs.get("height") is not None:
            info["height"] = int(vs["height"])
    return info


def validate_video_file(
    path_or_bytes: str | Path | bytes | bytearray,
    *,
    use_ffprobe: bool = True,
    strict_ffprobe: bool = False,
) -> dict[str, Any]:
    """Validate non-empty size, MP4/MOV ``ftyp`` magic box, and optional ``ffprobe``.

    Raises ``InvalidRequest`` when the input is missing, empty, or lacks an
    ISO BMFF ``ftyp`` box (MP4/MOV). If ``ffprobe`` is installed and succeeds,
    the returned dict includes ``duration``, ``width``, ``height``, and
    ``codec``.
    """
    path: Path | None = None
    if isinstance(path_or_bytes, (bytes, bytearray)):
        raw = bytes(path_or_bytes)
        size = len(raw)
        head = raw[:64]
    elif isinstance(path_or_bytes, (str, Path)):
        path = Path(path_or_bytes)
        if not path.is_file():
            raise InvalidRequest(f"no such video file: {path}")
        size = path.stat().st_size
        head = _read_header(path, 64) if size > 0 else b""
    else:
        raise InvalidRequest("expected a file path or bytes for video validation")

    if size <= 0:
        raise InvalidRequest("video file is empty")
    if len(head) < _ISO_BMFF_MIN_HEADER or head[4:8] != b"ftyp":
        raise InvalidRequest("invalid MP4/MOV file: missing ISO BMFF 'ftyp' box")

    brand = head[8:12].decode("ascii", errors="replace").strip()
    meta: dict[str, Any] = {
        "valid": True,
        "size": size,
        "container": "mp4/mov",
        "major_brand": brand,
    }
    if path is not None and use_ffprobe:
        probe = _probe_with_ffprobe(path)
        if strict_ffprobe and probe.get("ffprobe") is False:
            raise InvalidRequest(f"ffprobe failed: {probe.get('ffprobe_error', 'unknown error')}")
        meta.update(probe)
    return meta


def parse_webvtt(text: str) -> list[dict[str, str]]:
    """Parse WebVTT (or SRT-style timestamps) into ``[{start, end, text}]`` cues."""
    if not text:
        return []
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", cleaned)
    cues: list[dict[str, str]] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        first = lines[0]
        if first.startswith("WEBVTT") or first.startswith("NOTE") or first.startswith("STYLE"):
            continue
        ts_idx = 0
        if "-->" not in lines[0] and len(lines) >= 2 and "-->" in lines[1]:
            ts_idx = 1
        if "-->" not in lines[ts_idx]:
            continue
        ts_line = lines[ts_idx]
        m = _WEBP_OR_VTT_TS_RE.match(ts_line)
        if m:
            h1, m1, s1, ms1, h2, m2, s2, ms2 = m.groups()
            start = f"{h1 or '00'}:{m1}:{s1}.{ms1}"
            end = f"{h2 or '00'}:{m2}:{s2}.{ms2}"
        else:
            parts = [p.strip() for p in ts_line.split("-->", 1)]
            start = parts[0]
            end = parts[1].split(" ", 1)[0] if len(parts) > 1 else ""
        cue_text = " ".join(lines[ts_idx + 1 :]).strip()
        if cue_text:
            cues.append({"start": start, "end": end, "text": cue_text})
    return cues


def extract_caption_tracks(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize mobile ``cla_info.caption_infos`` or web ``subtitleInfos`` tracks."""
    aweme = detail.get("aweme_detail") if isinstance(detail, dict) else None
    if not isinstance(aweme, dict):
        aweme = detail if isinstance(detail, dict) else {}
    video = aweme.get("video") if isinstance(aweme, dict) else None
    if not isinstance(video, dict):
        return []

    cla_info = video.get("cla_info") if isinstance(video.get("cla_info"), dict) else {}
    raw_tracks = cla_info.get("caption_infos") or video.get("subtitleInfos") or []
    tracks: list[dict[str, Any]] = []
    for entry in raw_tracks:
        if not isinstance(entry, dict):
            continue
        url = entry.get("url") or entry.get("Url") or ""
        if not url:
            url_list = entry.get("url_list") or []
            if isinstance(url_list, list) and url_list:
                url = str(url_list[0] or "")
        lang = str(entry.get("lang") or entry.get("language_code") or entry.get("LanguageCodeName") or "")
        fmt = str(entry.get("caption_format") or entry.get("Format") or "webvtt")
        lang_id = entry.get("language_id") or entry.get("lang_id") or entry.get("LanguageID")
        tracks.append({
            "language": lang,
            "language_id": str(lang_id) if lang_id is not None else "",
            "format": fmt,
            "url": str(url),
        })
    return tracks


def extract_video_download_url(detail: dict[str, Any]) -> str:
    """Return the best playback or download URL from a video ``detail()`` dict."""
    aweme = detail.get("aweme_detail") if isinstance(detail, dict) else None
    if not isinstance(aweme, dict):
        aweme = detail if isinstance(detail, dict) else {}
    video = aweme.get("video") if isinstance(aweme, dict) else None
    if not isinstance(video, dict):
        return ""
    for key in ("play_addr", "download_addr", "playAddr", "downloadAddr"):
        node = video.get(key)
        if isinstance(node, dict):
            urls = node.get("url_list") or []
            if isinstance(urls, list):
                for u in urls:
                    if isinstance(u, str) and u.strip():
                        return u.strip()
            src = node.get("src") or node.get("url")
            if isinstance(src, str) and src.strip():
                return src.strip()
        elif isinstance(node, str) and node.strip():
            return node.strip()
    return ""
