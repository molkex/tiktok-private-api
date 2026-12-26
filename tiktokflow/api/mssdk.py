"""MSSDK security lifecycle endpoints.

Cold-start order captured from the real app (frida startup capture):

    ms/get_seed -> ms/dyn/task -> ms/dyn/report -> ri/report
    (iOS also needs ms/get_token -> dc/get_dctoken -> dc_at)
    and optionally xdevice/boot/ (did_cert)

Endpoints: get_seed, get_token, dyn_task, dyn_report, ri_report,
common_setting, get_dctoken, dc_at, did_cert.
"""
from __future__ import annotations

import base64
import json as _json
import logging
from typing import Any

from ..core.region import resolve_domain_selection
from ..errors import InvalidRequest, ServerError

log = logging.getLogger(__name__)

DEFAULT_MSSDK_BASE = "https://mssdk16-normal-useast1a.tiktokv.com"
FALLBACK_MSSDK_BASE = "https://mssdk16-normal-useast2a.tiktokv.com"
MSSDK_VERSION = "v05.03.04-alpha.2-ov-android"
MSSDK_VERSION_CODE = "84083744"
# Android 48.2.4 ships MSSDK v05.03.05 (genuine query sdk_ver/sdk_ver_code
# captured in r37/r38 48.2.4 ri/report + sdi/get_token requests).
MSSDK_VERSION_482 = "v05.03.05-alpha.2-ov-android"
MSSDK_VERSION_CODE_482 = "84084000"
MSSDK_LEGACY_VERSION = "v05.02.09-alpha.3-ov-android"
MSSDK_LEGACY_VERSION_CODE = "84019488"
MSSDK_LC_ID = "2142840551"
IOS_MSSDK_VERSION = "v05.03.03-alpha.1-ov-iOS"
IOS_MSSDK_LC_ID = "466012054"
IOS_MSSDK_UNSUPPORTED_REASON = (
    "iOS MSSDK request bodies are not supported by the hosted /v1/mssdk/build "
    "builder (Android 48.0.4 wire format only); use iOS /service/2/dsign/ "
    "(IOSClient.refresh_device_guard) for device-guard enrollment, or pass an "
    "explicit payload bytes"
)
IOS_MSSDK_SKIP_STATUS = "skipped:ios_mssdk_unsupported"


def _is_ios_device(device: Any) -> bool:
    """True when ``device`` identifies as an iOS/iPhone client."""
    plat = str(getattr(device, "device_platform", "") or "").strip().lower()
    return plat in ("iphone", "ios")


def _reject_ios_mssdk(device: Any, endpoint: str, payload: Any = None) -> None:
    """Refuse to send Android-built MSSDK bodies to iOS endpoints.

    ``/v1/mssdk/build`` only implements the Android 48.0.4 MSSDK wire format.
    Pairing that body with iOS query parameters makes TikTok's iOS MSSDK host
    answer envelope ``status_code=9`` (and sometimes HTTP 403/AuthError), so
    fail fast with a clear diagnostic instead. An explicit ``payload`` is
    treated as an advanced caller-supplied escape hatch.
    """
    if payload is None and _is_ios_device(device):
        raise InvalidRequest(f"{endpoint}: {IOS_MSSDK_UNSUPPORTED_REASON}")


def _resolve_mssdk_base(device: Any) -> str:
    dom = getattr(device, "domain_selection", None)
    if dom is not None:
        mssdk_url = getattr(dom, "mssdk", "") if not isinstance(dom, dict) else dom.get("mssdk", "")
        if mssdk_url:
            return str(mssdk_url).rstrip("/")
    store_idc = getattr(device, "store_idc", "") or ""
    if store_idc:
        selected = resolve_domain_selection(store_idc).get("mssdk")
        if selected:
            return selected.rstrip("/")
    return DEFAULT_MSSDK_BASE


def _resolve_normal_base(device: Any) -> str:
    dom = getattr(device, "domain_selection", None)
    if dom is not None:
        normal_url = getattr(dom, "normal", "") if not isinstance(dom, dict) else dom.get("normal", "")
        if normal_url:
            return str(normal_url).rstrip("/")
    store_idc = getattr(device, "store_idc", "") or ""
    if store_idc:
        selected = resolve_domain_selection(store_idc).get("normal")
        if selected:
            return selected.rstrip("/")
    return ""


def _build_url(base: str, path: str) -> str:
    return f"{base.rstrip('/')}{path}" if base else path


