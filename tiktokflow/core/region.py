"""Geographic region, timezone, GeoNames PNS, and IDC host lookup tables."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RegionProfile:
    """Immutable locale/timezone/routing metadata for an ISO country code."""

    code: str
    language: str
    locale: str
    accept_language: str
    tz_name: str
    tz_offset: str
    pns_region: str
    default_idc: str


IDC_BASE_URLS: dict[str, str] = {
    "alisg": "https://api32-core-alisg.tiktokv.com",
    "maliva": "https://api16-normal-c-useast2a.tiktokv.com",
    "useast2a": "https://api16-normal-c-useast2a.tiktokv.com",
    "useast5": "https://api16-normal-c-useast2a.tiktokv.com",
    "eu-ttp": "https://api16-normal-c-useast2a.tiktokv.com",
    "ycru": "https://api16-normal-ycru.tiktokv.com",
}


REGION_TABLE: dict[str, RegionProfile] = {
    "US": RegionProfile("US", "en", "en-US", "en-US,en;q=0.9", "America/New_York", "-14400", "US|6252001", "useast2a"),
    "UA": RegionProfile("UA", "ru", "ru-RU", "ru-RU,ru;q=0.9,uk-UA;q=0.8,en;q=0.7", "Europe/Kyiv", "7200", "UA|690791|703446", "alisg"),
    "RU": RegionProfile("RU", "ru", "ru-RU", "ru-RU,ru;q=0.9,en;q=0.8", "Europe/Moscow", "10800", "RU|2017370", "alisg"),
    "GB": RegionProfile("GB", "en", "en-GB", "en-GB,en;q=0.9", "Europe/London", "0", "GB|2635167", "maliva"),
    "DE": RegionProfile("DE", "de", "de-DE", "de-DE,de;q=0.9,en;q=0.8", "Europe/Berlin", "3600", "DE|2921044", "maliva"),
    "PL": RegionProfile("PL", "pl", "pl-PL", "pl-PL,pl;q=0.9,en;q=0.8", "Europe/Warsaw", "3600", "PL|798544", "maliva"),
    "FR": RegionProfile("FR", "fr", "fr-FR", "fr-FR,fr;q=0.9,en;q=0.8", "Europe/Paris", "3600", "FR|3017382", "maliva"),
    "ES": RegionProfile("ES", "es", "es-ES", "es-ES,es;q=0.9,en;q=0.8", "Europe/Madrid", "3600", "ES|2510769", "maliva"),
    "IT": RegionProfile("IT", "it", "it-IT", "it-IT,it;q=0.9,en;q=0.8", "Europe/Rome", "3600", "IT|3175395", "maliva"),
    "TR": RegionProfile("TR", "tr", "tr-TR", "tr-TR,tr;q=0.9,en;q=0.8", "Europe/Istanbul", "10800", "TR|298795", "alisg"),
    "BR": RegionProfile("BR", "pt", "pt-BR", "pt-BR,pt;q=0.9,en;q=0.8", "America/Sao_Paulo", "-10800", "BR|3469034", "useast2a"),
    "KZ": RegionProfile("KZ", "ru", "ru-KZ", "ru-KZ,ru;q=0.9,kk;q=0.8,en;q=0.7", "Asia/Almaty", "18000", "KZ|1522867", "alisg"),
    "BY": RegionProfile("BY", "ru", "ru-BY", "ru-BY,ru;q=0.9,be;q=0.8,en;q=0.7", "Europe/Minsk", "10800", "BY|630336", "alisg"),
    "CA": RegionProfile("CA", "en", "en-CA", "en-CA,en;q=0.9", "America/Toronto", "-18000", "CA|6251999", "useast2a"),
    "AU": RegionProfile("AU", "en", "en-AU", "en-AU,en;q=0.9", "Australia/Sydney", "36000", "AU|2077456", "alisg"),
    "JP": RegionProfile("JP", "ja", "ja-JP", "ja-JP,ja;q=0.9,en;q=0.8", "Asia/Tokyo", "32400", "JP|1861060", "alisg"),
    "KR": RegionProfile("KR", "ko", "ko-KR", "ko-KR,ko;q=0.9,en;q=0.8", "Asia/Seoul", "32400", "KR|1835841", "alisg"),
}


def resolve_region(code: str) -> RegionProfile:
    """Resolve an ISO 3166-1 alpha-2 country code into a RegionProfile."""
    c = (code or "US").strip().upper()
    if c in REGION_TABLE:
        return REGION_TABLE[c]
    return RegionProfile(
        code=c,
        language="en",
        locale=f"en-{c}",
        accept_language=f"en-{c},en;q=0.9",
        tz_name="UTC",
        tz_offset="0",
        pns_region=c,
        default_idc="alisg",
    )


def resolve_idc_base_url(store_idc: str, *, default: str) -> str:
    """Map a TikTok store-idc token to its regional API base URL."""
    idc = (store_idc or "").strip().lower()
    if idc in IDC_BASE_URLS:
        return IDC_BASE_URLS[idc]
    return default
