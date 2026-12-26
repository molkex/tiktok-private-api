"""Pure-HTTP Android Device-Guard bootstrap: ``POST /service/2/dsign/``.

Desktop equivalent of the genuine 48.x client (jadx 48.2.4 ``X.C0BeX``): the
request body is a TTEncrypt-wrapped JSON object (device_id/install_id/aid/
app_version/model/os/openudid/google_aid/properties_version/device_properties),
the URL is derived from the ``device_register`` applog host (``/service/2/
device_register/`` -> ``/service/2/dsign/``) and carries ``from=normal``,
``from_error=normal`` and ``tt_data=a``. The response header
``tt-device-guard-server-data`` (base64 JSON) carries ``device_token`` +
``dtoken_sign``, which the signing server turns into
``tt-device-guard-client-data``.

TTEncrypt and request signing are delegated to ``RemoteSigner`` /
``AsyncRemoteSigner``; the P-256 guard keypair is generated locally and its
private scalar is forwarded as ``guard_priv_d`` per request (the public key
goes in ``tt-ticket-guard-public-key``), mirroring the iOS dsign flow.

Live note (W96-E): the EU ``log16-normal-no1a.tiktokv.eu`` dsign endpoint only
issues server-data for a device that was registered on the same EU applog
host. Devices registered on ``log.snssdk.com`` get HTTP 200
``{"message":"error"}`` from dsign.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import json
import random
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from ..core.constants import TIKTOK_AID
from ..errors import InvalidRequest
from .device import Device

ANDROID_DSIGN_PATH = "/service/2/dsign/"
DEVICE_GUARD_ITERATION_VERSION = "1"
_DSIGN_FIELDS = ("device_token", "dtoken_sign", "ts_sign", "opti_ut", "bd_client_key")
_HOSTED_HINT = (
    "Android refresh_device_guard requires a RemoteSigner — TTEncrypt and "
    "request signing run server-side only. Pass signer=RemoteSigner(url, api_key)."
)


def resolve_dsign_url(device: Device, *, dsign_url: str | None = None) -> str:
    """Resolve ``/service/2/dsign/`` from the device's ``device_register`` host."""
    if dsign_url:
        return dsign_url
    from .register import resolve_register_url

    reg = resolve_register_url(device)
    if "/service/2/device_register/" in reg:
        return reg.replace("/service/2/device_register/", ANDROID_DSIGN_PATH)
    return f"{reg.rstrip('/')}{ANDROID_DSIGN_PATH}"


def _sha256_hex(text: object) -> str:
    return hashlib.sha256(str(text).encode()).hexdigest()


def build_dsign_payload(device: Device) -> dict[str, Any]:
    """Genuine Android dsign JSON body (jadx 48.2.4, ``X.C0BeX.LIZIZ``)."""
    width, sep, height = (getattr(device, "resolution", "") or "").partition("x")
    resolution_text = f"{height}x{width}" if sep else (width or height)
    manufacturer = getattr(device, "device_brand", "") or ""
    hw = getattr(device, "hardware_info", None)
    disk_size = str(getattr(hw, "storage_total", 0) or 64000000000)
    memory_size = str(getattr(hw, "ram_total", 0) or 3221225472)
    try:
        aid: object = int(TIKTOK_AID)
    except (TypeError, ValueError):
        aid = TIKTOK_AID
    return {
        "device_id": str(device.device_id),
        "install_id": str(device.install_id),
        "aid": aid,
        "app_version": device.app_version,
        "model": device.device_type,
        "os": "Android",
        "openudid": device.openudid,
        "google_aid": getattr(device, "google_aid", "") or "",
        "properties_version": "android-1.0",
        "device_properties": {
            "device_model": _sha256_hex(device.device_type),
            "device_manufacturer": _sha256_hex(manufacturer),
            "disk_size": _sha256_hex(disk_size),
            "memory_size": _sha256_hex(memory_size),
            "resolution": _sha256_hex(resolution_text),
        },
    }


