"""Geographic region, DST-aware timezone, GeoNames PNS, and IDC host resolution."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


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
    "US": RegionProfile("US", "en", "en-US", "en-US,en;q=0.9", "America/New_York", "-18000", "US|6252001", "useast2a"),
    "UA": RegionProfile("UA", "ru", "ru-RU", "ru-RU,ru;q=0.9,uk-UA;q=0.8,en;q=0.7", "Europe/Kyiv", "7200", "UA|690791|703446", "alisg"),
    "RU": RegionProfile("RU", "ru", "ru-RU", "ru-RU,ru;q=0.9,en;q=0.8", "Europe/Moscow", "10800", "RU|2017370", "alisg"),
    "GB": RegionProfile("GB", "en", "en-GB", "en-GB,en;q=0.9", "Europe/London", "0", "GB|2635167", "maliva"),
    "DE": RegionProfile("DE", "de", "de-DE", "de-DE,de;q=0.9,en;q=0.8", "Europe/Berlin", "3600", "DE|2921044", "maliva"),
    "PL": RegionProfile("PL", "pl", "pl-PL", "pl-PL,pl;q=0.9,en;q=0.8", "Europe/Warsaw", "3600", "PL|798544", "maliva"),
    "FR": RegionProfile("FR", "fr", "fr-FR", "fr-FR,fr;q=0.9,en;q=0.8", "Europe/Paris", "3600", "FR|3017382", "maliva"),
    "ES": RegionProfile("ES", "es", "es-ES", "es-ES,es;q=0.9,en;q=0.8", "Europe/Madrid", "3600", "ES|2510769", "maliva"),
    "IT": RegionProfile("IT", "it", "it-IT", "it-IT,it;q=0.9,en;q=0.8", "Europe/Rome", "3600", "IT|3175395", "maliva"),
    "NL": RegionProfile("NL", "nl", "nl-NL", "nl-NL,nl;q=0.9,en;q=0.8", "Europe/Amsterdam", "3600", "NL|2750405", "maliva"),
    "SE": RegionProfile("SE", "sv", "sv-SE", "sv-SE,sv;q=0.9,en;q=0.8", "Europe/Stockholm", "3600", "SE|2661886", "maliva"),
    "NO": RegionProfile("NO", "nb", "nb-NO", "nb-NO,nb;q=0.9,en;q=0.8", "Europe/Oslo", "3600", "NO|3144096", "maliva"),
    "FI": RegionProfile("FI", "fi", "fi-FI", "fi-FI,fi;q=0.9,en;q=0.8", "Europe/Helsinki", "7200", "FI|660013", "maliva"),
    "DK": RegionProfile("DK", "da", "da-DK", "da-DK,da;q=0.9,en;q=0.8", "Europe/Copenhagen", "3600", "DK|2623032", "maliva"),
    "CH": RegionProfile("CH", "de", "de-CH", "de-CH,de;q=0.9,fr-CH;q=0.8,en;q=0.7", "Europe/Zurich", "3600", "CH|2658434", "maliva"),
    "AT": RegionProfile("AT", "de", "de-AT", "de-AT,de;q=0.9,en;q=0.8", "Europe/Vienna", "3600", "AT|2782113", "maliva"),
    "BE": RegionProfile("BE", "nl", "nl-BE", "nl-BE,nl;q=0.9,fr-BE;q=0.8,en;q=0.7", "Europe/Brussels", "3600", "BE|2802361", "maliva"),
    "CZ": RegionProfile("CZ", "cs", "cs-CZ", "cs-CZ,cs;q=0.9,en;q=0.8", "Europe/Prague", "3600", "CZ|3077311", "maliva"),
    "RO": RegionProfile("RO", "ro", "ro-RO", "ro-RO,ro;q=0.9,en;q=0.8", "Europe/Bucharest", "7200", "RO|798549", "maliva"),
    "HU": RegionProfile("HU", "hu", "hu-HU", "hu-HU,hu;q=0.9,en;q=0.8", "Europe/Budapest", "3600", "HU|719819", "maliva"),
    "GR": RegionProfile("GR", "el", "el-GR", "el-GR,el;q=0.9,en;q=0.8", "Europe/Athens", "7200", "GR|390903", "maliva"),
    "PT": RegionProfile("PT", "pt", "pt-PT", "pt-PT,pt;q=0.9,en;q=0.8", "Europe/Lisbon", "0", "PT|2264397", "maliva"),
    "IE": RegionProfile("IE", "en", "en-IE", "en-IE,en;q=0.9", "Europe/Dublin", "0", "IE|2963597", "maliva"),
    "TR": RegionProfile("TR", "tr", "tr-TR", "tr-TR,tr;q=0.9,en;q=0.8", "Europe/Istanbul", "10800", "TR|298795", "alisg"),
    "BR": RegionProfile("BR", "pt", "pt-BR", "pt-BR,pt;q=0.9,en;q=0.8", "America/Sao_Paulo", "-10800", "BR|3469034", "useast2a"),
    "MX": RegionProfile("MX", "es", "es-MX", "es-MX,es;q=0.9,en;q=0.8", "America/Mexico_City", "-21600", "MX|3996063", "useast2a"),
    "AR": RegionProfile("AR", "es", "es-AR", "es-AR,es;q=0.9,en;q=0.8", "America/Argentina/Buenos_Aires", "-10800", "AR|3865483", "useast2a"),
    "CO": RegionProfile("CO", "es", "es-CO", "es-CO,es;q=0.9,en;q=0.8", "America/Bogota", "-18000", "CO|3686110", "useast2a"),
    "CL": RegionProfile("CL", "es", "es-CL", "es-CL,es;q=0.9,en;q=0.8", "America/Santiago", "-14400", "CL|3895114", "useast2a"),
    "CA": RegionProfile("CA", "en", "en-CA", "en-CA,en;q=0.9", "America/Toronto", "-18000", "CA|6251999", "useast2a"),
    "KZ": RegionProfile("KZ", "ru", "ru-KZ", "ru-KZ,ru;q=0.9,kk;q=0.8,en;q=0.7", "Asia/Almaty", "18000", "KZ|1522867", "alisg"),
    "BY": RegionProfile("BY", "ru", "ru-BY", "ru-BY,ru;q=0.9,be;q=0.8,en;q=0.7", "Europe/Minsk", "10800", "BY|630336", "alisg"),
    "AU": RegionProfile("AU", "en", "en-AU", "en-AU,en;q=0.9", "Australia/Sydney", "36000", "AU|2077456", "alisg"),
    "JP": RegionProfile("JP", "ja", "ja-JP", "ja-JP,ja;q=0.9,en;q=0.8", "Asia/Tokyo", "32400", "JP|1861060", "alisg"),
    "KR": RegionProfile("KR", "ko", "ko-KR", "ko-KR,ko;q=0.9,en;q=0.8", "Asia/Seoul", "32400", "KR|1835841", "alisg"),
    "ID": RegionProfile("ID", "id", "id-ID", "id-ID,id;q=0.9,en;q=0.8", "Asia/Jakarta", "25200", "ID|1643084", "alisg"),
    "VN": RegionProfile("VN", "vi", "vi-VN", "vi-VN,vi;q=0.9,en;q=0.8", "Asia/Ho_Chi_Minh", "25200", "VN|1562822", "alisg"),
    "TH": RegionProfile("TH", "th", "th-TH", "th-TH,th;q=0.9,en;q=0.8", "Asia/Bangkok", "25200", "TH|1605651", "alisg"),
    "PH": RegionProfile("PH", "en", "en-PH", "en-PH,en;q=0.9,tl;q=0.8", "Asia/Manila", "28800", "PH|1694008", "alisg"),
    "MY": RegionProfile("MY", "ms", "ms-MY", "ms-MY,ms;q=0.9,en;q=0.8", "Asia/Kuala_Lumpur", "28800", "MY|1733045", "alisg"),
    "SG": RegionProfile("SG", "en", "en-SG", "en-SG,en;q=0.9,zh;q=0.8", "Asia/Singapore", "28800", "SG|1880251", "alisg"),
    "IN": RegionProfile("IN", "en", "en-IN", "en-IN,en;q=0.9,hi;q=0.8", "Asia/Kolkata", "19800", "IN|1269750", "alisg"),
    "PK": RegionProfile("PK", "ur", "ur-PK", "ur-PK,ur;q=0.9,en;q=0.8", "Asia/Karachi", "18000", "PK|1168579", "alisg"),
    "SA": RegionProfile("SA", "ar", "ar-SA", "ar-SA,ar;q=0.9,en;q=0.8", "Asia/Riyadh", "10800", "SA|102358", "alisg"),
    "AE": RegionProfile("AE", "ar", "ar-AE", "ar-AE,ar;q=0.9,en;q=0.8", "Asia/Dubai", "14400", "AE|290557", "alisg"),
    "EG": RegionProfile("EG", "ar", "ar-EG", "ar-EG,ar;q=0.9,en;q=0.8", "Africa/Cairo", "7200", "EG|357994", "alisg"),
    "IL": RegionProfile("IL", "he", "he-IL", "he-IL,he;q=0.9,en;q=0.8", "Asia/Jerusalem", "7200", "IL|294640", "alisg"),
    "ZA": RegionProfile("ZA", "en", "en-ZA", "en-ZA,en;q=0.9", "Africa/Johannesburg", "7200", "ZA|953987", "alisg"),
    "NG": RegionProfile("NG", "en", "en-NG", "en-NG,en;q=0.9", "Africa/Lagos", "3600", "NG|2328926", "alisg"),
}


def live_utc_offset_seconds(
    tz_name: str,
    *,
    now: datetime | None = None,
    fallback: str = "0",
) -> str:
    """Compute DST-aware UTC offset in seconds for an IANA timezone via stdlib zoneinfo."""
    if not tz_name:
        return fallback
    try:
        zi = ZoneInfo(tz_name)
        ref = now or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        delta = ref.astimezone(zi).utcoffset()
        if delta is None:
            return fallback
        return str(int(delta.total_seconds()))
    except Exception:
        return fallback


def resolve_region(
    code: str,
    *,
    tz_name: str | None = None,
    language: str | None = None,
    now: datetime | None = None,
) -> RegionProfile:
    """Resolve an ISO country code into a RegionProfile with live DST-aware offset."""
    c = (code or "US").strip().upper()
    base = REGION_TABLE.get(c) or RegionProfile(
        code=c,
        language="en",
        locale=f"en-{c}",
        accept_language=f"en-{c},en;q=0.9",
        tz_name="UTC",
        tz_offset="0",
        pns_region=c,
        default_idc="alisg",
    )
    eff_tz = (tz_name or "").strip() or base.tz_name
    eff_offset = live_utc_offset_seconds(eff_tz, now=now, fallback=base.tz_offset)

    eff_lang = (language or "").strip() or base.language
    if language and eff_lang != base.language:
        eff_locale = f"{eff_lang}-{c}"
        eff_accept = f"{eff_locale},{eff_lang};q=0.9,en;q=0.7"
    else:
        eff_locale = base.locale
        eff_accept = base.accept_language

    return RegionProfile(
        code=base.code,
        language=eff_lang,
        locale=eff_locale,
        accept_language=eff_accept,
        tz_name=eff_tz,
        tz_offset=eff_offset,
        pns_region=base.pns_region,
        default_idc=base.default_idc,
    )


def resolve_idc_base_url(store_idc: str, *, default: str) -> str:
    """Map a TikTok store-idc token to its regional API base URL."""
    idc = (store_idc or "").strip().lower()
    if idc in IDC_BASE_URLS:
        return IDC_BASE_URLS[idc]
    return default
