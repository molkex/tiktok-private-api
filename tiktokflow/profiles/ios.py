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
    "iPhone16,2": ("1290x2796", 460),  # iPhone 15 Pro Max
    "iPhone15,3": ("1290x2796", 460),  # iPhone 14 Pro Max
    "iPhone15,2": ("1179x2556", 460),  # iPhone 14 Pro
    "iPhone14,5": ("1170x2532", 460),  # iPhone 13
}

OS_VERSIONS = ["18.1", "17.6", "18.0"]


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
