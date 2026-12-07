"""Backward-compat shim — moved to ``tiktokflow.transport.base``."""
from ..transport.base import (  # noqa: F401
    DEFAULT_TIMEOUT,
    MAX_RETRIES,
    WRITE_MAX_RETRIES,
    MobileTransport,
    _SENSITIVE_RESPONSE_HEADERS,
    _map_http,
    _merge_headers,
    _parse_aweme_envelope,
    _parse_aweme_envelope_raw,
    _parse_retry_after,
    _scrub_headers,
)


class AndroidTransport(MobileTransport):
    """Android mobile API transport (alias of :class:`MobileTransport`)."""
