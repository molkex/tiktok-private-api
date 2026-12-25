"""Pure-HTTP iOS Device-Guard bootstrap: ``POST /service/2/dsign/``.

Delegates TTEncrypt and request signing to ``RemoteSigner`` /
``AsyncRemoteSigner`` (``/v1/ttencrypt`` + ``/v1/sign``) so no private signing
crypto lives in the open SDK. Strictly iOS-only (never imports ``android/`` or
``web/``).

Preserves any existing ``device.guard_priv_d`` (for example ticket-guard keys
extracted from an authenticated iOS session export) by deriving the matching
uncompressed P-256 public key when ``cryptography`` is available, or accepting
an explicit ``pubkey_b64`` argument when ``cryptography`` is not installed.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import inspect
import json
import random
import re
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from ..core.constants import TIKTOK_AID, TIKTOK_APP_NAME
from ..core.region import resolve_domain_selection, resolve_region
from ..errors import InvalidRequest
from ..profiles.ios import get_ios_build, resolve_ios_os_api
from .device import IOSDevice
from .register import (
    IOS_OS_API,
    _ensure_ios_identifiers,
    _ios_resolution,
    _ios_tz_offset,
    _screen_width,
)

IOS_DSIGN_PATH = "/service/2/dsign/"
IOS_DSIGN_URL = f"https://log-boot.tiktokv.com{IOS_DSIGN_PATH}"
IOS_DSIGN_EU_URL = f"https://log16-normal-no1a.tiktokv.eu{IOS_DSIGN_PATH}"
DEVICE_GUARD_ITERATION_VERSION = "1"

_EU_DSIGN_REGIONS = frozenset({
    "AT", "BE", "BG", "CH", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR",
    "GB", "GR", "HR", "HU", "IE", "IS", "IT", "LI", "LT", "LU", "LV", "MT",
    "NL", "NO", "PL", "PT", "RO", "SE", "SI", "SK", "UK",
})
_EU_DSIGN_IDCS = frozenset({"eu-ttp", "no1a", "useastred", "us-eastred"})

_HEX_CLEAN_RE = re.compile(r"^[0-9a-fA-F]+$")
_B64_CHARS_RE = re.compile(r"^[A-Za-z0-9+/=_-]+$")

_HOSTED_HINT = (
    "iOS refresh_device_guard requires a RemoteSigner — TTEncrypt and request "
    "signing run server-side only. Pass signer=RemoteSigner(url, api_key)."
)


def resolve_dsign_url(device: IOSDevice, *, dsign_url: str | None = None) -> str:
    """Resolve the ``/service/2/dsign/`` URL for ``device``.

    EU/EEA regions (such as ``DE``, ``PL``, ``FR``, ``GB``) and EU IDCs
    (``eu-ttp``, ``no1a``, ``US-EastRed``) must route to ``log16-normal-no1a.tiktokv.eu``
    because ``log16-normal-useast1a.tiktokv.com`` rejects EU traffic with
    ``HTTP 403`` (``tt_block: 2022``).
    """
    if dsign_url:
        return dsign_url
    dom = getattr(device, "domain_selection", None)
    applog = ""
    if dom is not None:
        applog = (
            str(dom.get("applog", "") or "")
            if isinstance(dom, dict)
            else str(getattr(dom, "applog", "") or "")
        )
    store_idc = str(getattr(device, "store_idc", "") or "").strip()
    region = str(getattr(device, "region", "") or "").strip().upper()
    if region in _EU_DSIGN_REGIONS or store_idc.lower() in _EU_DSIGN_IDCS:
        if applog and ".tiktokv.eu" in applog.lower():
            return f"{applog.rstrip('/')}{IOS_DSIGN_PATH}"
        return IOS_DSIGN_EU_URL
    if not applog and store_idc:
        applog = str(resolve_domain_selection(store_idc).get("applog", "") or "")
    if applog:
        return f"{applog.rstrip('/')}{IOS_DSIGN_PATH}"
    return IOS_DSIGN_URL


def _fallback_dsign_url(primary_url: str) -> str | None:
    """Return an alternate regional host for one-shot retry after HTTP 403."""
    if ".tiktokv.eu" in primary_url.lower():
        return IOS_DSIGN_URL
    return IOS_DSIGN_EU_URL


def _require_cryptography() -> tuple[Any, Any]:
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError as exc:
        raise RuntimeError(
            "cryptography is required to derive or generate a P-256 guard keypair "
            "for /service/2/dsign/; install cryptography or pass pubkey_b64=..."
        ) from exc
    return ec, serialization


def _public_key_b64(priv: Any) -> str:
    nums = priv.public_key().public_numbers()
    point = b"\x04" + nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")
    return base64.b64encode(point).decode("ascii")


def _decode_b64_bytes(text: str) -> bytes | None:
    compact = re.sub(r"\s+", "", text)
    if not compact or not _B64_CHARS_RE.match(compact):
        return None
    if "-" in compact or "_" in compact:
        compact = compact.replace("-", "+").replace("_", "/")
    pad = (-len(compact)) % 4
    if pad == 3:
        return None
    try:
        return base64.b64decode(compact + ("=" * pad), validate=True)
    except (binascii.Error, ValueError):
        return None


def _ensure_p256_private_key(key: Any, ec: Any) -> Any:
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("Guard private key must be ECDSA P-256 (secp256r1)")
    return key


def _parse_guard_bytes(raw_bytes: bytes, ec: Any, serialization: Any) -> Any:
    if len(raw_bytes) == 32:
        return ec.derive_private_key(int.from_bytes(raw_bytes, "big"), ec.SECP256R1())
    if len(raw_bytes) == 97 and raw_bytes[0] == 0x04:
        x = int.from_bytes(raw_bytes[1:33], "big")
        y = int.from_bytes(raw_bytes[33:65], "big")
        d = int.from_bytes(raw_bytes[65:97], "big")
        key = ec.derive_private_key(d, ec.SECP256R1())
        nums = key.public_key().public_numbers()
        if (nums.x, nums.y) != (x, y):
            raise ValueError("X9.63 EC P-256 public point does not match private scalar")
        return key
    return _ensure_p256_private_key(serialization.load_der_private_key(raw_bytes, password=None), ec)


def _derive_pubkey_b64_from_guard_priv(raw_key: str | bytes | bytearray) -> str:
    """Derive the uncompressed 65-byte SEC1 public key (base64) from ``guard_priv_d``."""
    ec, serialization = _require_cryptography()
    if isinstance(raw_key, (bytes, bytearray)):
        priv = _parse_guard_bytes(bytes(raw_key), ec, serialization)
        return _public_key_b64(priv)

    text = str(raw_key or "").strip()
    if not text:
        raise ValueError("Empty guard private key")
    if "-----BEGIN " in text:
        priv = _ensure_p256_private_key(
            serialization.load_pem_private_key(text.encode("utf-8"), password=None),
            ec,
        )
        return _public_key_b64(priv)

    hex_body = text[2:] if text.lower().startswith("0x") else text
    hex_clean = re.sub(r"[\s:]+", "", hex_body)
    if ":" not in hex_body and not any(ch in hex_body for ch in " \t\n"):
        if "-" in hex_clean and re.fullmatch(r"(?:[0-9a-fA-F]{2}-)+[0-9a-fA-F]{2}", hex_body):
            hex_clean = hex_clean.replace("-", "")
    if hex_clean and _HEX_CLEAN_RE.match(hex_clean):
        if len(hex_clean) <= 64:
            priv = ec.derive_private_key(int(hex_clean, 16), ec.SECP256R1())
            return _public_key_b64(priv)
        if len(hex_clean) % 2 == 0:
            priv = _parse_guard_bytes(bytes.fromhex(hex_clean), ec, serialization)
            return _public_key_b64(priv)
        raise ValueError("Invalid hex guard private key length")

    decoded = _decode_b64_bytes(text)
    if decoded is not None:
        priv = _parse_guard_bytes(decoded, ec, serialization)
        return _public_key_b64(priv)
    raise ValueError("Unsupported ECDSA P-256 guard private key format")


def _resolve_dsign_keypair(
    device: IOSDevice,
    *,
    pubkey_b64: str | None = None,
) -> tuple[str, str]:
    """Return ``(pubkey_b64, new_priv_hex)``.

    Never overwrites an existing ``device.guard_priv_d``: when present, the
    matching public key is derived and ``new_priv_hex`` is ``""``.
    """
    if pubkey_b64:
        return pubkey_b64, ""
    existing_priv = getattr(device, "guard_priv_d", "")
    has_existing = bool(
        bytes(existing_priv)
        if isinstance(existing_priv, (bytes, bytearray))
        else str(existing_priv or "").strip()
    )
    if has_existing:
        return _derive_pubkey_b64_from_guard_priv(existing_priv), ""

    ec, _serialization = _require_cryptography()
    priv = ec.generate_private_key(ec.SECP256R1())
    priv_hex = format(priv.private_numbers().private_value, "064x")
    return _public_key_b64(priv), priv_hex


def _build_ios_dsign_payload(device: IOSDevice) -> dict[str, Any]:
    idfv, cdid, idfa = _ensure_ios_identifiers(device)
    dev_type = str(device.device_type or "iPhone15,2")
    res_str = _ios_resolution(device) or "1179*2556"
    hw = getattr(device, "hardware_info", None)
    storage_total = int(getattr(hw, "storage_total", 0) or 64000000000)
    ram_total = int(getattr(hw, "ram_total", 0) or 3221225472)
    return {
        "app_version": str(device.app_version or "48.0.0"),
        "os": "iOS",
        "device_id": str(device.device_id or ""),
        "install_id": str(device.install_id or getattr(device, "iid", "") or ""),
        "aid": int(TIKTOK_AID),
        "model": dev_type,
        "properties_version": "ios-1.0",
        "device_properties": {
            "device_model": hashlib.sha256(dev_type.encode("utf-8")).hexdigest(),
            "disk_mount_id": hashlib.sha256(f"{cdid}:disk".encode("utf-8")).hexdigest(),
            "disk_size": hashlib.sha256(str(storage_total).encode("utf-8")).hexdigest(),
            "resolution": hashlib.sha256(res_str.encode("utf-8")).hexdigest(),
            "memory_size": hashlib.sha256(str(ram_total).encode("utf-8")).hexdigest(),
        },
        "clientudid": idfv,
        "idfa": idfa,
    }


def _build_ios_dsign_query(device: IOSDevice) -> dict[str, str]:
    reg = str(device.region or "US").upper()
    prof = resolve_region(reg)
    build = get_ios_build(getattr(device, "app_version", None))
    lang = str(device.language or prof.language).lower()
    os_ver = str(device.os_version or "18.0")
    os_api = str(getattr(device, "os_api", "") or resolve_ios_os_api(os_ver, build.os_api or IOS_OS_API))
    res_str = _ios_resolution(device) or "1179*2556"
    idfv, cdid, idfa = _ensure_ios_identifiers(device)
    tz_offset = _ios_tz_offset(device, prof.tz_offset)
    tz_name = str(getattr(device, "timezone_name", "") or prof.tz_name)
    build_num = str(
        getattr(device, "build_number", "")
        or getattr(device, "manifest_version_code", "")
        or build.build_number
    )
    app_ver = str(device.app_version or build.app_version)
    version_code = str(getattr(device, "version_code", "") or app_ver)
    mcc_mnc = str(getattr(device, "mcc_mnc", "") or prof.mcc_mnc)
    store_cc = str(getattr(device, "store_country_code", "") or reg).lower()
    carrier_reg = str(getattr(device, "carrier_region", "") or reg)
    return {
        "tt_data": "a",
        "from": "normal",
        "version_code": version_code,
        "language": lang,
        "app_name": TIKTOK_APP_NAME,
        "app_version": app_ver,
        "op_region": reg,
        "carrier_region": carrier_reg,
        "residence": "",
        "channel": str(getattr(device, "channel", "") or "App Store"),
        "mcc_mnc": mcc_mnc,
        "tz_offset": str(tz_offset),
        "device_id": str(device.device_id or ""),
        "account_region": store_cc,
        "sys_region": reg,
        "aid": TIKTOK_AID,
        "locale": f"{lang}-{reg}",
        "screen_width": str(_screen_width(res_str)),
        "uoo": "1",
        "openudid": str(device.openudid or ""),
        "cdid": cdid,
        "os_api": os_api,
        "idfv": idfv,
        "ac": "WIFI",
        "os_version": os_ver,
        "app_language": lang,
        "content_language": "",
        "tz_name": tz_name,
        "current_region": "",
        "device_platform": "iphone",
        "build_number": build_num,
        "device_type": str(device.device_type or ""),
        "iid": str(device.install_id or getattr(device, "iid", "") or ""),
        "idfa": idfa,
    }


def _build_ios_dsign_headers(
    device: IOSDevice,
    encrypted_body: bytes,
    pubkey_b64: str,
    sign_hdrs: dict[str, str],
) -> dict[str, str]:
    build = get_ios_build(getattr(device, "app_version", None))
    headers: dict[str, str] = {
        "Accept": "application/json",
        "tt-ticket-guard-public-key": pubkey_b64,
        "Content-Type": "application/octet-stream;tt-data=a",
        "x-tt-request-tag": "t=0;n=1",
        "tt-request-time": str(int(time.time() * 1000)),
        "User-Agent": device.user_agent,
        "tt-device-guard-iteration-version": DEVICE_GUARD_ITERATION_VERSION,
        "aid": TIKTOK_AID,
        "x-ss-dp": TIKTOK_AID,
        "x-ttnet-request-api-type": "request_api_type_json",
        "x-vc-bdturing-sdk-version": build.bdturing_sdk_version,
    }
    if device.token:
        headers["x-tt-token"] = device.token
    cookie = device.cookie_string()
    if cookie:
        headers["Cookie"] = cookie
    if not any(k.lower() == "x-ss-stub" for k in sign_hdrs):
        headers["x-ss-stub"] = hashlib.md5(encrypted_body).hexdigest().upper()
    headers.update(sign_hdrs)
    # Keep the resolved dsign pubkey and iteration version authoritative.
    headers["tt-ticket-guard-public-key"] = pubkey_b64
    headers["tt-device-guard-iteration-version"] = DEVICE_GUARD_ITERATION_VERSION
    return headers


def _dsign_sign_kwargs(device: IOSDevice, qs: str, encrypted_body: bytes) -> dict[str, Any]:
    mssdk_obj = getattr(device, "mssdk", None)
    mssdk_payload = (
        mssdk_obj.to_dict()
        if hasattr(mssdk_obj, "to_dict")
        else (mssdk_obj if isinstance(mssdk_obj, dict) else None)
    )
    rec = getattr(device, "record", None)
    sign_count = getattr(rec, "sign_count", 0) if rec is not None else 0
    record_payload = (
        rec.to_sign_dict()
        if rec is not None and hasattr(rec, "to_sign_dict")
        else (rec if isinstance(rec, dict) else None)
    )
    hw_model = getattr(getattr(device, "hardware_info", None), "hw_model", "") or ""
    return {
        "query_string": qs,
        "body": encrypted_body,
        "cookie_string": device.cookie_string(),
        "path": IOS_DSIGN_PATH,
        "method": "POST",
        "device_id": str(device.device_id or ""),
        "install_id": str(device.install_id or getattr(device, "iid", "") or ""),
        "device_type": str(device.device_type or ""),
        "device_brand": str(device.device_brand or "Apple"),
        "device_platform": "iphone",
        "os_version": str(device.os_version or ""),
        "channel": str(device.channel or "App Store"),
        "app_version": str(device.app_version or ""),
        "version_code": str(device.version_code or device.app_version or ""),
        "manifest_version_code": str(device.manifest_version_code or device.build_number or ""),
        "token": str(getattr(device, "token", "") or ""),
        "ts_sign": str(getattr(device, "ts_sign", "") or ""),
        "guard_priv_d": getattr(device, "guard_priv_d", "") or "",
        "hw_model": hw_model,
        "mssdk": mssdk_payload,
        "record": record_payload,
        "sign_count": sign_count,
    }


def _header_value(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    target = name.lower()
    items = headers.multi_items() if hasattr(headers, "multi_items") else headers.items()
    for k, v in items:
        if str(k).lower() == target and v:
            return str(v)
    return ""


def _decode_server_data(raw_value: Any) -> dict[str, Any]:
    if isinstance(raw_value, dict):
        return raw_value
    if not isinstance(raw_value, str) or not raw_value.strip():
        return {}
    raw_text = raw_value.strip()
    pad = (-len(raw_text)) % 4
    try:
        decoded = base64.b64decode(raw_text + ("=" * pad))
        obj = json.loads(decoded.decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def parse_dsign_response(resp: Any) -> tuple[bool, dict[str, str]]:
    """Evaluate a ``/service/2/dsign/`` response by payload, not just HTTP status.

    TikTok answers HTTP 200 for both success and rejection (e.g.
    ``{"message":"error"}``). Returns ``(ok, parsed)`` where ``ok`` is ``True``
    only when HTTP status is 2xx and both ``device_token`` (or persisted
    ``dtoken`` alias) and ``dtoken_sign`` are present and non-empty.
    """
    status = int(getattr(resp, "status_code", 0) or 0)
    if not (200 <= status < 300):
        return False, {}

    raw_sd: Any = _header_value(getattr(resp, "headers", None), "tt-device-guard-server-data")
    if not raw_sd:
        try:
            body = resp.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            raw_sd = body.get("tt-device-guard-server-data")

    obj = _decode_server_data(raw_sd)
    if not obj:
        return False, {}

    parsed: dict[str, str] = {}
    device_token = str(obj.get("device_token") or obj.get("dtoken") or "").strip()
    dtoken_sign = str(obj.get("dtoken_sign") or "").strip()
    if device_token:
        parsed["device_token"] = device_token
    if dtoken_sign:
        parsed["dtoken_sign"] = dtoken_sign

    return bool(device_token and dtoken_sign), parsed


def _harvest_dsign_cookies(resp: Any, device: IOSDevice) -> None:
    headers = getattr(resp, "headers", None)
    if headers is None:
        return
    cookie_lines: list[str] = []
    if hasattr(headers, "get_list"):
        cookie_lines.extend(str(x) for x in headers.get_list("set-cookie"))
    elif hasattr(headers, "multi_items"):
        cookie_lines.extend(str(v) for k, v in headers.multi_items() if str(k).lower() == "set-cookie")
    else:
        for k, v in headers.items():
            if str(k).lower() == "set-cookie":
                cookie_lines.append(str(v))
    cookies: dict[str, str] = {}
    for line in cookie_lines:
        name_value = line.split(";", 1)[0].strip()
        if "=" in name_value:
            name, _, val = name_value.partition("=")
            if name.strip() and val.strip():
                cookies[name.strip()] = val.strip()
    if cookies:
        device.update_session(cookies=cookies)


def _apply_dsign_response(
    resp: Any,
    device: IOSDevice,
    *,
    new_priv_hex: str,
    url: str,
) -> dict[str, Any]:
    status = int(getattr(resp, "status_code", 0) or 0)
    ok, parsed = parse_dsign_response(resp)
    if not ok:
        if 200 <= status < 300:
            err = "missing device_token or dtoken_sign in /service/2/dsign/ response"
        else:
            err = f"iOS /service/2/dsign/ HTTP {status}"
        return {
            "ok": False,
            "status": "failed",
            "http_status": status,
            "device_token": parsed.get("device_token", ""),
            "dtoken_sign": parsed.get("dtoken_sign", ""),
            "url": url,
            "error": err,
        }

    device.device_token = parsed["device_token"]
    device.dtoken_sign = parsed["dtoken_sign"]
    if new_priv_hex and not getattr(device, "guard_priv_d", ""):
        device.guard_priv_d = new_priv_hex
    _harvest_dsign_cookies(resp, device)
    return {
        "ok": True,
        "status": "ok",
        "http_status": status,
        "device_token": parsed["device_token"],
        "dtoken_sign": parsed["dtoken_sign"],
        "url": url,
    }


def _validate_dsign_device(device: IOSDevice, signer: Any | None) -> None:
    if signer is None:
        raise InvalidRequest(_HOSTED_HINT)
    did = str(getattr(device, "device_id", "") or "").strip()
    iid = str(getattr(device, "install_id", "") or getattr(device, "iid", "") or "").strip()
    if not did or did == "0" or not iid or iid == "0":
        raise InvalidRequest(
            "iOS refresh_device_guard requires registered device_id and install_id"
        )


def _prepare_dsign_request(
    device: IOSDevice,
    signer: Any,
    *,
    dsign_url: str | None = None,
    pubkey_b64: str | None = None,
) -> tuple[str, bytes, dict[str, str], str]:
    resolved_pub, new_priv_hex = _resolve_dsign_keypair(device, pubkey_b64=pubkey_b64)
    payload_bytes = json.dumps(_build_ios_dsign_payload(device), separators=(",", ":")).encode("utf-8")
    qs = urlencode(_build_ios_dsign_query(device))
    encrypted_body = signer.ttencrypt(payload_bytes)
    sign_hdrs, _ = signer.sign(**_dsign_sign_kwargs(device, qs, encrypted_body))
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_sign"):
        rec.bump_sign()
    headers = _build_ios_dsign_headers(device, encrypted_body, resolved_pub, sign_hdrs)
    url = f"{resolve_dsign_url(device, dsign_url=dsign_url)}?{qs}"
    return url, encrypted_body, headers, new_priv_hex


async def _prepare_dsign_request_async(
    device: IOSDevice,
    signer: Any,
    *,
    dsign_url: str | None = None,
    pubkey_b64: str | None = None,
) -> tuple[str, bytes, dict[str, str], str]:
    resolved_pub, new_priv_hex = _resolve_dsign_keypair(device, pubkey_b64=pubkey_b64)
    payload_bytes = json.dumps(_build_ios_dsign_payload(device), separators=(",", ":")).encode("utf-8")
    qs = urlencode(_build_ios_dsign_query(device))
    if inspect.iscoroutinefunction(signer.ttencrypt):
        encrypted_body = await signer.ttencrypt(payload_bytes)
    else:
        encrypted_body = signer.ttencrypt(payload_bytes)
    sign_kw = _dsign_sign_kwargs(device, qs, encrypted_body)
    if inspect.iscoroutinefunction(signer.sign):
        sign_hdrs, _ = await signer.sign(**sign_kw)
    else:
        sign_hdrs, _ = signer.sign(**sign_kw)
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_sign"):
        rec.bump_sign()
    headers = _build_ios_dsign_headers(device, encrypted_body, resolved_pub, sign_hdrs)
    url = f"{resolve_dsign_url(device, dsign_url=dsign_url)}?{qs}"
    return url, encrypted_body, headers, new_priv_hex


def refresh_device_guard(
    device: IOSDevice,
    *,
    signer: Any | None = None,
    force: bool = False,
    dsign_url: str | None = None,
    pubkey_b64: str | None = None,
    proxy: str | None = None,
    proxies: list[str] | None = None,
    timeout: float = 25.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Bootstrap or refresh ``device_token``/``dtoken_sign`` via iOS ``/service/2/dsign/``."""
    _validate_dsign_device(device, signer)
    if not force and device.device_token and device.dtoken_sign:
        return {
            "ok": True,
            "status": "skipped",
            "device_token": device.device_token,
            "dtoken_sign": device.dtoken_sign,
        }

    url, body, headers, new_priv_hex = _prepare_dsign_request(
        device,
        signer,
        dsign_url=dsign_url,
        pubkey_b64=pubkey_b64,
    )

    def _post(target_url: str, target_body: bytes, target_headers: dict[str, str]) -> Any:
        if client is not None:
            return client.post(target_url, content=target_body, headers=target_headers)
        ckw: dict[str, Any] = {"timeout": timeout}
        sel_proxy = proxy or (random.choice(proxies) if proxies else None)
        if sel_proxy:
            ckw["proxy"] = sel_proxy
        with httpx.Client(**ckw) as c:
            return c.post(target_url, content=target_body, headers=target_headers)

    resp = _post(url, body, headers)
    if dsign_url is None and int(getattr(resp, "status_code", 0) or 0) == 403:
        alt_url = _fallback_dsign_url(url)
        if alt_url:
            url2, body2, headers2, new_priv_hex2 = _prepare_dsign_request(
                device,
                signer,
                dsign_url=alt_url,
                pubkey_b64=pubkey_b64,
            )
            resp2 = _post(url2, body2, headers2)
            res2 = _apply_dsign_response(resp2, device, new_priv_hex=new_priv_hex2, url=url2)
            if res2["ok"]:
                return res2
    return _apply_dsign_response(resp, device, new_priv_hex=new_priv_hex, url=url)


