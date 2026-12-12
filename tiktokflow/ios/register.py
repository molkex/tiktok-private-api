"""Pure-HTTP iOS device registration: ``POST /service/2/device_register/``.

Delegates TTEncrypt and request signing to ``RemoteSigner`` / ``AsyncRemoteSigner``
(``/v1/ttencrypt`` + ``/v1/sign``) so no private signing crypto lives in the
open SDK. Strictly iOS-only (never imports ``android/`` or ``web/``).
"""
from __future__ import annotations

import hashlib
import json
import random
import time
import uuid
from typing import Any
from urllib.parse import urlencode

import httpx

from ..core.constants import TIKTOK_AID, TIKTOK_APP_NAME
from ..core.region import live_utc_offset_seconds
from .device import IOSDevice

TIKTOK_PACKAGE = "com.zhiliaoapp.musically"
IOS_DEVICE_REGISTER_URL = "https://log-boot.tiktokv.com/service/2/device_register/"
IOS_SDK_VERSION = "1.0.7"
IOS_OS_API = "18"

_HOSTED_HINT = (
    "iOS register_device requires a RemoteSigner — TTEncrypt and request signing "
    "run server-side only. Pass signer=RemoteSigner(url, api_key)."
)


def _ios_resolution(device: IOSDevice) -> str:
    res = str(getattr(device, "resolution", "") or "")
    return res.replace("x", "*", 1) if res else res


def _ios_tz_offset(device: IOSDevice) -> int:
    raw = getattr(device, "timezone_offset", "")
    try:
        return int(raw)
    except (TypeError, ValueError):
        tz_name = str(getattr(device, "timezone_name", "") or "America/New_York")
        return live_utc_offset_seconds(tz_name)


def _build_ios_register_payload(device: IOSDevice) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    tz_offset = _ios_tz_offset(device)
    tz_name = str(getattr(device, "timezone_name", "") or "America/New_York")
    resolution = _ios_resolution(device)
    reg = str(device.region or "US").upper()
    lang = str(device.language or "en").lower()
    idfv = str(getattr(device, "idfv", "") or uuid.uuid4()).upper()
    cdid = str(getattr(device, "cdid", "") or uuid.uuid4()).upper()
    idfa = str(getattr(device, "idfa", "") or "00000000-0000-0000-0000-000000000000")
    build_num = str(getattr(device, "build_number", "") or getattr(device, "manifest_version_code", "") or "")
    build_int = int(build_num) if build_num.isdigit() else 0

    return {
        "magic_tag": "ss_app_log",
        "header": {
            "display_name": "TikTok",
            "update_version_code": build_int,
            "manifest_version_code": build_int,
            "app_version_minor": "",
            "aid": int(TIKTOK_AID),
            "channel": device.channel,
            "package": TIKTOK_PACKAGE,
            "app_name": TIKTOK_APP_NAME,
            "version_code": str(device.version_code or device.app_version),
            "version_name": device.app_version,
            "build_number": build_num,
            "device_id": 0,
            "os": "iOS",
            "os_version": device.os_version,
            "os_api": int(device.os_api) if str(getattr(device, "os_api", "")).isdigit() else int(IOS_OS_API),
            "device_model": device.device_type,
            "device_brand": "Apple",
            "device_type": device.device_type,
            "device_manufacturer": "Apple",
            "device_platform": "iphone",
            "language": f"{lang}-{reg}",
            "region": reg,
            "openudid": device.openudid,
            "cdid": cdid,
            "clientudid": device.clientudid,
            "idfa": idfa,
            "idfv": idfv,
            "vendor_id": idfv,
            "resolution": resolution,
            "dpi": device.dpi,
            "timezone": tz_offset // 3600,
            "timezone_name": tz_name,
            "timezone_offset": tz_offset,
            "tz_name": tz_name,
            "tz_offset": tz_offset,
            "carrier": device.carrier,
            "mcc_mnc": str(getattr(device, "mcc_mnc", "") or ""),
            "locale": f"{lang}-{reg}",
            "app_language": lang,
            "sys_region": reg,
            "carrier_region": reg.lower(),
            "app_region": reg,
            "not_request_sender": 0,
            "ac": "WIFI",
            "uoo": 1,
            "is_pad": 0,
            "is_jailbroken": 0,
            "guest_mode": 0,
            "sdk_version": IOS_SDK_VERSION,
            "user_agent": device.user_agent,
            "custom": {
                "client_first_activation_time": now_ms - 1500,
                "build_number": build_num,
                "app_region": reg,
                "priority_region": reg,
                "app_language": lang,
                "app_locale": f"{lang}-{reg}",
            },
            "_gen_i": 1,
        },
        "_gen_ts": int(time.time()),
    }


