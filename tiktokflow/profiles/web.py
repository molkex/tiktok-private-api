"""Web browser fingerprint profiles: desktop, mobile_ios, mobile_android."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WebProfile:
    variant: str
    user_agent: str
    impersonate: str
    sec_ch_ua: str
    sec_ch_ua_mobile: str
    sec_ch_ua_platform: str
    is_mobile: bool


WEB_PROFILES: dict[str, WebProfile] = {
    "desktop": WebProfile(
        variant="desktop",
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/146.0.0.0 Safari/537.36"
        ),
        impersonate="chrome146",
        sec_ch_ua='"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
        sec_ch_ua_mobile="?0",
        sec_ch_ua_platform='"Windows"',
        is_mobile=False,
    ),
    "mobile_ios": WebProfile(
        variant="mobile_ios",
        user_agent=(
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Version/18.1 Mobile/15E148 Safari/604.1"
        ),
        impersonate="safari18_0_ios",
        sec_ch_ua="",
        sec_ch_ua_mobile="",
        sec_ch_ua_platform="",
        is_mobile=True,
    ),
    "mobile_android": WebProfile(
        variant="mobile_android",
        user_agent=(
            "Mozilla/5.0 (Linux; Android 15; SM-S928B) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/146.0.0.0 Mobile Safari/537.36"
        ),
        impersonate="chrome_android",
        sec_ch_ua='"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
        sec_ch_ua_mobile="?1",
        sec_ch_ua_platform='"Android"',
        is_mobile=True,
    ),
}


def get_web_profile(variant: str = "desktop") -> WebProfile:
    """Return a WebProfile for `desktop`, `mobile_ios`, or `mobile_android`."""
    key = (variant or "desktop").strip().lower()
    aliases = {
        "web": "desktop",
        "web_desktop": "desktop",
        "web_ios": "mobile_ios",
        "ios": "mobile_ios",
        "web_android": "mobile_android",
        "android": "mobile_android",
    }
    key = aliases.get(key, key)
    if key not in WEB_PROFILES:
        raise ValueError(f"Unknown web variant {variant!r}; expected one of {sorted(WEB_PROFILES)}")
    return WEB_PROFILES[key]
