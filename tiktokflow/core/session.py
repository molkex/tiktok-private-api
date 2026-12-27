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


SESSION_SCHEMA = "tiktokflow.session/1"

# Fields of SessionBundle that mirror device attributes 1:1 (used to split
# device.to_dict() into explicit bundle fields vs. opaque ``device_state``).
_BUNDLE_DEVICE_FIELDS = (
    "device_id", "install_id", "openudid", "cdid", "clientudid", "idfv", "idfa",
    "device_type", "device_brand", "os_version", "os_api", "build_id",
    "app_version", "version_code", "build_number", "manifest_version_code",
    "channel", "resolution", "dpi", "language", "content_language", "region",
    "store_country_code", "store_idc", "store_country_sign", "sys_region",
    "op_region", "residence", "current_region", "locale", "carrier",
    "carrier_region", "mcc_mnc", "pns_region", "session_id", "sid_tt",
    "uid_tt", "multi_sids", "token", "user_id", "device_token", "ttreq",
    "odin_tt", "sid_ucp_v1", "ssid_ucp_v1", "d_ticket", "cmpl_token",
    "sid_guard", "ttwid", "buyer_token", "passport_csrf_token",
    "passport_csrf_token_default", "tt_session_tlb_tag", "dtoken_sign",
    "ts_sign", "guard_priv_d", "opti_ut", "bd_client_key", "mssdk_seed",
    "last_install_time", "rom", "rom_version", "cpu_abi", "cpu_abilist",
    "soc", "google_aid", "mssdk", "record", "domain_selection",
    "hardware_info", "system_info", "network_info", "extra_info",
)
# Device raw keys that are represented by an alias on the bundle and must not
# be duplicated into ``device_state``.
_BUNDLE_ALIAS_DEVICE_KEYS = frozenset({
    "iid", "timezone_name", "timezone_offset", "msToken", "custom_user_agent",
    "_raw_cookies", "device_platform", "cookies", "raw_cookie_header",
    "cookie_string",
})
# Device raw keys intentionally kept in ``device_state`` for exact restore.
_STATE_DEVICE_KEYS = frozenset({"_carrier_region_explicit", "_mcc_mnc_explicit"})

_SESSION_COOKIE_FIELDS: tuple[tuple[str, str], ...] = (
    ("sessionid", "session_id"),
    ("sessionid_ss", "session_id"),
    ("sid_tt", "sid_tt"),
    ("uid_tt", "uid_tt"),
    ("multi_sids", "multi_sids"),
    ("ttreq", "ttreq"),
    ("odin_tt", "odin_tt"),
    ("msToken", "ms_token"),
    ("d_ticket", "d_ticket"),
    ("cmpl_token", "cmpl_token"),
    ("sid_guard", "sid_guard"),
    ("BUYER_TOKEN", "buyer_token"),
    ("passport_csrf_token", "passport_csrf_token"),
    ("passport_csrf_token_default", "passport_csrf_token_default"),
    ("tt_session_tlb_tag", "tt_session_tlb_tag"),
    ("ttwid", "ttwid"),
    ("sid_ucp_v1", "sid_ucp_v1"),
    ("ssid_ucp_v1", "ssid_ucp_v1"),
    ("install_id", "install_id"),
)


