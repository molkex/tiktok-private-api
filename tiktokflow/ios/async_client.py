"""Async high-level iOS SDK client: concurrent HTTP/2 + Safari TLS impersonation."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..api.async_endpoints import (
    AsyncCommentAPI,
    AsyncDMAPI,
    AsyncEffectAPI,
    AsyncFeedAPI,
    AsyncLiveAPI,
    AsyncMusicAPI,
    AsyncNoticeAPI,
    AsyncPassportAPI,
    AsyncSearchAPI,
    AsyncSocialAPI,
    AsyncUploadAPI,
    AsyncUserAPI,
    AsyncVideoAPI,
)
from ..api.mssdk import AsyncMSSDKAPI
from ..core.ratelimit import RateLimiter
from .async_transport import AsyncIOSTransport
from .device import IOSDevice


class AsyncIOSClient:
    """Async drop-in counterpart to :class:`IOSClient` for high-throughput multi-session HTTP work."""

    def __init__(
        self,
        device: IOSDevice,
        *,
        base_url: str = "",
        timeout: float = 30.0,
        max_retries: int = 3,
        full_sign: bool = True,
        rate_limit: float | None = None,
        rate_limiter: RateLimiter | None = None,
        proxy: str | None = None,
        proxies: list[str] | None = None,
        proxy_rotate: str = "round_robin",
        signer: Any | None = None,
        oracle: Any | None = None,
        oracle_account: str = "",
    ):
        kwargs: dict[str, Any] = {
            "device": device,
            "timeout": timeout,
            "max_retries": max_retries,
            "full_sign": full_sign,
            "signer": signer,
        }
        self._signer = signer
        self.oracle = oracle
        self.oracle_account = oracle_account
        if base_url:
            kwargs["base_url"] = base_url
        if rate_limit is not None:
            kwargs["rate_limit"] = rate_limit
        if rate_limiter is not None:
            kwargs["rate_limiter"] = rate_limiter
        if proxy is not None:
            kwargs["proxy"] = proxy
        if proxies is not None:
            kwargs["proxies"] = proxies
        if proxy_rotate != "round_robin":
            kwargs["proxy_rotate"] = proxy_rotate

        self.transport = AsyncIOSTransport(**kwargs)
        self.device = device

        self.feed = AsyncFeedAPI(self.transport)
        self.user = AsyncUserAPI(self.transport)
        self.video = AsyncVideoAPI(self.transport)
        self.upload = AsyncUploadAPI(self.transport)
        self.search = AsyncSearchAPI(self.transport)
        self.comment = AsyncCommentAPI(self.transport, oracle=oracle, oracle_account=oracle_account)
        self.social = AsyncSocialAPI(self.transport, oracle=oracle, oracle_account=oracle_account)
        self.music = AsyncMusicAPI(self.transport)
        self.notice = AsyncNoticeAPI(self.transport)
        self.passport = AsyncPassportAPI(self.transport)
        self.live = AsyncLiveAPI(self.transport)
        self.dm = AsyncDMAPI(self.transport)
        self.effect = AsyncEffectAPI(self.transport)
        self.mssdk = AsyncMSSDKAPI(self.transport)

    @property
    def is_authenticated(self) -> bool:
        return self.device.is_authenticated

    async def close(self) -> None:
        await self.transport.close()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    @classmethod
    def from_file(cls, path: str | Path, **kwargs) -> "AsyncIOSClient":
        return cls(IOSDevice.load(path), **kwargs)

    @classmethod
    def from_session(cls, session: Any, *, build: str | None = None, **kwargs) -> "AsyncIOSClient":
        from ..core.session import SessionBundle

        device = SessionBundle.from_any(session).to_device("ios", build=build)
        return cls(device, **kwargs)

    @classmethod
    def from_session_env(cls, path: str = "~/.secrets.env", **kwargs) -> "AsyncIOSClient":
        """Build a pure-HTTP async iOS client from a captured session in an env file."""
        device = IOSDevice()
        device.load_session_env(path)
        return cls(device, **kwargs)
