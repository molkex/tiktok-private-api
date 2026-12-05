"""Versioned Android app build profiles."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AndroidBuild:
    app_version: str
    version_code: str
    manifest_version_code: str
    channel: str
    oec_cs_sdk_version: str
    bdturing_sdk_version: str
    impersonate: str = "chrome_android"


ANDROID_APP_VERSION = "46.7.3"

ANDROID_BUILDS: dict[str, AndroidBuild] = {
    "46.7.3": AndroidBuild(
        app_version="46.7.3",
        version_code="460703",
        manifest_version_code="2024607030",
        channel="googleplay",
        oec_cs_sdk_version="v10.02.11-ov-android_V34",
        bdturing_sdk_version="2.4.2.i18n",
        impersonate="chrome_android",
    ),
}


def get_android_build(version: str | None = None) -> AndroidBuild:
    """Return the versioned AndroidBuild profile (defaults to 46.7.3)."""
    if not version or version in ANDROID_BUILDS:
        return ANDROID_BUILDS[version or ANDROID_APP_VERSION]
    raise ValueError(f"Unknown Android build {version!r}; available: {sorted(ANDROID_BUILDS)}")
