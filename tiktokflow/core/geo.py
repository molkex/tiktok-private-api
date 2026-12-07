"""Dynamic proxy IP geolocation (country + IANA timezone) with TTL caching."""
from __future__ import annotations

import time
from dataclasses import dataclass

from .region import RegionProfile, resolve_region

_GEO_CACHE_TTL_S = 300.0
_GEO_CACHE: dict[str, tuple[float, "GeoProbeResult"]] = {}


@dataclass(frozen=True)
class GeoProbeResult:
    """Result of probing the egress IP through an optional proxy."""

    ip: str
    country_code: str
    tz_name: str
    tz_offset: str
    region_profile: RegionProfile
    isp: str = ""
    asn: str = ""
    carrier: str = ""
    mcc_mnc: str = ""


_ISP_CARRIER_RULES: tuple[tuple[str, str, str, str], ...] = (
    ("UA", "vodafone", "Vodafone UA", "25501"),
    ("UA", "vf ukraine", "Vodafone UA", "25501"),
    ("UA", "kyivstar", "Kyivstar", "25503"),
    ("UA", "lifecell", "lifecell", "25506"),
    ("PL", "orange", "Orange", "26003"),
    ("PL", "play", "Play", "26006"),
    ("PL", "p4", "Play", "26006"),
    ("PL", "t-mobile", "T-Mobile.pl", "26002"),
    ("PL", "polkomtel", "Plus", "26001"),
    ("DE", "telekom", "Telekom.de", "26201"),
    ("DE", "vodafone", "Vodafone.de", "26202"),
    ("DE", "telefonica", "o2-de", "26203"),
    ("US", "t-mobile", "T-Mobile", "310260"),
    ("US", "verizon", "Verizon", "311480"),
    ("US", "at&t", "AT&T", "310410"),
    ("GB", "vodafone", "Vodafone UK", "23415"),
    ("GB", "o2", "O2-UK", "23410"),
    ("GB", "three", "3", "23420"),
    ("GB", "ee", "EE", "23430"),
)


def match_carrier_from_isp(country_code: str, isp: str, fallback: RegionProfile) -> tuple[str, str]:
    """Match a country's mobile carrier & MCC/MNC from proxy ISP/ASN, falling back to RegionProfile."""
    cc = (country_code or "").upper()
    isp_low = (isp or "").lower()
    if cc and isp_low:
        for rule_cc, needle, carrier, mccmnc in _ISP_CARRIER_RULES:
            if rule_cc == cc and needle in isp_low:
                return carrier, mccmnc
    return fallback.carrier, fallback.mcc_mnc


def clear_geo_cache() -> None:
    """Clear the cached proxy geolocation results."""
    _GEO_CACHE.clear()


def _parse_geo_payload(data: dict) -> tuple[str, str, str, str, str] | None:
    # ip-api.com format
    if data.get("status") == "success" and data.get("countryCode"):
        return (
            str(data.get("query") or ""),
            str(data.get("countryCode") or "").upper(),
            str(data.get("timezone") or ""),
            str(data.get("isp") or ""),
            str(data.get("as") or ""),
        )
    # ipwho.is format
    if data.get("success") is True and data.get("country_code"):
        tz_obj = data.get("timezone")
        tz_id = tz_obj.get("id", "") if isinstance(tz_obj, dict) else str(tz_obj or "")
        conn = data.get("connection") or {}
        isp = str(conn.get("isp") or "") if isinstance(conn, dict) else ""
        asn = str(conn.get("asn") or "") if isinstance(conn, dict) else ""
        return (
            str(data.get("ip") or ""),
            str(data.get("country_code") or "").upper(),
            str(tz_id),
            isp,
            asn,
        )
    return None


def detect_geo_from_proxy(
    proxy: str | None = None,
    *,
    timeout: float = 5.0,
    use_cache: bool = True,
) -> GeoProbeResult | None:
    """Detect country code and live DST-aware timezone for the egress IP."""
    cache_key = (proxy or "").strip()
    now = time.monotonic()
    if use_cache and cache_key in _GEO_CACHE:
        ts, cached = _GEO_CACHE[cache_key]
        if now - ts < _GEO_CACHE_TTL_S:
            return cached

    try:
        import httpx
    except ImportError:
        return None

    endpoints = (
        "http://ip-api.com/json/?fields=status,countryCode,timezone,query,isp,as",
        "https://ipwho.is/",
    )
    try:
        with httpx.Client(proxy=proxy or None, timeout=timeout, follow_redirects=True) as client:
            for url in endpoints:
                try:
                    resp = client.get(url)
                    if resp.status_code != 200:
                        continue
                    parsed = _parse_geo_payload(resp.json())
                    if not parsed or not parsed[1]:
                        continue
                    ip, cc, tz_name, isp, asn = parsed
                    profile = resolve_region(cc, tz_name=tz_name or None)
                    carrier, mcc_mnc = match_carrier_from_isp(cc, f"{isp} {asn}", profile)
                    result = GeoProbeResult(
                        ip=ip,
                        country_code=profile.code,
                        tz_name=profile.tz_name,
                        tz_offset=profile.tz_offset,
                        region_profile=profile,
                        isp=isp,
                        asn=asn,
                        carrier=carrier,
                        mcc_mnc=mcc_mnc,
                    )
                    if use_cache:
                        _GEO_CACHE[cache_key] = (now, result)
                    return result
                except Exception:
                    continue
    except Exception:
        return None
    return None