def _resolve_keypair(device: Device) -> tuple[str, str]:
    """Return ``(pubkey_b64, priv_hex)``; reuses ``device.guard_priv_d`` when present."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    existing = getattr(device, "guard_priv_d", "") or ""
    if isinstance(existing, (bytes, bytearray)):
        existing = bytes(existing).hex()
    existing = str(existing).strip()
    if existing:
        if existing.lower().startswith("0x"):
            existing = existing[2:]
        if len(existing) <= 64:
            scalar = int(existing or "0", 16) or 1
            priv = ec.derive_private_key(scalar, ec.SECP256R1())
            priv_hex = format(scalar, "064x")
        else:
            raw = bytes.fromhex(existing)
            if len(raw) == 32:
                scalar = int.from_bytes(raw, "big")
            elif len(raw) == 97 and raw[0] == 0x04:
                scalar = int.from_bytes(raw[65:97], "big")
            else:
                priv = serialization.load_der_private_key(raw, password=None)
                scalar = priv.private_numbers().private_value
            priv = ec.derive_private_key(scalar, ec.SECP256R1())
            priv_hex = format(scalar, "064x")
    else:
        priv = ec.generate_private_key(ec.SECP256R1())
        priv_hex = format(priv.private_numbers().private_value, "064x")
    nums = priv.public_key().public_numbers()
    point = b"\x04" + nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")
    return base64.b64encode(point).decode("ascii"), priv_hex


def _decode_server_data(raw_value: Any) -> dict[str, Any]:
    if isinstance(raw_value, dict):
        return raw_value
    if not isinstance(raw_value, str) or not raw_value.strip():
        return {}
    text = raw_value.strip()
    pad = (-len(text)) % 4
    try:
        obj = json.loads(base64.b64decode(text + ("=" * pad)).decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def parse_dsign_response(resp: Any) -> tuple[bool, dict[str, str]]:
    """Parse ``tt-device-guard-server-data`` from a dsign response.

    HTTP 200 is returned for both success (``{"message":"success", ...}``) and
    rejection (``{"message":"error"}``); success requires both ``device_token``
    and ``dtoken_sign``.
    """
    status = int(getattr(resp, "status_code", 0) or 0)
    if not (200 <= status < 300):
        return False, {}
    headers = getattr(resp, "headers", None)
    raw_sd = ""
    if headers is not None:
        for k, v in headers.items():
            if str(k).lower() == "tt-device-guard-server-data" and v:
                raw_sd = str(v)
                break
    if not raw_sd:
        try:
            body = resp.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            raw_sd = body.get("tt-device-guard-server-data", "")
    obj = _decode_server_data(raw_sd)
    parsed = {f: str(obj[f]).strip() for f in _DSIGN_FIELDS if obj.get(f)}
    return bool(parsed.get("device_token") and parsed.get("dtoken_sign")), parsed


def apply_dsign_state(device: Device, parsed: dict[str, str]) -> None:
    """Persist dsign-issued guard fields onto ``device``."""
    for field in _DSIGN_FIELDS:
        val = parsed.get(field)
        if val and hasattr(device, field):
            setattr(device, field, val)


def _dsign_sign_kwargs(device: Device, qs: str, encrypted_body: bytes, priv_hex: str) -> dict[str, Any]:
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
        "path": ANDROID_DSIGN_PATH,
        "method": "POST",
        "device_id": str(device.device_id or ""),
        "install_id": str(device.install_id or ""),
        "device_type": str(device.device_type or ""),
        "device_brand": str(device.device_brand or ""),
        "device_platform": "android",
        "os_version": str(device.os_version or ""),
        "channel": str(device.channel or ""),
        "app_version": str(device.app_version or ""),
        "version_code": str(device.version_code or ""),
        "manifest_version_code": str(device.manifest_version_code or ""),
        "device_token": str(getattr(device, "device_token", "") or ""),
        "dtoken_sign": str(getattr(device, "dtoken_sign", "") or ""),
        "token": str(getattr(device, "token", "") or ""),
        "ts_sign": str(getattr(device, "ts_sign", "") or ""),
        "guard_priv_d": priv_hex,
        "hw_model": hw_model,
        "mssdk": mssdk_payload,
        "record": record_payload,
        "sign_count": sign_count,
    }


def _build_dsign_headers(device: Device, sign_hdrs: dict[str, str], pub_b64: str) -> dict[str, str]:
    headers = dict(device.headers())
    headers.update(sign_hdrs)
    headers["tt-ticket-guard-public-key"] = pub_b64
    headers["tt-device-guard-iteration-version"] = DEVICE_GUARD_ITERATION_VERSION
    headers["Content-Type"] = "application/octet-stream;tt-data=a"
    headers["Accept"] = "application/json"
    return headers


def _build_dsign_query(device: Device) -> str:
    params = device.common_params()
    params["from"] = "normal"
    params["from_error"] = "normal"
    return urlencode(params)


def _validate_dsign_device(device: Device, signer: Any | None) -> None:
    if signer is None or not (hasattr(signer, "ttencrypt") and hasattr(signer, "sign")):
        raise InvalidRequest(_HOSTED_HINT)
    did = str(getattr(device, "device_id", "") or "").strip()
    iid = str(getattr(device, "install_id", "") or "").strip()
    if not did or did == "0" or not iid or iid == "0":
        raise InvalidRequest("Android refresh_device_guard requires registered device_id and install_id")


def _prepare_dsign_request(device: Device, signer: Any, *, dsign_url: str | None = None):
    pub_b64, priv_hex = _resolve_keypair(device)
    qs = _build_dsign_query(device)
    payload = json.dumps(build_dsign_payload(device), separators=(",", ":")).encode("utf-8")
    encrypted_body = signer.ttencrypt(payload)
    sign_kw = _dsign_sign_kwargs(device, qs, encrypted_body, priv_hex)
    sign_hdrs, _ = signer.sign(**sign_kw)
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_sign"):
        rec.bump_sign()
    headers = _build_dsign_headers(device, sign_hdrs, pub_b64)
    base = resolve_dsign_url(device, dsign_url=dsign_url)
    return f"{base}?{qs}&tt_data=a", encrypted_body, headers, priv_hex


async def _prepare_dsign_request_async(device: Device, signer: Any, *, dsign_url: str | None = None):
    pub_b64, priv_hex = _resolve_keypair(device)
    qs = _build_dsign_query(device)
    payload = json.dumps(build_dsign_payload(device), separators=(",", ":")).encode("utf-8")
    if inspect.iscoroutinefunction(signer.ttencrypt):
        encrypted_body = await signer.ttencrypt(payload)
    else:
        encrypted_body = signer.ttencrypt(payload)
    sign_kw = _dsign_sign_kwargs(device, qs, encrypted_body, priv_hex)
    if inspect.iscoroutinefunction(signer.sign):
        sign_hdrs, _ = await signer.sign(**sign_kw)
    else:
        sign_hdrs, _ = signer.sign(**sign_kw)
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_sign"):
        rec.bump_sign()
    headers = _build_dsign_headers(device, sign_hdrs, pub_b64)
    base = resolve_dsign_url(device, dsign_url=dsign_url)
    return f"{base}?{qs}&tt_data=a", encrypted_body, headers, priv_hex


def _apply_dsign_response(resp: Any, device: Device, *, priv_hex: str, url: str) -> dict[str, Any]:
    status = int(getattr(resp, "status_code", 0) or 0)
    ok, parsed = parse_dsign_response(resp)
    if not ok:
        return {
            "ok": False,
            "status": "failed",
            "http_status": status,
            "url": url,
            "error": (
                "missing device_token or dtoken_sign in /service/2/dsign/ response"
                if 200 <= status < 300
                else f"Android /service/2/dsign/ HTTP {status}"
            ),
            "message": _safe_message(resp),
        }
    apply_dsign_state(device, parsed)
    if priv_hex and not getattr(device, "guard_priv_d", ""):
        device.guard_priv_d = priv_hex
    return {
        "ok": True,
        "status": "ok",
        "http_status": status,
        "url": url,
        "device_token_len": len(device.device_token or ""),
        "dtoken_sign_len": len(device.dtoken_sign or ""),
    }


def _safe_message(resp: Any) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict) and isinstance(body.get("message"), str):
            return body["message"][:64]
    except Exception:
        pass
    return ""


def refresh_device_guard(
    device: Device,
    *,
    signer: Any | None = None,
    force: bool = False,
    dsign_url: str | None = None,
    proxy: str | None = None,
    proxies: list[str] | None = None,
    timeout: float = 25.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Bootstrap or refresh ``device_token``/``dtoken_sign`` via Android dsign."""
    _validate_dsign_device(device, signer)
    if not force and device.device_token and device.dtoken_sign:
        return {"ok": True, "status": "skipped", "url": resolve_dsign_url(device, dsign_url=dsign_url)}
    url, body, headers, priv_hex = _prepare_dsign_request(device, signer, dsign_url=dsign_url)
    if client is not None:
        resp = client.post(url, content=body, headers=headers)
    else:
        ckw: dict[str, Any] = {"timeout": timeout}
        sel_proxy = proxy or (random.choice(proxies) if proxies else None)
        if sel_proxy:
            ckw["proxy"] = sel_proxy
        with httpx.Client(**ckw) as c:
            resp = c.post(url, content=body, headers=headers)
    return _apply_dsign_response(resp, device, priv_hex=priv_hex, url=url)


