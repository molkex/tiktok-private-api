"""Versioned iOS app build profiles and device hardware constants."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class IOSBuild:
    app_version: str
    build_number: str
    os_api: str
    oec_cs_sdk_version: str
    oec_vc_sdk_version: str
    bdturing_sdk_version: str
    passport_sdk_version: str
    pba_encode: str
    impersonate: str = "safari18_0_ios"


IOS_APP_VERSION = "47.1.0"
IOS_BUILD_NUMBER = "471044"

IOS_BUILDS: dict[str, IOSBuild] = {
    "48.0.0": IOSBuild(
        app_version="48.0.0",
        build_number="480032",
        os_api="18",
        oec_cs_sdk_version="v10.03.00_V65",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.4",
        passport_sdk_version="5.12.1",
        pba_encode="4020",
        impersonate="safari18_0_ios",
    ),
    "47.1.0": IOSBuild(
        app_version="47.1.0",
        build_number="471044",
        os_api="18",
        oec_cs_sdk_version="v10.03.00_V65",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.4",
        passport_sdk_version="5.12.1",
        pba_encode="4020",
        impersonate="safari18_0_ios",
    ),
    "47.9.0": IOSBuild(
        app_version="47.9.0",
        build_number="479014",
        os_api="18",
        oec_cs_sdk_version="v10.03.00_V65",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.4",
        passport_sdk_version="5.12.1",
        pba_encode="4020",
        impersonate="safari18_0_ios",
    ),
    "46.7.3": IOSBuild(
        app_version="46.7.3",
        build_number="467030",
        os_api="18",
        oec_cs_sdk_version="v10.02.11_V34",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.2.i18n",
        passport_sdk_version="5.12.1",
        pba_encode="0020",
        impersonate="safari18_0_ios",
    ),
}

IPHONE_MODELS: dict[str, tuple[str, int]] = {
    "iPhone9,1": ("750x1334", 326),    # iPhone 7
    "iPhone9,3": ("750x1334", 326),    # iPhone 7
    "iPhone9,2": ("1080x1920", 401),   # iPhone 7 Plus
    "iPhone9,4": ("1080x1920", 401),   # iPhone 7 Plus
    "iPhone10,1": ("750x1334", 326),   # iPhone 8
    "iPhone10,4": ("750x1334", 326),   # iPhone 8
    "iPhone10,2": ("1080x1920", 401),  # iPhone 8 Plus
    "iPhone10,5": ("1080x1920", 401),  # iPhone 8 Plus
    "iPhone10,3": ("1125x2436", 458),  # iPhone X
    "iPhone10,6": ("1125x2436", 458),  # iPhone X
    "iPhone11,8": ("828x1792", 326),   # iPhone XR
    "iPhone12,1": ("828x1792", 326),   # iPhone 11
    "iPhone13,2": ("1170x2532", 460),  # iPhone 12
    "iPhone14,5": ("1170x2532", 460),  # iPhone 13
    "iPhone14,7": ("1170x2532", 460),  # iPhone 14
    "iPhone15,2": ("1179x2556", 460),  # iPhone 14 Pro
    "iPhone15,3": ("1290x2796", 460),  # iPhone 14 Pro Max
    "iPhone16,1": ("1179x2556", 460),  # iPhone 15 Pro
    "iPhone16,2": ("1290x2796", 460),  # iPhone 15 Pro Max
    "iPhone17,1": ("1206x2622", 460),  # iPhone 16 Pro
    "iPhone17,2": ("1320x2868", 460),  # iPhone 16 Pro Max
}

DEFAULT_RANDOM_IPHONE_MODELS: tuple[str, ...] = (
    "iPhone16,2",
    "iPhone15,3",
    "iPhone15,2",
    "iPhone14,5",
)

OS_VERSIONS = ["18.1", "17.6", "18.0"]


def resolve_iphone_hardware(device_type: str) -> tuple[str, int]:
    """Return `(resolution, dpi)` for a known iPhone model identifier."""
    return IPHONE_MODELS.get(device_type, ("1179x2556", 460))


def get_ios_build(version: str | None = None) -> IOSBuild:
    """Return the versioned IOSBuild profile (defaults to 47.1.0)."""
    if not version:
        return IOS_BUILDS[IOS_APP_VERSION]
    if version in IOS_BUILDS:
        return IOS_BUILDS[version]
    default = IOS_BUILDS[IOS_APP_VERSION]
    digits = "".join(c for c in version if c.isdigit())
    return IOSBuild(
        app_version=version,
        build_number=digits.ljust(6, "0")[:6] or default.build_number,
        os_api=default.os_api,
        oec_cs_sdk_version=default.oec_cs_sdk_version,
        oec_vc_sdk_version=default.oec_vc_sdk_version,
        bdturing_sdk_version=default.bdturing_sdk_version,
        passport_sdk_version=default.passport_sdk_version,
        pba_encode=default.pba_encode,
        impersonate=default.impersonate,
    )
