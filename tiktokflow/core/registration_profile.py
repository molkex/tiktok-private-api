"""Unique, geo-consistent zero-device registration profiles (iOS 48.3.0 / Android 48.2.4).

Opt-in factory + validator on top of :class:`tiktokflow.ios.IOSDevice` and
:class:`tiktokflow.android.Device`. Default constructor behaviour is untouched;
this module only builds fresh per-account profiles with:

* unique identity fields (device_id, install_id/iid, openudid, cdid,
  clientudid, idfv, idfa, google_aid, mssdk_id, mssdk_seed, install time);
* country-consistent geo fields (region/store_country_code, timezone + live
  DST-aware offset, language/locale, carrier + MCC/MNC, sys/op/residence/
  current/PNS region, store_idc);
* coherent hardware (model + hw_model + resolution + dpi + OS version/os_api/
  build_id + SoC/ROM/UA) from a realistic per-country catalogue;
* fresh empty MSSDK/session/record state (no capture-session defaults such as
  f16/f18/f24/f32, no cookies, no guard tokens, no device_token);
* an optional hash-only ledger so a seed/fingerprint can never be re-issued
  across accounts (deterministic ``seed=`` reproduces a profile exactly).
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import secrets
import struct
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .audit import AuditIssue, audit_device
from .region import (
    EU_EEA_REGIONS,
    REGION_TABLE,
    live_utc_offset_seconds,
    resolve_region,
)

IOS_REGISTRATION_VERSION = "48.3.0"
ANDROID_REGISTRATION_VERSION = "48.2.4"

# ---------------------------------------------------------------------------
# Country catalog: carriers (MCC/MNC) and timezones
# ---------------------------------------------------------------------------

COUNTRY_CARRIERS: dict[str, tuple[tuple[str, str], ...]] = {
    "US": (("T-Mobile", "310260"), ("AT&T", "310410"), ("Verizon", "311480")),
    "CA": (("Rogers", "302720"), ("Bell", "302610"), ("Telus", "302220")),
    "GB": (("EE", "23430"), ("Vodafone UK", "23415"), ("O2-UK", "23410"), ("Three UK", "23420")),
    "DE": (("Telekom.de", "26201"), ("Vodafone.de", "26202"), ("o2-de", "26203")),
    "PL": (("Orange", "26003"), ("Play", "26006"), ("T-Mobile.pl", "26002"), ("Plus", "26001")),
    "FR": (("Orange F", "20801"), ("SFR", "20810"), ("Bouygues", "20820"), ("Free", "20815")),
    "ES": (("Movistar", "21407"), ("Orange ES", "21403"), ("Vodafone ES", "21401")),
    "IT": (("TIM", "22201"), ("Vodafone IT", "22210"), ("Wind Tre", "22288")),
    "NL": (("KPN", "20408"), ("Vodafone NL", "20404"), ("T-Mobile NL", "20416")),
    "ID": (("Telkomsel", "51010"), ("Indosat", "51001"), ("XL Axiata", "51011"), ("Tri", "51089"), ("Smartfren", "51009")),
    "UA": (("Kyivstar", "25503"), ("Vodafone UA", "25501"), ("lifecell", "25506")),
    "RU": (("MTS", "25001"), ("MegaFon", "25002"), ("Beeline", "25099"), ("Tele2", "25020")),
    "KZ": (("Kcell", "40102"), ("Beeline KZ", "40101"), ("Tele2 KZ", "40177"), ("Altel", "40107")),
    "TR": (("Turkcell", "28601"), ("Vodafone TR", "28602"), ("Turk Telekom", "28603")),
    "BR": (("Vivo", "72406"), ("Claro BR", "72405"), ("TIM BR", "72402")),
    "MX": (("Telcel", "334020"), ("AT&T MX", "334050"), ("Movistar MX", "334030")),
    "JP": (("NTT DOCOMO", "44010"), ("au", "44020"), ("SoftBank", "44020")),
    "KR": (("SKTelecom", "45005"), ("KT", "45008"), ("LG U+", "45006")),
    "TH": (("AIS", "52001"), ("TrueMove H", "52004"), ("dtac", "52005")),
    "PH": (("Globe", "51502"), ("Smart", "51503")),
    "VN": (("Viettel", "45204"), ("Vinaphone", "45202"), ("Mobifone", "45201")),
    "MY": (("Maxis", "50212"), ("Celcom", "50219"), ("Digi", "50216")),
    "SG": (("Singtel", "52501"), ("StarHub", "52505"), ("M1", "52503")),
    "IN": (("Jio", "405854"), ("Airtel", "40410"), ("Vi", "40420")),
    "PK": (("Jazz", "41001"), ("Zong", "41004"), ("Telenor PK", "41006")),
    "AU": (("Telstra", "50501"), ("Optus", "50502"), ("Vodafone AU", "50503")),
}

COUNTRY_TIMEZONES: dict[str, tuple[str, ...]] = {
    "US": ("America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles"),
    "CA": ("America/Toronto", "America/Vancouver"),
    "GB": ("Europe/London",),
    "DE": ("Europe/Berlin",),
    "PL": ("Europe/Warsaw",),
    "FR": ("Europe/Paris",),
    "ES": ("Europe/Madrid",),
    "IT": ("Europe/Rome",),
    "NL": ("Europe/Amsterdam",),
    "ID": ("Asia/Jakarta", "Asia/Makassar", "Asia/Jayapura"),
    "UA": ("Europe/Kyiv",),
    "RU": ("Europe/Moscow", "Asia/Yekaterinburg", "Asia/Novosibirsk"),
    "KZ": ("Asia/Almaty", "Asia/Aqtobe"),
    "TR": ("Europe/Istanbul",),
    "BR": ("America/Sao_Paulo", "America/Manaus"),
    "MX": ("America/Mexico_City", "America/Monterrey", "America/Tijuana"),
    "JP": ("Asia/Tokyo",),
    "KR": ("Asia/Seoul",),
    "TH": ("Asia/Bangkok",),
    "PH": ("Asia/Manila",),
    "VN": ("Asia/Ho_Chi_Minh",),
    "MY": ("Asia/Kuala_Lumpur",),
    "SG": ("Asia/Singapore",),
    "IN": ("Asia/Kolkata",),
    "PK": ("Asia/Karachi",),
    "AU": ("Australia/Sydney", "Australia/Melbourne", "Australia/Brisbane", "Australia/Perth"),
}

# ---------------------------------------------------------------------------
# Device catalogue (only models with complete hardware specs; no legacy
# capture device iPhone9,4, no iPhone8/iPhone10,1 which cannot run iOS 17/18)
# ---------------------------------------------------------------------------

IOS_MODEL_OS: dict[str, tuple[str, ...]] = {
    "iPhone13,2": ("17.6", "18.0", "18.1"),   # iPhone 12
    "iPhone14,5": ("17.6", "18.0", "18.1"),   # iPhone 13
    "iPhone15,2": ("17.6", "18.0", "18.1"),   # iPhone 14 Pro
    "iPhone15,3": ("17.6", "18.0", "18.1"),   # iPhone 14 Pro Max
    "iPhone16,1": ("17.6", "18.0", "18.1"),   # iPhone 15 Pro
    "iPhone16,2": ("17.6", "18.0", "18.1"),   # iPhone 15 Pro Max
    "iPhone17,1": ("18.0", "18.1"),           # iPhone 16 Pro
    "iPhone17,2": ("18.0", "18.1"),           # iPhone 16 Pro Max
}

COUNTRY_IOS_MODELS: dict[str, tuple[tuple[str, int], ...]] = {
    "US": (("iPhone16,2", 3), ("iPhone16,1", 3), ("iPhone17,1", 2), ("iPhone17,2", 2),
           ("iPhone15,2", 2), ("iPhone15,3", 2), ("iPhone14,5", 2), ("iPhone13,2", 1)),
    "GB": (("iPhone15,2", 3), ("iPhone14,5", 3), ("iPhone13,2", 2), ("iPhone16,1", 2),
           ("iPhone15,3", 2), ("iPhone16,2", 1)),
    "PL": (("iPhone15,2", 3), ("iPhone14,5", 4), ("iPhone13,2", 3), ("iPhone16,1", 2),
           ("iPhone15,3", 1), ("iPhone16,2", 1)),
    "DE": (("iPhone15,2", 3), ("iPhone14,5", 3), ("iPhone13,2", 2), ("iPhone16,1", 2),
           ("iPhone15,3", 2), ("iPhone16,2", 1)),
    "ID": (("iPhone14,5", 3), ("iPhone13,2", 3), ("iPhone15,2", 2), ("iPhone16,1", 2),
           ("iPhone15,3", 1)),
    "UA": (("iPhone14,5", 3), ("iPhone13,2", 3), ("iPhone15,2", 2), ("iPhone16,1", 1)),
    "RU": (("iPhone14,5", 3), ("iPhone13,2", 3), ("iPhone15,2", 2), ("iPhone15,3", 1),
           ("iPhone16,1", 1)),
}
DEFAULT_IOS_MODELS: tuple[tuple[str, int], ...] = (
    ("iPhone15,2", 3), ("iPhone14,5", 3), ("iPhone13,2", 2),
    ("iPhone16,1", 2), ("iPhone15,3", 1), ("iPhone16,2", 1),
)

ANDROID_MODEL_OS: dict[str, tuple[str, ...]] = {
    "SM-S928B": ("15", "16"),
    "SM-S926B": ("15", "16"),
    "SM-S916B": ("14", "15", "16"),
    "SM-S921B": ("15", "16"),
    "SM-G998B": ("14", "15"),
    "SM-A546B": ("14", "15", "16"),
    "SM-A356B": ("14", "15", "16"),
    "SM-A346E": ("15", "16"),
    "SM-A156B": ("14", "15", "16"),
    "Pixel 9 Pro": ("15", "16"),
    "Pixel 9": ("15", "16"),
    "Pixel 8 Pro": ("14", "15", "16"),
    "Pixel 8": ("14", "15", "16"),
    "Pixel 7": ("14", "15", "16"),
    "Pixel 7a": ("14", "15", "16"),
    "OnePlus 12": ("14", "15", "16"),
    "CPH2581": ("14", "15", "16"),
    "22101316G": ("14", "15", "16"),
    "2312DRA50G": ("14", "15", "16"),
    "V2254A": ("14", "15", "16"),
}

# Per-model SoC/ROM identity (Device.soc / Device.rom / Device.rom_version).
ANDROID_MODEL_ROM: dict[str, dict[str, str]] = {
    "SM-S928B": {"soc": "qcom", "rom": "ONEUI", "rom_version": "S928BXXU5CXK1"},
    "SM-S926B": {"soc": "exynos", "rom": "ONEUI", "rom_version": "S926BXXU5CXK1"},
    "SM-S916B": {"soc": "qcom", "rom": "ONEUI", "rom_version": "S916BXXU6CXK1"},
    "SM-S921B": {"soc": "exynos", "rom": "ONEUI", "rom_version": "S921BXXU5CXK1"},
    "SM-G998B": {"soc": "exynos", "rom": "ONEUI", "rom_version": "G998BXXU9GXK1"},
    "SM-A546B": {"soc": "exynos", "rom": "ONEUI", "rom_version": "A546BXXU9CXK1"},
    "SM-A356B": {"soc": "exynos", "rom": "ONEUI", "rom_version": "A356BXXU6CXK1"},
    "SM-A346E": {"soc": "mt6877", "rom": "ONEUI", "rom_version": "A346EXXUEFZE6"},
    "SM-A156B": {"soc": "mt6835", "rom": "ONEUI", "rom_version": "A156BXXU5CXK1"},
    "Pixel 9 Pro": {"soc": "tensor", "rom": "", "rom_version": ""},
    "Pixel 9": {"soc": "tensor", "rom": "", "rom_version": ""},
    "Pixel 8 Pro": {"soc": "tensor", "rom": "", "rom_version": ""},
    "Pixel 8": {"soc": "tensor", "rom": "", "rom_version": ""},
    "Pixel 7": {"soc": "tensor", "rom": "", "rom_version": ""},
    "Pixel 7a": {"soc": "tensor", "rom": "", "rom_version": ""},
    "OnePlus 12": {"soc": "qcom", "rom": "OxygenOS", "rom_version": "CPH2573_15.0.0.600"},
    "CPH2581": {"soc": "qcom", "rom": "OxygenOS", "rom_version": "CPH2581_15.0.0.600"},
    "22101316G": {"soc": "mt6877", "rom": "HyperOS", "rom_version": "OS2.0.2.0.TMOMIXM"},
    "2312DRA50G": {"soc": "qcom", "rom": "HyperOS", "rom_version": "OS2.0.4.0.VNQMIXM"},
    "V2254A": {"soc": "qcom", "rom": "OriginOS", "rom_version": "PD2227_A_15.1.9.0"},
}

COUNTRY_ANDROID_MODELS: dict[str, tuple[tuple[str, int], ...]] = {
    "US": (("Pixel 9", 3), ("Pixel 9 Pro", 3), ("Pixel 8", 3), ("Pixel 8 Pro", 2),
           ("SM-S928B", 3), ("SM-S926B", 2), ("SM-S921B", 2), ("SM-A546B", 3),
           ("OnePlus 12", 1), ("2312DRA50G", 1)),
    "GB": (("SM-A546B", 4), ("SM-A346E", 3), ("SM-A356B", 2), ("SM-A156B", 2),
           ("SM-S921B", 2), ("Pixel 8", 2), ("Pixel 9", 2), ("2312DRA50G", 1)),
    "PL": (("SM-A546B", 4), ("SM-A346E", 3), ("SM-A356B", 2), ("SM-A156B", 2),
           ("SM-S921B", 2), ("Pixel 8", 2), ("Pixel 9", 2), ("2312DRA50G", 1),
           ("22101316G", 1), ("SM-S928B", 1)),
    "DE": (("SM-A546B", 4), ("SM-A346E", 3), ("SM-A356B", 2), ("SM-A156B", 2),
           ("SM-S921B", 2), ("SM-S926B", 1), ("Pixel 8", 2), ("Pixel 9", 2),
           ("2312DRA50G", 1)),
    "ID": (("SM-A546B", 4), ("SM-A346E", 4), ("SM-A356B", 3), ("SM-A156B", 3),
           ("22101316G", 3), ("2312DRA50G", 3), ("V2254A", 1), ("Pixel 8", 1)),
    "UA": (("SM-A546B", 4), ("SM-A346E", 3), ("SM-A356B", 3), ("SM-A156B", 3),
           ("2312DRA50G", 2), ("22101316G", 2), ("Pixel 8", 1), ("SM-S921B", 1)),
    "RU": (("SM-A546B", 4), ("SM-A346E", 3), ("SM-A356B", 3), ("SM-A156B", 3),
           ("2312DRA50G", 2), ("22101316G", 2), ("Pixel 8", 1), ("SM-S921B", 1)),
}
DEFAULT_ANDROID_MODELS: tuple[tuple[str, int], ...] = (
    ("SM-A546B", 4), ("SM-A346E", 3), ("SM-A356B", 2), ("SM-A156B", 2),
    ("Pixel 8", 2), ("Pixel 9", 2), ("SM-S921B", 1), ("2312DRA50G", 1),
)

_ZERO_IDFA = "00000000-0000-0000-0000-000000000000"
_UUID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")
_UUID_UPPER_RE = re.compile(r"^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$")
_UUID_LOWER_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")
_HEX8_RE = re.compile(r"^[0-9a-f]{8}$")
_DIGITS19_RE = re.compile(r"^\d{19}$")
_DIGITS_RE = re.compile(r"^\d{16,20}$")
_LEGACY_IOS_MODELS = frozenset({"iPhone9,4"})
_LEGACY_IOS_OS = frozenset({"15.8.8"})

# Fields that must be unique per device/account (never shared/copied).
_IDENTITY_DIRECT_FIELDS = (
    "device_id", "install_id", "iid", "openudid", "cdid", "clientudid",
    "idfv", "idfa", "google_aid", "mssdk_seed",
    "device_token", "ttreq", "odin_tt", "session_id", "sid_tt", "uid_tt",
    "multi_sids", "user_id", "token", "sid_guard", "msToken", "d_ticket",
    "cmpl_token", "ttwid", "sid_ucp_v1", "ssid_ucp_v1", "store_country_sign",
    "ts_sign", "guard_priv_d", "dtoken_sign", "passport_csrf_token",
)
_IDENTITY_MSSDK_FIELDS = (
    "mssdk_id", "mssdk_id2", "mssdk_id3", "token", "dynamic_seed",
    "f16_token", "f18_token", "f24_blob", "f32_token", "dctoken", "dc_at",
    "lanusk", "report_string",
)
_PURE_ID_FIELDS = (
    "device_id", "install_id", "openudid", "cdid", "clientudid",
    "idfv", "idfa", "google_aid",
)


# ---------------------------------------------------------------------------
# Random / format helpers
# ---------------------------------------------------------------------------

def _uuid_from_rng(rng: random.Random, *, upper: bool) -> str:
    raw = bytearray(rng.getrandbits(128).to_bytes(16, "big"))
    raw[6] = (raw[6] & 0x0F) | 0x40  # UUID v4
    raw[8] = (raw[8] & 0x3F) | 0x80  # RFC 4122 variant
    s = str(uuid.UUID(bytes=bytes(raw)))
    return s.upper() if upper else s


def _digits_from_rng(rng: random.Random, length: int) -> str:
    first = str(rng.randint(1, 9))
    return first + "".join(str(rng.randint(0, 9)) for _ in range(length - 1))


def _hex_from_rng(rng: random.Random, length: int) -> str:
    return "".join(rng.choice("0123456789abcdef") for _ in range(length))


def _pick_weighted(rng: random.Random, choices: Sequence[tuple[str, int]]) -> str:
    items = [c for c in choices if c[1] > 0]
    total = sum(w for _, w in items)
    n = rng.randrange(total)
    acc = 0
    for value, weight in items:
        acc += weight
        if n < acc:
            return value
    return items[-1][0]


def _country_carriers(region: str) -> tuple[tuple[str, str], ...]:
    region = (region or "").upper()
    if region in COUNTRY_CARRIERS:
        return COUNTRY_CARRIERS[region]
    prof = resolve_region(region)
    if prof.carrier and prof.mcc_mnc:
        return ((prof.carrier, prof.mcc_mnc),)
    return tuple(
        v for v in (getattr(prof, "carrier", ""), getattr(prof, "mcc_mnc", "")) if v
    )


def _country_timezones(region: str) -> tuple[str, ...]:
    region = (region or "").upper()
    if region in COUNTRY_TIMEZONES:
        return COUNTRY_TIMEZONES[region]
    return (resolve_region(region).tz_name,)


def _ios_models_for(region: str) -> tuple[tuple[str, int], ...]:
    return COUNTRY_IOS_MODELS.get((region or "").upper(), DEFAULT_IOS_MODELS)


def _android_models_for(region: str) -> tuple[tuple[str, int], ...]:
    return COUNTRY_ANDROID_MODELS.get((region or "").upper(), DEFAULT_ANDROID_MODELS)


def _expected_store_idc(region: str, app_version: str) -> str:
    region = (region or "").upper()
    if region in EU_EEA_REGIONS and str(app_version or "").startswith("48."):
        return "no1a"
    return resolve_region(region).default_idc


def _normalize_platform(platform: str) -> str:
    p = (platform or "").strip().lower()
    if p in ("ios", "iphone", "ios_device", "ios483"):
        return "ios"
    if p in ("android", "android_device", "android482"):
        return "android"
    raise ValueError(f"Unsupported platform {platform!r}; expected 'ios' or 'android'")


# ---------------------------------------------------------------------------
# Identity fingerprinting (hash-only; safe to log/store)
# ---------------------------------------------------------------------------

def _identity_pairs(device: Any) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for name in _IDENTITY_DIRECT_FIELDS:
        val = getattr(device, name, "")
        if val is None:
            continue
        val = str(val).strip()
        if not val:
            continue
        if name == "idfa" and val == _ZERO_IDFA:
            continue  # ATT-denied zero IDFA is a shared non-identifier, not a link
        pairs[name] = val
    raw_cookies = str(getattr(device, "_raw_cookies", "") or "").strip()
    if raw_cookies and not _is_fresh_derived_cookie_header(raw_cookies):
        pairs["raw_cookies"] = raw_cookies
    mssdk = getattr(device, "mssdk", None)
    if mssdk is not None:
        for name in _IDENTITY_MSSDK_FIELDS:
            val = mssdk.get(name) if isinstance(mssdk, dict) else getattr(mssdk, name, "")
            if val in (None, ""):
                continue
            pairs[f"mssdk_{name}"] = str(val)
    return pairs


_FRESH_DERIVED_COOKIES = frozenset({
    "install_id", "store-country-code", "store-country-code-src",
    "store-idc", "tt-target-idc",
})


def _cookie_header_keys(header: str) -> list[str]:
    keys: list[str] = []
    for part in str(header or "").split(";"):
        key, _, value = part.strip().partition("=")
        key = key.strip()
        if key and value.strip():
            keys.append(key)
    return keys


def _is_fresh_derived_cookie_header(header: str) -> bool:
    keys = _cookie_header_keys(header)
    return bool(keys) and all(k in _FRESH_DERIVED_COOKIES for k in keys)


def identity_hashes(device: Any) -> dict[str, str]:
    """Return ``{field: sha256(field:value)[:16]}`` for every set identity value.

    Shared zero/placeholder values are skipped. Two profiles that share ANY
    returned hash are linked (same device/session state reused).
    """
    out: dict[str, str] = {}
    for name, value in _identity_pairs(device).items():
        digest = hashlib.sha256(f"{name}:{value}".encode("utf-8")).hexdigest()[:16]
        out[name] = digest
    return out


def find_shared_identities(devices: Sequence[Any]) -> dict[str, list[int]]:
    """Map each identity field shared by >1 device to the device indices."""
    buckets: dict[tuple[str, str], list[int]] = {}
    for idx, dev in enumerate(devices):
        for name, digest in identity_hashes(dev).items():
            buckets.setdefault((name, digest), []).append(idx)
    shared: dict[str, list[int]] = {}
    for (name, _digest), holders in sorted(buckets.items()):
        if len(holders) > 1:
            shared.setdefault(name, [])
            shared[name].extend(h for h in holders if h not in shared[name])
    return {name: sorted(idx) for name, idx in shared.items()}


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

_UNSET = object()


@dataclass
class RegistrationProfileFactory:
    """Deterministic-by-seed, unique-by-default registration device factory.

    ``RegistrationProfileFactory("ios", region="PL")`` creates fresh iOS 48.3.0
    profiles; ``"android"`` creates Android 48.2.4. ``seed`` makes generation
    deterministic; ``None`` uses OS entropy. The same factory instance (and an
    optional ``ledger_path``) never issues the same identity value twice.
    """

    platform: str = "ios"
    region: str = "US"
    seed: Any = None
    app_version: str | None = None
    device_type: str | None = None
    os_version: str | None = None
    language: str | None = None
    timezone_name: str | None = None
    carrier: str | None = None
    mcc_mnc: str | None = None
    store_idc: str | None = None
    idfa: str | None = None  # None/"random" -> unique UUID; "zero" -> all-zero ATT-denied
    ledger_path: str | None = None
    _issued: set[str] = field(default_factory=set, init=False, repr=False)
    _issued_timestamps: set[int] = field(default_factory=set, init=False, repr=False)
    _ledger: set[str] = field(default_factory=set, init=False, repr=False)

    def __post_init__(self) -> None:
        self.platform = _normalize_platform(self.platform)
        self.region = (self.region or "").strip().upper()
        if self.region not in REGION_TABLE:
            raise ValueError(
                f"Unsupported region {self.region!r}; known: {', '.join(sorted(REGION_TABLE))}"
            )
        if self.seed is not None and not isinstance(self.seed, (str, int, float, bytes)):
            raise ValueError("seed must be str, int, float, bytes or None")
        self._load_ledger()

    # -- ledger ----------------------------------------------------------
    def _load_ledger(self) -> None:
        path = self.ledger_path
        if not path:
            return
        try:
            with open(path) as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return
        hashes = data.get("hashes", []) if isinstance(data, dict) else data
        if isinstance(hashes, list):
            self._ledger = {str(h) for h in hashes if isinstance(h, str)}

    def _save_ledger(self) -> None:
        path = self.ledger_path
        if not path:
            return
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        tmp = f"{path}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump({"version": 1, "hashes": sorted(self._ledger)}, fh, indent=1)
        finally:
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        os.replace(tmp, path)

    def _collisions(self, hashes: dict[str, str]) -> list[str]:
        return [
            name for name, digest in hashes.items()
            if digest in self._issued or digest in self._ledger
        ]

    def _record(self, hashes: dict[str, str], *timestamps: int) -> None:
        self._issued.update(hashes.values())
        self._issued_timestamps.update(int(t) for t in timestamps if int(t) > 0)
        if self.ledger_path:
            self._ledger.update(hashes.values())
            self._save_ledger()

    # -- config helpers --------------------------------------------------
    def _resolve_carrier(
        self, rng: random.Random, *, carrier: str | None = None, mcc_mnc: str | None = None,
    ) -> tuple[str, str]:
        allowed = _country_carriers(self.region)
        carrier = (carrier if carrier is not None else self.carrier or "").strip()
        mcc = (mcc_mnc if mcc_mnc is not None else self.mcc_mnc or "").strip()
        if carrier and mcc:
            return carrier, mcc
        if mcc:
            for c, m in allowed:
                if m == mcc:
                    return (carrier or c), m
            return (carrier or resolve_region(self.region).carrier or "Carrier"), mcc
        if carrier:
            for c, m in allowed:
                if c.lower() == carrier.lower():
                    return c, m
            return carrier, (allowed[0][1] if allowed else resolve_region(self.region).mcc_mnc)
        return rng.choice(list(allowed))

    def _resolve_timezone(self, rng: random.Random, *, timezone_name: str | None = None) -> str:
        allowed = _country_timezones(self.region)
        tz = (timezone_name if timezone_name is not None else self.timezone_name or "").strip()
        if tz:
            if tz not in allowed and tz != resolve_region(self.region).tz_name:
                raise ValueError(
                    f"timezone {tz!r} is not in the {self.region} timezone set {allowed}"
                )
            return tz
        return rng.choice(list(allowed))

    def _unique_timestamp(self, rng: random.Random, now: int) -> int:
        for _ in range(200):
            ts = int(now - rng.randint(3600, 30 * 86400))
            if ts not in self._issued_timestamps:
                return ts
        # Deterministic fallback: step backwards one second at a time.
        ts = int(now - 3600)
        while ts in self._issued_timestamps:
            ts -= 1
        return ts

    # -- public API ------------------------------------------------------
    @classmethod
    def for_proxy(
        cls,
        platform: str,
        proxy: str,
        *,
        timeout: float = 5.0,
        **kwargs: Any,
    ) -> "RegistrationProfileFactory":
        """Probe the proxy egress IP and bind the factory to its country/TZ/ISP."""
        from .geo import detect_geo_from_proxy

        geo = detect_geo_from_proxy(proxy, timeout=timeout)
        if geo is None:
            raise ValueError("proxy geolocation failed; pass region=... explicitly")
        carrier = geo.carrier or None
        mcc_mnc = geo.mcc_mnc or None
        # Only override timezone when it belongs to the detected country set.
        tz_kw: dict[str, Any] = {}
        if geo.tz_name and geo.tz_name in _country_timezones(geo.country_code):
            tz_kw["timezone_name"] = geo.tz_name
        kwargs.setdefault("carrier", carrier)
        kwargs.setdefault("mcc_mnc", mcc_mnc)
        kwargs.update(tz_kw)
        return cls(platform=platform, region=geo.country_code, **kwargs)

    def create(
        self,
        *,
        seed: Any = _UNSET,
        device_type: str | None = None,
        os_version: str | None = None,
        language: str | None = None,
        timezone_name: str | None = None,
        carrier: str | None = None,
        mcc_mnc: str | None = None,
        store_idc: str | None = None,
        idfa: str | None = None,
        app_version: str | None = None,
    ) -> Any:
        """Create one fresh unique IOSDevice / Device profile."""
        base_seed = self.seed if seed is _UNSET else seed
        overrides = {
            "device_type": device_type if device_type is not None else self.device_type,
            "os_version": os_version if os_version is not None else self.os_version,
            "language": language if language is not None else self.language,
            "timezone_name": timezone_name if timezone_name is not None else self.timezone_name,
            "carrier": carrier if carrier is not None else self.carrier,
            "mcc_mnc": mcc_mnc if mcc_mnc is not None else self.mcc_mnc,
            "store_idc": store_idc if store_idc is not None else self.store_idc,
            "idfa": idfa if idfa is not None else self.idfa,
            "app_version": app_version if app_version is not None else self.app_version,
        }
        last_collisions: list[str] = []
        for attempt in range(8):
            if base_seed is None:
                rng_seed: Any = secrets.token_hex(16) if attempt == 0 else secrets.token_hex(16)
            elif attempt == 0:
                rng_seed = base_seed
            else:
                rng_seed = f"{base_seed}#{attempt}"
            rng = random.Random(rng_seed)
            if self.platform == "ios":
                dev = self._build_ios(rng, overrides)
            else:
                dev = self._build_android(rng, overrides)
            hashes = identity_hashes(dev)
            collisions = self._collisions(hashes)
            if not collisions:
                ts = int(getattr(getattr(dev, "system_info", None), "last_install_time", 0) or 0)
                launch = int(getattr(getattr(dev, "record", None), "app_launch_time", 0) or 0)
                self._record(hashes, ts, launch)
                return dev
            last_collisions = collisions
            if base_seed is not None:
                break
        raise ValueError(
            "Registration profile reuses already issued identity field(s): "
            + ", ".join(sorted(last_collisions))
            + (f" (seed={base_seed!r}); use a new seed or a fresh factory" if base_seed is not None else "")
        )

    def create_many(self, count: int, **kwargs: Any) -> list[Any]:
        """Create ``count`` mutually distinct profiles (all unique identity fields)."""
        return [self.create(**kwargs) for _ in range(int(count))]

    # -- iOS builder -----------------------------------------------------
    def _build_ios(self, rng: random.Random, ov: dict[str, Any]) -> Any:
        from ..ios.device import IOSDevice
        from ..profiles.ios import (
            IPHONE_HARDWARE_SPECS,
            IPHONE_MODELS,
            OS_VERSIONS,
            get_ios_build,
        )
        from .telemetry import SessionRecord

        region = self.region
        app_version = str(ov["app_version"] or IOS_REGISTRATION_VERSION)
        model = ov["device_type"] or _pick_weighted(rng, _ios_models_for(region))
        if model not in IPHONE_HARDWARE_SPECS or model not in IPHONE_MODELS:
            raise ValueError(
                f"iOS model {model!r} has no complete hardware spec; "
                f"choose from {sorted(IOS_MODEL_OS)}"
            )
        if model in _LEGACY_IOS_MODELS:
            raise ValueError(f"{model} is the capture-legacy jailbroken profile; do not use")
        os_choices = IOS_MODEL_OS.get(model, tuple(OS_VERSIONS))
        os_version = str(ov["os_version"] or rng.choice(list(os_choices)))
        if os_version not in os_choices:
            raise ValueError(
                f"iOS {os_version!r} is not realistic for {model} (allowed: {os_choices})"
            )
        if os_version in _LEGACY_IOS_OS:
            raise ValueError("iOS 15.8.8 is the capture-legacy profile; do not use")

        carrier, mcc_mnc = self._resolve_carrier(
            rng, carrier=ov["carrier"], mcc_mnc=ov["mcc_mnc"],
        )
        tz_name = self._resolve_timezone(rng, timezone_name=ov["timezone_name"])
        eff_lang = (ov["language"] or "").strip() or None
        prof = resolve_region(region, tz_name=tz_name, language=eff_lang)
        tz_offset = prof.tz_offset
        store_idc = str(ov["store_idc"] or _expected_store_idc(region, app_version)).lower()
        resolution, dpi = IPHONE_MODELS[model]

        dev_id = _digits_from_rng(rng, 19)
        inst_id = _digits_from_rng(rng, 19)
        while inst_id == dev_id:
            inst_id = _digits_from_rng(rng, 19)
        idfa_mode = str(ov["idfa"] or "random").strip().lower()
        if idfa_mode in ("zero", "zeros", "att_denied"):
            idfa = _ZERO_IDFA
        elif idfa_mode in ("random", "uuid", "auto"):
            idfa = _uuid_from_rng(rng, upper=True)
        else:
            idfa = str(ov["idfa"]).strip().upper()
            if idfa != _ZERO_IDFA and not _UUID_RE.match(idfa):
                raise ValueError(f"invalid idfa override {ov['idfa']!r}")

        # NOTE: do NOT pass carrier_region/mcc_mnc as constructor kwargs: on
        # iOS 48.3.0 the live-captured 28-key x-common-params-v2 carries blank
        # carrier_region/mcc_mnc (only the register query/body carry them), and
        # that depends on the internal *_explicit flags staying False.
        dev = IOSDevice(
            app_version=app_version,
            region=region,
            store_country_code=region,
            store_idc=store_idc,
            device_id=dev_id,
            install_id=inst_id,
            iid=inst_id,
            openudid=_hex_from_rng(rng, 40),
            cdid=_uuid_from_rng(rng, upper=True),
            clientudid=_uuid_from_rng(rng, upper=True),
            idfv=_uuid_from_rng(rng, upper=True),
            idfa=idfa,
            device_type=model,
            os_version=os_version,
            resolution=resolution,
            dpi=dpi,
            language=prof.language,
            locale=prof.locale,
            timezone_name=tz_name,
            timezone_offset=tz_offset,
        )
        dev.carrier = carrier
        dev.mcc_mnc = mcc_mnc
        dev.carrier_region = region
        dev._carrier_region_explicit = False
        dev._mcc_mnc_explicit = False
        dev.sys_region = region
        dev.op_region = region
        dev.residence = region
        dev.current_region = region
        dev.pns_region = prof.pns_region
        dev.content_language = prof.content_language or prof.language
        dev._sync_network_info()

        now = int(time.time())
        install_ts = self._unique_timestamp(rng, now)
        self._personalize_ios_telemetry(dev, rng, now=now, install_ts=install_ts)
        dev.record = SessionRecord(app_launch_time=self._unique_launch_ts(rng, now, install_ts))
        return dev

    def _personalize_ios_telemetry(self, dev: Any, rng: random.Random, *, now: int, install_ts: int) -> None:
        from ..profiles.ios import IOS_OS_BUILD_IDS, resolve_ios_os_api

        hw = dev.hardware_info
        if hw is not None:
            hw.ram_available = int(hw.ram_total * rng.uniform(0.55, 0.88))
            hw.storage_available = int(hw.storage_total * rng.uniform(0.42, 0.82))
            hw.battery_pct = round(rng.uniform(35.0, 96.0), 1)
            hw.battery_temp = round(rng.uniform(21.0, 31.5), 1)
            hw.brightness = round(rng.uniform(0.25, 0.78), 2)
            hw.is_charging = rng.choice([0, 0, 1])
        sys_p = dev.system_info
        if sys_p is not None:
            sys_p.os_version = dev.os_version
            sys_p.os_api = resolve_ios_os_api(dev.os_version, dev.os_api or "18")
            sys_p.build_id = IOS_OS_BUILD_IDS.get(dev.os_version, sys_p.build_id or "22A3354")
            sys_p.last_install_time = install_ts
            sys_p.os_boot_time = round((now - rng.randint(1800, 7 * 86400)) * 1000, 3)
        net = dev.network_info
        if net is not None:
            net.local_ip = f"192.168.{rng.randint(0, 3)}.{rng.randint(12, 240)}"
            net.carrier = dev.carrier
            net.carrier_region = dev.region
            net.mcc_mnc = dev.mcc_mnc
            net.carrier_region_v2 = dev.mcc_mnc[:3] if len(dev.mcc_mnc) >= 3 else ""
        if dev.mssdk is not None:
            dev.mssdk.mssdk_id = _uuid_from_rng(rng, upper=False)
            for attr in (
                "f16_token", "f18_token", "f24_blob", "f32_token", "token",
                "dynamic_seed", "dctoken", "dc_at", "lanusk", "report_string",
                "mssdk_id2", "mssdk_id3",
            ):
                setattr(dev.mssdk, attr, "")
            dev.mssdk.dyn_version = None

    # -- Android builder -------------------------------------------------
    def _build_android(self, rng: random.Random, ov: dict[str, Any]) -> Any:
        from ..android.device import DEVICE_PROFILES, OS_VERSION_MAP, Device
        from ..profiles.android import ANDROID_HARDWARE_SPECS

        region = self.region
        app_version = str(ov["app_version"] or ANDROID_REGISTRATION_VERSION)
        model = ov["device_type"] or _pick_weighted(rng, _android_models_for(region))
        if model not in DEVICE_PROFILES or model not in ANDROID_HARDWARE_SPECS:
            raise ValueError(
                f"Android model {model!r} is missing from DEVICE_PROFILES/"
                f"ANDROID_HARDWARE_SPECS; choose from {sorted(ANDROID_MODEL_OS)}"
            )
        spec = ANDROID_HARDWARE_SPECS[model]
        brand = DEVICE_PROFILES[model]["brand"]
        os_choices = ANDROID_MODEL_OS.get(model, ("14", "15", "16"))
        os_version = str(ov["os_version"] or rng.choice(list(os_choices)))
        if os_version not in os_choices:
            raise ValueError(
                f"Android {os_version!r} is not realistic for {model} (allowed: {os_choices})"
            )
        if os_version not in OS_VERSION_MAP:
            raise ValueError(f"unknown Android os_version {os_version!r}")
        os_api, build_id = OS_VERSION_MAP[os_version]

        carrier, mcc_mnc = self._resolve_carrier(
            rng, carrier=ov["carrier"], mcc_mnc=ov["mcc_mnc"],
        )
        tz_name = self._resolve_timezone(rng, timezone_name=ov["timezone_name"])
        eff_lang = (ov["language"] or "").strip() or None
        prof = resolve_region(region, tz_name=tz_name, language=eff_lang)
        tz_offset = int(prof.tz_offset)
        store_idc = str(ov["store_idc"] or _expected_store_idc(region, app_version)).lower()

        dev_id = _digits_from_rng(rng, 19)
        inst_id = _digits_from_rng(rng, 19)
        while inst_id == dev_id:
            inst_id = _digits_from_rng(rng, 19)
        openudid = _hex_from_rng(rng, 16)
        cdid = _uuid_from_rng(rng, upper=False)
        clientudid = _uuid_from_rng(rng, upper=False)
        google_aid = _uuid_from_rng(rng, upper=False)

        now = int(time.time())
        install_ts = self._unique_timestamp(rng, now)
        mssdk_seed = struct.pack(">I", install_ts & 0xFFFFFFFF).hex()
        rom_info = ANDROID_MODEL_ROM.get(model, {"soc": "qcom", "rom": "", "rom_version": ""})

        dev = Device(
            app_version=app_version,
            region=region,
            store_country_code=region,
            store_idc=store_idc,
            device_id=dev_id,
            install_id=inst_id,
            iid=inst_id,
            openudid=openudid,
            cdid=cdid,
            clientudid=clientudid,
            google_aid=google_aid,
            device_type=model,
            device_brand=brand,
            os_version=os_version,
            os_api=os_api,
            build_id=build_id,
            resolution=spec["res"],
            dpi=int(spec["dpi"]),
            language=prof.language,
            locale="",
            timezone_name=tz_name,
            timezone_offset=tz_offset,
            carrier=carrier,
            mcc_mnc=mcc_mnc,
            soc=rom_info["soc"],
            rom=rom_info["rom"],
            rom_version=rom_info["rom_version"],
            cpu_abi="arm64-v8a",
            cpu_abilist="arm64-v8a,armeabi-v7a,armeabi",
            last_install_time=install_ts,
            mssdk_seed=mssdk_seed,
        )
        # Device.__post_init__ rewrites language="en" to the country default
        # for non-US regions and treats a 0 UTC offset as "unset"; restore both.
        dev.language = prof.language
        dev.timezone_offset = tz_offset
        self._personalize_android_telemetry(dev, rng, now=now, install_ts=install_ts)
        from .telemetry import SessionRecord

        dev.record = SessionRecord(app_launch_time=self._unique_launch_ts(rng, now, install_ts))
        return dev

    def _personalize_android_telemetry(self, dev: Any, rng: random.Random, *, now: int, install_ts: int) -> None:
        hw = dev.hardware_info
        if hw is not None:
            hw.ram_available = int(hw.ram_total * rng.uniform(0.45, 0.78))
            hw.storage_available = int(hw.storage_total * rng.uniform(0.40, 0.85))
            hw.battery_pct = round(rng.uniform(35.0, 96.0), 1)
            hw.battery_temp = round(rng.uniform(24.0, 34.0), 1)
            hw.brightness = round(rng.uniform(0.30, 0.80), 2)
            hw.is_charging = rng.choice([0, 0, 1])
        sys_p = dev.system_info
        if sys_p is not None:
            sys_p.os_version = dev.os_version
            sys_p.os_api = dev.os_api
            sys_p.build_id = dev.build_id
            sys_p.last_install_time = install_ts
            sys_p.os_boot_time = round((now - rng.randint(1800, 7 * 86400)) * 1000, 3)
        net = dev.network_info
        if net is not None:
            net.local_ip = f"192.168.{rng.randint(0, 3)}.{rng.randint(12, 240)}"
            net.carrier = dev.carrier
            net.carrier_region = dev.region
            net.mcc_mnc = dev.mcc_mnc
            net.carrier_region_v2 = dev.mcc_mnc[:3] if len(dev.mcc_mnc) >= 3 else ""
        if dev.mssdk is not None:
            dev.mssdk.mssdk_id = _uuid_from_rng(rng, upper=False)
            for attr in (
                "f16_token", "f18_token", "f24_blob", "f32_token", "token",
                "dynamic_seed", "dctoken", "dc_at", "lanusk", "report_string",
                "mssdk_id2", "mssdk_id3",
            ):
                setattr(dev.mssdk, attr, "")
            dev.mssdk.dyn_version = None

    def _unique_launch_ts(self, rng: random.Random, now: int, install_ts: int) -> int:
        span = max(6, min(86400, now - install_ts))
        for _ in range(200):
            ts = int(now - rng.randint(5, span))
            if ts not in self._issued_timestamps:
                return ts
        ts = int(now - 5)
        while ts in self._issued_timestamps:
            ts -= 1
        return ts


def create_registration_profile(platform: str, region: str, *, seed: Any = None, **kwargs: Any) -> Any:
    """One-shot helper: ``create_registration_profile("ios", "PL", seed=1)``."""
    factory_kwargs = {k: kwargs.pop(k) for k in list(kwargs) if k in {
        "app_version", "device_type", "os_version", "language", "timezone_name",
        "carrier", "mcc_mnc", "store_idc", "idfa", "ledger_path",
    }}
    return RegistrationProfileFactory(
        platform=platform, region=region, seed=seed, **factory_kwargs
    ).create(**kwargs)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _issue(severity: str, code: str, message: str) -> AuditIssue:
    return AuditIssue(severity=severity, code=code, message=message)


# ---------------------------------------------------------------------------
# Register-time wire compatibility (Android 48.x /service/2/device_register/)
# ---------------------------------------------------------------------------
#
# Live A/B evidence (W106-A, Android 48.2.4, PL):
#   * factory profile with non-empty ``rom_version`` -> HTTP 200 {} (device_id=0)
#   * factory profile with ``store-idc=no1a`` cookie  -> HTTP 200 {} (device_id=0)
#   * rom_version="" + cookie store-idc=maliva        -> first-try register OK,
#     app_version 48.2.4 and MSSDK 05.03.05 preserved; store_idc=no1a restored
#     after enroll for passport calls.
# ``prepare_for_register`` applies exactly that normalization on the wire while
# ``restore_after_register`` puts the profile's post-enroll fields back, so a
# factory profile works with no manual workaround and passport keeps no1a.

REGISTER_WIRE_IDC = "maliva"
_REGISTER_WIRE_COOKIE_KEYS = frozenset({"store-idc", "tt-target-idc"})


@dataclass
class RegisterWireSnapshot:
    """Saved device fields overwritten for the device_register request."""

    rom_version: str = ""
    store_idc: str = ""
    raw_cookies: str = ""


def _is_android_wire_device(device: Any, platform: str | None = None) -> bool:
    if platform is not None:
        try:
            return _normalize_platform(platform) == "android"
        except ValueError:
            return False
    if hasattr(device, "rom_version"):
        return True
    try:
        params = device.common_params()
    except Exception:
        params = {}
    return str(params.get("device_platform", "") or "").strip().lower() == "android"


def _rewrite_register_raw_cookies(raw: str) -> str:
    out: list[str] = []
    for part in str(raw or "").split(";"):
        item = part.strip()
        if not item:
            continue
        key, sep, _value = item.partition("=")
        key = key.strip()
        if sep and key.lower() in _REGISTER_WIRE_COOKIE_KEYS:
            out.append(f"{key}={REGISTER_WIRE_IDC}")
        else:
            out.append(item)
    return "; ".join(out)


def register_wire_issues(device: Any, *, platform: str | None = None) -> list[AuditIssue]:
    """Report Android 48.x fields that device_register cannot accept as-is.

    These are findings about the *stored* profile: :func:`prepare_for_register`
    (called automatically by ``register_device``) clears ``rom_version`` and
    forces the register-time store-idc cookie to ``maliva``, then restores the
    original values afterwards. iOS is not affected and returns no issues.
    """
    if not _is_android_wire_device(device, platform):
        return []
    issues: list[AuditIssue] = []
    rom_version = str(getattr(device, "rom_version", "") or "")
    if rom_version:
        issues.append(_issue(
            "warning",
            "register_wire_rom_version_sanitized",
            f"rom_version={rom_version!r} makes /device_register return empty {{}}; "
            "register_device() clears it on the register request and restores it after",
        ))
    store_idc = str(getattr(device, "store_idc", "") or "").strip()
    if store_idc and store_idc.lower() != REGISTER_WIRE_IDC:
        issues.append(_issue(
            "warning",
            "register_wire_store_idc_sanitized",
            f"store_idc={store_idc!r} sends cookie store-idc={store_idc.lower()} which makes "
            "/device_register return empty {}; register_device() registers with "
            f"store-idc={REGISTER_WIRE_IDC!r} and restores store_idc afterwards",
        ))
    raw_cookies = str(getattr(device, "_raw_cookies", "") or "")
    if raw_cookies:
        for part in raw_cookies.split(";"):
            key, sep, value = part.strip().partition("=")
            if (
                sep
                and key.strip().lower() in _REGISTER_WIRE_COOKIE_KEYS
                and value.strip().lower() != REGISTER_WIRE_IDC
            ):
                issues.append(_issue(
                    "warning",
                    "register_wire_raw_cookie_idc_sanitized",
                    f"raw cookie {key.strip()}={value.strip()} is rewritten to "
                    f"{REGISTER_WIRE_IDC} for /device_register and restored afterwards",
                ))
                break
    return issues


def prepare_for_register(device: Any) -> RegisterWireSnapshot:
    """Normalize an Android device for ``/service/2/device_register``.

    Returns a snapshot for :func:`restore_after_register`. Non-Android devices
    are returned untouched. Safe to call multiple times (idempotent).
    """
    snapshot = RegisterWireSnapshot(
        rom_version=str(getattr(device, "rom_version", "") or ""),
        store_idc=str(getattr(device, "store_idc", "") or ""),
        raw_cookies=str(getattr(device, "_raw_cookies", "") or ""),
    )
    if not _is_android_wire_device(device):
        return snapshot
    if hasattr(device, "rom_version"):
        device.rom_version = ""
    if hasattr(device, "store_idc"):
        device.store_idc = REGISTER_WIRE_IDC
    if snapshot.raw_cookies:
        device._raw_cookies = _rewrite_register_raw_cookies(snapshot.raw_cookies)
    return snapshot


def restore_after_register(device: Any, snapshot: RegisterWireSnapshot) -> None:
    """Restore the profile fields saved by :func:`prepare_for_register`."""
    if hasattr(device, "rom_version"):
        device.rom_version = snapshot.rom_version
    if hasattr(device, "store_idc"):
        device.store_idc = snapshot.store_idc
    if hasattr(device, "_raw_cookies"):
        device._raw_cookies = snapshot.raw_cookies


def validate_device_profile(
    device: Any,
    *,
    platform: str | None = None,
    expect_region: str | None = None,
    fresh: bool = True,
) -> list[AuditIssue]:
    """Validate uniqueness/format/geo/hardware consistency of a registration profile.

    ``fresh=True`` additionally requires an empty MSSDK/session/record state
    (no copied f16/f18/f24/f32, cookies, guard tokens, device_token, sign
    counters). Returns a list of :class:`AuditIssue`; empty list = clean.
    """
    issues: list[AuditIssue] = []
    issues.extend(audit_device(device))

    params = device.common_params()
    hdrs = device.headers(method="POST")
    raw_platform = str(
        platform
        or getattr(device, "device_platform", "")
        or params.get("device_platform", "")
    ).strip().lower()
    if raw_platform in ("ios", "iphone"):
        plat = "ios"
    elif raw_platform == "android":
        plat = "android"
    else:
        plat = ""
    if not plat:
        issues.append(_issue("error", "profile_platform_unknown", "cannot determine platform"))
        return issues

    region = str(getattr(device, "region", "") or "").strip().upper()
    store_cc = str(getattr(device, "store_country_code", "") or "").strip().upper()
    app_version = str(getattr(device, "app_version", "") or "")
    if expect_region and region != expect_region.strip().upper():
        issues.append(_issue(
            "error", "profile_region_mismatch",
            f"device.region={region!r} != expected {expect_region!r}",
        ))
    if not region or region not in REGION_TABLE:
        issues.append(_issue("error", "profile_region_unknown", f"region={region!r} is not supported"))
        return issues
    if store_cc != region:
        issues.append(_issue(
            "error", "profile_store_country_mismatch",
            f"store_country_code={store_cc!r} != region={region!r}",
        ))

    # ---- geo consistency (both platforms) ----
    prof = resolve_region(region)
    lang = str(getattr(device, "language", "") or "").strip()
    if not lang:
        issues.append(_issue("error", "profile_language_missing", "language is empty"))
    elif lang != resolve_region(region, language=lang).language:
        issues.append(_issue("error", "profile_language_format", f"language={lang!r} invalid"))
    elif lang != prof.language:
        issues.append(_issue(
            "warning", "profile_language_non_default",
            f"language={lang!r} differs from {region} default {prof.language!r}",
        ))

    tz_name = str(getattr(device, "timezone_name", "") or "").strip()
    allowed_tz = _country_timezones(region)
    if not tz_name:
        issues.append(_issue("error", "profile_timezone_missing", "timezone_name is empty"))
    elif tz_name not in allowed_tz:
        issues.append(_issue(
            "error", "profile_timezone_mismatch",
            f"timezone_name={tz_name!r} is not in {region} set {allowed_tz}",
        ))
    off_val = getattr(device, "timezone_offset", "")
    raw_off = "" if off_val is None else str(off_val).strip()
    try:
        tz_off = int(raw_off)
    except ValueError:
        tz_off = None
    if tz_off is None:
        issues.append(_issue("error", "profile_timezone_offset_invalid", f"timezone_offset={raw_off!r}"))
    elif tz_name:
        live_off = int(live_utc_offset_seconds(tz_name, fallback=str(tz_off)))
        if abs(tz_off - live_off) > 60:
            issues.append(_issue(
                "error", "profile_timezone_offset_mismatch",
                f"timezone_offset={tz_off} != live {live_off} for {tz_name}",
            ))
        wire_raw = params.get("tz_offset") if plat == "ios" else params.get("timezone_offset")
        try:
            wire_off = int(str(wire_raw)) if wire_raw not in ("", None) else None
        except ValueError:
            wire_off = None
        if wire_off is None or abs(wire_off - live_off) > 60:
            issues.append(_issue(
                "error", "profile_timezone_offset_wire_mismatch",
                f"wire tz offset {wire_raw!r} != live {live_off} for {tz_name}",
            ))

    allowed_carriers = _country_carriers(region)
    allowed_mcc = {m for _, m in allowed_carriers if m}
    carrier = str(getattr(device, "carrier", "") or "").strip()
    mcc_mnc = str(getattr(device, "mcc_mnc", "") or "").strip()
    if not carrier:
        issues.append(_issue("error", "profile_carrier_missing", "carrier is empty"))
    if not mcc_mnc:
        issues.append(_issue("error", "profile_mcc_mnc_missing", "mcc_mnc is empty"))
    elif mcc_mnc not in allowed_mcc:
        issues.append(_issue(
            "error", "profile_carrier_mismatch",
            f"mcc_mnc={mcc_mnc!r} does not belong to {region} carriers {sorted(allowed_mcc)}",
        ))
    elif carrier and carrier not in {c for c, _ in allowed_carriers}:
        issues.append(_issue(
            "warning", "profile_carrier_name_nonstandard",
            f"carrier={carrier!r} not in {region} carrier list (mcc {mcc_mnc} ok)",
        ))

    exp_idc = _expected_store_idc(region, app_version)
    got_idc = str(getattr(device, "store_idc", "") or "").strip().lower()
    if got_idc != exp_idc:
        issues.append(_issue(
            "error", "profile_store_idc_mismatch",
            f"store_idc={got_idc!r} != expected {exp_idc!r} for {region}/{app_version}",
        ))
    dom = getattr(device, "domain_selection", None)
    if dom is not None and exp_idc:
        from .region import resolve_domain_selection

        expected_host = resolve_domain_selection(exp_idc).get("normal", "")
        got_host = dom.get("normal", "") if isinstance(dom, dict) else getattr(dom, "normal", "")
        if expected_host and got_host and got_host.rstrip("/") != expected_host.rstrip("/"):
            issues.append(_issue(
                "error", "profile_domain_mismatch",
                f"domain_selection.normal={got_host!r} != {expected_host!r} for idc {exp_idc}",
            ))

    # ---- duplicate identifiers inside one profile ----
    pure_ids: dict[str, str] = {}
    for name in _PURE_ID_FIELDS:
        val = str(getattr(device, name, "") or "").strip()
        if not val:
            continue
        if name == "idfa" and val == _ZERO_IDFA:
            continue
        pure_ids[name] = val
    seen: dict[str, str] = {}
    for name, val in pure_ids.items():
        if val in seen:
            issues.append(_issue(
                "error", "profile_duplicate_ids",
                f"{name} duplicates {seen[val]} inside one profile",
            ))
        else:
            seen[val] = name

    # ---- platform specific ----
    if plat == "ios":
        issues.extend(_validate_ios(device, params, region, allowed_carriers, store_cc))
    else:
        issues.extend(_validate_android(device, params, region, allowed_carriers, store_cc))
        # Raw imported cookies must agree with the profile's store_idc; a
        # no1a/maliva or conflicting raw header is a register-wire hazard
        # (register_device() rewrites store-idc to maliva while registering).
        raw_cookie_idcs: list[str] = []
        for part in str(getattr(device, "_raw_cookies", "") or "").split(";"):
            key, sep, val = part.strip().partition("=")
            if sep and key.strip().lower() in _REGISTER_WIRE_COOKIE_KEYS and val.strip():
                raw_cookie_idcs.append(val.strip().lower())
        if len(set(raw_cookie_idcs)) > 1:
            issues.append(_issue(
                "error", "profile_raw_cookie_idc_conflict",
                f"_raw_cookies carries conflicting store-idc values {sorted(set(raw_cookie_idcs))}",
            ))
        elif raw_cookie_idcs:
            expected_raw_idc = got_idc or resolve_region(region).default_idc
            if raw_cookie_idcs[0] != expected_raw_idc:
                issues.append(_issue(
                    "error", "profile_raw_cookie_idc_mismatch",
                    f"_raw_cookies store-idc={raw_cookie_idcs[0]!r} != profile store_idc "
                    f"{expected_raw_idc!r} for {region}/{app_version}",
                ))

    # ---- fresh-state check (no copied session/MSSDK/guard state) ----
    if fresh:
        issues.extend(_validate_fresh(device, plat))
    return issues


def _validate_ios(
    device: Any,
    params: dict[str, Any],
    region: str,
    allowed_carriers: tuple[tuple[str, str], ...],
    store_cc: str,
) -> list[AuditIssue]:
    from ..profiles.ios import (
        IPHONE_HARDWARE_SPECS,
        IPHONE_MODELS,
        OS_VERSIONS,
        get_ios_build,
        resolve_ios_os_api,
    )

    issues: list[AuditIssue] = []
    model = str(getattr(device, "device_type", "") or "")
    os_version = str(getattr(device, "os_version", "") or "")
    app_version = str(getattr(device, "app_version", "") or "")

    if model in _LEGACY_IOS_MODELS or os_version in _LEGACY_IOS_OS:
        issues.append(_issue(
            "error", "profile_legacy_capture_device",
            f"{model}/{os_version} is the jailbroken capture-legacy device profile (iPhone9,4/D111AP/15.8.8)",
        ))
    if model not in IPHONE_MODELS or model not in IPHONE_HARDWARE_SPECS:
        issues.append(_issue(
            "error", "profile_ios_model_unsupported",
            f"iOS model {model!r} has no complete hardware spec (would fall back to another model's spec)",
        ))
    else:
        spec = IPHONE_HARDWARE_SPECS[model]
        hw = getattr(device, "hardware_info", None)
        hw_model = str(getattr(hw, "hw_model", "") or "")
        if hw_model != spec["hw_model"]:
            issues.append(_issue(
                "error", "profile_ios_hw_model_mismatch",
                f"hardware_info.hw_model={hw_model!r} != {spec['hw_model']!r} for {model}",
            ))
        exp_res, exp_dpi = IPHONE_MODELS[model]
        got_res = str(getattr(device, "resolution", "") or "").replace("*", "x")
        if got_res != exp_res.replace("*", "x"):
            issues.append(_issue(
                "error", "profile_ios_resolution_mismatch",
                f"resolution={got_res!r} != {exp_res!r} for {model}",
            ))
        if int(getattr(device, "dpi", 0) or 0) != int(exp_dpi):
            issues.append(_issue(
                "error", "profile_ios_dpi_mismatch",
                f"dpi={getattr(device, 'dpi', None)} != {exp_dpi} for {model}",
            ))
        os_choices = IOS_MODEL_OS.get(model)
        if os_choices and os_version not in os_choices:
            issues.append(_issue(
                "error", "profile_ios_os_model_mismatch",
                f"os_version={os_version!r} not realistic for {model} {os_choices}",
            ))
        if not os_choices and os_version not in OS_VERSIONS:
            issues.append(_issue(
                "error", "profile_ios_os_model_mismatch",
                f"os_version={os_version!r} not in {OS_VERSIONS}",
            ))

    build = get_ios_build(app_version)
    if app_version != IOS_REGISTRATION_VERSION:
        issues.append(_issue(
            "warning", "profile_ios_version_not_483",
            f"app_version={app_version!r} (registration profile targets {IOS_REGISTRATION_VERSION})",
        ))
    if str(getattr(device, "version_code", "") or "") != app_version:
        issues.append(_issue(
            "error", "profile_ios_version_code_mismatch",
            f"version_code={getattr(device, 'version_code', '')!r} != app_version {app_version!r}",
        ))
    if str(getattr(device, "build_number", "") or "") != build.build_number:
        issues.append(_issue(
            "error", "profile_ios_build_number_mismatch",
            f"build_number={getattr(device, 'build_number', '')!r} != {build.build_number!r}",
        ))
    exp_os_api = resolve_ios_os_api(os_version, build.os_api or "18")
    if str(getattr(device, "os_api", "") or "") != exp_os_api:
        issues.append(_issue(
            "error", "profile_ios_os_api_mismatch",
            f"os_api={getattr(device, 'os_api', '')!r} != {exp_os_api!r} for iOS {os_version}",
        ))
    if str(getattr(device, "channel", "") or "") != "App Store":
        issues.append(_issue("error", "profile_ios_channel_mismatch", "channel must be 'App Store'"))

    # identifier formats
    did = str(getattr(device, "device_id", "") or "")
    iid = str(getattr(device, "install_id", "") or "")
    if not _DIGITS19_RE.match(did):
        issues.append(_issue("error", "profile_ios_device_id_format", f"device_id {did!r} is not 19 digits"))
    if not _DIGITS19_RE.match(iid):
        issues.append(_issue("error", "profile_ios_install_id_format", f"install_id {iid!r} is not 19 digits"))
    if str(getattr(device, "iid", "") or "") != iid:
        issues.append(_issue("error", "profile_ios_iid_mismatch", "iid must equal install_id"))
    openudid = str(getattr(device, "openudid", "") or "")
    if not _HEX40_RE.match(openudid):
        issues.append(_issue("error", "profile_ios_openudid_format", "openudid must be 40 lowercase hex chars"))
    for name in ("cdid", "clientudid", "idfv"):
        val = str(getattr(device, name, "") or "")
        if not _UUID_UPPER_RE.match(val):
            issues.append(_issue("error", f"profile_ios_{name}_format", f"{name} must be uppercase UUID"))
    idfa = str(getattr(device, "idfa", "") or "")
    if idfa != _ZERO_IDFA and not _UUID_UPPER_RE.match(idfa):
        issues.append(_issue("error", "profile_ios_idfa_format", "idfa must be zero UUID or uppercase UUID"))

    # geo field wiring
    pns = str(getattr(device, "pns_region", "") or "")
    exp_pns = resolve_region(region).pns_region
    if pns and pns != exp_pns:
        issues.append(_issue(
            "error", "profile_ios_pns_mismatch",
            f"pns_region={pns!r} != {exp_pns!r} for {region}",
        ))
    elif not pns:
        issues.append(_issue("warning", "profile_ios_pns_missing", "pns_region is empty"))
    for name in ("sys_region", "op_region", "residence", "current_region"):
        val = str(getattr(device, name, "") or "").strip().upper()
        if not val:
            issues.append(_issue("warning", f"profile_ios_{name}_missing", f"{name} is empty"))
        elif val != region:
            issues.append(_issue(
                "error", f"profile_ios_{name}_mismatch",
                f"{name}={val!r} != region={region!r}",
            ))
    locale = str(getattr(device, "locale", "") or "")
    lang = str(getattr(device, "language", "") or "")
    exp_locale = resolve_region(region, language=lang).locale if lang else ""
    if locale != exp_locale:
        issues.append(_issue(
            "error", "profile_ios_locale_mismatch",
            f"locale={locale!r} != {exp_locale!r}",
        ))
    ua = str(getattr(device, "user_agent", "") or "")
    if f"(iPhone; iOS {os_version}; {lang}_{region}) Cronet" not in ua:
        issues.append(_issue(
            "error", "profile_ios_ua_mismatch",
            f"UA {ua!r} does not match iOS {os_version}/{lang}_{region} Cronet format",
        ))
    if str(getattr(device, "device_platform", "") or "") != "iphone":
        issues.append(_issue("error", "profile_ios_platform_mismatch", "device_platform must be 'iphone'"))
    if store_cc and str(getattr(device, "store_country_code", "")).upper() != region:
        issues.append(_issue("error", "profile_ios_store_country_mismatch", "store country != region"))
    # 48.3.0 wire parity: 28-key common block keeps carrier_region/mcc_mnc blank
    if app_version == IOS_REGISTRATION_VERSION:
        if params.get("carrier_region") not in ("", None) or params.get("mcc_mnc") not in ("", None):
            issues.append(_issue(
                "warning", "profile_ios_carrier_explicit",
                "iOS 48.3.0 common block should keep carrier_region/mcc_mnc blank; "
                "device was built with explicit carrier flags (differs from live capture)",
            ))
    return issues


def _validate_android(
    device: Any,
    params: dict[str, Any],
    region: str,
    allowed_carriers: tuple[tuple[str, str], ...],
    store_cc: str,
) -> list[AuditIssue]:
    from ..android.device import DEVICE_PROFILES, OS_VERSION_MAP
    from ..profiles.android import ANDROID_HARDWARE_SPECS

    issues: list[AuditIssue] = []
    model = str(getattr(device, "device_type", "") or "")
    os_version = str(getattr(device, "os_version", "") or "")
    app_version = str(getattr(device, "app_version", "") or "")

    if app_version != ANDROID_REGISTRATION_VERSION:
        issues.append(_issue(
            "warning", "profile_android_version_not_4824",
            f"app_version={app_version!r} (registration profile targets {ANDROID_REGISTRATION_VERSION})",
        ))
    if model not in DEVICE_PROFILES or model not in ANDROID_HARDWARE_SPECS:
        issues.append(_issue(
            "error", "profile_android_model_unsupported",
            f"Android model {model!r} is missing from DEVICE_PROFILES/ANDROID_HARDWARE_SPECS",
        ))
    else:
        spec = ANDROID_HARDWARE_SPECS[model]
        brand = DEVICE_PROFILES[model]["brand"]
        if str(getattr(device, "device_brand", "") or "") != brand:
            issues.append(_issue(
                "error", "profile_android_brand_mismatch",
                f"device_brand={getattr(device, 'device_brand', '')!r} != {brand!r} for {model}",
            ))
        hw = getattr(device, "hardware_info", None)
        hw_model = str(getattr(hw, "hw_model", "") or "")
        if hw_model != spec["hw_model"]:
            issues.append(_issue(
                "error", "profile_android_hw_model_mismatch",
                f"hardware_info.hw_model={hw_model!r} != {spec['hw_model']!r} for {model}",
            ))
        got_res = str(getattr(device, "resolution", "") or "").replace("*", "x")
        if got_res != str(spec["res"]).replace("*", "x"):
            issues.append(_issue(
                "error", "profile_android_resolution_mismatch",
                f"resolution={got_res!r} != {spec['res']!r} for {model}",
            ))
        if int(getattr(device, "dpi", 0) or 0) != int(spec["dpi"]):
            issues.append(_issue(
                "error", "profile_android_dpi_mismatch",
                f"dpi={getattr(device, 'dpi', None)} != {spec['dpi']} for {model}",
            ))
        os_choices = ANDROID_MODEL_OS.get(model)
        if os_choices and os_version not in os_choices:
            issues.append(_issue(
                "error", "profile_android_os_model_mismatch",
                f"os_version={os_version!r} not realistic for {model} {os_choices}",
            ))
        soc = str(getattr(device, "soc", "") or "")
        if not soc:
            issues.append(_issue("error", "profile_android_soc_missing", "soc is empty"))
        elif brand == "google" and "tensor" not in soc:
            issues.append(_issue(
                "error", "profile_android_soc_mismatch",
                f"Pixel {model} soc={soc!r} (expected tensor family)",
            ))
        elif brand == "samsung" and soc in ("tensor",):
            issues.append(_issue("error", "profile_android_soc_mismatch", f"Samsung {model} soc={soc!r}"))
        rom = str(getattr(device, "rom", "") or "")
        rom_version = str(getattr(device, "rom_version", "") or "")
        if brand in ("samsung", "Xiaomi", "OnePlus", "vivo") and not rom:
            issues.append(_issue("error", "profile_android_rom_missing", f"rom is empty for {brand} {model}"))
        if brand == "samsung" and not rom_version:
            issues.append(_issue(
                "error", "profile_android_rom_version_missing",
                f"rom_version is empty for Samsung {model}",
            ))

    if os_version not in OS_VERSION_MAP:
        issues.append(_issue(
            "error", "profile_android_os_unknown",
            f"os_version={os_version!r} not in {sorted(OS_VERSION_MAP)}",
        ))
    else:
        exp_api, exp_build = OS_VERSION_MAP[os_version]
        if str(getattr(device, "os_api", "") or "") != exp_api:
            issues.append(_issue(
                "error", "profile_android_os_api_mismatch",
                f"os_api={getattr(device, 'os_api', '')!r} != {exp_api!r} for Android {os_version}",
            ))
        if str(getattr(device, "build_id", "") or "") != exp_build:
            issues.append(_issue(
                "error", "profile_android_build_id_mismatch",
                f"build_id={getattr(device, 'build_id', '')!r} != {exp_build!r} for Android {os_version}",
            ))
    if str(getattr(device, "cpu_abi", "") or "") != "arm64-v8a":
        issues.append(_issue("error", "profile_android_abi_mismatch", "cpu_abi must be arm64-v8a"))
    if "arm64-v8a" not in str(getattr(device, "cpu_abilist", "") or ""):
        issues.append(_issue("error", "profile_android_abilist_mismatch", "cpu_abilist must include arm64-v8a"))

    did = str(getattr(device, "device_id", "") or "")
    iid = str(getattr(device, "install_id", "") or "")
    if not _DIGITS19_RE.match(did):
        issues.append(_issue("error", "profile_android_device_id_format", f"device_id {did!r} is not 19 digits"))
    if not _DIGITS19_RE.match(iid):
        issues.append(_issue("error", "profile_android_install_id_format", f"install_id {iid!r} is not 19 digits"))
    if str(getattr(device, "iid", "") or "") != iid:
        issues.append(_issue("error", "profile_android_iid_mismatch", "iid must equal install_id"))
    openudid = str(getattr(device, "openudid", "") or "")
    if not _HEX16_RE.match(openudid):
        issues.append(_issue("error", "profile_android_openudid_format", "openudid must be 16 lowercase hex chars"))
    for name in ("cdid", "clientudid", "google_aid"):
        val = str(getattr(device, name, "") or "")
        if not _UUID_LOWER_RE.match(val):
            issues.append(_issue("error", f"profile_android_{name}_format", f"{name} must be lowercase UUID4"))
    seed = str(getattr(device, "mssdk_seed", "") or "")
    if not _HEX8_RE.match(seed):
        issues.append(_issue("error", "profile_android_mssdk_seed_format", "mssdk_seed must be 8 hex chars"))
    install_ts = int(getattr(device, "last_install_time", 0) or 0)
    if install_ts <= 0:
        issues.append(_issue("error", "profile_android_install_time_missing", "last_install_time is not set"))
    elif seed and seed != struct.pack(">I", install_ts & 0xFFFFFFFF).hex():
        issues.append(_issue(
            "error", "profile_android_mssdk_seed_mismatch",
            "mssdk_seed is not derived from last_install_time",
        ))

    lang = str(getattr(device, "language", "") or "")
    ua = str(getattr(device, "user_agent", "") or "")
    vc = str(getattr(device, "version_code", "") or "")
    build_id = str(getattr(device, "build_id", "") or "")
    expected_frag = f"Android {os_version}; {lang}_{region}; {model}; Build/{build_id};"
    if expected_frag not in ua:
        issues.append(_issue(
            "error", "profile_android_ua_mismatch",
            f"UA {ua!r} does not contain {expected_frag!r}",
        ))
    if not ua.startswith(f"com.zhiliaoapp.musically/{vc} "):
        issues.append(_issue(
            "error", "profile_android_ua_version_mismatch",
            f"UA does not start with package/version_code {vc!r}",
        ))
    if str(getattr(device, "device_platform", "")) and getattr(device, "device_platform") != "android":
        pass  # Android Device has no device_platform attribute; common_params covers it
    if params.get("device_platform") != "android":
        issues.append(_issue("error", "profile_android_platform_mismatch", "device_platform must be 'android'"))
    if params.get("mcc_mnc") != str(getattr(device, "mcc_mnc", "")):
        issues.append(_issue("error", "profile_android_params_mcc_mismatch", "common params mcc_mnc drift"))
    if params.get("os_version") != os_version:
        issues.append(_issue("error", "profile_android_params_os_mismatch", "common params os_version drift"))
    if str(params.get("device_type") or "") != model:
        issues.append(_issue("error", "profile_android_params_model_mismatch", "common params device_type drift"))
    return issues


def _validate_fresh(device: Any, plat: str) -> list[AuditIssue]:
    issues: list[AuditIssue] = []
    session_fields = (
        "session_id", "sid_tt", "uid_tt", "multi_sids", "token", "user_id",
        "device_token", "ttreq", "odin_tt", "msToken", "d_ticket", "cmpl_token",
        "sid_guard", "store_country_sign", "buyer_token", "passport_csrf_token",
        "passport_csrf_token_default", "ts_sign", "guard_priv_d", "opti_ut",
        "dtoken_sign", "ttwid", "sid_ucp_v1", "ssid_ucp_v1", "bd_client_key",
    )
    for name in session_fields:
        if not hasattr(device, name):
            continue
        if str(getattr(device, name, "") or "").strip() not in ("", "0"):
            issues.append(_issue(
                "error", "profile_not_fresh_session",
                f"fresh registration profile must not carry {name} (reused account/session state)",
            ))
    raw_cookies = str(getattr(device, "_raw_cookies", "") or "").strip()
    if raw_cookies:
        unexpected = [
            k for k in _cookie_header_keys(raw_cookies) if k not in _FRESH_DERIVED_COOKIES
        ]
        if unexpected:
            issues.append(_issue(
                "error", "profile_not_fresh_cookies",
                "fresh registration profile must not carry session/guard cookies "
                f"(found: {', '.join(sorted(set(unexpected)))})",
            ))
    mssdk = getattr(device, "mssdk", None)
    if mssdk is not None:
        for name in (
            "token", "dynamic_seed", "f16_token", "f18_token", "f24_blob",
            "f32_token", "dctoken", "dc_at", "lanusk", "report_string",
            "mssdk_id2", "mssdk_id3",
        ):
            val = mssdk.get(name) if isinstance(mssdk, dict) else getattr(mssdk, name, "")
            if str(val or "").strip():
                issues.append(_issue(
                    "error", "profile_not_fresh_mssdk",
                    f"fresh registration profile must not carry mssdk.{name} (cross-device attestation clone)",
                ))
        mid = mssdk.get("mssdk_id") if isinstance(mssdk, dict) else getattr(mssdk, "mssdk_id", "")
        if not _UUID_RE.match(str(mid or "")):
            issues.append(_issue(
                "error", "profile_mssdk_id_invalid",
                "mssdk.mssdk_id must be a fresh per-device UUID",
            ))
    rec = getattr(device, "record", None)
    if rec is not None:
        getter = rec.get if isinstance(rec, dict) else (lambda k, d=None: getattr(rec, k, d))
        for name in ("sign_count", "report_count", "setting_count", "report_fail_count",
                     "report_success_count", "action_incremental", "app_usage", "last_sign_time"):
            if int(getter(name, 0) or 0) != 0:
                issues.append(_issue(
                    "error", "profile_not_fresh_record",
                    f"fresh registration profile must have record.{name}=0 (got {getter(name, 0)})",
                ))
        if int(getter("app_launch_time", 0) or 0) <= 0:
            issues.append(_issue(
                "error", "profile_record_launch_missing",
                "record.app_launch_time must be > 0",
            ))
    else:
        issues.append(_issue("error", "profile_record_missing", "record telemetry is missing"))
    # device-level dynamic_version/dyn_version must not pin a capture session
    dyn = getattr(device, "dyn_version", None)
    if dyn is not None:
        issues.append(_issue(
            "warning", "profile_dyn_version_pinned",
            f"fresh profile pins mssdk.dyn_version={dyn}; leave it None until per-device MSSDK enrollment",
        ))
    return issues


__all__ = [
    "ANDROID_REGISTRATION_VERSION",
    "IOS_REGISTRATION_VERSION",
    "REGISTER_WIRE_IDC",
    "RegisterWireSnapshot",
    "RegistrationProfileFactory",
    "create_registration_profile",
    "find_shared_identities",
    "identity_hashes",
    "prepare_for_register",
    "register_wire_issues",
    "restore_after_register",
    "validate_device_profile",
]
