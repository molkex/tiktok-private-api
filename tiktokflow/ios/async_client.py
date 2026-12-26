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
from ..api.shop import AsyncShopAPI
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
        self.shop = AsyncShopAPI(self.transport)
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

    async def login_email(self, email: str, password: str) -> dict[str, Any]:
        """Login with email/password and capture session cookies."""
        return await self.passport.email_login(email, password)

    async def login_sms(self, mobile: str, code: str) -> dict[str, Any]:
        """Login with SMS code and capture session cookies."""
        return await self.passport.sms_login(mobile, code)

    async def register_sms(
        self, mobile: str, code: str, *,
        password: str | None = None, captcha: str | None = None,
    ) -> dict[str, Any]:
        """Register a new account with phone number and SMS code."""
        return await self.passport.mobile_register(
            mobile, code, password=password, captcha=captcha,
        )

    async def send_sms_code(
        self, mobile: str, *, scene: str = "register",
        captcha: str | None = None,
    ) -> dict[str, Any]:
        """Request SMS verification code for registration or login."""
        return await self.passport.send_sms_code(mobile, scene=scene, captcha=captcha)

    async def setup_totp(self) -> dict[str, Any]:
        """Initiate TOTP enrollment (returns shared secret and URI)."""
        return await self.passport.totp_register()

    async def confirm_totp(self, code: str) -> dict[str, Any]:
        """Confirm and activate TOTP using the 6-digit authenticator code."""
        bind_res = await self.passport.totp_bind_verify(code)
        if bind_res.get("message") == "success" or \
                bind_res.get("data", {}).get("error_code") == 0:
            try:
                await self.passport.totp_enable_2sv()
            except Exception:
                pass
        return bind_res

    async def refresh_device_guard(
        self,
        *,
        force: bool = False,
        dsign_url: str | None = None,
        pubkey_b64: str | None = None,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        """Async bootstrap or refresh of ``device_token``/``dtoken_sign`` via ``/service/2/dsign/``."""
        from .dsign import refresh_device_guard_async

        proxies = getattr(self.transport, "_proxy_list", None) or None
        proxy = (
            self.transport._next_proxy()
            if hasattr(self.transport, "_next_proxy")
            else (proxies[0] if proxies else None)
        )
        return await refresh_device_guard_async(
            self.device,
            signer=self._signer,
            force=force,
            dsign_url=dsign_url,
            pubkey_b64=pubkey_b64,
            proxy=proxy,
            proxies=proxies,
            timeout=timeout,
        )

    async def enroll(
        self,
        *,
        include_dc: bool = True,
        include_did_cert: bool = False,
        include_dsign: bool = False,
    ):
        """Mint a fresh iOS device (if needed) and run supported iOS enrollment asynchronously.

        The hosted ``/v1/mssdk/build`` builder only produces Android 48.x MSSDK
        bodies, so iOS MSSDK steps (``get_seed``/``get_token``/``ri_report``)
        are reported as skipped instead of being sent to the iOS host. Set
        ``include_dsign=True`` to bootstrap ``device_token``/``dtoken_sign``
        via ``/service/2/dsign/`` when missing and ``device_id``/``install_id``
        exist (safe for authenticated imported sessions). For iOS,
        ``report.ready`` reflects the device-guard pair (``dtoken_sign_ok``).
        """
        from ..api.enrollment import AsyncEnrollment
        from ..errors import InvalidRequest
        from .register import register_device_async

        needs_register = (
            not self.device.device_id
            or self.device.device_id == "0"
            or (
                not getattr(self.device, "_registered", False)
                and not getattr(self.device, "device_token", "")
                and not getattr(self.device, "is_authenticated", False)
            )
        )
        if needs_register:
            if self._signer is None:
                raise InvalidRequest(
                    "AsyncIOSClient.enroll() requires a signer when device registration is needed"
                )
            proxies = getattr(self.transport, "_proxy_list", None) or None
            proxy = (
                self.transport._next_proxy()
                if hasattr(self.transport, "_next_proxy")
                else (proxies[0] if proxies else None)
            )
            await register_device_async(
                self.device,
                signer=self._signer,
                proxy=proxy,
                proxies=proxies,
            )

        dsign_step: str | None = None
        if include_dsign:
            if self.device.device_token and self.device.dtoken_sign:
                dsign_step = "skipped"
            elif (
                not self.device.device_id
                or self.device.device_id == "0"
                or not self.device.install_id
                or self.device.install_id == "0"
            ):
                dsign_step = "skipped:no_ids"
            else:
                try:
                    res = await self.refresh_device_guard()
                    dsign_step = (
                        "skipped"
                        if res.get("status") == "skipped"
                        else ("ok" if res.get("ok") else "failed")
                    )
                except Exception as exc:
                    dsign_step = f"error:{type(exc).__name__}"

        report = await AsyncEnrollment(self.transport, self.mssdk).run(
            include_dc=include_dc,
            include_did_cert=include_did_cert,
        )
        if dsign_step is not None and hasattr(report, "steps"):
            report.steps["dsign"] = dsign_step
        return report

    async def write_sticky(
        self,
        action: Any,
        verify: Any,
        *,
        attempts: int = 3,
    ):
        """Run a write and prove it persisted, re-enrolling between tries."""
        from ..api.writes import sticky_write_async

        return await sticky_write_async(
            action, verify, attempts=attempts, reenroll=self.enroll,
        )

    async def set_username(self, username: str) -> dict[str, Any]:
        """Change public account handle (@username)."""
        return await self.user.set_unique_id(username)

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
    def from_session(
        cls,
        session: Any = None,
        cookies: dict[str, str] | str | None = None,
        *,
        api_key: str | None = None,
        proxy: str | None = None,
        signing_server: str | None = None,
        build: str | None = None,
        region: str | None = None,
        network_region: str | None = None,
        device: IOSDevice | None = None,
        user_id: str | None = None,
        signer: Any | None = None,
        **kwargs: Any,
    ) -> "AsyncIOSClient":
        """Build an AsyncIOSClient from SessionBundle, dict, file path, cookies, or raw sessionid."""
        from ..core.fleet import prepare_session_client_args

        target_device, resolved_kwargs = prepare_session_client_args(
            "ios",
            session,
            cookies=cookies,
            api_key=api_key,
            proxy=proxy,
            signing_server=signing_server,
            build=build,
            region=region,
            network_region=network_region,
            device=device,
            user_id=user_id,
            signer=signer,
            is_async=True,
            client_kwargs=kwargs,
        )
        return cls(target_device, **resolved_kwargs)

    @classmethod
    def from_session_env(cls, path: str = "~/.secrets.env", **kwargs) -> "AsyncIOSClient":
        """Build a pure-HTTP async iOS client from a captured session in an env file."""
        device = IOSDevice()
        device.load_session_env(path)
        return cls(device, **kwargs)
