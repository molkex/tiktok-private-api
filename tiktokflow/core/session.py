"""Unified SessionBundle that normalizes cookies, tokens, and device bindings."""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .region import live_utc_offset_seconds, resolve_region


_GUARD_FIELD_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "token",
        (
            "token",
            "x_tt_token",
            "x-tt-token",
            "X-Tt-Token",
            "kTTAccountTokenGuardXTTToken",
            "kTTAccountTokenGuardTicket",
            "guard_ticket",
        ),
    ),
    (
        "ts_sign",
        (
            "ts_sign",
            "kTTAccountTokenGuardTsSign",
            "kTTAccountTokenGuardTSSign",
            "guard_ts_sign",
        ),
    ),
    (
        "device_token",
        (
            "device_token",
            "kTTAccountTokenGuardDeviceToken",
            "kTTDeviceGuardDeviceToken",
        ),
    ),
    (
        "dtoken_sign",
        (
            "dtoken_sign",
            "kTTAccountTokenGuardDTokenSign",
            "kTTAccountTokenGuardDtokenSign",
            "kTTAccountTokenGuardDTSign",
            "kTTDeviceGuardDTokenSign",
            "kTTDeviceGuardDtokenSign",
        ),
    ),
    (
        "guard_priv_d",
        (
            "guard_priv_d",
            "kTTAccountTokenGuardPrivD",
            "bdtg_priv_d",
            "ree_priv_d",
            "ecdsa_private_key",
            "priv_d",
        ),
    ),
)
_GUARD_NESTED_CONTAINERS = ("extra_info", "guard", "account", "defaults")


def unwrap_ts_sign(value: Any) -> str:
    """Extract the inner ``ts_sign`` token if wrapped in a JSON object/dict.

    iOS keychain/UserDefaults exports often store ``kTTAccountTokenGuardTsSign``
    as ``{"ticket": "...", "ts_sign": "ts.2...."}`` rather than the bare inner
    ``ts_sign`` string. Plain strings are returned stripped unchanged.
    """
    if value is None:
        return ""
    if isinstance(value, Mapping):
        inner = value.get("ts_sign") or value.get("tsSign")
        return str(inner).strip() if inner not in (None, "") else ""
    raw = str(value).strip()
    if not raw or not raw.startswith("{"):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if isinstance(parsed, Mapping):
        inner = parsed.get("ts_sign") or parsed.get("tsSign")
        if isinstance(inner, str) and inner.strip():
            return inner.strip()
    return raw


def _normalize_guard_value(value: Any, *, allow_bytes_hex: bool = False) -> str:
    if value is None:
        return ""
    if allow_bytes_hex and isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def extract_guard_fields(data: Mapping[str, Any]) -> dict[str, str]:
    """Extract normalized guard/token fields from canonical or iOS export dicts."""
    sources: list[Mapping[str, Any]] = [data]
    for container_key in _GUARD_NESTED_CONTAINERS:
        nested = data.get(container_key)
        if isinstance(nested, Mapping):
            sources.append(nested)

    out: dict[str, str] = {}
    for canonical, aliases in _GUARD_FIELD_ALIASES:
        is_priv = canonical == "guard_priv_d"
        found = ""
        for src in sources:
            for key in aliases:
                raw_val = src.get(key)
                if canonical == "ts_sign":
                    val = unwrap_ts_sign(raw_val)
                else:
                    val = _normalize_guard_value(raw_val, allow_bytes_hex=is_priv)
                if val:
                    found = val
                    break
            if found:
                break
        out[canonical] = found
    return out


