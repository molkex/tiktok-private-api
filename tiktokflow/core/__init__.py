"""Adaptive Magic core primitives: region profiles, geo/hardware probing, session bundles, capabilities, and auditor."""
from __future__ import annotations

from .audit import AuditIssue, audit_device, audit_web_headers
from .capabilities import CapabilityMatrix, ExecutionMode, PlatformKind
from .fleet import (
    AccountStore,
    AsyncAccountFleet,
    FleetAccountHealth,
    JsonAccountStore,
    MemoryAccountStore,
    PostgresAccountStore,
    RedisAccountStore,
    bundle_from_device,
    bundle_to_dict,
    resolve_client_signer,
    resolve_session_input,
)
from .geo import GeoProbeResult, clear_geo_cache, detect_geo_from_proxy, match_carrier_from_isp
from .mailbox import HeroSmsMailbox, InboxKitten, MailTm, Mailbox
from .media_meta import (
    align_jpeg_exif,
    inspect_mp4_metadata,
    is_mp4,
    strip_jpeg_exif,
    strip_mp4_metadata,
)
from .oracle import AsyncHybridOracleClient, CONFIRM_TOKEN, HybridOracleClient, OracleJobResult
from .quota import (
    DEFAULT_UPGRADE_URL,
    QuotaStatus,
    maybe_warn_quota,
    parse_quota_headers,
    parse_retry_after,
)
from .hardware import (
    HardwareInfo,
    apply_hardware_to_device,
    detect_connected_android,
    detect_connected_device,
    detect_connected_ios,
)
from .region import (
    IDC_BASE_URLS,
    IDC_DOMAIN_SELECTION,
    REGION_TABLE,
    RegionProfile,
    live_utc_offset_seconds,
    resolve_domain_selection,
    resolve_idc_base_url,
    resolve_region,
)
from .session import SessionBundle, merge_raw_cookies
from .telemetry import (
    DomainSelection,
    HardwareProfile,
    MSSDKState,
    NetworkProfile,
    SessionRecord,
    SystemProfile,
)

__all__ = [
    "AccountStore",
    "AsyncAccountFleet",
    "AsyncHybridOracleClient",
    "AuditIssue",
    "CONFIRM_TOKEN",
    "CapabilityMatrix",
    "DomainSelection",
    "ExecutionMode",
    "FleetAccountHealth",
    "GeoProbeResult",
    "HardwareInfo",
    "HardwareProfile",
    "HeroSmsMailbox",
    "HybridOracleClient",
    "InboxKitten",
    "IDC_BASE_URLS",
    "IDC_DOMAIN_SELECTION",
    "JsonAccountStore",
    "MSSDKState",
    "MailTm",
    "Mailbox",
    "MemoryAccountStore",
    "NetworkProfile",
    "OracleJobResult",
    "PlatformKind",
    "PostgresAccountStore",
    "QuotaStatus",
    "REGION_TABLE",
    "RedisAccountStore",
    "RegionProfile",
    "SessionBundle",
    "SessionRecord",
    "SystemProfile",
    "align_jpeg_exif",
    "apply_hardware_to_device",
    "audit_device",
    "audit_web_headers",
    "bundle_from_device",
    "bundle_to_dict",
    "clear_geo_cache",
    "detect_connected_android",
    "detect_connected_device",
    "detect_connected_ios",
    "detect_geo_from_proxy",
    "inspect_mp4_metadata",
    "is_mp4",
    "live_utc_offset_seconds",
    "match_carrier_from_isp",
    "merge_raw_cookies",
    "parse_retry_after",
    "resolve_client_signer",
    "resolve_domain_selection",
    "resolve_idc_base_url",
    "resolve_region",
    "resolve_session_input",
    "strip_jpeg_exif",
    "strip_mp4_metadata",
]