def _body_kwargs(payload: bytes | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(payload, (bytes, bytearray)):
        return {
            "content": bytes(payload),
            "headers": {"Content-Type": "application/octet-stream"},
        }
    if isinstance(payload, dict):
        return {
            "content": _json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            "headers": {"Content-Type": "application/json"},
        }
    return {"content": b""}


def _payload_bytes(payload: bytes | dict[str, Any] | None) -> bytes:
    """Encode an MSSDK body: raw bytes stay raw, dicts become compact JSON."""
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    if isinstance(payload, dict):
        return _json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return b""


def _is_android_48_device(device: Any) -> bool:
    plat = str(getattr(device, "device_platform", "") or "").lower()
    if plat and plat != "android":
        return False
    if getattr(device, "bundle_id", "") or getattr(device, "ios_version", ""):
        return False
    app_ver = str(getattr(device, "app_version", "") or "").strip()
    head = app_ver.split(".", 1)[0]
    return head.isdigit() and int(head) >= 48


def _resolve_sdk_version(device: Any) -> tuple[str, str]:
    app_ver = str(getattr(device, "app_version", "") or "").strip()
    plat = str(getattr(device, "device_platform", "") or "").lower()
    mssdk = getattr(device, "mssdk", None)
    ms_ver = ""
    if mssdk is not None:
        ms_ver = str(mssdk.get("version", "") if isinstance(mssdk, dict) else getattr(mssdk, "version", "") or "").strip()
    if plat in ("iphone", "ios"):
        sdk_ver = ms_ver or IOS_MSSDK_VERSION
        sdk_ver_code = str(getattr(device, "mssdk_sdk_ver_code", "") or "")
        return sdk_ver, sdk_ver_code
    head = app_ver.split(".", 1)[0]
    parts = app_ver.split(".")
    is_482 = False
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        is_482 = (int(parts[0]), int(parts[1])) >= (48, 2)
    if is_482 or "05.03.05" in ms_ver:
        return (
            ms_ver if "05.03.05" in ms_ver else MSSDK_VERSION_482,
            MSSDK_VERSION_CODE_482,
        )
    is_48 = (head.isdigit() and int(head) >= 48) or ("05.03.04" in ms_ver)
    if is_48:
        return ms_ver if "05.03.04" in ms_ver else MSSDK_VERSION, MSSDK_VERSION_CODE
    if ms_ver:
        return ms_ver, MSSDK_LEGACY_VERSION_CODE
    return MSSDK_LEGACY_VERSION, MSSDK_LEGACY_VERSION_CODE


def _mssdk_params(device: Any) -> dict[str, str]:
    """Query params the real app sends on every mssdk/ri call (captured)."""
    sdk_ver, sdk_ver_code = _resolve_sdk_version(device)
    plat = str(getattr(device, "device_platform", "") or "android").lower()
    is_ios = plat in ("iphone", "ios")
    version_code = (
        str(
            getattr(device, "build_number", "")
            or getattr(device, "manifest_version_code", "")
            or getattr(device, "version_code", "")
            or ""
        )
        if is_ios
        else str(getattr(device, "manifest_version_code", "") or "")
    )
    return {
        "lc_id": IOS_MSSDK_LC_ID if is_ios else MSSDK_LC_ID,
        "platform": "ios" if is_ios else "android",
        "device_platform": "iphone" if is_ios else "android",
        "sdk_ver": sdk_ver,
        "sdk_ver_code": sdk_ver_code,
        "app_ver": str(getattr(device, "app_version", "") or ""),
        "version_code": version_code,
        "aid": "1233",
        "sdkid": "",
        "subaid": "",
        "iid": str(getattr(device, "iid", "") or getattr(device, "install_id", "") or ""),
        "did": str(getattr(device, "device_id", "") or ""),
        "bd_did": "",
        "client_type": "inhouse",
        "region_type": "ov",
        "mode": "2",
    }


def _device_snapshot(device: Any) -> dict[str, Any]:
    """Serialize safe public device metadata for remote MSSDK payload generation."""
    tz_name = str(
        getattr(device, "timezone_name", "")
        or getattr(device, "tz_name", "")
        or "America/New_York"
    )
    tz_raw = getattr(device, "timezone_offset", None)
    if tz_raw in ("", None):
        tz_raw = getattr(device, "tz_offset", 0)
    try:
        tz_offset = int(tz_raw or 0)
    except (TypeError, ValueError):
        tz_offset = 0
    plat = str(getattr(device, "device_platform", "") or "android").lower()
    is_ios = plat in ("iphone", "ios")
    snap: dict[str, Any] = {
        "device_id": str(getattr(device, "device_id", "") or ""),
        "install_id": str(getattr(device, "install_id", "") or getattr(device, "iid", "") or ""),
        "device_platform": str(getattr(device, "device_platform", "") or "android"),
        "device_type": str(getattr(device, "device_type", "") or ""),
        "device_brand": str(getattr(device, "device_brand", "") or ""),
        "os_version": str(getattr(device, "os_version", "") or ""),
        "channel": str(getattr(device, "channel", "") or ("App Store" if is_ios else "googleplay")),
        "app_version": str(getattr(device, "app_version", "") or ("48.0.0" if is_ios else "48.0.4")),
        "manifest_version_code": str(
            getattr(device, "manifest_version_code", "")
            or getattr(device, "build_number", "")
            or ("480032" if is_ios else "2024800040")
        ),
        "language": str(getattr(device, "language", "") or "en"),
        "region": str(getattr(device, "region", "") or "US"),
        "tz_name": tz_name,
        "tz_offset": tz_offset,
        "openudid": str(getattr(device, "openudid", "") or ""),
        "resolution": str(getattr(device, "resolution", "") or ""),
        "dpi": int(getattr(device, "dpi", 0) or 0),
    }
    hw = getattr(device, "hardware_info", None) or getattr(device, "hw", None)
    if hw is not None:
        hw_d = hw.to_dict() if hasattr(hw, "to_dict") else (dict(hw) if isinstance(hw, dict) else {})
        for k in ("hw_model", "chipset", "cpu_cores", "cpu_max_freq", "cpu_min_freq", "ram_total", "storage_total", "storage_available", "battery_capacity", "battery_pct"):
            if hw_d.get(k):
                snap[k] = hw_d[k]
    sys_p = getattr(device, "system_info", None) or getattr(device, "sys", None)
    if sys_p is not None:
        sys_d = sys_p.to_dict() if hasattr(sys_p, "to_dict") else (dict(sys_p) if isinstance(sys_p, dict) else {})
        if sys_d.get("build_id"):
            snap["build_id"] = sys_d["build_id"]
        if sys_d.get("last_install_time"):
            snap["last_install_time"] = sys_d["last_install_time"]
        if sys_d.get("os_api"):
            snap["os_api"] = sys_d["os_api"]
    net = getattr(device, "network_info", None) or getattr(device, "net", None)
    if net is not None:
        net_d = net.to_dict() if hasattr(net, "to_dict") else (dict(net) if isinstance(net, dict) else {})
        if net_d.get("local_ip"):
            snap["local_ip"] = net_d["local_ip"]
        if net_d.get("carrier"):
            snap["carrier"] = net_d["carrier"]
        if net_d.get("mcc_mnc"):
            snap["mcc_mnc"] = net_d["mcc_mnc"]
    mssdk = getattr(device, "mssdk", None)
    if mssdk is not None:
        ms_d = mssdk.to_dict() if hasattr(mssdk, "to_dict") else (dict(mssdk) if isinstance(mssdk, dict) else {})
        if ms_d.get("f16_token"):
            snap["f16_token"] = ms_d["f16_token"]
        if ms_d.get("mssdk_id"):
            snap["kiid"] = ms_d["mssdk_id"]
    return snap


def _resolve_signer(transport: Any) -> Any:
    return (
        getattr(transport, "signer", None)
        or getattr(transport, "_remote_signer", None)
        or getattr(transport, "_signer", None)
    )


def _build_body_sync(transport: Any, endpoint: str, payload: bytes | dict[str, Any] | None) -> tuple[bytes, dict[str, str] | None]:
    if payload is not None:
        return _payload_bytes(payload), ({"Content-Type": "application/octet-stream"} if isinstance(payload, (bytes, bytearray)) else None)
    _reject_ios_mssdk(getattr(transport, "device", None), endpoint, payload)
    signer = _resolve_signer(transport)
    builder = getattr(signer, "build_mssdk", None) if signer is not None else None
    if callable(builder):
        try:
            res = builder(endpoint=endpoint, device=_device_snapshot(transport.device))
            b64 = res.get("body_b64", "") if isinstance(res, dict) else ""
            if b64:
                return base64.b64decode(b64), {"Content-Type": "application/octet-stream"}
        except Exception as exc:
            log.warning("mssdk build_mssdk failed for %s: %s: %s", endpoint, type(exc).__name__, exc)
    return b"", None


async def _build_body_async(transport: Any, endpoint: str, payload: bytes | dict[str, Any] | None) -> tuple[bytes, dict[str, str] | None]:
    if payload is not None:
        return _payload_bytes(payload), ({"Content-Type": "application/octet-stream"} if isinstance(payload, (bytes, bytearray)) else None)
    _reject_ios_mssdk(getattr(transport, "device", None), endpoint, payload)
    signer = _resolve_signer(transport)
    builder = getattr(signer, "build_mssdk", None) if signer is not None else None
    if callable(builder):
        try:
            res = builder(endpoint=endpoint, device=_device_snapshot(transport.device))
            if hasattr(res, "__await__"):
                res = await res
            b64 = res.get("body_b64", "") if isinstance(res, dict) else ""
            if b64:
                return base64.b64decode(b64), {"Content-Type": "application/octet-stream"}
        except Exception as exc:
            log.warning("mssdk build_mssdk failed for %s: %s: %s", endpoint, type(exc).__name__, exc)
    return b"", None


def _decode_raw_resp(resp: Any, signer_parsed: dict[str, Any] | None = None) -> dict[str, Any]:
    if isinstance(resp, dict):
        return resp
    status = getattr(resp, "status_code", None)
    content = getattr(resp, "content", None)
    if signer_parsed:
        out = {"status_code": 0 if (isinstance(status, int) and 200 <= status < 300) else status, "data": signer_parsed, **signer_parsed}
        if isinstance(status, int):
            out["_http_status"] = status
        return out
    if isinstance(content, (bytes, bytearray)) and content:
        try:
            parsed = _json.loads(bytes(content).decode("utf-8"))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
        if isinstance(status, int) and 200 <= status < 300:
            return {"status_code": 0, "_http_status": status, "raw_len": len(content)}
    if isinstance(status, int) and 200 <= status < 300:
        return {"status_code": 0, "_http_status": status}
    return {"raw": resp}


def _parse_resp_sync(transport: Any, endpoint: str, resp: Any) -> dict[str, Any]:
    if isinstance(resp, dict):
        return resp
    content = getattr(resp, "content", None)
    signer = _resolve_signer(transport)
    parser = getattr(signer, "parse_mssdk", None) if signer is not None else None
    parsed: dict[str, Any] | None = None
    if isinstance(content, (bytes, bytearray)) and content and callable(parser):
        try:
            res = parser(data=bytes(content), endpoint=endpoint)
            if isinstance(res, dict):
                parsed = res
        except Exception as exc:
            log.warning("mssdk parse_mssdk failed for %s: %s: %s", endpoint, type(exc).__name__, exc)
    return _decode_raw_resp(resp, parsed)


async def _parse_resp_async(transport: Any, endpoint: str, resp: Any) -> dict[str, Any]:
    if isinstance(resp, dict):
        return resp
    content = getattr(resp, "content", None)
    signer = _resolve_signer(transport)
    parser = getattr(signer, "parse_mssdk", None) if signer is not None else None
    parsed: dict[str, Any] | None = None
    if isinstance(content, (bytes, bytearray)) and content and callable(parser):
        try:
            res = parser(data=bytes(content), endpoint=endpoint)
            if hasattr(res, "__await__"):
                res = await res
            if isinstance(res, dict):
                parsed = res
        except Exception as exc:
            log.warning("mssdk parse_mssdk failed for %s: %s: %s", endpoint, type(exc).__name__, exc)
    return _decode_raw_resp(resp, parsed)


def _apply_ri_response(device: Any, resp: Any) -> None:
    data = _extract_payload(resp)
    rtk2 = data.get("f32_token") or data.get("rtk2_ms") or ""
    mssdk = getattr(device, "mssdk", None)
    if mssdk is not None and rtk2:
        if isinstance(mssdk, dict):
            mssdk["f32_token"] = str(rtk2)
        else:
            mssdk.f32_token = str(rtk2)


def _extract_payload(resp: Any) -> dict[str, Any]:
    if not isinstance(resp, dict):
        return {}
    inner = resp.get("data")
    if isinstance(inner, dict):
        return {**resp, **inner}
    return resp


def _parse_pb_fields(buf: bytes) -> dict[int, Any]:
    """Minimal protobuf reader for MSSDK get_seed plaintext (scalar/length fields)."""
    out: dict[int, Any] = {}
    i, n = 0, len(buf)

    def _varint(pos: int) -> tuple[int, int]:
        val = shift = 0
        while pos < n:
            c = buf[pos]
            pos += 1
            val |= (c & 0x7F) << shift
            if not (c & 0x80):
                break
            shift += 7
            if shift > 63:
                raise ValueError("varint too long")
        return val, pos

    while i < n:
        tag, i = _varint(i)
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            val, i = _varint(i)
            out[fn] = val
        elif wt == 2:
            ln, i = _varint(i)
            if i + ln > n:
                raise ValueError("length-delimited field overflows")
            out[fn] = buf[i : i + ln]
            i += ln
        elif wt == 1:
            out[fn] = buf[i : i + 8]
            i += 8
        elif wt == 5:
            out[fn] = buf[i : i + 4]
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
    return out


def _seed_dyn_version_from_plain_hex(plain_hex: Any) -> int | None:
    """Extract the MSSDK selector k from a get_seed plaintext.

    Live Android 48.2.4 /ms/get_seed responses are
    ``{1: dyn_seed_b64, 2: {1: <1-byte length-delimited tag>}}``.  That byte is
    the f26 tag ``2*k`` (even 2..16, e.g. 0x0a -> k=5) generated together with
    the seed: passport X-Argus only accepts the seed when f26 uses that tag
    (W102-B2: fresh 48.2.4 seed + tag 8 -> empty 200; same seed + k=5 -> success).
    Legacy 48.0.4 payloads may carry ``{1: <varint k>}`` instead; accept 1..8.
    """
    if not isinstance(plain_hex, str) or not plain_hex:
        return None
    try:
        outer = _parse_pb_fields(bytes.fromhex(plain_hex))
        sub = outer.get(2)
        if not isinstance(sub, (bytes, bytearray)):
            return None
        inner = _parse_pb_fields(bytes(sub))
        v = inner.get(1)
        if isinstance(v, bool):
            return None
        if isinstance(v, int) and 1 <= v <= 8:
            return v
        if isinstance(v, (bytes, bytearray)) and len(v) == 1:
            tag = v[0]
            if 2 <= tag <= 16 and tag % 2 == 0:
                return tag // 2
    except Exception:
        return None
    return None


def _apply_seed_response(device: Any, resp: Any) -> None:
    data = _extract_payload(resp)
    seed = data.get("dynamic_seed") or data.get("dyn_seed") or data.get("seed") or ""
    dyn_ver = (
        data.get("dyn_version")
        or data.get("dynamic_version")
        or data.get("version")
    )
    # Prefer the f26 tag shipped with the seed (0x2a -> k=5 etc). Live 48.2.4
    # signer /v1/mssdk/parse returns ``_plain_hex``; older signer builds do not
    # decode field 2 yet, so derive k here without requiring a signer deploy.
    if not (isinstance(dyn_ver, int) and not isinstance(dyn_ver, bool) and 1 <= dyn_ver <= 8):
        from_plain = _seed_dyn_version_from_plain_hex(data.get("_plain_hex"))
        if from_plain is not None:
            dyn_ver = from_plain
    mssdk = getattr(device, "mssdk", None)
    if mssdk is not None and seed:
        if isinstance(mssdk, dict):
            mssdk["dynamic_seed"] = str(seed)
            mssdk["f24_blob"] = str(seed)
            if isinstance(dyn_ver, int) and not isinstance(dyn_ver, bool):
                mssdk["dynamic_version"] = dyn_ver
                if 1 <= dyn_ver <= 8:
                    mssdk["dyn_version"] = dyn_ver
        else:
            mssdk.dynamic_seed = str(seed)
            if hasattr(mssdk, "f24_blob"):
                mssdk.f24_blob = str(seed)
            if isinstance(dyn_ver, int) and not isinstance(dyn_ver, bool):
                mssdk.dynamic_version = dyn_ver
                if 1 <= dyn_ver <= 8 and hasattr(mssdk, "dyn_version"):
                    mssdk.dyn_version = dyn_ver
    if seed and hasattr(device, "mssdk_seed"):
        device.mssdk_seed = str(seed)


def _apply_token_response(device: Any, resp: Any) -> None:
    data = _extract_payload(resp)
    tok = data.get("token") or data.get("sdk_token") or data.get("f16_token") or ""
    f16 = data.get("f16_token") or tok
    mssdk = getattr(device, "mssdk", None)
    if mssdk is not None and (tok or f16):
        if isinstance(mssdk, dict):
            if tok:
                mssdk["token"] = str(tok)
            if f16 and (data.get("f16_token") or not mssdk.get("f16_token")):
                mssdk["f16_token"] = str(f16)
        else:
            if tok:
                mssdk.token = str(tok)
            if f16 and (data.get("f16_token") or not getattr(mssdk, "f16_token", "")):
                mssdk.f16_token = str(f16)


def _apply_dc_response(device: Any, resp: Any) -> None:
    """Store dctoken / dc_at from a DC response on the device mssdk state."""
    data = _extract_payload(resp)
    values = {
        "dctoken": data.get("dctoken") or data.get("dc_token") or "",
        "dc_at": data.get("dc_at") or data.get("dcat") or "",
        "f18_token": data.get("f18_token") or data.get("f18") or "",
    }
    mssdk = getattr(device, "mssdk", None)
    if mssdk is None:
        return
    for field_name, value in values.items():
        if not value:
            continue
        if isinstance(mssdk, dict):
            mssdk[field_name] = str(value)
        else:
            setattr(mssdk, field_name, str(value))


def _is_report_ok(resp: Any) -> bool:
    status = getattr(resp, "status_code", None)
    if isinstance(status, int):
        return 200 <= status < 300
    if isinstance(resp, (bytes, bytearray)):
        return bool(resp)
    if not isinstance(resp, dict) or resp.get("_empty"):
        return False
    code = resp.get("status_code")
    if code is not None and code != 0:
        return False
    err_no = resp.get("err_no")
    if err_no is not None and err_no != 0:
        return False
    return True


def _bump_setting(device: Any) -> None:
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_setting"):
        rec.bump_setting()


def _bump_report(device: Any, resp: Any) -> None:
    ok = _is_report_ok(resp)
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_report"):
        rec.bump_report(ok)
    data = _extract_payload(resp)
    ms_tok = data.get("ms_token") or data.get("msToken") or ""
    if ms_tok and hasattr(device, "msToken"):
        device.msToken = str(ms_tok)


def _bump_action(device: Any) -> None:
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_action"):
        rec.bump_action()


def _fallback_mssdk_base(base: str) -> str:
    if base.rstrip("/") == DEFAULT_MSSDK_BASE:
        return FALLBACK_MSSDK_BASE
    return ""


def _post_mssdk_sync(
    transport: Any,
    base: str,
    path: str,
    *,
    allow_fallback: bool,
    params: dict[str, str],
    content: bytes,
    headers: dict[str, str] | None,
) -> Any:
    try:
        return transport.post(_build_url(base, path), params=params, content=content, headers=headers, bare=False, raw=True)
    except ServerError:
        fb = _fallback_mssdk_base(base) if allow_fallback else ""
        if not fb:
            raise
        return transport.post(_build_url(fb, path), params=params, content=content, headers=headers, bare=False, raw=True)


async def _post_mssdk_async(
    transport: Any,
    base: str,
    path: str,
    *,
    allow_fallback: bool,
    params: dict[str, str],
    content: bytes,
    headers: dict[str, str] | None,
) -> Any:
    try:
        return await transport.post(_build_url(base, path), params=params, content=content, headers=headers, bare=False, raw=True)
    except ServerError:
        fb = _fallback_mssdk_base(base) if allow_fallback else ""
        if not fb:
            raise
        return await transport.post(_build_url(fb, path), params=params, content=content, headers=headers, bare=False, raw=True)


def _state_snapshot(device: Any) -> dict[str, Any]:
    mssdk = getattr(device, "mssdk", None)
    rec = getattr(device, "record", None)
    return {
        "mssdk": mssdk.to_dict() if hasattr(mssdk, "to_dict") else (dict(mssdk) if isinstance(mssdk, dict) else {}),
        "record": rec.to_dict() if hasattr(rec, "to_dict") else (dict(rec) if isinstance(rec, dict) else {}),
    }


class MSSDKAPI:
    """Synchronous MSSDK lifecycle client (OS-agnostic)."""

    def __init__(self, transport: Any):
        self._t = transport

    def get_seed(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/get_seed — fetch dynamic MSSDK seed and bump setting_count."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = _build_body_sync(self._t, "get_seed", payload)
        resp = _post_mssdk_sync(self._t, base, "/ms/get_seed", allow_fallback=(base_url is None), params=_mssdk_params(device), content=body, headers=hdrs)
        out = _parse_resp_sync(self._t, "get_seed", resp)
        _apply_seed_response(device, out)
        _bump_setting(device)
        return out

    def get_token(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /sdi/get_token — fetch SDI SDK token and update device.mssdk."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = _build_body_sync(self._t, "get_token", payload)
        resp = _post_mssdk_sync(self._t, base, "/sdi/get_token", allow_fallback=(base_url is None), params=_mssdk_params(device), content=body, headers=hdrs)
        out = _parse_resp_sync(self._t, "get_token", resp)
        _apply_token_response(device, out)
        _bump_setting(device)
        return out

    def ri_report(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ri/report — submit device telemetry report and update report counters."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = _build_body_sync(self._t, "ri_report", payload)
        params = _mssdk_params(device)
        params["msgtk"] = "1"
        resp = _post_mssdk_sync(self._t, base, "/ri/report", allow_fallback=(base_url is None), params=params, content=body, headers=hdrs)
        out = _parse_resp_sync(self._t, "ri_report", resp)
        _apply_ri_response(device, out)
        _bump_report(device, out)
        return out

    def dyn_task(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/dyn/task — MSSDK dynamic task exchange (2nd cold-start call)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = _build_body_sync(self._t, "dyn_task", payload)
        resp = _post_mssdk_sync(self._t, base, "/ms/dyn/task", allow_fallback=(base_url is None), params=_mssdk_params(device), content=body, headers=hdrs)
        out = _parse_resp_sync(self._t, "dyn_task", resp)
        _apply_seed_response(device, out)
        return out

    def dyn_report(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/dyn/report — MSSDK dynamic report (3rd cold-start call)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = _build_body_sync(self._t, "dyn_report", payload)
        resp = _post_mssdk_sync(self._t, base, "/ms/dyn/report", allow_fallback=(base_url is None), params=_mssdk_params(device), content=body, headers=hdrs)
        return _parse_resp_sync(self._t, "dyn_report", resp)

    def get_dctoken(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /dc/get_dctoken — device DC token (feeds the Argus f-fields)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/dc/get_dctoken"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        out = _parse_resp_sync(self._t, "get_dctoken", resp)
        _apply_dc_response(device, out)
        _bump_setting(device)
        return out

    def dc_at(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /dc_at — device attestation token (feeds the Argus f-fields)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/dc_at"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        out = _parse_resp_sync(self._t, "dc_at", resp)
        _apply_dc_response(device, out)
        _bump_setting(device)
        return out

    def common_setting(self, *, base_url: str | None = None) -> dict[str, Any]:
        """POST /ms/common_setting — fetch MSSDK remote settings."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/ms/common_setting"), params=_mssdk_params(device), content=b"", bare=True, raw=True)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def did_cert(self, *, base_url: str | None = None) -> dict[str, Any]:
        """GET /xdevice/boot/ — fetch iOS xdevice-boot DID certificate."""
        device = self._t.device
        base = base_url if base_url is not None else _resolve_normal_base(device)
        resp = self._t.get(_build_url(base, "/xdevice/boot/"), params=_mssdk_params(device), bare=True, raw=True)
        _bump_action(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def bootstrap(
        self, *, include_did_cert: bool = False, include_dc: bool = False,
    ) -> dict[str, Any]:
        """Run the MSSDK cold-start sequence in the captured app order.

        get_seed -> dyn_task -> dyn_report -> get_token -> ri_report,
        optionally followed by get_dctoken -> dc_at (include_dc) and
        xdevice/boot/ (include_did_cert). Order matters: the real app sends
        the dyn pair right after the seed and only then reports.
        """
        device = self._t.device
        if _is_android_48_device(device):
            dyn_task = self.dyn_task()
            seed = self.get_seed()
            report = self.ri_report()
            token = self.get_token()
            dyn_report: dict[str, Any] = {"status_code": 0, "skipped": True}
        else:
            seed = self.get_seed()
            dyn_task = self.dyn_task()
            dyn_report = self.dyn_report()
            token = self.get_token()
            report = self.ri_report()
        result: dict[str, Any] = {
            "seed": seed,
            "dyn_task": dyn_task,
            "dyn_report": dyn_report,
            "token": token,
            "report": report,
            **_state_snapshot(device),
        }
        if include_dc:
            result["dctoken"] = self.get_dctoken()
            result["dc_at"] = self.dc_at()
        if include_did_cert:
            result["did_cert"] = self.did_cert()
            result["record"] = _state_snapshot(device)["record"]
        return result


class AsyncMSSDKAPI:
    """Async MSSDK lifecycle client (OS-agnostic)."""

    def __init__(self, transport: Any):
        self._t = transport

    async def get_seed(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/get_seed — fetch dynamic MSSDK seed and bump setting_count."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = await _build_body_async(self._t, "get_seed", payload)
        resp = await _post_mssdk_async(self._t, base, "/ms/get_seed", allow_fallback=(base_url is None), params=_mssdk_params(device), content=body, headers=hdrs)
        out = await _parse_resp_async(self._t, "get_seed", resp)
        _apply_seed_response(device, out)
        _bump_setting(device)
        return out

    async def get_token(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /sdi/get_token — fetch SDI SDK token and update device.mssdk."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = await _build_body_async(self._t, "get_token", payload)
        resp = await _post_mssdk_async(self._t, base, "/sdi/get_token", allow_fallback=(base_url is None), params=_mssdk_params(device), content=body, headers=hdrs)
        out = await _parse_resp_async(self._t, "get_token", resp)
        _apply_token_response(device, out)
        _bump_setting(device)
        return out

    async def ri_report(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ri/report — submit device telemetry report and update report counters."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = await _build_body_async(self._t, "ri_report", payload)
        params = _mssdk_params(device)
        params["msgtk"] = "1"
        resp = await _post_mssdk_async(self._t, base, "/ri/report", allow_fallback=(base_url is None), params=params, content=body, headers=hdrs)
        out = await _parse_resp_async(self._t, "ri_report", resp)
        _apply_ri_response(device, out)
        _bump_report(device, out)
        return out

    async def dyn_task(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/dyn/task — MSSDK dynamic task exchange (2nd cold-start call)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = await _build_body_async(self._t, "dyn_task", payload)
        resp = await _post_mssdk_async(self._t, base, "/ms/dyn/task", allow_fallback=(base_url is None), params=_mssdk_params(device), content=body, headers=hdrs)
        out = await _parse_resp_async(self._t, "dyn_task", resp)
        _apply_seed_response(device, out)
        return out

    async def dyn_report(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/dyn/report — MSSDK dynamic report (3rd cold-start call)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        body, hdrs = await _build_body_async(self._t, "dyn_report", payload)
        resp = await _post_mssdk_async(self._t, base, "/ms/dyn/report", allow_fallback=(base_url is None), params=_mssdk_params(device), content=body, headers=hdrs)
        return await _parse_resp_async(self._t, "dyn_report", resp)

    async def get_dctoken(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /dc/get_dctoken — device DC token (feeds the Argus f-fields)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/dc/get_dctoken"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        out = await _parse_resp_async(self._t, "get_dctoken", resp)
        _apply_dc_response(device, out)
        _bump_setting(device)
        return out

    async def dc_at(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /dc_at — device attestation token (feeds the Argus f-fields)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/dc_at"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        out = await _parse_resp_async(self._t, "dc_at", resp)
        _apply_dc_response(device, out)
        _bump_setting(device)
        return out

    async def common_setting(self, *, base_url: str | None = None) -> dict[str, Any]:
        """POST /ms/common_setting — fetch MSSDK remote settings."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/ms/common_setting"), params=_mssdk_params(device), content=b"", bare=True, raw=True)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def did_cert(self, *, base_url: str | None = None) -> dict[str, Any]:
        """GET /xdevice/boot/ — fetch iOS xdevice-boot DID certificate."""
        device = self._t.device
        base = base_url if base_url is not None else _resolve_normal_base(device)
        resp = await self._t.get(_build_url(base, "/xdevice/boot/"), params=_mssdk_params(device), bare=True, raw=True)
        _bump_action(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def bootstrap(
        self, *, include_did_cert: bool = False, include_dc: bool = False,
    ) -> dict[str, Any]:
        """Run the async MSSDK cold-start sequence in the captured app order.

        get_seed -> dyn_task -> dyn_report -> get_token -> ri_report,
        then optionally get_dctoken -> dc_at and xdevice/boot/.
        """
        device = self._t.device
        if _is_android_48_device(device):
            dyn_task = await self.dyn_task()
            seed = await self.get_seed()
            report = await self.ri_report()
            token = await self.get_token()
            dyn_report: dict[str, Any] = {"status_code": 0, "skipped": True}
        else:
            seed = await self.get_seed()
            dyn_task = await self.dyn_task()
            dyn_report = await self.dyn_report()
            token = await self.get_token()
            report = await self.ri_report()
        result: dict[str, Any] = {
            "seed": seed,
            "dyn_task": dyn_task,
            "dyn_report": dyn_report,
            "token": token,
            "report": report,
            **_state_snapshot(device),
        }
        if include_dc:
            result["dctoken"] = await self.get_dctoken()
            result["dc_at"] = await self.dc_at()
        if include_did_cert:
            result["did_cert"] = await self.did_cert()
            result["record"] = _state_snapshot(device)["record"]
        return result