def _parse_cookie_header(cookie_string: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in (cookie_string or "").split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        k, _, v = part.partition("=")
        k = k.strip()
        v = v.strip()
        if k:
            cookies[k] = v
    return cookies


def merge_raw_cookies(raw: str, updates: dict[str, str]) -> str:
    """Merge updated cookie values into an existing raw Cookie header preserving order."""
    ordered: list[tuple[str, str]] = []
    index_by_key: dict[str, int] = {}
    for part in (raw or "").split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        k, _, v = part.partition("=")
        k = k.strip()
        v = v.strip()
        if not k:
            continue
        if k in index_by_key:
            ordered[index_by_key[k]] = (k, v)
        else:
            index_by_key[k] = len(ordered)
            ordered.append((k, v))
    for k, v in (updates or {}).items():
        if not k or v is None or v == "":
            continue
        if k in index_by_key:
            ordered[index_by_key[k]] = (k, str(v))
        else:
            index_by_key[k] = len(ordered)
            ordered.append((k, str(v)))
    return "; ".join(f"{k}={v}" for k, v in ordered)


@dataclass
class SessionBundle:
    """Platform-agnostic container for an authenticated TikTok session."""

    device_id: str = ""
    install_id: str = ""
    cookies: dict[str, str] = field(default_factory=dict)
    raw_cookie_header: str = ""
    region: str = ""
    store_idc: str = ""
    token: str = ""
    ts_sign: str = ""
    device_token: str = ""
    dtoken_sign: str = ""
    guard_priv_d: str = ""
    platform: str = ""
    tz_name: str = ""
    locale: str = ""
    language: str = ""
    device_type: str = ""
    os_version: str = ""
    resolution: str = ""
    dpi: int = 0
    openudid: str = ""
    cdid: str = ""
    idfv: str = ""
    carrier_region: str = ""
    mcc_mnc: str = ""
    app_version: str = ""
    build_number: str = ""
    user_agent: str = ""
    sys_region: str = ""
    op_region: str = ""
    residence: str = ""
    current_region: str = ""
    content_language: str = ""
    pns_region: str = ""
    store_country_sign: str = ""

    def __post_init__(self) -> None:
        if not self.cookies and self.raw_cookie_header:
            self.cookies = _parse_cookie_header(self.raw_cookie_header)
        if not self.install_id and self.cookies.get("install_id"):
            self.install_id = str(self.cookies["install_id"])
        if not self.region and self.cookies.get("store-country-code"):
            self.region = str(self.cookies["store-country-code"]).upper()
        if self.region:
            self.region = self.region.upper()
        if not self.store_idc:
            self.store_idc = str(
                self.cookies.get("store-idc")
                or self.cookies.get("tt-target-idc")
                or ""
            ).lower()
        else:
            self.store_idc = self.store_idc.lower()
        if self.ts_sign:
            self.ts_sign = unwrap_ts_sign(self.ts_sign)

    @classmethod
    def from_cookies(
        cls,
        cookie_string: str,
        *,
        device_id: str = "",
        install_id: str = "",
        platform: str = "",
    ) -> "SessionBundle":
        cookies = _parse_cookie_header(cookie_string)
        return cls(
            device_id=device_id,
            install_id=install_id or cookies.get("install_id", ""),
            cookies=cookies,
            raw_cookie_header=cookie_string.strip(),
            platform=platform,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionBundle":
        """Build from either `{device_id, install_id, cookies: {...}}` or flat `Device.to_dict()`."""
        raw_cookies_field = data.get("cookies")
        raw_header = str(
            data.get("_raw_cookies")
            or data.get("raw_cookie_header")
            or data.get("cookie_string")
            or ""
        )
        cookies: dict[str, str] = {}
        if isinstance(raw_cookies_field, dict):
            cookies = {str(k): str(v) for k, v in raw_cookies_field.items() if v is not None and v != ""}
        elif isinstance(raw_cookies_field, str):
            cookies = _parse_cookie_header(raw_cookies_field)
            if not raw_header:
                raw_header = raw_cookies_field
        elif raw_header:
            cookies = _parse_cookie_header(raw_header)

        flat_cookie_map = {
            "session_id": "sessionid",
            "sessionid": "sessionid",
            "sid_tt": "sid_tt",
            "uid_tt": "uid_tt",
            "multi_sids": "multi_sids",
            "ttreq": "ttreq",
            "odin_tt": "odin_tt",
            "msToken": "msToken",
            "d_ticket": "d_ticket",
            "cmpl_token": "cmpl_token",
            "sid_guard": "sid_guard",
            "ttwid": "ttwid",
            "passport_csrf_token": "passport_csrf_token",
        }
        for src_key, ck_name in flat_cookie_map.items():
            if ck_name not in cookies and data.get(src_key):
                cookies[ck_name] = str(data[src_key])

        extra = data.get("extra_info")
        extra_info = extra if isinstance(extra, dict) else {}

        def _extra(*names: str) -> str:
            for name in names:
                val = extra_info.get(name)
                if val not in (None, ""):
                    return str(val).strip()
            return ""

        store_cc = str(
            cookies.get("store-country-code")
            or data.get("store_country_code")
            or _extra("account_region", "store_country_code")
            or data.get("region")
            or ""
        ).upper()
        if store_cc and "store-country-code" not in cookies:
            cookies["store-country-code"] = store_cc.lower()

        store_idc = str(
            cookies.get("store-idc")
            or cookies.get("tt-target-idc")
            or data.get("store_idc")
            or _extra("store_idc")
            or ""
        ).lower()
        install_id = str(
            data.get("install_id")
            or data.get("iid")
            or cookies.get("install_id")
            or ""
        )
        device_id = str(data.get("device_id") or data.get("safemode_cache_device_id") or "")
        platform = str(data.get("platform") or data.get("device_platform") or "")
        if platform == "iphone":
            platform = "ios"
        guard_fields = extract_guard_fields(data)
        tz_name = str(
            data.get("tz_name")
            or data.get("timezone_name")
            or _extra("tz_name", "timezone_name")
            or ""
        )
        locale = str(data.get("locale") or _extra("locale") or "")
        language = str(
            data.get("language") or _extra("language", "app_language") or ""
        )
        sys_region = str(data.get("sys_region") or _extra("sys_region") or "").upper()
        op_region = str(data.get("op_region") or _extra("op_region") or "").upper()
        residence = str(data.get("residence") or _extra("residence") or "").upper()
        current_region = str(
            data.get("current_region") or _extra("current_region") or ""
        ).upper()
        content_language = str(
            data.get("content_language") or _extra("content_language") or ""
        )
        pns_region = str(
            data.get("pns_region")
            or data.get("PNSRegionHeader")
            or data.get("pns_region_header")
            or _extra("pns_region", "PNSRegionHeader", "pns_region_header")
            or ""
        )
        store_country_sign = str(
            data.get("store_country_sign")
            or _extra("store_country_sign")
            or cookies.get("store-country-sign")
            or ""
        )

        return cls(
            device_id=device_id,
            install_id=install_id,
            cookies=cookies,
            raw_cookie_header=raw_header,
            region=store_cc,
            store_idc=store_idc,
            token=guard_fields["token"],
            ts_sign=guard_fields["ts_sign"],
            device_token=guard_fields["device_token"],
            dtoken_sign=guard_fields["dtoken_sign"],
            guard_priv_d=guard_fields["guard_priv_d"],
            platform=platform,
            tz_name=tz_name,
            locale=locale,
            language=language,
            device_type=str(data.get("device_type") or ""),
            os_version=str(data.get("os_version") or ""),
            resolution=str(data.get("resolution") or ""),
            dpi=int(data.get("dpi") or 0),
            openudid=str(data.get("openudid") or ""),
            cdid=str(data.get("cdid") or ""),
            idfv=str(data.get("idfv") or ""),
            carrier_region=str(data.get("carrier_region") or ""),
            mcc_mnc=str(data.get("mcc_mnc") or ""),
            app_version=str(data.get("app_version") or ""),
            build_number=str(data.get("build_number") or ""),
            user_agent=str(data.get("user_agent") or data.get("custom_user_agent") or ""),
            sys_region=sys_region,
            op_region=op_region,
            residence=residence,
            current_region=current_region,
            content_language=content_language,
            pns_region=pns_region,
            store_country_sign=store_country_sign,
        )

    @classmethod
    def from_file(cls, path: str | Path) -> "SessionBundle":
        p = Path(path).expanduser()
        if p.name.endswith(".env") or p.suffix == ".env":
            secrets: dict[str, str] = {}
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                v = v.strip()
                if (v.startswith("'") and v.endswith("'")) or (v.startswith('"') and v.endswith('"')):
                    v = v[1:-1]
                secrets[k.strip()] = v
            cookie_str = secrets.get("TIKTOK_IOS_COOKIE_STRING") or secrets.get("TIKTOK_COOKIE_STRING") or ""
            if not cookie_str and secrets.get("TIKTOK_IOS_SESSIONID"):
                kv = {
                    "sessionid": secrets.get("TIKTOK_IOS_SESSIONID"),
                    "sessionid_ss": secrets.get("TIKTOK_IOS_SESSIONID_SS"),
                    "sid_tt": secrets.get("TIKTOK_IOS_SID_TT"),
                    "sid_guard": secrets.get("TIKTOK_IOS_SID_GUARD"),
                    "uid_tt": secrets.get("TIKTOK_IOS_UID_TT"),
                    "odin_tt": secrets.get("TIKTOK_IOS_ODIN_TT"),
                    "install_id": secrets.get("TIKTOK_IOS_INSTALL_ID"),
                    "store-idc": secrets.get("TIKTOK_IOS_STORE_IDC"),
                    "ttreq": secrets.get("TIKTOK_IOS_TTREQ"),
                    "cmpl_token": secrets.get("TIKTOK_IOS_CMPL_TOKEN"),
                    "msToken": secrets.get("TIKTOK_IOS_MSTOKEN"),
                }
                cookie_str = "; ".join(f"{k}={v}" for k, v in kv.items() if v)
            did = (
                secrets.get("TIKTOK_IOS_SAFEMODE_CACHE_DEVICE_ID")
                or secrets.get("TIKTOK_IOS_DEVICE_ID")
                or secrets.get("TK_IOS_DEVICE_ID")
                or secrets.get("TK_DEVICE_ID")
                or ""
            )
            iid = (
                secrets.get("TIKTOK_IOS_INSTALL_ID")
                or secrets.get("TK_IOS_INSTALL_ID")
                or secrets.get("TK_INSTALL_ID")
                or ""
            )
            bundle = cls.from_cookies(cookie_str, device_id=did, install_id=iid)
            bundle.token = (
                secrets.get("TIKTOK_IOS_GUARD_XTT_TOKEN")
                or secrets.get("TIKTOK_IOS_GUARD_TICKET")
                or secrets.get("kTTAccountTokenGuardXTTToken")
                or secrets.get("kTTAccountTokenGuardTicket")
                or secrets.get("TIKTOK_IOS_X_TT_TOKEN")
                or secrets.get("TIKTOK_X_TT_TOKEN")
                or ""
            )
            bundle.ts_sign = (
                secrets.get("TIKTOK_IOS_GUARD_TS_SIGN")
                or secrets.get("kTTAccountTokenGuardTsSign")
                or secrets.get("kTTAccountTokenGuardTSSign")
                or secrets.get("TIKTOK_IOS_TS_SIGN")
                or secrets.get("TIKTOK_TS_SIGN")
                or ""
            )
            bundle.device_token = (
                secrets.get("TIKTOK_IOS_DEVICE_TOKEN")
                or secrets.get("TIKTOK_DEVICE_TOKEN")
                or ""
            )
            bundle.dtoken_sign = (
                secrets.get("TIKTOK_IOS_DTOKEN_SIGN")
                or secrets.get("TIKTOK_DTOKEN_SIGN")
                or ""
            )
            bundle.guard_priv_d = (
                secrets.get("TIKTOK_IOS_BDTG_PRIV_D")
                or secrets.get("TIKTOK_IOS_REE_PRIV_D")
                or secrets.get("TIKTOK_IOS_GUARD_PRIV_D")
                or secrets.get("kTTAccountTokenGuardPrivD")
                or ""
            )
            return bundle

        data = json.loads(p.read_text(encoding="utf-8"))
        return cls.from_dict(data)

    @classmethod
    def from_any(cls, source: Any) -> "SessionBundle":
        if isinstance(source, SessionBundle):
            return source
        if isinstance(source, dict):
            return cls.from_dict(source)
        if isinstance(source, Path):
            return cls.from_file(source)
        if isinstance(source, str):
            candidate = source.strip()
            if "=" in candidate and not Path(candidate).expanduser().exists():
                return cls.from_cookies(candidate)
            return cls.from_file(candidate)
        raise TypeError(f"Unsupported session source type: {type(source).__name__}")

    def cookie_header(self) -> str:
        if self.cookies:
            return "; ".join(f"{k}={v}" for k, v in self.cookies.items() if v)
        return self.raw_cookie_header

    def apply_to(self, device: Any) -> Any:
        """Apply identifiers, region/IDC, cookies, guard tokens, and dump overrides."""
        if self.device_id:
            device.device_id = self.device_id
        if self.install_id:
            device.install_id = self.install_id
            device.iid = self.install_id
        if self.store_idc and hasattr(device, "store_idc"):
            device.store_idc = self.store_idc
        if self.region:
            device.store_country_code = self.region.upper()
            device.region = self.region.upper()
        header = self.cookie_header()
        if header and hasattr(device, "import_cookies"):
            device.import_cookies(header)
        if self.region:
            prof = resolve_region(
                self.region,
                tz_name=self.tz_name or None,
                language=self.language or None,
            )
            device.region = prof.code
            device.store_country_code = prof.code
            if hasattr(device, "_apply_region_defaults"):
                device._apply_region_defaults(force=True)
            else:
                device.language = prof.language
                device.timezone_name = prof.tz_name
                device.timezone_offset = int(prof.tz_offset)

        # Phone dump overrides take highest precedence
        if self.language:
            device.language = self.language
        if self.locale and hasattr(device, "locale"):
            device.locale = self.locale
        if self.tz_name:
            device.timezone_name = self.tz_name
            off = live_utc_offset_seconds(self.tz_name, fallback="0")
            if isinstance(getattr(device, "timezone_offset", ""), int):
                device.timezone_offset = int(off)
            else:
                device.timezone_offset = off
        # Preserve export-split geo fields (network vs account/store region)
        for attr in ("sys_region", "op_region", "residence", "current_region"):
            value = getattr(self, attr, "")
            if value and hasattr(device, attr):
                setattr(device, attr, value)
        if self.content_language and hasattr(device, "content_language"):
            device.content_language = self.content_language
        if self.pns_region and hasattr(device, "pns_region"):
            device.pns_region = self.pns_region
        elif hasattr(device, "pns_region"):
            net_region = self.sys_region or self.current_region or self.residence
            if net_region:
                device.pns_region = resolve_region(net_region).pns_region
        if self.store_country_sign and hasattr(device, "store_country_sign"):
            device.store_country_sign = self.store_country_sign
        if self.openudid:
            device.openudid = self.openudid
        if self.cdid:
            device.cdid = self.cdid
        if self.idfv and hasattr(device, "idfv"):
            device.idfv = self.idfv
        if self.carrier_region and hasattr(device, "carrier_region"):
            device.carrier_region = self.carrier_region
        if self.mcc_mnc and hasattr(device, "mcc_mnc"):
            device.mcc_mnc = self.mcc_mnc
        if self.app_version:
            device.app_version = self.app_version
            if getattr(device, "device_platform", "") == "iphone":
                device.version_code = self.app_version
        if self.build_number and hasattr(device, "build_number"):
            device.build_number = self.build_number
            if getattr(device, "device_platform", "") == "iphone":
                device.manifest_version_code = self.build_number
        if self.user_agent and hasattr(device, "custom_user_agent"):
            device.custom_user_agent = self.user_agent
        if self.device_type or self.os_version or self.resolution or self.dpi:
            if hasattr(device, "set_hardware"):
                device.set_hardware(
                    device_type=self.device_type,
                    os_version=self.os_version,
                    resolution=self.resolution,
                    dpi=self.dpi or None,
                )
            else:
                if self.device_type:
                    device.device_type = self.device_type
                if self.os_version:
                    device.os_version = self.os_version
                if self.resolution:
                    device.resolution = self.resolution
                if self.dpi:
                    device.dpi = self.dpi

        if self.token:
            device.token = self.token
        if self.ts_sign and hasattr(device, "ts_sign"):
            device.ts_sign = self.ts_sign
        if self.device_token and hasattr(device, "device_token"):
            device.device_token = self.device_token
        if self.dtoken_sign and hasattr(device, "dtoken_sign"):
            device.dtoken_sign = self.dtoken_sign
        if self.guard_priv_d and hasattr(device, "guard_priv_d"):
            device.guard_priv_d = _normalize_guard_value(self.guard_priv_d, allow_bytes_hex=True)
        return device

    def to_device(
        self,
        platform: str = "ios",
        *,
        build: str | None = None,
        region: str | None = None,
    ) -> Any:
        """Instantiate the proper platform Device/IOSDevice and hydrate it from this bundle."""
        plat = (platform or self.platform or "ios").lower()
        reg = (region or self.region or "US").upper()
        if plat == "ios":
            from ..ios.device import IOSDevice
            from ..profiles.ios import get_ios_build

            b = get_ios_build(build or self.app_version or None)
            device = IOSDevice(
                device_id=self.device_id,
                install_id=self.install_id,
                iid=self.install_id,
                app_version=b.app_version,
                version_code=b.app_version,
                build_number=b.build_number,
                manifest_version_code=b.build_number,
                os_api=b.os_api,
                region=reg,
                store_country_code=reg,
                store_idc=self.store_idc,
            )
            return self.apply_to(device)

        from ..android.device import Device
        from ..profiles.android import get_android_build

        ab = get_android_build(build)
        device = Device(
            device_id=self.device_id,
            install_id=self.install_id,
            iid=self.install_id,
            app_version=ab.app_version,
            version_code=ab.version_code,
            manifest_version_code=ab.manifest_version_code,
            channel=ab.channel,
            region=reg,
            store_country_code=reg,
            store_idc=self.store_idc,
        )
        return self.apply_to(device)