def _build_ios_register_query(device: IOSDevice) -> dict[str, str]:
    ts_ms = str(int(time.time() * 1000))
    reg = str(device.region or "US").upper()
    lang = str(device.language or "en").lower()
    build_num = str(getattr(device, "build_number", "") or getattr(device, "manifest_version_code", "") or "")
    return {
        "aid": TIKTOK_AID,
        "app_name": TIKTOK_APP_NAME,
        "version_code": str(device.version_code or device.app_version),
        "version_name": device.app_version,
        "build_number": build_num,
        "manifest_version_code": build_num,
        "update_version_code": build_num,
        "channel": device.channel,
        "device_type": device.device_type,
        "device_brand": "Apple",
        "device_platform": "iphone",
        "os": "iOS",
        "os_version": device.os_version,
        "os_api": str(getattr(device, "os_api", "") or IOS_OS_API),
        "resolution": _ios_resolution(device),
        "dpi": str(device.dpi),
        "language": lang,
        "region": reg,
        "sys_region": reg,
        "carrier_region": reg,
        "app_language": lang,
        "locale": f"{lang}-{reg}",
        "openudid": device.openudid,
        "cdid": device.cdid,
        "idfa": str(getattr(device, "idfa", "") or "00000000-0000-0000-0000-000000000000"),
        "idfv": str(getattr(device, "idfv", "") or ""),
        "ac": "wifi",
        "timezone_name": str(getattr(device, "timezone_name", "") or "America/New_York"),
        "timezone_offset": str(_ios_tz_offset(device)),
        "SdkToken": "all",
        "GetSeed": "all",
        "_rticket": ts_ms,
        "ts": str(int(time.time())),
    }


def _prepare_request(device: IOSDevice, signer: Any) -> tuple[str, bytes, dict[str, str]]:
    payload_bytes = json.dumps(_build_ios_register_payload(device), separators=(",", ":")).encode("utf-8")
    qs = urlencode(_build_ios_register_query(device))
    encrypted_body = signer.ttencrypt(payload_bytes)
    hw_model = getattr(getattr(device, "hardware_info", None), "hw_model", "") or ""
    sign_hdrs, _ = signer.sign(
        query_string=qs,
        body=encrypted_body,
        path="/service/2/device_register/",
        method="POST",
        device_id=device.device_id or "0",
        install_id=device.install_id or "0",
        device_type=device.device_type,
        device_brand="Apple",
        device_platform="iphone",
        os_version=device.os_version,
        channel=device.channel,
        app_version=device.app_version,
        version_code=str(device.version_code or device.app_version),
        manifest_version_code=str(device.manifest_version_code or device.build_number or ""),
        hw_model=hw_model,
    )
    headers = {
        "User-Agent": device.user_agent,
        "Content-Type": "application/octet-stream;tt-data=a",
        "x-ss-stub": hashlib.md5(encrypted_body).hexdigest().upper(),
        "x-tt-dm-status": "login=0;ct=0;rt=1",
        "x-vc-bdturing-sdk-version": "2.4.4",
    }
    headers.update(sign_hdrs)
    return f"{IOS_DEVICE_REGISTER_URL}?{qs}", encrypted_body, headers


async def _prepare_request_async(device: IOSDevice, signer: Any) -> tuple[str, bytes, dict[str, str]]:
    import inspect

    payload_bytes = json.dumps(_build_ios_register_payload(device), separators=(",", ":")).encode("utf-8")
    qs = urlencode(_build_ios_register_query(device))
    if inspect.iscoroutinefunction(signer.ttencrypt):
        encrypted_body = await signer.ttencrypt(payload_bytes)
    else:
        encrypted_body = signer.ttencrypt(payload_bytes)

    hw_model = getattr(getattr(device, "hardware_info", None), "hw_model", "") or ""
    sign_kw = dict(
        query_string=qs,
        body=encrypted_body,
        path="/service/2/device_register/",
        method="POST",
        device_id=device.device_id or "0",
        install_id=device.install_id or "0",
        device_type=device.device_type,
        device_brand="Apple",
        device_platform="iphone",
        os_version=device.os_version,
        channel=device.channel,
        app_version=device.app_version,
        version_code=str(device.version_code or device.app_version),
        manifest_version_code=str(device.manifest_version_code or device.build_number or ""),
        hw_model=hw_model,
    )
    if inspect.iscoroutinefunction(signer.sign):
        sign_hdrs, _ = await signer.sign(**sign_kw)
    else:
        sign_hdrs, _ = signer.sign(**sign_kw)

    headers = {
        "User-Agent": device.user_agent,
        "Content-Type": "application/octet-stream;tt-data=a",
        "x-ss-stub": hashlib.md5(encrypted_body).hexdigest().upper(),
        "x-tt-dm-status": "login=0;ct=0;rt=1",
        "x-vc-bdturing-sdk-version": "2.4.4",
    }
    headers.update(sign_hdrs)
    return f"{IOS_DEVICE_REGISTER_URL}?{qs}", encrypted_body, headers