@dataclass
class SessionBundle:
    """Platform-agnostic container for an authenticated TikTok session.

    Captures everything needed to resume a registered device/session on a
    zero-device host: cookies/guard tokens, identifiers, geo/locale, version
    descriptors and the signing state (``mssdk``, ``record``, ``domain_selection``,
    hardware/system/network profiles, ``guard_priv_d``, MSSDK ``dyn_version``).
    Unknown platform-specific fields survive in ``device_state`` so
    ``from_device`` -> ``to_device`` is lossless.
    """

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
    store_country_code: str = ""
    # Auth/session cookies mirrored as fields (also kept in ``cookies``)
    user_id: str = ""
    session_id: str = ""
    sid_tt: str = ""
    uid_tt: str = ""
    multi_sids: str = ""
    ttreq: str = ""
    odin_tt: str = ""
    ms_token: str = ""
    sid_ucp_v1: str = ""
    ssid_ucp_v1: str = ""
    d_ticket: str = ""
    cmpl_token: str = ""
    sid_guard: str = ""
    buyer_token: str = ""
    passport_csrf_token: str = ""
    passport_csrf_token_default: str = ""
    tt_session_tlb_tag: str = ""
    ttwid: str = ""
    # Build / hardware descriptors
    version_code: str = ""
    manifest_version_code: str = ""
    channel: str = ""
    os_api: str = ""
    device_brand: str = ""
    idfa: str = ""
    clientudid: str = ""
    timezone_offset: str = ""
    carrier: str = ""
    opti_ut: str = ""
    bd_client_key: str = ""
    mssdk_seed: str = ""
    last_install_time: int = 0
    build_id: str = ""
    rom: str = ""
    rom_version: str = ""
    cpu_abi: str = ""
    cpu_abilist: str = ""
    soc: str = ""
    google_aid: str = ""
    # Lossless signing / telemetry state (dicts mirror *_state.to_dict())
    mssdk: dict[str, Any] | None = None
    record: dict[str, Any] | None = None
    domain_selection: dict[str, Any] | None = None
    hardware_info: dict[str, Any] | None = None
    system_info: dict[str, Any] | None = None
    network_info: dict[str, Any] | None = None
    extra_info: dict[str, Any] = field(default_factory=dict)
    device_state: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.cookies and self.raw_cookie_header:
            self.cookies = _parse_cookie_header(self.raw_cookie_header)
        if not self.install_id and self.cookies.get("install_id"):
            self.install_id = str(self.cookies["install_id"])
        cookie_ci = {str(k).lower(): str(v).strip() for k, v in self.cookies.items() if v not in (None, "")}
        if not self.store_country_code and cookie_ci.get("store-country-code"):
            self.store_country_code = cookie_ci["store-country-code"].upper()
        if not self.region and self.store_country_code:
            self.region = self.store_country_code
        if not self.region and cookie_ci.get("store-country-code"):
            self.region = cookie_ci["store-country-code"].upper()
        if self.region:
            self.region = self.region.upper()
        if not self.store_country_code and self.region:
            self.store_country_code = self.region
        if self.store_country_code:
            self.store_country_code = self.store_country_code.upper()
        if not self.store_idc:
            self.store_idc = str(
                cookie_ci.get("store-idc")
                or cookie_ci.get("tt-target-idc")
                or ""
            ).strip().lower()
        else:
            self.store_idc = self.store_idc.strip().lower()
        if not self.store_country_sign:
            self.store_country_sign = str(cookie_ci.get("store-country-sign") or "")
        for cookie_name, field_name in _SESSION_COOKIE_FIELDS:
            if not getattr(self, field_name) and self.cookies.get(cookie_name):
                setattr(self, field_name, str(self.cookies[cookie_name]))
        if self.ts_sign:
            self.ts_sign = unwrap_ts_sign(self.ts_sign)
        if not self.cookies and not self.raw_cookie_header:
            # Device JSON saved without ``_raw_cookies`` carries session values
            # only as scalar fields: rebuild a cookie map so exports keep them.
            pairs: list[tuple[str, str]] = []

            def _add(name: str, value: str) -> None:
                if value:
                    pairs.append((name, str(value)))

            _add("install_id", self.install_id)
            _add("ttreq", self.ttreq)
            _add("odin_tt", self.odin_tt)
            _add("d_ticket", self.d_ticket)
            if self.session_id:
                _add("sessionid", self.session_id)
                _add("sessionid_ss", self.session_id)
            _add("sid_tt", self.sid_tt)
            _add("sid_guard", self.sid_guard)
            if self.uid_tt:
                _add("uid_tt", self.uid_tt)
                _add("uid_tt_ss", self.uid_tt)
            _add("multi_sids", self.multi_sids)
            _add("cmpl_token", self.cmpl_token)
            _add("msToken", self.ms_token)
            _add("ttwid", self.ttwid)
            _add("sid_ucp_v1", self.sid_ucp_v1)
            _add("ssid_ucp_v1", self.ssid_ucp_v1)
            _add("BUYER_TOKEN", self.buyer_token)
            _add("passport_csrf_token", self.passport_csrf_token)
            _add("passport_csrf_token_default", self.passport_csrf_token_default)
            _add("tt_session_tlb_tag", self.tt_session_tlb_tag)
            if any(name != "install_id" for name, _ in pairs):
                if self.store_country_code:
                    _add("store-country-code", self.store_country_code.lower())
                _add("store-country-sign", self.store_country_sign)
                if self.store_idc:
                    _add("store-idc", self.store_idc)
                    _add("tt-target-idc", self.store_idc)
                self.cookies = dict(pairs)
        if self.mssdk is not None and not isinstance(self.mssdk, dict):
            self.mssdk = dict(self.mssdk) if isinstance(self.mssdk, Mapping) else None
        if self.record is not None and not isinstance(self.record, dict):
            self.record = dict(self.record) if isinstance(self.record, Mapping) else None
        if self.domain_selection is not None and not isinstance(self.domain_selection, dict):
            self.domain_selection = (
                dict(self.domain_selection) if isinstance(self.domain_selection, Mapping) else None
            )
        if not isinstance(self.extra_info, dict):
            self.extra_info = {}
        if not isinstance(self.device_state, dict):
            self.device_state = {}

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
        """Build from a ``Device.to_dict()``, canonical bundle dict or export dict."""
        if not isinstance(data, Mapping):
            raise TypeError(f"SessionBundle.from_dict expects a mapping, got {type(data).__name__}")
        raw_cookies_field = data.get("cookies")
        raw_header = str(
            data.get("_raw_cookies")
            or data.get("raw_cookie_header")
            or data.get("cookie_string")
            or ""
        )
        cookies: dict[str, str] = {}
        if isinstance(raw_cookies_field, Mapping):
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
            "buyer_token": "BUYER_TOKEN",
            "BUYER_TOKEN": "BUYER_TOKEN",
            "passport_csrf_token": "passport_csrf_token",
            "passport_csrf_token_default": "passport_csrf_token_default",
            "tt_session_tlb_tag": "tt_session_tlb_tag",
        }
        for src_key, ck_name in flat_cookie_map.items():
            if ck_name not in cookies and data.get(src_key):
                cookies[ck_name] = str(data[src_key])

        extra = data.get("extra_info")
        extra_info = dict(extra) if isinstance(extra, Mapping) else {}

        def _extra(*names: str) -> str:
            for name in names:
                val = extra_info.get(name)
                if val not in (None, ""):
                    return str(val).strip()
            return ""

        def _first(*names: str) -> str:
            for name in names:
                val = data.get(name)
                if val not in (None, ""):
                    return str(val).strip()
            return ""

        def _first_or_extra(*names: str) -> str:
            val = _first(*names)
            return val if val else _extra(*names)

        cookies_ci = {str(k).lower(): str(v).strip() for k, v in cookies.items() if v not in (None, "")}

        def _cookie_ci(name: str) -> str:
            return cookies_ci.get(name.lower(), "")

        def _int(*names: str) -> int:
            for name in names:
                val = data.get(name)
                if val not in (None, ""):
                    try:
                        return int(float(val))
                    except (TypeError, ValueError):
                        return 0
            return 0

        def _mapping(*names: str) -> dict[str, Any] | None:
            for name in names:
                val = data.get(name)
                if isinstance(val, Mapping):
                    return dict(val)
            return None

        store_cc = str(
            _cookie_ci("store-country-code")
            or data.get("store_country_code")
            or _extra("account_region", "store_country_code")
            or data.get("region")
            or ""
        ).strip().upper()
        raw_region = str(data.get("region") or "").upper()
        if not store_cc:
            store_cc = raw_region
        if store_cc and "store-country-code" not in cookies_ci:
            cookies["store-country-code"] = store_cc.lower()
        # ``region`` stays the uid-bound store/account region (historical
        # SessionBundle contract); the raw export/network region survives in
        # ``device_state["region"]`` when it differs.
        region = store_cc

        store_idc = str(
            _cookie_ci("store-idc")
            or _cookie_ci("tt-target-idc")
            or data.get("store_idc")
            or data.get("store-idc")
            or _extra("store_idc", "store-idc")
            or ""
        ).strip().lower()
        install_id = str(
            data.get("install_id")
            or data.get("iid")
            or _cookie_ci("install_id")
            or _extra("iid", "install_id")
            or ""
        ).strip()
        device_id = str(
            data.get("device_id")
            or data.get("safemode_cache_device_id")
            or _extra("device_id")
            or ""
        ).strip()
        platform = str(data.get("platform") or data.get("device_platform") or _extra("device_platform") or "")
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
            or _cookie_ci("store-country-sign")
            or ""
        )
        tz_offset_raw = data.get("timezone_offset")
        if tz_offset_raw in (None, ""):
            tz_offset_raw = data.get("tz_offset")
        if tz_offset_raw in (None, ""):
            tz_offset_raw = _extra("tz_offset")
        tz_offset_str = "" if tz_offset_raw in (None, "") else str(tz_offset_raw).strip()

        return cls(
            device_id=device_id,
            install_id=install_id,
            cookies=cookies,
            raw_cookie_header=raw_header,
            region=region or store_cc,
            store_country_code=store_cc or region,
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
            device_type=_first_or_extra("device_type"),
            os_version=_first_or_extra("os_version"),
            resolution=str(data.get("resolution") or ""),
            dpi=_int("dpi"),
            openudid=_first_or_extra("openudid"),
            cdid=_first_or_extra("cdid"),
            idfv=_first_or_extra("idfv"),
            carrier_region=_first_or_extra("carrier_region"),
            mcc_mnc=_first_or_extra("mcc_mnc"),
            app_version=_first_or_extra("app_version"),
            build_number=_first_or_extra("build_number"),
            user_agent=str(data.get("user_agent") or data.get("custom_user_agent") or ""),
            sys_region=sys_region,
            op_region=op_region,
            residence=residence,
            current_region=current_region,
            content_language=content_language,
            pns_region=pns_region,
            store_country_sign=store_country_sign,
            user_id=_first("user_id"),
            session_id=_first("session_id"),
            sid_tt=_first("sid_tt"),
            uid_tt=_first("uid_tt"),
            multi_sids=_first("multi_sids"),
            ttreq=_first("ttreq"),
            odin_tt=_first("odin_tt"),
            ms_token=_first("ms_token", "msToken"),
            sid_ucp_v1=_first("sid_ucp_v1"),
            ssid_ucp_v1=_first("ssid_ucp_v1"),
            d_ticket=_first("d_ticket"),
            cmpl_token=_first("cmpl_token"),
            sid_guard=_first("sid_guard"),
            buyer_token=_first("buyer_token"),
            passport_csrf_token=_first("passport_csrf_token"),
            passport_csrf_token_default=_first("passport_csrf_token_default"),
            tt_session_tlb_tag=_first("tt_session_tlb_tag"),
            ttwid=_first("ttwid"),
            version_code=_first_or_extra("version_code"),
            manifest_version_code=_first_or_extra("manifest_version_code"),
            channel=_first_or_extra("channel"),
            os_api=_first_or_extra("os_api"),
            device_brand=_first("device_brand"),
            idfa=_first("idfa"),
            clientudid=_first("clientudid"),
            timezone_offset=tz_offset_str,
            carrier=_first("carrier"),
            opti_ut=_first("opti_ut"),
            bd_client_key=_first("bd_client_key"),
            mssdk_seed=_first("mssdk_seed"),
            last_install_time=_int("last_install_time"),
            build_id=_first("build_id"),
            rom=_first("rom"),
            rom_version=_first("rom_version"),
            cpu_abi=_first("cpu_abi"),
            cpu_abilist=_first("cpu_abilist"),
            soc=_first("soc"),
            google_aid=_first("google_aid"),
            mssdk=_mapping("mssdk"),
            record=_mapping("record"),
            domain_selection=_mapping("domain_selection"),
            hardware_info=_mapping("hardware_info"),
            system_info=_mapping("system_info"),
            network_info=_mapping("network_info"),
            extra_info=extra_info,
            device_state=dict(data["device_state"]) if isinstance(data.get("device_state"), Mapping) else {},
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize to the canonical, portably lossless ``tiktokflow.session/1`` dict."""
        from dataclasses import asdict

        data = asdict(self)
        data["schema"] = SESSION_SCHEMA
        return data

    @classmethod
    def from_device(cls, device: Any, *, platform: str = "") -> "SessionBundle":
        """Snapshot an ``IOSDevice`` / Android ``Device`` losslessly (incl. signing state)."""
        if hasattr(device, "to_dict"):
            raw = dict(device.to_dict())
        else:
            raw = {
                k: v
                for k, v in vars(device).items()
                if not k.startswith("_") and not callable(v)
            }
        cls_name = type(device).__name__
        plat = (platform or "").lower()
        if not plat:
            dp = str(raw.get("device_platform") or "").lower()
            plat = "ios" if (dp in ("iphone", "ios") or cls_name == "IOSDevice") else "android"
        raw_cookie = str(raw.get("_raw_cookies") or "")
        if not raw_cookie and hasattr(device, "cookie_string"):
            try:
                raw_cookie = str(device.cookie_string() or "")
            except Exception:
                raw_cookie = ""
        payload = dict(raw)
        payload["platform"] = plat
        if raw_cookie:
            payload["raw_cookie_header"] = raw_cookie
            payload.setdefault("_raw_cookies", raw_cookie)
        bundle = cls.from_dict(payload)
        claimed = set(_BUNDLE_DEVICE_FIELDS) | set(_BUNDLE_ALIAS_DEVICE_KEYS)
        claimed.add("dpi")
        bundle.device_state = {
            k: v
            for k, v in raw.items()
            if (k not in claimed or k in _STATE_DEVICE_KEYS) and k not in ("cookies", "extra_info")
        }
        raw_region = str(raw.get("region") or "").upper()
        if raw_region and raw_region != bundle.region:
            bundle.device_state["region"] = raw_region
        return bundle

    @classmethod
    def from_file(cls, path: str | Path, *, platform: str | None = None) -> "SessionBundle":
        from .session_exchange import load_session

        return load_session(path, platform=platform)

    @classmethod
    def from_any(cls, source: Any) -> "SessionBundle":
        if isinstance(source, SessionBundle):
            return source
        if isinstance(source, Mapping):
            from .session_exchange import import_session

            return import_session(source)
        if isinstance(source, Path):
            return cls.from_file(source)
        if isinstance(source, str):
            candidate = source.strip()
            try:
                exists = candidate and "\n" not in candidate and Path(candidate).expanduser().is_file()
            except OSError:
                exists = False
            if exists:
                return cls.from_file(candidate)
            if "=" in candidate and "\n" not in candidate:
                return cls.from_cookies(candidate)
            from .session_exchange import import_session

            return import_session(candidate)
        raise TypeError(f"Unsupported session source type: {type(source).__name__}")

    @property
    def dyn_version(self) -> int | None:
        """MSSDK selector ``k`` (1..8) from ``mssdk['dyn_version']`` when set."""
        if isinstance(self.mssdk, Mapping):
            value = self.mssdk.get("dyn_version")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return int(value)
        return None

    def cookie_header(self) -> str:
        if self.cookies:
            return "; ".join(f"{k}={v}" for k, v in self.cookies.items() if v)
        return self.raw_cookie_header

    def apply_to(self, device: Any, *, preserve_build: bool = False) -> Any:
        """Apply identifiers, region/IDC, cookies, guard tokens, and dump overrides."""
        norm_idc = self.store_idc.strip().lower() if self.store_idc else ""
        if self.device_id:
            device.device_id = self.device_id
        if self.install_id:
            device.install_id = self.install_id
            device.iid = self.install_id
        if norm_idc and hasattr(device, "store_idc"):
            device.store_idc = norm_idc
        if self.region:
            device.store_country_code = self.store_country_code.upper() if self.store_country_code else self.region.upper()
            device.region = self.region.upper()
        if self.store_country_code and hasattr(device, "store_country_code"):
            device.store_country_code = self.store_country_code.upper()
        # Session cookie fields mirrored as scalars (cookies below are authoritative
        # when present; this also supports bundles built from flat scalar fields).
        for attr in (
            "user_id", "session_id", "sid_tt", "uid_tt", "multi_sids", "ttreq",
            "odin_tt", "d_ticket", "cmpl_token", "sid_guard", "buyer_token",
            "passport_csrf_token", "passport_csrf_token_default",
            "tt_session_tlb_tag", "ttwid", "sid_ucp_v1", "ssid_ucp_v1",
        ):
            value = getattr(self, attr, "")
            if value and hasattr(device, attr):
                setattr(device, attr, str(value))
        if self.ms_token and hasattr(device, "msToken"):
            device.msToken = self.ms_token
        header = self.raw_cookie_header or self.cookie_header()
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
            # _apply_region_defaults(force=True) resets store_idc to the region
            # default (maliva for PL/DE/GB); restore the bundle's explicit IDC
            # (e.g. no1a for EU 48.x devices) so round-trips stay lossless.
            if norm_idc and hasattr(device, "store_idc"):
                device.store_idc = norm_idc
        elif norm_idc and hasattr(device, "store_idc"):
            device.store_idc = norm_idc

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
        if not preserve_build:
            if self.app_version:
                device.app_version = self.app_version
                if getattr(device, "device_platform", "") == "iphone":
                    from ..profiles.ios import get_ios_build

                    ios_build = get_ios_build(self.app_version)
                    if not self.version_code:
                        device.version_code = self.app_version
                    if not self.build_number and hasattr(device, "build_number"):
                        device.build_number = ios_build.build_number
                    if not self.manifest_version_code and hasattr(device, "manifest_version_code"):
                        device.manifest_version_code = self.build_number or ios_build.build_number
            if self.build_number and hasattr(device, "build_number"):
                device.build_number = self.build_number
                if getattr(device, "device_platform", "") == "iphone":
                    device.manifest_version_code = self.manifest_version_code or self.build_number
        if self.user_agent and hasattr(device, "custom_user_agent"):
            stale_build_ua = (
                preserve_build
                and bool(self.app_version)
                and self.app_version != getattr(device, "app_version", "")
                and f"TikTok {self.app_version} " in self.user_agent
            )
            if not stale_build_ua:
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

        # Build descriptors captured from the device dump (lossless restart).
        skip_build_attrs = (
            frozenset({"version_code", "manifest_version_code", "os_api"})
            if preserve_build
            else frozenset()
        )
        for attr in (
            "version_code", "manifest_version_code", "channel", "os_api",
            "device_brand", "idfa", "clientudid", "carrier", "opti_ut",
            "bd_client_key", "mssdk_seed", "build_id", "rom", "rom_version",
            "cpu_abi", "cpu_abilist", "soc", "google_aid",
        ):
            if attr in skip_build_attrs:
                continue
            value = getattr(self, attr, "")
            if value not in (None, "") and hasattr(device, attr):
                setattr(device, attr, str(value))
        if self.last_install_time and hasattr(device, "last_install_time"):
            device.last_install_time = int(self.last_install_time)
        if self.timezone_offset not in (None, ""):
            current = getattr(device, "timezone_offset", "")
            if isinstance(current, int):
                try:
                    device.timezone_offset = int(float(self.timezone_offset))
                except (TypeError, ValueError):
                    pass
            else:
                device.timezone_offset = str(self.timezone_offset)

        # Signing / telemetry state (MSSDK f-tokens + dyn_version, record counters,
        # domain selection, hardware/system/network profiles, raw extra_info).
        from .telemetry import (
            DomainSelection,
            HardwareProfile,
            MSSDKState,
            NetworkProfile,
            SessionRecord,
            SystemProfile,
        )

        for attr, cls_obj in (
            ("mssdk", MSSDKState),
            ("record", SessionRecord),
            ("domain_selection", DomainSelection),
            ("hardware_info", HardwareProfile),
            ("system_info", SystemProfile),
            ("network_info", NetworkProfile),
        ):
            value = getattr(self, attr, None)
            if isinstance(value, Mapping) and hasattr(device, attr):
                setattr(device, attr, cls_obj.from_dict(dict(value)))
        if norm_idc and not isinstance(self.domain_selection, Mapping) and hasattr(device, "domain_selection"):
            device.domain_selection = DomainSelection.for_idc(norm_idc)
        if self.extra_info and hasattr(device, "extra_info"):
            device.extra_info = dict(self.extra_info)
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

            override_build = bool(build) and (not self.app_version or build != self.app_version)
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
                store_country_code=self.store_country_code or reg,
                store_idc=self.store_idc,
            )
            device = self.apply_to(device, preserve_build=override_build)
            return self._restore_device_state(
                device,
                IOSDevice,
                exclude_keys=(
                    "app_version", "version_code", "build_number",
                    "manifest_version_code", "os_api", "custom_user_agent",
                )
                if override_build
                else (),
            )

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
            store_country_code=self.store_country_code or reg,
            store_idc=self.store_idc,
        )
        device = self.apply_to(device)
        return self._restore_device_state(device, Device)

    def _restore_device_state(
        self,
        device: Any,
        device_cls: Any,
        *,
        exclude_keys: tuple[str, ...] = (),
    ) -> Any:
        """Re-apply raw device fields not covered by explicit bundle fields."""
        fields = getattr(device_cls, "__dataclass_fields__", {})
        excluded = frozenset(exclude_keys) | frozenset(
            ("mssdk", "record", "domain_selection", "hardware_info", "system_info", "network_info")
        )
        state = {
            k: v
            for k, v in (self.device_state or {}).items()
            if k in fields and k not in excluded
        }
        if not state:
            return device
        merged = {**device.to_dict(), **state}
        try:
            return device_cls.from_dict(merged)
        except Exception:
            return device
