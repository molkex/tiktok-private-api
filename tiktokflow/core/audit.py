"""Fingerprint and geo/IDC consistency auditor for mobile devices and web headers."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .region import resolve_idc_base_url, resolve_region


@dataclass(frozen=True)
class AuditIssue:
    severity: str  # "error" | "warning"
    code: str
    message: str


def audit_device(device: Any, *, base_url: str = "") -> list[AuditIssue]:
    """Detect OS fingerprint leaks, region/timezone/GeoID mismatches, and IDC host drift."""
    issues: list[AuditIssue] = []
    params = device.common_params()
    platform = (getattr(device, "device_platform", "") or params.get("device_platform", "") or "").lower()
    ua = device.user_agent or ""
    headers = dict(device.headers(method="POST"))
    region = (getattr(device, "region", "") or "").upper()
    store_cc = (getattr(device, "store_country_code", "") or "").upper()
    store_idc = (getattr(device, "store_idc", "") or "").lower()

    blob_params = json.dumps(params, ensure_ascii=False).lower()
    blob_headers = json.dumps({k: v for k, v in headers.items() if k.lower() != "cookie"}, ensure_ascii=False).lower()

    if platform == "iphone":
        for bad in ("android", "linux", "build/ue1a", "googleplay"):
            if bad in ua.lower() or bad in blob_headers or bad in blob_params:
                issues.append(AuditIssue(
                    "error",
                    "ios_android_leak",
                    f"iOS device leaked Android/Linux marker '{bad}' in UA/headers/params",
                ))
        mvc = str(getattr(device, "manifest_version_code", "") or "")
        if len(mvc) >= 10 and mvc.isdigit():
            issues.append(AuditIssue(
                "error",
                "ios_android_manifest_leak",
                f"iOS device carries Android-style manifest_version_code={mvc!r}",
            ))
        openudid = str(params.get("openudid") or "")
        if openudid and len(openudid) != 40:
            issues.append(AuditIssue(
                "warning",
                "ios_openudid_length",
                f"iOS openudid length is {len(openudid)} (real iOS uses 40 hex chars)",
            ))
        cdid = str(params.get("cdid") or "")
        if cdid and len(cdid) != 36:
            issues.append(AuditIssue(
                "warning",
                "ios_cdid_format",
                f"iOS cdid {cdid!r} is not UUID4 format (36 chars)",
            ))
    elif platform == "android":
        for bad in ("iphone", "ios", "app store"):
            if bad in ua.lower() or bad in blob_headers or bad in blob_params:
                issues.append(AuditIssue(
                    "error",
                    "android_ios_leak",
                    f"Android device leaked iOS marker '{bad}' in UA/headers/params",
                ))

    app_ver = str(getattr(device, "app_version", "") or params.get("version_name") or params.get("app_version") or "").strip()
    vc = str(getattr(device, "version_code", "") or params.get("version_code") or "").strip()
    mvc = str(getattr(device, "manifest_version_code", "") or params.get("manifest_version_code") or "").strip()
    if platform == "android" and app_ver:
        parts = app_ver.split(".")
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            expected_vc = f"{int(parts[0]):02d}{int(parts[1]):02d}{int(parts[2]):02d}"
            expected_mvc = f"202{expected_vc}0"
            if (vc and vc != expected_vc) or (mvc and mvc != expected_mvc):
                issues.append(AuditIssue(
                    "error",
                    "android_version_code_mismatch",
                    f"Android app_version={app_ver!r} expects version_code={expected_vc!r}, "
                    f"manifest_version_code={expected_mvc!r}; got version_code={vc!r}, manifest_version_code={mvc!r}",
                ))
    elif platform == "iphone" and app_ver and vc and vc != app_ver:
        issues.append(AuditIssue(
            "error",
            "ios_version_code_mismatch",
            f"iOS app_version={app_ver!r} expects version_code={app_ver!r}; got {vc!r}",
        ))

    if getattr(device, "custom_user_agent", ""):
        ua_low = ua.lower()
        if platform == "iphone" and ("tiktok " not in ua_low or "iphone" not in ua_low):
            issues.append(AuditIssue(
                "warning",
                "custom_ua_format",
                "Custom iOS User-Agent does not match TikTok iOS Cronet format",
            ))
        elif platform == "android" and ("com.zhiliaoapp.musically" not in ua_low or "android" not in ua_low):
            issues.append(AuditIssue(
                "warning",
                "custom_ua_format",
                "Custom Android User-Agent does not match TikTok Android format",
            ))

    if not region:
        issues.append(AuditIssue(
            "warning",
            "missing_region",
            "device.region is empty (bind via proxy/auto_geo, explicit region, or SessionBundle)",
        ))

    if region and store_cc and region != store_cc:
        issues.append(AuditIssue(
            "error",
            "region_store_mismatch",
            f"device.region={region!r} does not match store_country_code={store_cc!r}",
        ))

    if region and region != "US":
        pns = " ".join(str(headers.get(f"rpc-persist-pns-region-{i}", "")) for i in (1, 2, 3))
        if "6252001" in pns:
            issues.append(AuditIssue(
                "error",
                "us_pns_geoid_leak",
                f"Non-US device ({region}) still sends US GeoID 6252001 in rpc-persist-pns-region",
            ))
        tz_name = str(params.get("tz_name") or params.get("timezone_name") or "")
        tz_off = str(params.get("tz_offset") or params.get("timezone_offset") or "")
        if tz_name == "America/New_York" or tz_off == "-14400":
            issues.append(AuditIssue(
                "error",
                "us_timezone_leak",
                f"Non-US device ({region}) leaked US timezone ({tz_name} / {tz_off})",
            ))

    if base_url and store_idc:
        expected_base = resolve_idc_base_url(store_idc, default="")
        if expected_base and base_url.rstrip("/") != expected_base.rstrip("/"):
            issues.append(AuditIssue(
                "error",
                "idc_host_mismatch",
                f"store_idc={store_idc!r} expects {expected_base}, got {base_url}",
            ))

    return issues


def audit_web_headers(
    headers: dict[str, str],
    *,
    variant: str,
    region: str = "US",
    language: str | None = None,
) -> list[AuditIssue]:
    """Verify WebClient headers match the selected variant and region without mobile leaks."""
    issues: list[AuditIssue] = []
    lowered = {k.lower(): v for k, v in headers.items()}
    ua = lowered.get("user-agent", "").lower()

    for mobile_hdr in ("x-ss-dp", "x-argus", "x-gorgon", "x-ladon", "x-khronos"):
        if mobile_hdr in lowered:
            issues.append(AuditIssue(
                "error",
                "web_mobile_header_leak",
                f"Web request leaked mobile app header '{mobile_hdr}'",
            ))

    if variant == "desktop":
        if "iphone" in ua or "android" in ua or "mobile" in ua:
            issues.append(AuditIssue("error", "web_ua_mismatch", f"Desktop UA looks mobile: {ua}"))
    elif variant == "mobile_ios":
        if "iphone" not in ua or "safari" not in ua or "android" in ua:
            issues.append(AuditIssue("error", "web_ua_mismatch", f"mobile_ios UA invalid: {ua}"))
        if "sec-ch-ua" in lowered:
            issues.append(AuditIssue("error", "safari_sec_ch_ua_leak", "iOS Safari must not send sec-ch-ua headers"))
    elif variant == "mobile_android":
        if "android" not in ua or "iphone" in ua:
            issues.append(AuditIssue("error", "web_ua_mismatch", f"mobile_android UA invalid: {ua}"))

    prof = resolve_region(region, language=language)
    accept_lang = lowered.get("accept-language", "")
    if prof.language and prof.language not in accept_lang.lower():
        issues.append(AuditIssue(
            "warning",
            "web_lang_mismatch",
            f"Accept-Language={accept_lang!r} does not include expected language {prof.language!r}",
        ))

    return issues
