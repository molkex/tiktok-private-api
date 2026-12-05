"""Adaptive Magic core primitives: region profiles, session bundles, capabilities, and auditor."""
from __future__ import annotations

from .audit import AuditIssue, audit_device, audit_web_headers
from .capabilities import CapabilityMatrix, ExecutionMode, PlatformKind
from .region import IDC_BASE_URLS, RegionProfile, REGION_TABLE, resolve_idc_base_url, resolve_region
from .session import SessionBundle

__all__ = [
    "AuditIssue",
    "CapabilityMatrix",
    "ExecutionMode",
    "IDC_BASE_URLS",
    "PlatformKind",
    "REGION_TABLE",
    "RegionProfile",
    "SessionBundle",
    "audit_device",
    "audit_web_headers",
    "resolve_idc_base_url",
    "resolve_region",
]
