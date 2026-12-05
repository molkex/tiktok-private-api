"""Video and photo-carousel upload flow for the TikTok mobile API.

Flow:
  1. GET  /aweme/v1/upload/authkey/  — fetch STS credentials for VOD / ImageX.
  2. GET  /top/v1?Action=ApplyUploadInner (or ApplyImageUpload) — allocate upload node (AWS SigV4).
  3. POST https://{UploadHost}/upload/v1/{StoreUri} — upload raw media bytes.
  4. POST /top/v1?Action=CommitUploadInner (or CommitImageUpload) — commit media (AWS SigV4).
  5. POST /aweme/v1/create/aweme/ (or /aweme/v1/create/photo/) — publish item via signed mobile transport.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import uuid
import zlib
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import quote

from ..errors import InvalidRequest, TikTokError
from .transport import AndroidTransport

UPLOAD_AUTHKEY = "/aweme/v1/upload/authkey/"
CREATE_AWEME = "/aweme/v1/create/aweme/"
CREATE_PHOTO = "/aweme/v1/create/photo/"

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


class UploadAPI:
    def __init__(self, transport: AndroidTransport):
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
        privacy: int = 0,
        disable_comment: bool = False,
        disable_duet: bool = False,
        disable_stitch: bool = False,
        cover_ts_ms: int = 0,
    ) -> dict[str, Any]:
        """Full flow: authkey -> VOD ApplyUploadInner -> POST bytes to TOS ->
        VOD CommitUploadInner -> POST /aweme/v1/create/aweme/.

        The VOD upload half (apply/put/commit) is verified end-to-end. The
        create/aweme half uses the app's normal signed transport; the exact
        winning field set is still being pinned down, so a create failure
        surfaces the upstream message rather than a signing error."""
        if not os.path.isfile(path):
            raise InvalidRequest(f"no such file: {path}")

        creds = self._authkey()
        video_cfg = creds.get("video_config") or {}
        auth2 = video_cfg.get("authorization2") or {}
        if not auth2:
            raise InvalidRequest(f"upload/authkey response missing video_config.authorization2: {creds}")

        with open(path, "rb") as f:
            data = f.read()

        vid, meta = self._vod_upload_file(data, auth2, service=VOD_SERVICE_VOD, file_type="video")

        # Field names verified against decompiled CreateAwemeApi (v46.4.3):
        # POST /aweme/v1/create/aweme/ form-urlencoded @FieldMap. item_* are
        # ENABLE flags (inverse of the disable_* args); is_private is binary
        # (0 = public, non-zero = private/self); cover_tsp is float seconds.
        caption = _build_text(title, hashtags)
        data_params: dict[str, Any] = {
            "video_id": vid,
            "markup_text": caption,   # verified field name (decompiled CreateAwemeApi)
            "text": caption,          # sent alongside for robustness
            "text_extra": "[]",
            "is_private": 0 if int(privacy) == 0 else 1,
            "item_comment": 3 if disable_comment else 0,
            "item_duet": int(not disable_duet),
            "item_stitch": int(not disable_stitch),
            "item_react": 1,
            "creation_id": str(uuid.uuid4()),
            "new_sdk": 1,
        }
        if meta.get("Width"):
            data_params["video_width"] = int(meta["Width"])
        if meta.get("Height"):
            data_params["video_height"] = int(meta["Height"])
        if music_id:
            data_params["music_id"] = music_id
        if cover_ts_ms:
            data_params["cover_tsp"] = round(cover_ts_ms / 1000.0, 3)

        return self._t.post(CREATE_AWEME, data=data_params)

    def upload_photo(
        self,
        paths: list[str],
        *,
        title: str,
        hashtags: Iterable[str] = (),
        music_id: str = "",
        privacy: int = 0,
        cover_index: int = 0,
        disable_comment: bool = False,
    ) -> dict[str, Any]:
        """Photo carousel: authkey -> ImageX ApplyImageUpload -> POST bytes ->
        ImageX CommitImageUpload per image, then POST /aweme/v1/create/photo/.

        Mirrors the (verified) video flow against the ImageX service; the exact
        ImageX response shape is less battle-tested here."""
        if not paths:
            raise InvalidRequest("upload_photo requires at least one path")
        for p in paths:
            if not os.path.isfile(p):
                raise InvalidRequest(f"no such file: {p}")

        creds = self._authkey()
        photo_cfg = creds.get("photo_upload_config") or {}
        auth2 = photo_cfg.get("authorization2") or {}
        if not auth2:
            raise InvalidRequest(f"upload/authkey response missing photo_upload_config.authorization2: {creds}")

        image_items: list[dict[str, Any]] = []
        for p in paths:
            with open(p, "rb") as f:
                data = f.read()
            ref, meta = self._vod_upload_file(
                data, auth2, service=VOD_SERVICE_IMAGEX, file_type="image",
                apply_action="ApplyImageUpload", commit_action="CommitImageUpload",
            )
            w = int(meta.get("ImageWidth") or meta.get("Width") or 1080)
            h = int(meta.get("ImageHeight") or meta.get("Height") or 1920)
            image_items.append({
                "height_px": h,
                "width_px": w,
                "alternate_text": "",
                "uri": ref,
                "subscription_info": {"is_preview": False},
            })

        cover_idx = min(max(int(cover_index), 0), len(image_items) - 1)
        cover_item = dict(image_items[cover_idx])
        image_post_content = {
            "music_volume": 0.5,
            "title": "",
            "images": image_items,
            "cover": cover_item,
        }

        caption = _build_text(title, hashtags)
        text_extra: list[dict[str, Any]] = []
        search_from = 0
        for tag in hashtags:
            clean_tag = str(tag).lstrip("#").strip()
            if not clean_tag:
                continue
            token = f"#{clean_tag}"
            pos = caption.find(token, search_from)
            if pos != -1:
                text_extra.append({
                    "sub_type": 0,
                    "start": pos,
                    "end": pos + len(token),
                    "hashtag_name": clean_tag,
                    "type": 1,
                    "is_commerce": False,
                })
                search_from = pos + len(token)

        is_priv = 0 if int(privacy) == 0 else 1
        data_params: dict[str, Any] = {
            "aweme_type": 150,
            "content_type": "multi_photo",
            "mix_type": "photo",
            "tab_name": "photo",
            "now_media_type": "post",
            "image_content_type": 4,
            "image_cnt": len(image_items),
            "pic_cnt": len(image_items),
            "video_cnt": 0,
            "is_multi_content": 1 if len(image_items) > 1 else 0,
            "is_private": is_priv,
            "initial_privacy_status": "public" if is_priv == 0 else "private",
            "item_comment": 3 if disable_comment else 0,
            "item_duet": 0,
            "item_stitch": 0,
            "item_download": 0,
            "item_react": 0,
            "new_sdk": 1,
            "shoot_way": "direct_shoot",
            "creation_id": str(uuid.uuid4()),
            "story_type": 1,
            "duration": "0.5",
            "segment_count": 1,
            "segment_durations": "0.500",
            "cover_tsp": 0,
            "video_width": 1080,
            "video_height": 1920,
            "markup_text": caption,
            "text": caption,
            "text_extra": json.dumps(text_extra, ensure_ascii=False),
            "is_hash_tag": 1 if text_extra else 0,
            "image_post_content": json.dumps(image_post_content, ensure_ascii=False),
        }
        if music_id:
            data_params.update({
                "music_id": music_id,
                "music_volume": 50,
                "music_selected_from": "edit_page_search",
                "music_begin_time": 0,
                "music_end_time": 500,
                "is_upload_audio_track": 1,
            })

        return self._t.post(CREATE_PHOTO, data=data_params)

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
    ) -> tuple[str, dict[str, Any]]:
        """apply -> POST bytes -> commit. Returns (committed Vid/Uri, VideoMeta)."""
        space = auth2.get("space_name", "")

        apply_resp = self._vod_call(apply_action, "GET", auth2, service=service, file_type=file_type)
        node = _first_upload_node(apply_resp)
        if not node:
            raise InvalidRequest(f"{apply_action} returned no UploadNodes: {json.dumps(apply_resp)[:400]}")

        upload_host = node.get("UploadHost", "")
        session_key = node.get("SessionKey", "")
        store_infos = node.get("StoreInfos") or []
        if not upload_host or not store_infos:
            raise InvalidRequest(f"{apply_action} node missing UploadHost/StoreInfos: {json.dumps(node)[:400]}")

        self._put_object(data, store_infos[0], upload_host, space=space, file_type=file_type)

        commit_payload: dict[str, Any] = {"SessionKey": session_key}
        if service != VOD_SERVICE_IMAGEX:
            commit_payload["Functions"] = []
        commit_body = json.dumps(commit_payload).encode()
        commit_resp = self._vod_call(
            commit_action, "POST", auth2, service=service, file_type=file_type, body=commit_body,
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
    ) -> dict[str, Any]:
        """AWS-SigV4-signed call to the TOP gateway VOD/ImageX control-plane."""
        space = auth2.get("space_name", "")
        did = getattr(self._t.device, "device_id", "") or "0"
        if service == VOD_SERVICE_IMAGEX:
            query = {
                "Action": action,
                "Version": VOD_VERSION_BY_SERVICE.get(service, VOD_VERSION),
                "ServiceId": space,
            }
            if action == "ApplyImageUpload":
                query["UploadNum"] = "1"
        else:
            query = {
                "Action": action,
                "Version": VOD_VERSION_BY_SERVICE.get(service, VOD_VERSION),
                "Region": VOD_REQ_REGION,
                "SpaceName": space,
                "StoreRegion": VOD_STORE_REGION,
                "UseQuic": "false",
                "aid": "1233",
                "appid": "1233",
                "device_platform": "android",
                "did": str(did),
                "net_type": "wifi",
                "version_code": "2024607030",
                "update_version_code": "2024607030",
                "carrier_region": "US",
            }
        headers = _sigv4_sign(
            method, VOD_HOST, VOD_PATH, query, body,
            auth2.get("access_key_id", ""), auth2.get("secret_access_key", ""),
            auth2.get("session_token", ""), VOD_REGION, service,
        )
        headers.update({
            "User-Agent": "BDFileUpload(0)",
            "x-ttnet-scene-type": "upload",
            "X-TT-Vod-File-Type": file_type,
            "X-TT-Vod-Space-Name": space,
        })
        if body:
            headers["Content-Type"] = "application/json"
        cqs = _canonical_query(query)
        full_url = f"https://{VOD_HOST}{VOD_PATH}?{cqs}"
        try:
            raw = self._t.request(
                method, full_url, bare=True, raw=True,
                content=body if body else None, headers=headers,
            )
        except TikTokError as e:
            raise InvalidRequest(f"VOD {action} failed: {e}") from e

        parsed = _as_json(raw, action)
        err = (parsed.get("ResponseMetadata") or {}).get("Error")
        if err:
            raise InvalidRequest(
                f"VOD {action} error {err.get('Code')}: {err.get('Message')}",
                code=str(err.get("CodeN", "")),
            )
        return parsed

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
        store_uri = store_info.get("StoreUri", "")
        auth = store_info.get("Auth", "")
        if not store_uri or not auth:
            raise InvalidRequest(f"StoreInfo missing StoreUri/Auth: {json.dumps(store_info)[:300]}")
        crc = format(zlib.crc32(data) & 0xFFFFFFFF, "08x")
        url = f"https://{upload_host}/upload/v1/{store_uri.lstrip('/')}"
        resp = self._t.request(
            "POST", url, content=data, bare=True, raw=True,
            headers={
                "Authorization": auth,
                "Content-Type": "application/octet-stream",
                "Content-CRC32": crc,
                "X-Upload-Content-CRC32": crc,
                "X-TT-Vod-File-Type": file_type,
                "X-TT-Vod-Space-Name": space,
                "User-Agent": "BDFileUpload(0)",
            },
        )
        parsed = _as_json(resp, "upload")
        code = parsed.get("code")
        if code not in (2000, "2000", 0, "0", None):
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
