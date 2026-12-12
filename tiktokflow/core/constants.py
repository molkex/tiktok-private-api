"""Shared mobile API constants (host bases & app identifiers, OS-agnostic)."""
from __future__ import annotations

TIKTOK_AID = "1233"
TIKTOK_APP_NAME = "musical_ly"

API_HOST = "api16-normal-c-useast2a.tiktokv.com"
API_BASE = f"https://{API_HOST}"
YCRU_HOST = "api16-normal-ycru.tiktokv.com"
YCRU_BASE = f"https://{YCRU_HOST}"
SEARCH_HOST = "search.tiktokv.com"
SEARCH_BASE = f"https://{SEARCH_HOST}"
USDS_HOST = "api16-normal-useast5.us.tiktokv.com"
USDS_BASE = f"https://{USDS_HOST}"

DEVICE_REGISTER_URL = "https://log.snssdk.com/service/2/device_register/"

__all__ = [
    "TIKTOK_AID",
    "TIKTOK_APP_NAME",
    "API_HOST",
    "API_BASE",
    "YCRU_HOST",
    "YCRU_BASE",
    "SEARCH_HOST",
    "SEARCH_BASE",
    "USDS_HOST",
    "USDS_BASE",
    "DEVICE_REGISTER_URL",
]
