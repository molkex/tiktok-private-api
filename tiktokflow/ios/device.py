"""iOS device identity: device_id, install_id, openudid, fingerprint params.

Mirrors tiktokflow/android/device.py field-for-field so the same signing
pipeline (tiktokflow/android/signing.py X-Gorgon/X-Argus/X-Ladon, guard.py
device-guard/ticket-guard) can sign it unmodified — those algorithms only
care about the field values, not which OS they describe.

Key differences from Device: device_platform=iphone, os=iOS, channel=App
Store, iPhone device_type strings (iPhoneNN,M model identifiers), no
os_api/host_abi (Android-only concepts), and the iOS Cronet user-agent
format ("iPhone OS X.Y" instead of "Android X")."""
from __future__ import annotations

import json
import random
import time
import uuid
from dataclasses import dataclass, asdict
from typing import Any

from ..core.constants import (
    API_BASE,
    API_HOST,
    DEVICE_REGISTER_URL,
    SEARCH_BASE,
    SEARCH_HOST,
    TIKTOK_AID,
    TIKTOK_APP_NAME,
    YCRU_BASE,
    YCRU_HOST,
)
from ..core.region import resolve_region
from ..core.session import extract_guard_fields, merge_raw_cookies, unwrap_ts_sign
from ..core.telemetry import (
    DomainSelection,
    HardwareProfile,
    MSSDKState,
    NetworkProfile,
    SessionRecord,
    SystemProfile,
)
from ..profiles.ios import (
    DEFAULT_RANDOM_IPHONE_MODELS,
    IOS_APP_VERSION,
    IOS_BUILD_NUMBER,
    IPHONE_MODELS,
    OS_VERSIONS,
    build_ios_telemetry,
    get_ios_build,
    resolve_ios_os_api,
    resolve_iphone_hardware,
)

TIKTOK_CHANNEL = "App Store"

# Exact key order of the wire ``x-common-params-v2`` header captured on iOS
# 48.3.0 writes (W72/W69). Same 28 common values as the ``search_stream``
# variant (no openudid/cdid/idfv/idfa), but in TTNet's wire order.
IOS_483_COMMON_V2_ORDER = (
    "residence", "device_id", "os_version", "iid", "app_name", "locale",
    "sys_region", "channel", "op_region", "os_api", "device_platform",
    "tz_offset", "app_language", "carrier_region", "build_number", "aid",
    "mcc_mnc", "uoo", "content_language", "current_region", "app_version",
    "ac", "language", "version_code", "account_region", "screen_width",
    "device_type", "tz_name",
)


def _random_hex(length: int) -> str:
    return "".join(random.choices("0123456789abcdef", k=length))


def _random_digits(length: int) -> str:
    return "".join(random.choices("0123456789", k=length))


