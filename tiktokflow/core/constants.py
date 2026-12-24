"""Shared mobile API constants (host bases & app identifiers, OS-agnostic)."""
from __future__ import annotations

TIKTOK_AID = "1233"
TIKTOK_APP_NAME = "musical_ly"

# TikTok Lite (Android: com.zhiliaoapp.musically.go).
# Note: Targeting aid="1340" on /v1/sign requires an explicit verified
# license_id supplied by the caller; no unverified Lite license_id is bundled.
TIKTOK_LITE_APP_ID = "1340"
TIKTOK_LITE_APP_NAME = "musically_lite"
TIKTOK_LITE_PACKAGE = "com.zhiliaoapp.musically.go"

API_HOST = "api16-normal-c-useast2a.tiktokv.com"
API_BASE = f"https://{API_HOST}"
YCRU_HOST = "api16-normal-ycru.tiktokv.com"
YCRU_BASE = f"https://{YCRU_HOST}"
SEARCH_HOST = "search.tiktokv.com"
SEARCH_BASE = f"https://{SEARCH_HOST}"
USDS_HOST = "api16-normal-useast5.us.tiktokv.com"
USDS_BASE = f"https://{USDS_HOST}"

DEVICE_REGISTER_URL = "https://log.snssdk.com/service/2/device_register/"


def _parse_positive_int(value: str | int, *, name: str) -> int:
    """Parse a positive integer (or ASCII digit string)."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive integer or digit string, got {value!r}")
    if isinstance(value, int):
        if value <= 0:
            raise ValueError(f"{name} must be > 0, got {value}")
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned or not cleaned.isascii() or not cleaned.isdigit():
            raise ValueError(f"{name} must be a positive integer string, got {value!r}")
        parsed = int(cleaned)
        if parsed <= 0:
            raise ValueError(f"{name} must be > 0, got {value!r}")
        return parsed
    raise ValueError(
        f"{name} must be a positive integer or digit string, got {type(value).__name__}"
    )


def normalize_aid(
    aid: str | int | None = None,
    *,
    default: str = TIKTOK_AID,
) -> str:
    """Validate and normalize an app ID (``aid``) as a positive integer string.

    When ``aid`` is ``None`` or ``""``, returns ``default`` (``"1233"``).
    """
    if aid is None or aid == "":
        return str(_parse_positive_int(default, name="aid"))
    return str(_parse_positive_int(aid, name="aid"))


def normalize_license_id(license_id: str | int) -> int:
    """Validate and normalize a ``license_id`` as a positive integer."""
    return _parse_positive_int(license_id, name="license_id")


__all__ = [
    "TIKTOK_AID",
    "TIKTOK_APP_NAME",
    "TIKTOK_LITE_APP_ID",
    "TIKTOK_LITE_APP_NAME",
    "TIKTOK_LITE_PACKAGE",
    "API_HOST",
    "API_BASE",
    "YCRU_HOST",
    "YCRU_BASE",
    "SEARCH_HOST",
    "SEARCH_BASE",
    "USDS_HOST",
    "USDS_BASE",
    "DEVICE_REGISTER_URL",
    "normalize_aid",
    "normalize_license_id",
]