async def refresh_device_guard_async(
    device: Device,
    *,
    signer: Any | None = None,
    force: bool = False,
    dsign_url: str | None = None,
    proxy: str | None = None,
    proxies: list[str] | None = None,
    timeout: float = 25.0,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Async counterpart of :func:`refresh_device_guard`."""
    _validate_dsign_device(device, signer)
    if not force and device.device_token and device.dtoken_sign:
        return {"ok": True, "status": "skipped", "url": resolve_dsign_url(device, dsign_url=dsign_url)}
    url, body, headers, priv_hex = await _prepare_dsign_request_async(device, signer, dsign_url=dsign_url)
    if client is not None:
        resp = await client.post(url, content=body, headers=headers)
    else:
        ckw: dict[str, Any] = {"timeout": timeout}
        sel_proxy = proxy or (random.choice(proxies) if proxies else None)
        if sel_proxy:
            ckw["proxy"] = sel_proxy
        async with httpx.AsyncClient(**ckw) as c:
            resp = await c.post(url, content=body, headers=headers)
    return _apply_dsign_response(resp, device, priv_hex=priv_hex, url=url)


__all__ = [
    "ANDROID_DSIGN_PATH",
    "resolve_dsign_url",
    "build_dsign_payload",
    "parse_dsign_response",
    "apply_dsign_state",
    "refresh_device_guard",
    "refresh_device_guard_async",
]
