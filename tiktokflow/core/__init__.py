"""Adaptive Magic core primitives: region profiles, geo probing, session bundles, capabilities, and auditor."""
from __future__ import annotations

from .audit import AuditIssue, audit_device, audit_web_headers
from .capabilities import CapabilityMatrix, ExecutionMode, PlatformKind
from .geo import GeoProbeResult, clear_geo_cache, detect_geo_from_proxy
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
    "IDC_BASE_URLS",
    "PlatformKind",
    "REGION_TABLE",
    "RegionProfile",
    "SessionBundle",
    "audit_device",
    "audit_web_headers",
    "clear_geo_cache",
    "detect_geo_from_proxy",
    "live_utc_offset_seconds",
    "merge_raw_cookies",
    "resolve_idc_base_url",
    "resolve_region",
]
