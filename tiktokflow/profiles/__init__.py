"""Versioned platform & browser profile definitions."""
from __future__ import annotations

from .android import (
    ANDROID_APP_VERSION,
    ANDROID_BUILDS,
    ANDROID_HARDWARE_SPECS,
    AndroidBuild,
    build_android_telemetry,
    get_android_build,
)
from .ios import (
    DEFAULT_RANDOM_IPHONE_MODELS,
    IOS_APP_VERSION,
    IOS_BUILDS,
    IOS_BUILD_NUMBER,
    IOS_OS_BUILD_IDS,
    IPHONE_HARDWARE_SPECS,
    IPHONE_MODELS,
    OS_VERSIONS,
    IOSBuild,
    build_ios_telemetry,
    get_ios_build,
    resolve_iphone_hardware,
)
from .web import (
    WEB_PROFILES,
    WebDeviceContext,
    WebGPUInfo,
    WebMSSDKState,
    WebNavigatorInfo,
    WebProfile,
    build_web_device,
    get_web_profile,
)

__all__ = [
    "ANDROID_APP_VERSION",
    "ANDROID_BUILDS",
    "ANDROID_HARDWARE_SPECS",
    "AndroidBuild",
    "DEFAULT_RANDOM_IPHONE_MODELS",
    "IOS_APP_VERSION",
    "IOS_BUILDS",
    "IOS_BUILD_NUMBER",
    "IOS_OS_BUILD_IDS",
    "IOSBuild",
    "IPHONE_HARDWARE_SPECS",
    "IPHONE_MODELS",
    "OS_VERSIONS",
    "WEB_PROFILES",
    "WebDeviceContext",
    "WebGPUInfo",
    "WebMSSDKState",
    "WebNavigatorInfo",
    "WebProfile",
    "build_android_telemetry",
    "build_ios_telemetry",
    "build_web_device",
    "get_android_build",
    "get_ios_build",
    "get_web_profile",
    "resolve_iphone_hardware",
]