def _apply_register_response(resp: httpx.Response, device: IOSDevice) -> IOSDevice:
    if resp.status_code != 200:
        raise RuntimeError(f"iOS device_register HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
    except Exception as exc:
        raise RuntimeError(f"iOS device_register non-JSON response: {resp.text[:200]}") from exc

    did = str(data.get("device_id_str") or data.get("device_id") or "")
    iid = str(data.get("install_id_str") or data.get("install_id") or "")
    if not did or did == "0" or not iid or iid == "0":
        raise RuntimeError(f"iOS device_register returned empty ids: {data}")

    device.device_id = did
    device.install_id = iid
    device.iid = iid
    if data.get("device_token"):
        device.device_token = str(data["device_token"])
    if data.get("did_cert") and hasattr(device, "did_cert"):
        setattr(device, "did_cert", str(data["did_cert"]))

    mssdk = data.get("mssdk")
    if isinstance(mssdk, dict) and getattr(device, "mssdk", None) is not None:
        for field in ("version", "default_version", "dynamic_seed", "dynamic_version", "token", "lanusk"):
            val = mssdk.get(field)
            if val not in (None, ""):
                try:
                    setattr(device.mssdk, field, val)
                except Exception:
                    pass

    for cookie_str in resp.headers.get_list("set-cookie"):
        if cookie_str.startswith("ttreq="):
            device.ttreq = cookie_str.split("=", 1)[1].split(";")[0].strip()

    return device


def register_device(
    device: IOSDevice | None = None,
    *,
    signer: Any | None = None,
    proxy: str | None = None,
    proxies: list[str] | None = None,
    timeout: float = 30.0,
    max_retries: int = 3,
    client: httpx.Client | None = None,
) -> IOSDevice:
    """Register a fresh iOS device identity with TikTok over pure HTTP."""
    if signer is None:
        raise ValueError(_HOSTED_HINT)
    d = device or IOSDevice()
    last_err: Exception | None = None
    for attempt in range(max_retries):
        url, body, headers = _prepare_request(d, signer)
        try:
            if client is not None:
                resp = client.post(url, content=body, headers=headers)
            else:
                ckw: dict[str, Any] = {"timeout": timeout}
                sel_proxy = proxy or (random.choice(proxies) if proxies else None)
                if sel_proxy:
                    ckw["proxy"] = sel_proxy
                with httpx.Client(**ckw) as c:
                    resp = c.post(url, content=body, headers=headers)
            return _apply_register_response(resp, d)
        except RuntimeError as exc:
            last_err = exc
            if attempt < max_retries - 1:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise
    raise last_err or RuntimeError("iOS device_register failed")


async def register_device_async(
    device: IOSDevice | None = None,
    *,
    signer: Any | None = None,
    proxy: str | None = None,
    proxies: list[str] | None = None,
    timeout: float = 30.0,
    max_retries: int = 3,
    client: httpx.AsyncClient | None = None,
) -> IOSDevice:
    """Async counterpart of :func:`register_device`."""
    if signer is None:
        raise ValueError(_HOSTED_HINT)
    d = device or IOSDevice()
    last_err: Exception | None = None
    for attempt in range(max_retries):
        url, body, headers = await _prepare_request_async(d, signer)
        try:
            if client is not None:
                resp = await client.post(url, content=body, headers=headers)
            else:
                ckw: dict[str, Any] = {"timeout": timeout}
                sel_proxy = proxy or (random.choice(proxies) if proxies else None)
                if sel_proxy:
                    ckw["proxy"] = sel_proxy
                async with httpx.AsyncClient(**ckw) as c:
                    resp = await c.post(url, content=body, headers=headers)
            return _apply_register_response(resp, d)
        except RuntimeError as exc:
            last_err = exc
            if attempt < max_retries - 1:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise
    raise last_err or RuntimeError("iOS device_register failed")
