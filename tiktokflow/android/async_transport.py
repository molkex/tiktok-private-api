"""Backward-compat shim — moved to ``tiktokflow.transport.async_base``."""
from ..transport.async_base import (  # noqa: F401
    DEFAULT_TIMEOUT,
    MAX_RETRIES,
    AsyncMobileTransport,
)


class AsyncAndroidTransport(AsyncMobileTransport):
    """Async Android mobile API transport (alias of :class:`AsyncMobileTransport`)."""
