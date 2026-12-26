"""Async high-level Android SDK client: one object, all APIs.

Drop-in async replacement for :class:`AndroidClient`. Same constructor
arguments, same attribute names — just use ``async with`` and ``await``::

    device = Device.load("device.json")
    async with AsyncAndroidClient(device) as tt:
        feed = await tt.feed.for_you(count=10)
        profile = await tt.user.profile_self()
"""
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
from .async_transport import AsyncAndroidTransport
from .device import Device


class AsyncAndroidClient:
    """Async entry point for the Android mobile API.

    Usage::

        device = Device.load("device.json")
        async with AsyncAndroidClient(device) as tt:
            feed = await tt.feed.for_you(count=10)
            profile = await tt.user.profile_self()
    """

    def __init__(
        self,
        device: Device,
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
        if signer is None:
            raise ValueError(
                "AsyncAndroidClient requires a signer (RemoteSigner). "
                "Pass signer=... or build the client through TikTokAPI(...), "
                "which wires the hosted signing service up for you."
            )
        self._signer = signer
        self.oracle = oracle
        self.oracle_account = oracle_account
        kwargs: dict[str, Any] = {
            "device": device, "timeout": timeout,
            "max_retries": max_retries, "full_sign": full_sign,
            "signer": signer,
        }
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

        self.transport = AsyncAndroidTransport(**kwargs)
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
        self, *, force: bool = False, dsign_url: str | None = None,
    ) -> dict:
        """Async Android ``POST /service/2/dsign/`` device-guard bootstrap."""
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
            proxy=proxy,
            proxies=proxies,
        )

    async def enroll(
        self, *, include_dc: bool = True, include_did_cert: bool = False,
        include_dsign: bool = False,
    ):
        """Mint a device when needed, then run the MSSDK cold start asynchronously."""
        from ..api.enrollment import AsyncEnrollment

        if not getattr(self.device, "device_id", ""):
            from .register import register_device_async

            minted = await register_device_async(signer=self._signer)
            self.device = minted
            self.transport.device = minted
        report = await AsyncEnrollment(self.transport, self.mssdk).run(
            include_dc=include_dc, include_did_cert=include_did_cert,
        )
        if include_dsign:
            try:
                res = await self.refresh_device_guard()
                report.diagnostics["dsign"] = str(res.get("status") or "")
                if not res.get("ok"):
                    detail = str(res.get("error") or "dsign_failed")
                    if res.get("http_status"):
                        detail = f"http={res.get('http_status')} {detail}"
                    report.diagnostics["dsign"] = detail[:160]
            except Exception as exc:
                report.diagnostics["dsign"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            report.dtoken_sign_ok = bool(getattr(self.device, "dtoken_sign", "") or "")
            report.ts_sign_ok = bool(getattr(self.device, "ts_sign", "") or "")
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
    def from_file(cls, path: str | Path, **kwargs) -> "AsyncAndroidClient":
        return cls(Device.load(path), **kwargs)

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
        device: Device | None = None,
        user_id: str | None = None,
        signer: Any | None = None,
        **client_kwargs: Any,
    ) -> "AsyncAndroidClient":
        """Build an AsyncAndroidClient from SessionBundle, dict, file path, cookies, or raw sessionid."""
        from ..core.fleet import prepare_session_client_args

        target_device, kwargs = prepare_session_client_args(
            "android",
            session,
            cookies=cookies,
            api_key=api_key,
            proxy=proxy,
            signing_server=signing_server,
            build=build,
            region=region,
            device=device,
            user_id=user_id,
            signer=signer,
            is_async=True,
            client_kwargs=client_kwargs,
        )
        return cls(target_device, **kwargs)
