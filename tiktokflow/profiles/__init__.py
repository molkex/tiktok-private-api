"""Versioned platform & browser profile definitions."""
from __future__ import annotations

from .android import ANDROID_APP_VERSION, ANDROID_BUILDS, AndroidBuild, get_android_build
from .ios import (
    DEFAULT_RANDOM_IPHONE_MODELS,
    IOS_APP_VERSION,
    IOS_BUILDS,
    IOS_BUILD_NUMBER,
    IPHONE_MODELS,
    OS_VERSIONS,
    IOSBuild,
    get_ios_build,
    resolve_iphone_hardware,
)
from .web import WEB_PROFILES, WebProfile, get_web_profile

__all__ = [
    "ANDROID_APP_VERSION",
    "ANDROID_BUILDS",
    "AndroidBuild",
    "DEFAULT_RANDOM_IPHONE_MODELS",
    "IOS_APP_VERSION",
    "IOS_BUILDS",
    "IOS_BUILD_NUMBER",
    "IOSBuild",
    "IPHONE_MODELS",
    "OS_VERSIONS",
    "WEB_PROFILES",
    "WebProfile",
    "get_android_build",
    "get_ios_build",
    "get_web_profile",
    "resolve_iphone_hardware",
]
