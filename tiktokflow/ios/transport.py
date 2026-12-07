"""iOS mobile API transport: thin subclass of MobileTransport.

Everything — retries, X-Gorgon/X-Argus/X-Ladon signing, device-guard/
ticket-guard headers, rate limiting, proxy rotation, and the curl_cffi
write-bypass with edge-IP pinning against Janus-Mini(fast)/Envoy SC — is
inherited unchanged from tiktokflow/transport/base.py: none of that logic
is platform-specific, it only depends on device.common_params()/headers().

The one real iOS difference is the TLS fingerprint used for the write-bypass
path: real iOS TikTok traffic looks like Safari/CFNetwork, not Chrome, so we
impersonate "safari18_0_ios" instead of "chrome120"."""
from __future__ import annotations

from ..core.region import IDC_BASE_URLS, resolve_idc_base_url
from ..profiles.ios import get_ios_build
from ..transport.base import MobileTransport
from .device import API_BASE, IOSDevice

IOS_IMPERSONATE = "safari18_0_ios"


class IOSTransport(MobileTransport):
    """MobileTransport configured for an IOSDevice + Safari TLS impersonation."""

    def __init__(self, device: IOSDevice, *, base_url: str = "", **kwargs):
        resolved_base_url = base_url or resolve_idc_base_url(
            getattr(device, "store_idc", ""),
            default=API_BASE,
        )
        super().__init__(device, base_url=resolved_base_url, **kwargs)
        self._impersonate = get_ios_build(getattr(device, "app_version", None)).impersonate
