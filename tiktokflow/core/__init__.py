"""Adaptive Magic core primitives: region profiles, geo/hardware probing, session bundles, capabilities, and auditor."""
from __future__ import annotations

from .audit import AuditIssue, audit_device, audit_web_headers
from .capabilities import CapabilityMatrix, ExecutionMode, PlatformKind
from .geo import GeoProbeResult, clear_geo_cache, detect_geo_from_proxy
from .hardware import (
    HardwareInfo,
    apply_hardware_to_device,
    detect_connected_android,
    detect_connected_device,
    detect_connected_ios,
)
from .region import (
    IDC_BASE_URLS,
    REGION_TABLE,
    RegionProfile,
    live_utc_offset_seconds,
    resolve_idc_base_url,
    resolve_region,
)
from .session import SessionBundle, merge_raw_cookies

__all__ = [
    "AuditIssue",
    "CapabilityMatrix",
    "ExecutionMode",
    "GeoProbeResult",
    "HardwareInfo",
    "IDC_BASE_URLS",
    "PlatformKind",
    "REGION_TABLE",
    "RegionProfile",
    "SessionBundle",
    "apply_hardware_to_device",
    "audit_device",
    "audit_web_headers",
    "clear_geo_cache",
    "detect_connected_android",
    "detect_connected_device",
    "detect_connected_ios",
    "detect_geo_from_proxy",
    "live_utc_offset_seconds",
    "merge_raw_cookies",
    "resolve_idc_base_url",
    "resolve_region",
]
