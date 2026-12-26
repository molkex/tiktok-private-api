"""Structured per-device telemetry, MSSDK state, and session counters (OS-agnostic)."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from .region import resolve_domain_selection


def _from_dict(cls: type, data: Any) -> Any:
    if isinstance(data, cls):
        return data
    if not isinstance(data, dict):
        return cls()
    valid = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in valid})


@dataclass
class HardwareProfile:
    """Hardware identity & telemetry for a simulated or physical device."""

    marketing_name: str = ""
    hw_model: str = ""
    chipset: str = ""
    cpu_abi: str = ""
    cpu_cores: int = 0
    cpu_max_freq: int = 0
    cpu_min_freq: int = 0
    ram_total: int = 0
    ram_available: int = 0
    storage_total: int = 0
    storage_available: int = 0
    battery_capacity: int = 0
    battery_pct: float = 0.0
    battery_temp: float = 0.0
    is_charging: int = 0
    brightness: float = 0.0
    screen_width_px: int = 0
    screen_height_px: int = 0
    logical_width: int = 0
    logical_height: int = 0
    dpi: int = 0
    refresh_rate: int = 60
    physical_size: str = ""
    display_type: str = ""
    perf_level: int = 0
    perf_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "HardwareProfile":
        return _from_dict(cls, data)


@dataclass
class SystemProfile:
    """Operating-system build & boot metadata."""

    os_name: str = ""
    os_version: str = ""
    os_api: str = ""
    build_id: str = ""
    bootloader: str = ""
    rom_compile_utc: int = 0
    supported_features: list[str] = field(default_factory=list)
    os_boot_time: float = 0.0
    last_install_time: int = 0
    coreml: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "SystemProfile":
        if isinstance(data, dict) and isinstance(data.get("supported_features"), str):
            data = {
                **data,
                "supported_features": [
                    s.strip() for s in data["supported_features"].split(",") if s.strip()
                ],
            }
        return _from_dict(cls, data)


@dataclass
class NetworkProfile:
    """Device network interface & carrier metadata."""

    interface: str = ""
    local_ip: str = ""
    access: str = "wifi"
    access_ac2: str = "wifi"
    carrier: str = ""
    carrier_region: str = ""
    mcc_mnc: str = ""
    carrier_region_v2: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "NetworkProfile":
        return _from_dict(cls, data)


@dataclass
class MSSDKState:
    """Per-device security SDK state & token slots."""

    default_version: str = ""
    version: str = ""
    dynamic_version: int = 4
    dynamic_seed: str = ""
    # MSSDK selector k (1..8, W87-D4B): forwarded to the signer as
    # argus_proto["dyn_version"]/mssdk["dyn_version"]. None = let signer decide
    # (legacy placeholder dynamic_version=4 is not forwarded without a seed).
    dyn_version: int | None = None
    token: str = ""
    mssdk_id: str = ""
    mssdk_id2: str = ""
    mssdk_id3: str = ""
    f16_token: str = ""
    f18_token: str = ""
    f24_blob: str = ""
    f32_token: str = ""
    dctoken: str = ""
    dc_at: str = ""
    lanusk: str = ""
    report_string: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "MSSDKState":
        return _from_dict(cls, data)

    def set_dyn_version(self, k: int | None) -> None:
        """Set the MSSDK selector k (1..8) used for Android 48.x f26 synthesis."""
        if k is not None and (isinstance(k, bool) or not isinstance(k, int) or not (1 <= k <= 8)):
            raise ValueError(f"dyn_version must be an int in [1, 8] or None, got {k!r}")
        self.dyn_version = k

    @property
    def k(self) -> int | None:
        """Alias for dyn_version."""
        return self.dyn_version

    @k.setter
    def k(self, value: int | None) -> None:
        self.set_dyn_version(value)


@dataclass
class SessionRecord:
    """Session activity counters matching ByteDance client telemetry."""

    sign_count: int = 0
    report_count: int = 0
    setting_count: int = 0
    report_fail_count: int = 0
    report_success_count: int = 0
    action_incremental: int = 0
    app_launch_time: int = field(default_factory=lambda: int(time.time()))
    app_usage: int = 0
    last_sign_time: int = 0

    def bump_sign(self, n: int = 1) -> None:
        self.sign_count += n
        self.last_sign_time = int(time.time())

    def bump_action(self, n: int = 1) -> None:
        self.action_incremental += n

    def bump_report(self, ok: bool) -> None:
        self.report_count += 1
        if ok:
            self.report_success_count += 1
        else:
            self.report_fail_count += 1

    def bump_setting(self, n: int = 1) -> None:
        self.setting_count += n

    def to_sign_dict(self) -> dict[str, int]:
        out = {
            "signCount": self.sign_count,
            "reportCount": self.report_count,
            "settingCount": self.setting_count,
            "reportFailCount": self.report_fail_count,
            "reportSuccessCount": self.report_success_count,
            "actionIncremental": self.action_incremental,
            "appLaunchTime": self.app_launch_time,
            "appUsage": self.app_usage,
        }
        if self.last_sign_time > 0:
            out["lastSignTime"] = self.last_sign_time
        return out

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "SessionRecord":
        return _from_dict(cls, data)


@dataclass
class DomainSelection:
    """Regional service endpoints per IDC (normal, applog, mssdk, webcast, captcha)."""

    normal: str = ""
    applog: str = ""
    mssdk: str = ""
    webcast: str = ""
    captcha: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "DomainSelection":
        return _from_dict(cls, data)

    @classmethod
    def for_idc(cls, store_idc: str) -> "DomainSelection":
        urls = resolve_domain_selection(store_idc)
        return cls(**{k: v for k, v in urls.items() if k in cls.__dataclass_fields__})


__all__ = [
    "HardwareProfile",
    "SystemProfile",
    "NetworkProfile",
    "MSSDKState",
    "SessionRecord",
]