@dataclass
class IOSDevice:
    device_id: str = ""
    install_id: str = ""
    iid: str = ""
    openudid: str = ""
    cdid: str = ""
    clientudid: str = ""
    idfv: str = ""
    idfa: str = "00000000-0000-0000-0000-000000000000"
    device_type: str = ""
    device_brand: str = "Apple"
    device_platform: str = "iphone"
    os_version: str = ""
    os_api: str = ""  # iOS API tier (derived from os_version when unset)
    app_version: str = IOS_APP_VERSION
    version_code: str = ""
    build_number: str = ""
    manifest_version_code: str = ""
    channel: str = TIKTOK_CHANNEL
    resolution: str = ""
    dpi: int = 460
    language: str = ""
    content_language: str = ""
    region: str = ""
    sys_region: str = ""
    op_region: str = ""
    residence: str = ""
    current_region: str = ""
    locale: str = ""
    timezone_name: str = ""
    timezone_offset: str = ""
    carrier: str = ""
    carrier_region: str = ""
    mcc_mnc: str = ""
    session_id: str = ""
    sid_tt: str = ""
    uid_tt: str = ""
    multi_sids: str = ""
    token: str = ""
    user_id: str = ""
    device_token: str = ""
    ttreq: str = ""
    odin_tt: str = ""
    msToken: str = ""
    d_ticket: str = ""
    cmpl_token: str = ""
    sid_guard: str = ""
    store_country_code: str = ""
    store_country_sign: str = ""
    store_idc: str = ""
    pns_region: str = ""
    buyer_token: str = ""
    passport_csrf_token: str = ""
    passport_csrf_token_default: str = ""
    tt_session_tlb_tag: str = ""
    dtoken_sign: str = ""
    ts_sign: str = ""
    guard_priv_d: str = ""
    opti_ut: str = ""
    custom_user_agent: str = ""
    hardware_info: HardwareProfile | None = None
    system_info: SystemProfile | None = None
    network_info: NetworkProfile | None = None
    mssdk: MSSDKState | None = None
    record: SessionRecord | None = None
    domain_selection: DomainSelection | None = None
    _raw_cookies: str = ""

    @property
    def dyn_version(self) -> int | None:
        """MSSDK selector k (1..8) forwarded to the signer (Android-only use)."""
        mssdk = self.mssdk
        val = mssdk.get("dyn_version") if isinstance(mssdk, dict) else getattr(mssdk, "dyn_version", None)
        if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= 8):
            return None
        return val

    def set_dyn_version(self, k: int | None) -> None:
        """Set MSSDK selector k (1..8) or clear it with None.

        Only meaningful for Android 48.x signing; the iOS signer ignores it.
        """
        if k is not None and (isinstance(k, bool) or not isinstance(k, int) or not (1 <= k <= 8)):
            raise ValueError(f"dyn_version must be an int in [1, 8] or None, got {k!r}")
        if self.mssdk is None:
            self.mssdk = MSSDKState()
        if isinstance(self.mssdk, dict):
            if k is None:
                self.mssdk.pop("dyn_version", None)
            else:
                self.mssdk["dyn_version"] = k
        else:
            self.mssdk.set_dyn_version(k)

    def _sync_network_info(self) -> None:
        if self.network_info is not None:
            self.network_info.carrier = self.carrier
            self.network_info.carrier_region = self.carrier_region
            self.network_info.mcc_mnc = self.mcc_mnc
            self.network_info.carrier_region_v2 = (
                self.mcc_mnc[:3] if len(self.mcc_mnc) >= 3 else ""
            )

    def _apply_region_defaults(self, *, force: bool = False) -> None:
        prof = resolve_region(self.region)
        if force or not self.language:
            self.language = prof.language
        if force or not self.locale:
            self.locale = prof.locale
        if force or not self.timezone_name:
            self.timezone_name = prof.tz_name
        if force or not self.timezone_offset:
            self.timezone_offset = prof.tz_offset
        if force or not self.carrier_region:
            self.carrier_region = prof.code
        if force or not self.carrier:
            self.carrier = prof.carrier
        if force or not self.mcc_mnc:
            self.mcc_mnc = prof.mcc_mnc
        if force or not self.store_idc:
            self.store_idc = prof.default_idc
        self._sync_network_info()

    def __post_init__(self):
        self._os_api_explicit = bool(self.os_api)
        self._carrier_region_explicit = bool(self.carrier_region)
        self._mcc_mnc_explicit = bool(self.mcc_mnc)
        self._registered = bool(self.device_token)
        if not self.device_id:
            self.device_id = _random_digits(19)
        if not self.install_id:
            self.install_id = _random_digits(19)
        if not self.iid:
            self.iid = self.install_id
        if not self.openudid:
            self.openudid = _random_hex(40)
        if not self.cdid:
            self.cdid = str(uuid.uuid4()).upper()
        if not self.clientudid:
            self.clientudid = str(uuid.uuid4()).upper()
        if not self.idfv:
            self.idfv = str(uuid.uuid4()).upper()
        build = get_ios_build(self.app_version)
        if not self.version_code:
            self.version_code = self.app_version
        if not self.build_number:
            self.build_number = build.build_number
        if not self.manifest_version_code:
            self.manifest_version_code = self.build_number or IOS_BUILD_NUMBER
        if not self.device_type:
            self.device_type = random.choice(DEFAULT_RANDOM_IPHONE_MODELS)
        if not self.os_version:
            self.os_version = random.choice(OS_VERSIONS)
        if not self.os_api:
            self.os_api = resolve_ios_os_api(self.os_version, build.os_api or "18")
        if not self.resolution:
            res, dpi = resolve_iphone_hardware(self.device_type)
            self.resolution = res
            if self.dpi == 460:  # only fill in if left at the dataclass default
                self.dpi = dpi
        if not self.region and self.store_country_code:
            self.region = self.store_country_code.upper()
        elif self.region:
            self.region = self.region.upper()
        if not self.store_country_code and self.region:
            self.store_country_code = self.region
        elif self.store_country_code:
            self.store_country_code = self.store_country_code.upper()
        if self.region:
            self._apply_region_defaults(force=False)

        if isinstance(self.hardware_info, dict):
            self.hardware_info = HardwareProfile.from_dict(self.hardware_info)
        if isinstance(self.system_info, dict):
            self.system_info = SystemProfile.from_dict(self.system_info)
        if isinstance(self.network_info, dict):
            self.network_info = NetworkProfile.from_dict(self.network_info)
        if isinstance(self.mssdk, dict):
            self.mssdk = MSSDKState.from_dict(self.mssdk)
        if isinstance(self.record, dict):
            self.record = SessionRecord.from_dict(self.record)
        if isinstance(self.domain_selection, dict):
            self.domain_selection = DomainSelection.from_dict(self.domain_selection)
        if self.domain_selection is None:
            idc = self.store_idc or (resolve_region(self.region).default_idc if self.region else "")
            self.domain_selection = DomainSelection.for_idc(idc)

        if any(x is None for x in (self.hardware_info, self.system_info, self.network_info, self.mssdk, self.record)):
            hw, sys_p, net_p, mssdk_p, rec_p = build_ios_telemetry(
                self.device_type,
                self.os_version,
                region=self.region,
                carrier=self.carrier,
                mcc_mnc=self.mcc_mnc,
                app_version=self.app_version,
            )
            if self.hardware_info is None:
                self.hardware_info = hw
            if self.system_info is None:
                self.system_info = sys_p
            if self.network_info is None:
                self.network_info = net_p
            if self.mssdk is None:
                self.mssdk = mssdk_p
            if self.record is None:
                self.record = rec_p
        self._sync_network_info()

    def set_network_region(self, region_code: str) -> None:
        """Align geo/PNS fields with the current proxy egress country.

        TikTok gates publish on ``residence``/``current_region``/``sys_region``
        and the ``rpc-persist-pns-region-*`` headers of the *current* network
        session, not on the store country. After switching egress to a non-RU
        proxy call this (e.g. ``dev.set_network_region("PL")``); the genuine
        device does the same after a cold restart under the new network.
        """
        code = (region_code or "").strip().upper()
        if not code:
            return
        prof = resolve_region(code)
        self.residence = code
        self.current_region = code
        self.sys_region = code
        self.pns_region = prof.pns_region

    def set_hardware(
        self,
        *,
        device_type: str = "",
        os_version: str = "",
        resolution: str = "",
        dpi: int | None = None,
        os_api: str = "",
    ) -> None:
        """Update hardware identity and sync resolution/dpi for the iPhone model."""
        if device_type:
            self.device_type = device_type
            default_res, default_dpi = resolve_iphone_hardware(device_type)
            self.resolution = resolution or default_res
            self.dpi = dpi if dpi is not None else default_dpi
        else:
            if resolution:
                self.resolution = resolution
            if dpi is not None:
                self.dpi = dpi
        if os_version:
            self.os_version = os_version
            if not os_api and not getattr(self, "_os_api_explicit", False):
                build = get_ios_build(self.app_version)
                self.os_api = resolve_ios_os_api(os_version, build.os_api or "18")
        if os_api:
            self.os_api = os_api
            self._os_api_explicit = True
        hw, sys_p, _, _, _ = build_ios_telemetry(
            self.device_type,
            self.os_version,
            region=self.region,
            carrier=self.carrier,
            mcc_mnc=self.mcc_mnc,
            app_version=self.app_version,
        )
        self.hardware_info = hw
        self.system_info = sys_p

    @property
    def ua_locale(self) -> str:
        loc_region = self.sys_region or self.region
        if self.language and loc_region:
            return f"{self.language}_{loc_region}"
        return self.language or self.locale or loc_region

    @property
    def store_region(self) -> str:
        return (self.store_country_code or self.region or "").lower()

    @property
    def screen_width(self) -> int:
        hw = self.hardware_info
        return int(hw.logical_width) if hw and hw.logical_width else 0

    @property
    def screen_height(self) -> int:
        hw = self.hardware_info
        return int(hw.logical_height) if hw and hw.logical_height else 0

    @property
    def user_agent(self) -> str:
        if self.custom_user_agent:
            return self.custom_user_agent
        return (
            f"TikTok {self.app_version} rv:{self.build_number} "
            f"(iPhone; iOS {self.os_version}; {self.ua_locale}) Cronet"
        )

    def cookie_string(self) -> str:
        if self._raw_cookies:
            return self._raw_cookies
        parts = [f"install_id={self.install_id}"]
        if self.ttreq:
            parts.append(f"ttreq={self.ttreq}")
        if self.odin_tt:
            parts.append(f"odin_tt={self.odin_tt}")
        if self.d_ticket:
            parts.append(f"d_ticket={self.d_ticket}")
        if self.session_id:
            parts.append(f"sessionid={self.session_id}")
            parts.append(f"sessionid_ss={self.session_id}")
        if self.sid_tt:
            parts.append(f"sid_tt={self.sid_tt}")
        if self.sid_guard:
            parts.append(f"sid_guard={self.sid_guard}")
        if self.uid_tt:
            parts.append(f"uid_tt={self.uid_tt}")
            parts.append(f"uid_tt_ss={self.uid_tt}")
        if self.multi_sids:
            parts.append(f"multi_sids={self.multi_sids}")
        if self.cmpl_token:
            parts.append(f"cmpl_token={self.cmpl_token}")
        if self.msToken:
            parts.append(f"msToken={self.msToken}")
        if self.buyer_token:
            parts.append(f"BUYER_TOKEN={self.buyer_token}")
        if self.passport_csrf_token:
            parts.append(f"passport_csrf_token={self.passport_csrf_token}")
        if self.passport_csrf_token_default:
            parts.append(f"passport_csrf_token_default={self.passport_csrf_token_default}")
        if self.tt_session_tlb_tag:
            parts.append(f"tt_session_tlb_tag={self.tt_session_tlb_tag}")
        idc = self.store_idc or (resolve_region(self.region).default_idc if self.region else "")
        region_src = "uid" if self.is_authenticated else "did"
        if self.store_country_code:
            parts.append(f"store-country-code={self.store_country_code.lower()}")
            parts.append(f"store-country-code-src={region_src}")
        if self.store_country_sign:
            parts.append(f"store-country-sign={self.store_country_sign}")
        if idc:
            parts.append(f"store-idc={idc}")
            parts.append(f"tt-target-idc={idc}")
        return "; ".join(parts)

    @property
    def is_authenticated(self) -> bool:
        return bool(self.session_id)

    @property
    def uses_live_483_wire(self) -> bool:
        """True for the live-captured iOS 48.3.0 wire shape."""
        return str(self.app_version or "") == "48.3.0"

    def update_session(
        self,
        response_data: dict[str, Any] | None = None,
        cookies: dict[str, str] | None = None,
    ) -> None:
        """Update session fields from login response body and Set-Cookie values."""
        if cookies:
            if cookies.get("sessionid"):
                self.session_id = cookies["sessionid"]
            if cookies.get("sid_tt"):
                self.sid_tt = cookies["sid_tt"]
            if cookies.get("uid_tt"):
                self.uid_tt = cookies["uid_tt"]
            if cookies.get("multi_sids"):
                self.multi_sids = cookies["multi_sids"]
            if cookies.get("msToken"):
                self.msToken = cookies["msToken"]
            if cookies.get("ttreq"):
                self.ttreq = cookies["ttreq"]
            if cookies.get("odin_tt"):
                self.odin_tt = cookies["odin_tt"]
            if cookies.get("d_ticket"):
                self.d_ticket = cookies["d_ticket"]
            if cookies.get("cmpl_token"):
                self.cmpl_token = cookies["cmpl_token"]
            if cookies.get("sid_guard"):
                self.sid_guard = cookies["sid_guard"]
            if cookies.get("BUYER_TOKEN"):
                self.buyer_token = cookies["BUYER_TOKEN"]
            if cookies.get("passport_csrf_token"):
                self.passport_csrf_token = cookies["passport_csrf_token"]
            if cookies.get("passport_csrf_token_default"):
                self.passport_csrf_token_default = cookies["passport_csrf_token_default"]
            if cookies.get("tt_session_tlb_tag"):
                self.tt_session_tlb_tag = cookies["tt_session_tlb_tag"]
            idc = cookies.get("store-idc") or cookies.get("tt-target-idc")
            if idc:
                self.store_idc = idc.lower()
            cc_sign = cookies.get("store-country-sign")
            if cc_sign:
                self.store_country_sign = cc_sign
            cc = cookies.get("store-country-code")
            if cc:
                cc_up = cc.upper()
                self.store_country_code = cc_up
                if self.region != cc_up:
                    self.region = cc_up
                    self._apply_region_defaults(force=True)
            if self._raw_cookies:
                self._raw_cookies = merge_raw_cookies(self._raw_cookies, cookies)
        if response_data:
            if not self.session_id and response_data.get("session_key"):
                self.session_id = response_data["session_key"]
            if response_data.get("user_id"):
                self.user_id = str(response_data["user_id"])
            if response_data.get("user_id_str"):
                self.user_id = response_data["user_id_str"]
            if response_data.get("token"):
                self.token = response_data["token"]

    def common_params(self, *, variant: str = "") -> dict[str, str]:
        if self.uses_live_483_wire:
            return self._common_params_483(variant=variant)
        now = time.time()
        ts_ms = str(int(now * 1000))
        ts_s = str(int(now))
        build = get_ios_build(self.app_version)
        if "x" in self.resolution:
            screen_width = self.resolution.split("x")[0]
        elif "*" in self.resolution:
            screen_width = self.resolution.split("*")[0]
        else:
            screen_width = "1179"
        params = {
            "device_platform": "iphone",
            "os": "iOS",
            "os_version": self.os_version,
            "os_api": self.os_api or "18",
            "ssmix": "a",
            "_rticket": ts_ms,
            "cdid": self.cdid,
            "channel": self.channel,
            "aid": TIKTOK_AID,
            "app_name": TIKTOK_APP_NAME,
            "app_version": self.app_version,
            "version_code": self.version_code or self.app_version,
            "build_number": self.build_number or IOS_BUILD_NUMBER,
            "resolution": self.resolution,
            "screen_width": screen_width,
            "dpi": str(self.dpi),
            "device_type": self.device_type,
            "device_brand": self.device_brand,
            "language": self.language,
            "app_language": self.language,
            "content_language": self.language,
            "locale": self.locale,
            "ac": "WIFI",
            "is_pad": "0",
            "app_type": "normal",
            "residence": self.residence or self.region,
            "sys_region": self.sys_region or self.region,
            "op_region": self.op_region or self.region,
            "current_region": self.current_region or self.region,
            "region": self.region,
            "account_region": self.store_country_code.lower(),
            "carrier_region": self.carrier_region,
            "carrier_region1": self.carrier_region,
            "mcc_mnc": self.mcc_mnc,
            "tz_name": self.timezone_name,
            "tz_offset": self.timezone_offset,
            "uoo": "1",
            "ts": ts_s,
            "device_id": self.device_id,
            "iid": self.iid,
            "openudid": self.openudid,
            "idfa": self.idfa,
            "idfv": self.idfv,
            **(
                {"last_install_time": str(self.system_info.last_install_time)}
                if self.system_info and self.system_info.last_install_time
                else {}
            ),
        }
        if build.cronet_version:
            params["cronet_version"] = build.cronet_version
        if build.ttnet_version:
            params["ttnet_version"] = build.ttnet_version
        return params

    def _common_params_483(self, *, variant: str = "") -> dict[str, str]:
        """Exact 32-key live iOS 48.3.0 common block (28 on search stream)."""
        if "x" in self.resolution:
            screen_width = self.resolution.split("x")[0]
        elif "*" in self.resolution:
            screen_width = self.resolution.split("*")[0]
        else:
            screen_width = "1179"
        prof = resolve_region(self.region)
        content_language = self.content_language or prof.content_language or self.language
        params = {
            "version_code": self.version_code or self.app_version,
            "language": self.language,
            "app_name": TIKTOK_APP_NAME,
            "app_version": self.app_version,
            "op_region": self.op_region or self.region,
            "carrier_region": (
                self.carrier_region
                if getattr(self, "_carrier_region_explicit", bool(self.carrier_region))
                else ""
            ),
            "residence": self.residence or self.region,
            "channel": self.channel,
            "mcc_mnc": (
                self.mcc_mnc
                if getattr(self, "_mcc_mnc_explicit", bool(self.mcc_mnc))
                else ""
            ),
            "tz_offset": self.timezone_offset,
            "device_id": self.device_id,
            "account_region": (self.store_country_code or self.region).lower(),
            "sys_region": self.sys_region or self.region,
            "aid": TIKTOK_AID,
            "locale": self.locale,
            "screen_width": screen_width,
            "uoo": "1",
            "openudid": self.openudid,
            "cdid": self.cdid,
            "os_api": self.os_api or "18",
            "idfv": self.idfv,
            "ac": "WIFI",
            "os_version": self.os_version,
            "app_language": self.language,
            "content_language": content_language,
            "tz_name": self.timezone_name,
            "current_region": self.current_region or self.region,
            "device_platform": "iphone",
            "build_number": self.build_number or IOS_BUILD_NUMBER,
            "device_type": self.device_type,
            "iid": self.iid,
            "idfa": self.idfa,
        }
        if variant == "search_stream":
            for key in ("openudid", "cdid", "idfv", "idfa"):
                params.pop(key, None)
        return params

    def common_params_v2(self) -> str:
        """Wire-order ``x-common-params-v2`` string for iOS 48.3.0 writes.

        Matches the captured 469-byte header: 28 keys, values URL-encoded
        with ``%20`` for spaces, literal commas (``content_language=ru,uk``)
        and literal slashes (``tz_name=Europe/Moscow``).
        """
        from urllib.parse import quote

        raw = self._common_params_483(variant="search_stream")
        parts: list[str] = []
        for key in IOS_483_COMMON_V2_ORDER:
            value = str(raw.get(key, ""))
            encoded = quote(value, safe=",/")
            parts.append(f"{key}={encoded}")
        return "&".join(parts)

    def headers(self, *, method: str = "GET") -> dict[str, str]:
        if self.uses_live_483_wire:
            return self._headers_483(method=method)
        ts_ms = str(int(time.time() * 1000))
        build = get_ios_build(self.app_version)
        prof = resolve_region(self.region)
        hdrs = {
            "User-Agent": self.user_agent,
            "Accept-Encoding": "gzip, deflate, br",
            "X-SS-REQ-TICKET": ts_ms,
            "x-ss-dp": TIKTOK_AID,
            "x-bd-kmsv": "0",
            "x-tt-pba-encode": build.pba_encode,
            "x-vc-bdturing-sdk-version": build.bdturing_sdk_version,
            "oec-cs-sdk-version": build.oec_cs_sdk_version,
            "oec-vc-sdk-version": build.oec_vc_sdk_version,
            "passport-sdk-version": build.passport_sdk_version,
            "sdk-version": "2",
            "pns-att-enable": "0",
            "x-tt-request-tag": "n=0;s=0",
            "rpc-persist-pyxis-policy-v-tnc": "1",
        }
        if self.store_country_code:
            hdrs["x-tt-store-region"] = self.store_country_code.lower()
            hdrs["x-tt-store-region-src"] = "uid" if self.is_authenticated else "did"
        if self.is_authenticated:
            hdrs["x-tt-dm-status"] = "login=1;ct=1;rt=0"
        if method == "POST":
            hdrs["content-type"] = "application/x-www-form-urlencoded"

        pns_region = self.pns_region or prof.pns_region
        if pns_region:
            hdrs["rpc-persist-pns-region-1"] = pns_region
            hdrs["rpc-persist-pns-region-2"] = pns_region
            hdrs["rpc-persist-pns-region-3"] = pns_region

        trace_hex = _random_hex(32)
        hdrs["x-tt-trace-id"] = f"00-{trace_hex}-{trace_hex[:16]}-01"

        if self.token:
            hdrs["x-tt-token"] = self.token

        cookie = self.cookie_string()
        if cookie:
            hdrs["Cookie"] = cookie
        return hdrs

    def _headers_483(self, *, method: str = "GET") -> dict[str, str]:
        """Live-captured iOS 48.3.0 signed-request header set."""
        ts_ms = str(int(time.time() * 1000))
        build = get_ios_build(self.app_version)
        prof = resolve_region(self.region)
        hdrs = {
            "User-Agent": self.user_agent,
            "x-tt-pba-encode": build.pba_encode,
            "x-vc-bdturing-sdk-version": build.bdturing_sdk_version,
            "oec-cs-sdk-version": build.oec_cs_sdk_version,
            "oec-vc-sdk-version": build.oec_vc_sdk_version,
            "passport-sdk-version": build.passport_sdk_version,
            "sdk-version": "2",
            "tt-request-time": ts_ms,
            "pns-att-enable": "",
            "x-tt-request-tag": "n=0",
            "x-ttnet-request-api-type": "request_api_type_json",
            "x-metasec-event-source": "native",
            "x-metasec-tspk-original-url": "",
            "x-metasec-tspk-task-id": str(random.randint(100000, 999999999)),
            "x-metasec-tspk-non-native": "1",
        }
        if method == "POST":
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        pns_region = self.pns_region or prof.pns_region
        if pns_region:
            hdrs["rpc-persist-pns-region-1"] = pns_region
            hdrs["rpc-persist-pns-region-2"] = pns_region
            hdrs["rpc-persist-pns-region-3"] = pns_region
        if self.opti_ut:
            hdrs["x-opti-ut"] = self.opti_ut
        if self.token:
            hdrs["x-tt-token"] = self.token
        cookie = self.cookie_string()
        if cookie:
            hdrs["Cookie"] = cookie
            hdrs["X-SS-Cookie"] = cookie
        return hdrs

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        # Preserve whether carrier_region/mcc_mnc were caller-supplied vs
        # auto-filled by _apply_region_defaults, so a save/load round-trip
        # keeps the iOS 48.3.0 common block byte-identical (blank by default).
        data["_carrier_region_explicit"] = bool(
            getattr(self, "_carrier_region_explicit", bool(self.carrier_region))
        )
        data["_mcc_mnc_explicit"] = bool(
            getattr(self, "_mcc_mnc_explicit", bool(self.mcc_mnc))
        )
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "IOSDevice":
        kwargs = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        extra = data.get("extra_info")
        extra_info = extra if isinstance(extra, dict) else {}
        raw_cookies_field = data.get("cookies")
        cookie_map: dict[str, str] = {}
        if isinstance(raw_cookies_field, dict):
            cookie_map = {
                str(k): str(v)
                for k, v in raw_cookies_field.items()
                if v is not None and str(v) != ""
            }
        if not kwargs.get("_raw_cookies"):
            for candidate in (
                data.get("raw_cookie_header"),
                data.get("cookie_string"),
                raw_cookies_field if isinstance(raw_cookies_field, str) else "",
            ):
                if isinstance(candidate, str) and candidate.strip():
                    kwargs["_raw_cookies"] = candidate.strip()
                    break
        raw_cookie_pairs: dict[str, str] = {}
        if isinstance(kwargs.get("_raw_cookies"), str) and kwargs["_raw_cookies"]:
            for _part in kwargs["_raw_cookies"].split(";"):
                _k, _, _v = _part.strip().partition("=")
                if _k.strip():
                    raw_cookie_pairs[_k.strip()] = _v.strip()
        # If only a cookie dict was supplied, preserve it as the raw header so
        # cookie_string() does not drop fields the dataclass has no attribute
        # for (store-country-code-src, tt_ticket_guard_has_set_public_key, …).
        if not kwargs.get("_raw_cookies") and cookie_map:
            kwargs["_raw_cookies"] = "; ".join(
                f"{k}={v}" for k, v in cookie_map.items() if v
            )
            raw_cookie_pairs = dict(cookie_map)
        cookie_ci = {str(k).lower(): v for k, v in cookie_map.items()}
        raw_ci = {str(k).lower(): v for k, v in raw_cookie_pairs.items()}

        def _cookie(name: str) -> str:
            return str(cookie_ci.get(name.lower()) or raw_ci.get(name.lower()) or "").strip()

        def _from_extra(*names: str) -> str:
            for name in names:
                val = extra_info.get(name)
                if val not in (None, ""):
                    return str(val).strip()
            return ""

        # Session cookies hydrate the dataclass' auth/guard fields. Without this
        # a phone export loaded via IOSDevice.from_dict() has session_id="" so
        # is_authenticated is False and x-tt-store-region-src falls back to
        # "did" instead of the genuine "uid" on iOS 48.3.0 writes.
        for cookie_name, field_name in (
            ("sessionid", "session_id"),
            ("sessionid_ss", "session_id"),
            ("sid_tt", "sid_tt"),
            ("uid_tt", "uid_tt"),
            ("multi_sids", "multi_sids"),
            ("ttreq", "ttreq"),
            ("odin_tt", "odin_tt"),
            ("msToken", "msToken"),
            ("d_ticket", "d_ticket"),
            ("cmpl_token", "cmpl_token"),
            ("sid_guard", "sid_guard"),
            ("BUYER_TOKEN", "buyer_token"),
            ("passport_csrf_token", "passport_csrf_token"),
            ("passport_csrf_token_default", "passport_csrf_token_default"),
            ("tt_session_tlb_tag", "tt_session_tlb_tag"),
            ("install_id", "install_id"),
        ):
            value = _cookie(cookie_name)
            if value and not kwargs.get(field_name):
                kwargs[field_name] = value

        # Store/account region is uid-bound (cookie store-country-code, else
        # extra_info.account_region), distinct from the network/export region.
        store_cc = _cookie("store-country-code")
        if not store_cc:
            store_cc = str(
                kwargs.get("store_country_code")
                or _from_extra("account_region", "store_country_code")
                or ""
            ).strip()
        if store_cc:
            kwargs["store_country_code"] = store_cc.upper()
        store_idc = _cookie("store-idc") or _cookie("tt-target-idc") or str(
            kwargs.get("store_idc") or _from_extra("store_idc") or ""
        ).strip()
        if store_idc:
            kwargs["store_idc"] = store_idc.lower()

        if not kwargs.get("store_country_sign"):
            sign = _cookie("store-country-sign") or _from_extra("store_country_sign")
            if sign:
                kwargs["store_country_sign"] = sign
        if isinstance(extra_info, dict):
            for field_name in (
                "sys_region", "op_region", "residence", "current_region",
                "content_language", "pns_region",
            ):
                if not kwargs.get(field_name) and extra_info.get(field_name):
                    kwargs[field_name] = str(extra_info[field_name]).strip()
            if not kwargs.get("language"):
                lang = _from_extra("language", "app_language")
                if lang:
                    kwargs["language"] = lang
            if not kwargs.get("locale"):
                loc = _from_extra("locale")
                if loc:
                    kwargs["locale"] = loc
        if not kwargs.get("timezone_name"):
            tz = str(
                data.get("tz_name")
                or data.get("timezone_name")
                or _from_extra("tz_name", "timezone_name")
                or ""
            ).strip()
            if tz:
                kwargs["timezone_name"] = tz
        if not kwargs.get("timezone_offset"):
            off = data.get("tz_offset")
            if off in (None, ""):
                off = extra_info.get("tz_offset")
            if off not in (None, ""):
                kwargs["timezone_offset"] = str(off).strip()
            elif kwargs.get("timezone_name"):
                from ..core.region import live_utc_offset_seconds

                kwargs["timezone_offset"] = live_utc_offset_seconds(
                    str(kwargs["timezone_name"]), fallback="0",
                )
        if not kwargs.get("custom_user_agent"):
            ua = data.get("custom_user_agent") or data.get("user_agent")
            if isinstance(ua, str) and ua.strip():
                kwargs["custom_user_agent"] = ua.strip()
        if not kwargs.get("pns_region"):
            pns = str(
                data.get("PNSRegionHeader")
                or data.get("pns_region_header")
                or _from_extra("pns_region", "PNSRegionHeader", "pns_region_header")
                or ""
            ).strip()
            if pns:
                kwargs["pns_region"] = pns
        guard_fields = extract_guard_fields(data)
        for field_name, value in guard_fields.items():
            if value and (field_name not in kwargs or not kwargs[field_name] or isinstance(kwargs[field_name], (bytes, bytearray))):
                kwargs[field_name] = value
        if kwargs.get("ts_sign"):
            kwargs["ts_sign"] = unwrap_ts_sign(kwargs["ts_sign"])
        if isinstance(kwargs.get("hardware_info"), dict):
            kwargs["hardware_info"] = HardwareProfile.from_dict(kwargs["hardware_info"])
        if isinstance(kwargs.get("system_info"), dict):
            kwargs["system_info"] = SystemProfile.from_dict(kwargs["system_info"])
        if isinstance(kwargs.get("network_info"), dict):
            kwargs["network_info"] = NetworkProfile.from_dict(kwargs["network_info"])
        if isinstance(kwargs.get("mssdk"), dict):
            kwargs["mssdk"] = MSSDKState.from_dict(kwargs["mssdk"])
        if isinstance(kwargs.get("record"), dict):
            kwargs["record"] = SessionRecord.from_dict(kwargs["record"])
        if isinstance(kwargs.get("domain_selection"), dict):
            kwargs["domain_selection"] = DomainSelection.from_dict(kwargs["domain_selection"])
        dev = cls(**kwargs)
        if "_carrier_region_explicit" in data:
            dev._carrier_region_explicit = bool(data["_carrier_region_explicit"])
        if "_mcc_mnc_explicit" in data:
            dev._mcc_mnc_explicit = bool(data["_mcc_mnc_explicit"])
        return dev

    def save(self, path: str) -> None:
        import os
        tmp = f"{path}.tmp"
        with open(tmp, "w") as f:
            json.dump(self.to_dict(), f, indent=2)
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str) -> "IOSDevice":
        with open(path) as f:
            return cls.from_dict(json.load(f))

    def load_session_env(self, path: str = "~/.secrets.env") -> None:
        """Load session credentials from env file.

        Tries TIKTOK_IOS_* keys first (a distinct iOS session/device can
        coexist with the Android one in the same secrets file), then falls
        back to the plain Android TIKTOK_*/TK_* keys."""
        import os
        path = os.path.expanduser(path)
        secrets: dict[str, str] = {}
        try:
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" not in line:
                        continue
                    k, _, v = line.partition("=")
                    k = k.strip()
                    if v.startswith("'") and v.endswith("'"):
                        v = v[1:-1]
                    secrets[k] = v
        except FileNotFoundError:
            return

        def pick(ios_key: str, android_key: str) -> str:
            return secrets.get(ios_key) or secrets.get(android_key) or ""

        # Whether a dedicated iOS session exists in this env file.
        _has_ios = bool(
            secrets.get("TIKTOK_IOS_COOKIE_STRING")
            or secrets.get("TIKTOK_IOS_SESSIONID")
        )
        # Bind to the iOS session's own device FIRST (a session is device-bound;
        # __post_init__ made a random device_id we must override). Do this before
        # any TK_*/Android fallback so it can't clobber the right device.
        if _has_ios:
            _did = secrets.get("TIKTOK_IOS_SAFEMODE_CACHE_DEVICE_ID") or secrets.get("TIKTOK_IOS_DEVICE_ID")
            if _did:
                self.device_id = _did
            if secrets.get("TIKTOK_IOS_INSTALL_ID"):
                self.install_id = secrets["TIKTOK_IOS_INSTALL_ID"]
                self.iid = self.install_id

        cookie = secrets.get("TIKTOK_IOS_COOKIE_STRING", "")
        if not cookie and secrets.get("TIKTOK_IOS_SESSIONID"):
            # Assemble from individual TIKTOK_IOS_* keys (ios_session_extract.py).
            _ck = {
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
                "BUYER_TOKEN": secrets.get("TIKTOK_IOS_BUYER_TOKEN"),
                "passport_csrf_token": secrets.get("TIKTOK_IOS_PASSPORT_CSRF_TOKEN"),
                "passport_csrf_token_default": secrets.get("TIKTOK_IOS_PASSPORT_CSRF_TOKEN_DEFAULT"),
                "tt_session_tlb_tag": secrets.get("TIKTOK_IOS_SESSION_TLB_TAG"),
            }
            cookie = "; ".join(f"{k}={v}" for k, v in _ck.items() if v)
        if not cookie:
            cookie = secrets.get("TIKTOK_COOKIE_STRING", "")  # Android fallback
        if cookie:
            self.import_cookies(cookie)
        if secrets.get("TIKTOK_IOS_CONTENT_LANGUAGE"):
            self.content_language = secrets["TIKTOK_IOS_CONTENT_LANGUAGE"]
        if secrets.get("TIKTOK_IOS_PNS_REGION"):
            self.pns_region = secrets["TIKTOK_IOS_PNS_REGION"]

        # For token/signing params, never fall back to Android TIKTOK_*/TK_* keys
        # when an iOS session is present — a stale Android X-Tt-Token would be
        # sent alongside the iOS session and trigger Login expired (code=8).
        def pick_tok(ios_key: str, android_key: str) -> str:
            if _has_ios:
                return secrets.get(ios_key) or ""
            return secrets.get(ios_key) or secrets.get(android_key) or ""

        # TIKTOK_IOS_GUARD_TICKET / _TS_SIGN = ticket-guard credentials extracted
        # from the iPhone (NSUserDefaults kTTAccountTokenGuard*). Signed with the
        # attested key (TIKTOK_IOS_GUARD_PRIV_D) they make writes get result:0.
        token = (
            secrets.get("TIKTOK_IOS_GUARD_XTT_TOKEN")
            or secrets.get("TIKTOK_IOS_GUARD_TICKET")
            or secrets.get("kTTAccountTokenGuardXTTToken")
            or secrets.get("kTTAccountTokenGuardTicket")
            or pick_tok("TIKTOK_IOS_X_TT_TOKEN", "TIKTOK_X_TT_TOKEN")
        )
        if token:
            self.token = token
        ts_sign = (
            secrets.get("TIKTOK_IOS_GUARD_TS_SIGN")
            or secrets.get("kTTAccountTokenGuardTsSign")
            or secrets.get("kTTAccountTokenGuardTSSign")
            or pick_tok("TIKTOK_IOS_TS_SIGN", "TIKTOK_TS_SIGN")
        )
        if ts_sign:
            self.ts_sign = unwrap_ts_sign(ts_sign)
        device_token = pick_tok("TIKTOK_IOS_DEVICE_TOKEN", "TIKTOK_DEVICE_TOKEN")
        if device_token:
            self.device_token = device_token
        dtoken_sign = pick_tok("TIKTOK_IOS_DTOKEN_SIGN", "TIKTOK_DTOKEN_SIGN")
        if dtoken_sign:
            self.dtoken_sign = dtoken_sign
        guard_priv_d = (
            secrets.get("TIKTOK_IOS_BDTG_PRIV_D")
            or secrets.get("TIKTOK_IOS_REE_PRIV_D")
            or secrets.get("TIKTOK_IOS_GUARD_PRIV_D")
            or secrets.get("kTTAccountTokenGuardPrivD")
            or ""
        )
        if guard_priv_d:
            self.guard_priv_d = guard_priv_d
        # TK_* device fallback — only when an iOS session device wasn't already
        # loaded above (TK_DEVICE_ID may belong to a different, e.g. Android,
        # device and would break a TIKTOK_IOS_* session bound to its own device).
        if not secrets.get("TIKTOK_IOS_SAFEMODE_CACHE_DEVICE_ID") and not secrets.get("TIKTOK_IOS_DEVICE_ID"):
            device_id = pick("TK_IOS_DEVICE_ID", "TK_DEVICE_ID")
            if device_id:
                self.device_id = device_id
            install_id = pick("TK_IOS_INSTALL_ID", "TK_INSTALL_ID")
            if install_id:
                self.install_id = install_id
                self.iid = install_id

    def import_cookies(self, cookie_string: str) -> None:
        """Import cookies from a raw cookie header or TTNetCookieStore XML."""
        self._raw_cookies = cookie_string.strip()
        for part in cookie_string.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            key, _, value = part.partition("=")
            key = key.strip()
            value = value.strip()
            mapping = {
                "sessionid": "session_id",
                "sessionid_ss": "session_id",
                "sid_tt": "sid_tt",
                "uid_tt": "uid_tt",
                "odin_tt": "odin_tt",
                "msToken": "msToken",
                "d_ticket": "d_ticket",
                "cmpl_token": "cmpl_token",
                "sid_guard": "sid_guard",
                "multi_sids": "multi_sids",
                "BUYER_TOKEN": "buyer_token",
                "passport_csrf_token": "passport_csrf_token",
                "passport_csrf_token_default": "passport_csrf_token_default",
                "tt_session_tlb_tag": "tt_session_tlb_tag",
                "install_id": "install_id",
                "ttreq": "ttreq",
                "store-country-code": "store_country_code",
                "store-country-sign": "store_country_sign",
                "store-idc": "store_idc",
            }
            if key == "tt-target-idc" and value and not self.store_idc:
                self.store_idc = value
                continue
            attr = mapping.get(key)
            if attr and value:
                if attr == "store_country_code":
                    cc = value.upper()
                    self.store_country_code = cc
                    if not self.region or (self.region == "US" and cc != "US"):
                        self.region = cc
                        self._apply_region_defaults(force=True)
                else:
                    setattr(self, attr, value)

    def save_session_env(self, path: str = "~/.secrets.env") -> None:
        """Persist current session credentials to env file under TIKTOK_IOS_*
        keys (update in-place) so it doesn't clobber an Android session."""
        import os
        import re
        path = os.path.expanduser(path)
        try:
            with open(path) as f:
                content = f.read()
        except FileNotFoundError:
            content = "# Global secrets — auto-managed\n# DO NOT commit this file to git\n\n"

        updates = {
            "TIKTOK_IOS_COOKIE_STRING": self.cookie_string(),
            "TIKTOK_IOS_X_TT_TOKEN": self.token,
            "TK_IOS_DEVICE_ID": self.device_id,
            "TK_IOS_INSTALL_ID": self.install_id,
        }
        if self.ts_sign:
            updates["TIKTOK_IOS_TS_SIGN"] = self.ts_sign
        if self.device_token:
            updates["TIKTOK_IOS_DEVICE_TOKEN"] = self.device_token
        if self.dtoken_sign:
            updates["TIKTOK_IOS_DTOKEN_SIGN"] = self.dtoken_sign
        if self.guard_priv_d:
            updates["TIKTOK_IOS_BDTG_PRIV_D"] = self.guard_priv_d

        # Keep higher-priority iOS guard aliases in sync when already present so
        # load_session_env() never reads stale values over newly saved ones.
        sync_aliases = (
            ("TIKTOK_IOS_GUARD_XTT_TOKEN", self.token),
            ("TIKTOK_IOS_GUARD_TICKET", self.token),
            ("TIKTOK_IOS_GUARD_TS_SIGN", self.ts_sign),
            ("TIKTOK_IOS_REE_PRIV_D", self.guard_priv_d),
            ("TIKTOK_IOS_GUARD_PRIV_D", self.guard_priv_d),
            ("kTTAccountTokenGuardXTTToken", self.token),
            ("kTTAccountTokenGuardTicket", self.token),
            ("kTTAccountTokenGuardTsSign", self.ts_sign),
            ("kTTAccountTokenGuardTSSign", self.ts_sign),
            ("kTTAccountTokenGuardPrivD", self.guard_priv_d),
        )
        for alias_key, alias_val in sync_aliases:
            if alias_val and re.search(rf"^{re.escape(alias_key)}=", content, re.MULTILINE):
                updates[alias_key] = alias_val

        for key, value in updates.items():
            if not value:
                continue
            pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
            if pattern.search(content):
                content = pattern.sub(lambda _m, line=f"{key}={value}": line, content)
            else:
                content = content.rstrip("\n") + f"\n{key}={value}\n"

        with open(path, "w") as f:
            f.write(content)
