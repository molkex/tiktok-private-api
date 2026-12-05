"""Capability matrix declaring which actions work over pure HTTP vs device/browser runtimes."""
from __future__ import annotations

from enum import Enum


class ExecutionMode(str, Enum):
    PURE_HTTP = "pure_http"
    DEVICE_BRIDGE = "device_bridge"
    BROWSER_RUNTIME = "browser_runtime"
    UNSUPPORTED = "unsupported"


class PlatformKind(str, Enum):
    ANDROID = "android"
    IOS = "ios"
    WEB_DESKTOP = "web_desktop"
    WEB_IOS = "web_ios"
    WEB_ANDROID = "web_android"


_MATRIX: dict[PlatformKind, dict[str, ExecutionMode]] = {
    PlatformKind.ANDROID: {
        "feed": ExecutionMode.PURE_HTTP,
        "profile": ExecutionMode.PURE_HTTP,
        "search": ExecutionMode.PURE_HTTP,
        "unfollow": ExecutionMode.PURE_HTTP,
        "upload_storage": ExecutionMode.PURE_HTTP,
        "publish_video": ExecutionMode.DEVICE_BRIDGE,
        "publish_photo": ExecutionMode.DEVICE_BRIDGE,
        "follow": ExecutionMode.DEVICE_BRIDGE,
        "like": ExecutionMode.DEVICE_BRIDGE,
        "comment": ExecutionMode.DEVICE_BRIDGE,
        "collect": ExecutionMode.DEVICE_BRIDGE,
        "profile_edit": ExecutionMode.DEVICE_BRIDGE,
        "register_device": ExecutionMode.PURE_HTTP,
    },
    PlatformKind.IOS: {
        "feed": ExecutionMode.PURE_HTTP,
        "profile": ExecutionMode.PURE_HTTP,
        "search": ExecutionMode.PURE_HTTP,
        "unfollow": ExecutionMode.PURE_HTTP,
        "upload_storage": ExecutionMode.PURE_HTTP,
        "publish_video": ExecutionMode.PURE_HTTP,
        "publish_photo": ExecutionMode.PURE_HTTP,
        "follow": ExecutionMode.DEVICE_BRIDGE,
        "like": ExecutionMode.DEVICE_BRIDGE,
        "comment": ExecutionMode.DEVICE_BRIDGE,
        "collect": ExecutionMode.DEVICE_BRIDGE,
        "profile_edit": ExecutionMode.DEVICE_BRIDGE,
        "register_device": ExecutionMode.DEVICE_BRIDGE,
    },
    PlatformKind.WEB_DESKTOP: {
        "feed": ExecutionMode.PURE_HTTP,
        "profile": ExecutionMode.PURE_HTTP,
        "search": ExecutionMode.PURE_HTTP,
        "unfollow": ExecutionMode.BROWSER_RUNTIME,
        "upload_storage": ExecutionMode.BROWSER_RUNTIME,
        "publish_video": ExecutionMode.BROWSER_RUNTIME,
        "publish_photo": ExecutionMode.BROWSER_RUNTIME,
        "follow": ExecutionMode.BROWSER_RUNTIME,
        "like": ExecutionMode.BROWSER_RUNTIME,
        "comment": ExecutionMode.BROWSER_RUNTIME,
        "collect": ExecutionMode.BROWSER_RUNTIME,
        "profile_edit": ExecutionMode.BROWSER_RUNTIME,
        "register_device": ExecutionMode.UNSUPPORTED,
    },
    PlatformKind.WEB_IOS: {
        "feed": ExecutionMode.PURE_HTTP,
        "profile": ExecutionMode.PURE_HTTP,
        "search": ExecutionMode.PURE_HTTP,
        "unfollow": ExecutionMode.BROWSER_RUNTIME,
        "upload_storage": ExecutionMode.UNSUPPORTED,
        "publish_video": ExecutionMode.UNSUPPORTED,
        "publish_photo": ExecutionMode.UNSUPPORTED,
        "follow": ExecutionMode.BROWSER_RUNTIME,
        "like": ExecutionMode.BROWSER_RUNTIME,
        "comment": ExecutionMode.BROWSER_RUNTIME,
        "collect": ExecutionMode.BROWSER_RUNTIME,
        "profile_edit": ExecutionMode.UNSUPPORTED,
        "register_device": ExecutionMode.UNSUPPORTED,
    },
    PlatformKind.WEB_ANDROID: {
        "feed": ExecutionMode.PURE_HTTP,
        "profile": ExecutionMode.PURE_HTTP,
        "search": ExecutionMode.PURE_HTTP,
        "unfollow": ExecutionMode.BROWSER_RUNTIME,
        "upload_storage": ExecutionMode.UNSUPPORTED,
        "publish_video": ExecutionMode.UNSUPPORTED,
        "publish_photo": ExecutionMode.UNSUPPORTED,
        "follow": ExecutionMode.BROWSER_RUNTIME,
        "like": ExecutionMode.BROWSER_RUNTIME,
        "comment": ExecutionMode.BROWSER_RUNTIME,
        "collect": ExecutionMode.BROWSER_RUNTIME,
        "profile_edit": ExecutionMode.UNSUPPORTED,
        "register_device": ExecutionMode.UNSUPPORTED,
    },
}


class CapabilityMatrix:
    """Query execution mode capabilities across mobile and web platforms."""

    @staticmethod
    def _norm(platform: PlatformKind | str) -> PlatformKind:
        if isinstance(platform, PlatformKind):
            return platform
        return PlatformKind(platform.lower())

    @classmethod
    def get(cls, platform: PlatformKind | str, action: str) -> ExecutionMode:
        pk = cls._norm(platform)
        return _MATRIX[pk].get(action, ExecutionMode.UNSUPPORTED)

    @classmethod
    def supported_actions(
        cls,
        platform: PlatformKind | str,
        mode: ExecutionMode | None = None,
    ) -> list[str]:
        pk = cls._norm(platform)
        table = _MATRIX[pk]
        if mode is None:
            return [act for act, m in table.items() if m != ExecutionMode.UNSUPPORTED]
        return [act for act, m in table.items() if m == mode]

    @classmethod
    def summary(cls) -> dict[str, dict[str, str]]:
        return {
            pk.value: {act: mode.value for act, mode in actions.items()}
            for pk, actions in _MATRIX.items()
        }
