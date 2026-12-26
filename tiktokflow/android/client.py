"""High-level Android SDK client (public, hosted-signing).

Thin wrapper around :class:`AndroidTransport` that wires the per-endpoint
API classes. All signing is delegated to :class:`RemoteSigner` running
against the hosted signing service — pass one in via ``signer=``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..api import (
    CommentAPI,
    DMAPI,
    EffectAPI,
    FeedAPI,
    LiveAPI,
    MSSDKAPI,
    MusicAPI,
    NoticeAPI,
    PassportAPI,
    SearchAPI,
    ShopAPI,
    SocialAPI,
    UploadAPI,
    UserAPI,
    VideoAPI,
)
from ..core.ratelimit import RateLimiter
from .device import Device
from .transport import AndroidTransport


class AndroidClient:
    """Single entry point for the Android mobile API.

    Usage::

        from tiktokflow import TikTokAPI
        api = TikTokAPI(api_key="sk_...", signing_server="https://sign.example.com")
        feed = api.feed.for_you(count=10)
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
        **_ignored: Any,
    ):
        if signer is None:
            raise ValueError(
                "AndroidClient requires a signer (RemoteSigner). "
                "Use tiktokflow.TikTokAPI(api_key=..., signing_server=...) "
                "to construct a client with a wired-up signer."
            )
        self._signer = signer

        kwargs: dict[str, Any] = {
            "device": device,
            "timeout": timeout,
            "max_retries": max_retries,
            "full_sign": full_sign,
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
        self.transport = AndroidTransport(**kwargs)
        self.device = device

        self.feed = FeedAPI(self.transport)
        self.user = UserAPI(self.transport)
        self.video = VideoAPI(self.transport)
        self.upload = UploadAPI(self.transport)
        self.search = SearchAPI(self.transport)
        self.shop = ShopAPI(self.transport)
        self.comment = CommentAPI(self.transport, oracle=oracle, oracle_account=oracle_account)
        self.social = SocialAPI(self.transport, oracle=oracle, oracle_account=oracle_account)
        self.oracle = oracle
        self.oracle_account = oracle_account
        self.music = MusicAPI(self.transport)
        self.notice = NoticeAPI(self.transport)
        self.passport = PassportAPI(self.transport)
        self.live = LiveAPI(self.transport)
        self.dm = DMAPI(self.transport)
        self.effect = EffectAPI(self.transport)
        self.mssdk = MSSDKAPI(self.transport)

    @property
    def is_authenticated(self) -> bool:
        return self.device.is_authenticated

    def login_email(self, email: str, password: str) -> dict[str, Any]:
        """Login with email/password and capture session cookies."""
        return self.passport.email_login(email, password)

    def login_sms(self, mobile: str, code: str) -> dict[str, Any]:
        """Login with SMS code and capture session cookies."""
        return self.passport.sms_login(mobile, code)

    def register_sms(
        self, mobile: str, code: str, *,
        password: str | None = None, captcha: str | None = None,
    ) -> dict[str, Any]:
        """Register a new account with phone number and SMS code."""
        return self.passport.mobile_register(
            mobile, code, password=password, captcha=captcha,
        )

    def send_sms_code(
        self, mobile: str, *, scene: str = "register",
        captcha: str | None = None,
    ) -> dict[str, Any]:
        """Request SMS verification code for registration or login."""
        return self.passport.send_sms_code(mobile, scene=scene, captcha=captcha)

    def setup_totp(self) -> dict[str, Any]:
        """Initiate TOTP enrollment (returns shared secret and URI)."""
        return self.passport.totp_register()

    def confirm_totp(self, code: str) -> dict[str, Any]:
        """Confirm and activate TOTP using the 6-digit authenticator code."""
        bind_res = self.passport.totp_bind_verify(code)
        if bind_res.get("message") == "success" or \
                bind_res.get("data", {}).get("error_code") == 0:
            try:
                self.passport.totp_enable_2sv()
            except Exception:
                pass
        return bind_res

    def refresh_device_guard(
        self, *, force: bool = False, dsign_url: str | None = None,
    ) -> dict:
        """Bootstrap ``device_token``/``dtoken_sign`` via Android ``/service/2/dsign/``."""
        from .dsign import refresh_device_guard

        proxies = getattr(self.transport, "_proxy_list", None) or None
        proxy = (
            self.transport._next_proxy()
            if hasattr(self.transport, "_next_proxy")
            else (proxies[0] if proxies else None)
        )
        return refresh_device_guard(
            self.device,
            signer=self._signer,
            force=force,
            dsign_url=dsign_url,
            proxy=proxy,
            proxies=proxies,
        )

    def enroll(
        self, *, include_dc: bool = True, include_did_cert: bool = False,
        include_dsign: bool = False,
    ):
        """Mint a device when needed, then run the MSSDK cold start.

        With ``include_dsign=True`` an Android device also runs
        ``POST /service/2/dsign/`` so ``device_token``/``dtoken_sign``/
        ``guard_priv_d`` are populated for the signing server's
        ``tt-device-guard-client-data`` header.

        Returns :class:`tiktokflow.api.enrollment.EnrollmentReport`; check
        ``report.ready`` before attempting an engagement write.
        """
        from ..api.enrollment import Enrollment

        needs_register = (
            not getattr(self.device, "device_id", "")
            or self.device.device_id == "0"
            or (
                not getattr(self.device, "_registered", False)
                and not getattr(self.device, "device_token", "")
                and not getattr(self.device, "is_authenticated", False)
            )
        )
        if needs_register:
            from .register import register_device

            proxies = getattr(self.transport, "_proxy_list", None) or None
            proxy = (
                self.transport._next_proxy()
                if hasattr(self.transport, "_next_proxy")
                else (proxies[0] if proxies else None)
            )
            seed = self.device
            if not getattr(seed, "device_id", ""):
                seed.device_id = "0"
            if not getattr(seed, "install_id", ""):
                seed.install_id = "0"
                seed.iid = "0"
            minted = register_device(
                device=seed,
                signer=self._signer,
                proxy=proxy,
                proxies=proxies,
            )
            self.device = minted
            self.transport.device = minted
        report = Enrollment(self.transport, self.mssdk).run(
            include_dc=include_dc, include_did_cert=include_did_cert,
        )
        if include_dsign:
            try:
                res = self.refresh_device_guard()
                report.diagnostics["dsign"] = str(res.get("status") or "")
                if not res.get("ok"):
                    detail = str(res.get("error") or "dsign_failed")
                    if res.get("http_status"):
                        detail = f"http={res.get('http_status')} {detail}"
                    report.diagnostics["dsign"] = detail[:160]
            except Exception as exc:  # network/signing errors stay diagnostic
                report.diagnostics["dsign"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            report.dtoken_sign_ok = bool(getattr(self.device, "dtoken_sign", "") or "")
            report.ts_sign_ok = bool(getattr(self.device, "ts_sign", "") or "")
        return report

    def write_sticky(
        self,
        action: Any,
        verify: Any,
        *,
        attempts: int = 3,
    ):
        """Run a write and prove it persisted, re-enrolling between tries.

        ``action`` performs the call (e.g. ``lambda: self.social.follow(...)``);
        ``verify`` re-reads state and returns True once the effect is visible.
        Returns :class:`tiktokflow.api.writes.WriteResult`.
        """
        from ..api.writes import sticky_write

        return sticky_write(
            action, verify, attempts=attempts, reenroll=self.enroll,
        )

    def set_username(self, username: str) -> dict[str, Any]:
        """Change public account handle (@username)."""
        return self.user.set_unique_id(username)

    def close(self) -> None:
        self.transport.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @classmethod
    def from_file(cls, path: str | Path, **kwargs) -> "AndroidClient":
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
    ) -> "AndroidClient":
        """Build an AndroidClient from SessionBundle, dict, file path, cookies, or raw sessionid."""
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
            is_async=False,
            client_kwargs=client_kwargs,
        )
        return cls(target_device, **kwargs)