async def refresh_device_guard_async(
    device: IOSDevice,
    *,
    signer: Any | None = None,
    force: bool = False,
    dsign_url: str | None = None,
    pubkey_b64: str | None = None,
    proxy: str | None = None,
    proxies: list[str] | None = None,
    timeout: float = 25.0,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Async counterpart of :func:`refresh_device_guard`."""
    _validate_dsign_device(device, signer)
    if not force and device.device_token and device.dtoken_sign:
        return {
            "ok": True,
            "status": "skipped",
            "device_token": device.device_token,
            "dtoken_sign": device.dtoken_sign,
        }

    url, body, headers, new_priv_hex = await _prepare_dsign_request_async(
        device,
        signer,
        dsign_url=dsign_url,
        pubkey_b64=pubkey_b64,
    )

    async def _post_async(target_url: str, target_body: bytes, target_headers: dict[str, str]) -> Any:
        if client is not None:
            return await client.post(target_url, content=target_body, headers=target_headers)
        ckw: dict[str, Any] = {"timeout": timeout}
        sel_proxy = proxy or (random.choice(proxies) if proxies else None)
        if sel_proxy:
            ckw["proxy"] = sel_proxy
        async with httpx.AsyncClient(**ckw) as c:
            return await c.post(target_url, content=target_body, headers=target_headers)

    resp = await _post_async(url, body, headers)
    if dsign_url is None and int(getattr(resp, "status_code", 0) or 0) == 403:
        alt_url = _fallback_dsign_url(url)
        if alt_url:
            url2, body2, headers2, new_priv_hex2 = await _prepare_dsign_request_async(
                device,
                signer,
                dsign_url=alt_url,
                pubkey_b64=pubkey_b64,
            )
            resp2 = await _post_async(url2, body2, headers2)
            res2 = _apply_dsign_response(resp2, device, new_priv_hex=new_priv_hex2, url=url2)
            if res2["ok"]:
                return res2
    return _apply_dsign_response(resp, device, new_priv_hex=new_priv_hex, url=url)


__all__ = [
    "IOS_DSIGN_PATH",
    "IOS_DSIGN_URL",
    "IOS_DSIGN_EU_URL",
    "DEVICE_GUARD_ITERATION_VERSION",
    "resolve_dsign_url",
    "parse_dsign_response",
    "refresh_device_guard",
    "refresh_device_guard_async",
]
