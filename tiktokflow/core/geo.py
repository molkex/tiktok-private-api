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


def clear_geo_cache() -> None:
    """Clear the cached proxy geolocation results."""
    _GEO_CACHE.clear()


def _parse_geo_payload(data: dict) -> tuple[str, str, str] | None:
    # ip-api.com format
    if data.get("status") == "success" and data.get("countryCode"):
        return (
            str(data.get("query") or ""),
            str(data.get("countryCode") or "").upper(),
            str(data.get("timezone") or ""),
        )
    # ipwho.is format
    if data.get("success") is True and data.get("country_code"):
        tz_obj = data.get("timezone")
        tz_id = tz_obj.get("id", "") if isinstance(tz_obj, dict) else str(tz_obj or "")
        return (
            str(data.get("ip") or ""),
            str(data.get("country_code") or "").upper(),
            str(tz_id),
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
        "http://ip-api.com/json/?fields=status,countryCode,timezone,query",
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
                    ip, cc, tz_name = parsed
                    profile = resolve_region(cc, tz_name=tz_name or None)
                    result = GeoProbeResult(
                        ip=ip,
                        country_code=profile.code,
                        tz_name=profile.tz_name,
                        tz_offset=profile.tz_offset,
                        region_profile=profile,
                    )
                    if use_cache:
                        _GEO_CACHE[cache_key] = (now, result)
                    return result
                except Exception:
                    continue
    except Exception:
        return None
    return None
