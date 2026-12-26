"""Pure-HTTP iOS device registration: ``POST /service/2/device_register/``.

Delegates TTEncrypt and request signing to ``RemoteSigner`` / ``AsyncRemoteSigner``
(``/v1/ttencrypt`` + ``/v1/sign``) so no private signing crypto lives in the
open SDK. Strictly iOS-only (never imports ``android/`` or ``web/``).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
import uuid
from typing import Any
from urllib.parse import urlencode

import httpx

from ..core.constants import TIKTOK_AID, TIKTOK_APP_NAME
from ..core.region import live_utc_offset_seconds, resolve_region
from ..profiles.ios import get_ios_build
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


def _screen_width(resolution: str) -> int:
    head = resolution.split("*", 1)[0].split("x", 1)[0]
    try:
        return int(head)
    except ValueError:
        return 0


def _ios_tz_offset(device: IOSDevice, default_offset: str = "0") -> int:
    raw = getattr(device, "timezone_offset", "")
    try:
        if raw not in ("", None):
            return int(raw)
    except (TypeError, ValueError):
        pass
    reg = str(getattr(device, "region", "") or "US").upper()
    prof = resolve_region(reg)
    tz_name = str(getattr(device, "timezone_name", "") or prof.tz_name)
    return int(live_utc_offset_seconds(tz_name, fallback=default_offset or prof.tz_offset))


def _ensure_ios_identifiers(device: IOSDevice) -> tuple[str, str, str]:
    """Ensure ``idfv``, ``cdid``, and ``idfa`` are populated consistently on ``device``."""
    idfv = str(getattr(device, "idfv", "") or "").upper()
    if not idfv:
        idfv = str(uuid.uuid4()).upper()
        if hasattr(device, "idfv"):
            device.idfv = idfv
    cdid = str(getattr(device, "cdid", "") or "").upper()
    if not cdid:
        cdid = str(uuid.uuid4()).upper()
        if hasattr(device, "cdid"):
            device.cdid = cdid
    idfa = str(getattr(device, "idfa", "") or "00000000-0000-0000-0000-000000000000")
    return idfv, cdid, idfa


def _build_ios_register_payload(device: IOSDevice) -> dict[str, Any]:
    """iOS 48.0.0 v4 ``header`` block matching live ``log-boot.tiktokv.com`` captures."""
    now_ms = int(time.time() * 1000)
    reg = str(device.region or "US").upper()
    prof = resolve_region(reg)
    tz_offset = _ios_tz_offset(device, prof.tz_offset)
    tz_name = str(getattr(device, "timezone_name", "") or prof.tz_name)
    resolution = _ios_resolution(device)
    lang = str(device.language or prof.language).lower()
    idfv, cdid, idfa = _ensure_ios_identifiers(device)
    build_num = str(getattr(device, "build_number", "") or getattr(device, "manifest_version_code", "") or "")
    carrier = str(getattr(device, "carrier", "") or prof.carrier)
    mcc_mnc = str(getattr(device, "mcc_mnc", "") or prof.mcc_mnc)

    return {
        "magic_tag": "ss_app_log",
        "header": {
            "region": reg,
            "access": "WIFI",
            "os_version": device.os_version,
            "device_model": device.device_type,
            "app_name": TIKTOK_APP_NAME,
            "vendor_id": idfv,
            "carrier": carrier,
            "scene": 0,
            "sdk_version": 272,
            "custom": {
                "client_first_activation_time": now_ms - 1500,
                "build_number": build_num,
                "is_pad": 0,
                "user_mode": 0,
                "app_region": reg,
                "filter_warn": 0,
                "priority_region": reg,
                "app_language": lang,
                "is_kids_mode": 0,
                "app_locale": f"{lang}-{reg}",
                "user_period": 0,
                "web_ua": "",
            },
            "model_display_name": device.device_type,
            "display_name": "TikTok",
            "device_token": "",
            "channel": device.channel,
            "app_region": reg,
            "auth_status": 2,
            "user_agent": device.user_agent,
            "idfa": idfa,
            "os": "iOS",
            "tz_name": tz_name,
            "tz_offset": tz_offset,
            "app_language": lang,
            "carrier_region": reg.lower(),
            # AppLog encodes these as integer flags (genuine iOS 48.0.0
            # register capture: header[is_jailbroken]=0, header[is_upgrade_user]=0),
            # not JSON booleans.
            "is_upgrade_user": 0,
            "mcc_mnc": mcc_mnc,
            "aid": str(TIKTOK_AID),
            "package": TIKTOK_PACKAGE,
            "is_jailbroken": 0,
            "language": f"{lang}-{reg}",
            "cdid": cdid,
            "app_version": device.app_version,
            "resolution": resolution,
            "timezone": tz_offset // 3600,
        },
    }


def _build_ios_register_query(device: IOSDevice) -> dict[str, str]:
    reg = str(device.region or "US").upper()
    prof = resolve_region(reg)
    build = get_ios_build(getattr(device, "app_version", None))
    tz_offset = _ios_tz_offset(device, prof.tz_offset)
    tz_name = str(getattr(device, "timezone_name", "") or prof.tz_name)
    resolution = _ios_resolution(device)
    lang = str(device.language or prof.language).lower()
    build_num = str(getattr(device, "build_number", "") or getattr(device, "manifest_version_code", "") or "")
    idfv, cdid, idfa = _ensure_ios_identifiers(device)
    mcc_mnc = str(getattr(device, "mcc_mnc", "") or prof.mcc_mnc)
    os_major = str(getattr(device, "os_version", "") or "").split(".", 1)[0].strip()
    os_api = str(getattr(device, "os_api", "") or (os_major if os_major.isdigit() else build.os_api or IOS_OS_API))
    return {
        "tt_data": "a",
        "aid": TIKTOK_AID,
        "trigger_from": "",
        "is_activated": "0",
        "version_code": device.app_version,
        "language": lang,
        "app_name": TIKTOK_APP_NAME,
        "app_version": device.app_version,
        "op_region": reg,
        "carrier_region": reg,
        "residence": "",
        "channel": device.channel,
        "mcc_mnc": mcc_mnc,
        "tz_offset": str(tz_offset),
        "device_id": "",
        "sys_region": reg,
        "locale": f"{lang}-{reg}",
        "screen_width": str(_screen_width(resolution)),
        "openudid": device.openudid,
        "cdid": cdid,
        "os_api": os_api,
        "idfv": idfv,
        "ac": "WIFI",
        "os_version": device.os_version,
        "app_language": lang,
        "tz_name": tz_name,
        "current_region": "",
        "device_platform": "iphone",
        "build_number": build_num,
        "device_type": device.device_type,
        "idfa": idfa,
        "cronet_version": build.cronet_version or "0a4e76a8_2026-11-10",
        "ttnet_version": build.ttnet_version or "4.2.243.30-tiktok",
        "use_store_region_cookie": "1",
    }


def _build_ios_register_headers(
    device: IOSDevice,
    encrypted_body: bytes,
    sign_hdrs: dict[str, str],
) -> dict[str, str]:
    reg = str(device.region or "US").upper()
    prof = resolve_region(reg)
    build = get_ios_build(getattr(device, "app_version", None))
    mcc_mnc = str(getattr(device, "mcc_mnc", "") or prof.mcc_mnc)
    headers: dict[str, str] = {
        "aid": TIKTOK_AID,
        "sdk-version": "2",
        "content-type": "application/octet-stream;tt-data=a",
        "user-agent": device.user_agent,
        "tt-request-time": str(int(time.time() * 1000)),
        "passport-sdk-version": build.passport_sdk_version or "5.12.1",
        "x-tt-dm-status": "login=0;ct=0;rt=0",
        "accept": "application/json",
        "x-tt-request-tag": "t=0;n=1",
        "x-tt-app-init-region": f"carrierregion={reg};mccmnc={mcc_mnc};sysregion={reg};",
        "x-ss-dp": TIKTOK_AID,
        "accept-encoding": "gzip, deflate, br",
    }
    if not any(k.lower() == "x-ss-stub" for k in sign_hdrs):
        headers["x-ss-stub"] = hashlib.md5(encrypted_body).hexdigest().upper()
    headers.update(sign_hdrs)
    return headers


def _register_sign_extras(device: IOSDevice) -> dict[str, Any]:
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
        "hw_model": hw_model,
        "mssdk": mssdk_payload,
        "record": record_payload,
        "sign_count": sign_count,
        "mode": "register",
    }


def _prepare_request(device: IOSDevice, signer: Any) -> tuple[str, bytes, dict[str, str]]:
    _ensure_ios_identifiers(device)
    payload_bytes = json.dumps(_build_ios_register_payload(device), separators=(",", ":")).encode("utf-8")
    qs = urlencode(_build_ios_register_query(device))
    encrypted_body = signer.ttencrypt(payload_bytes)
    extras = _register_sign_extras(device)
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
        **extras,
    )
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_sign"):
        rec.bump_sign()
    headers = _build_ios_register_headers(device, encrypted_body, sign_hdrs)
    return f"{IOS_DEVICE_REGISTER_URL}?{qs}", encrypted_body, headers


async def _prepare_request_async(device: IOSDevice, signer: Any) -> tuple[str, bytes, dict[str, str]]:
    import inspect

    _ensure_ios_identifiers(device)
    payload_bytes = json.dumps(_build_ios_register_payload(device), separators=(",", ":")).encode("utf-8")
    qs = urlencode(_build_ios_register_query(device))
    if inspect.iscoroutinefunction(signer.ttencrypt):
        encrypted_body = await signer.ttencrypt(payload_bytes)
    else:
        encrypted_body = signer.ttencrypt(payload_bytes)

    extras = _register_sign_extras(device)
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
        **extras,
    )
    if inspect.iscoroutinefunction(signer.sign):
        sign_hdrs, _ = await signer.sign(**sign_kw)
    else:
        sign_hdrs, _ = signer.sign(**sign_kw)
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_sign"):
        rec.bump_sign()

    headers = _build_ios_register_headers(device, encrypted_body, sign_hdrs)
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
    device._registered = True
    if data.get("device_token"):
        device.device_token = str(data["device_token"])
    if data.get("did_cert") and hasattr(device, "did_cert"):
        setattr(device, "did_cert", str(data["did_cert"]))

    mssdk = data.get("mssdk")
    if isinstance(mssdk, dict) and getattr(device, "mssdk", None) is not None:
        for field in (
            "version",
            "default_version",
            "dynamic_seed",
            "dynamic_version",
            "token",
            "lanusk",
            "report_string",
        ):
            val = mssdk.get(field)
            if val not in (None, ""):
                try:
                    setattr(device.mssdk, field, val)
                except Exception:
                    pass

    cookie_mapping = {
        "ttreq": "ttreq",
        "odin_tt": "odin_tt",
        "msToken": "msToken",
        "d_ticket": "d_ticket",
        "cmpl_token": "cmpl_token",
        "store-country-code": "store_country_code",
    }
    for cookie_str in resp.headers.get_list("set-cookie"):
        name_value = str(cookie_str).split(";", 1)[0].strip()
        if "=" not in name_value:
            continue
        name, _, value = name_value.partition("=")
        attr = cookie_mapping.get(name.strip())
        if attr and value.strip() and hasattr(device, attr):
            setattr(device, attr, value.strip())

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
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            raise
    raise last_err or RuntimeError("iOS device_register failed")
