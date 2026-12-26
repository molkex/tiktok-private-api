"""High-level iOS SDK client: one object, all APIs.

Uses :class:`IOSDevice` + :class:`IOSTransport` paired with the shared
transport-agnostic endpoint modules in :mod:`tiktokflow.api`."""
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
from .device import IOSDevice
from .transport import IOSTransport


class IOSClient:
    """Single entry point for the iOS mobile API.

    Usage:
        device = IOSDevice.load("device_ios.json")
        with IOSClient(device) as tt:
            feed = tt.feed.for_you(count=10)
            profile = tt.user.profile_self()
    """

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
        kwargs: dict[str, Any] = {"device": device, "timeout": timeout, "max_retries": max_retries, "full_sign": full_sign}
        self._signer = signer
        if signer is not None:
            kwargs["signer"] = signer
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
        self.transport = IOSTransport(**kwargs)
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
        auto_captcha: bool = True,
        reg_store_region: str | None = None,
        user_selected_region: Any = None,
    ) -> dict[str, Any]:
        """Request SMS verification code for registration or login."""
        return self.passport.send_sms_code(
            mobile, scene=scene, captcha=captcha, auto_captcha=auto_captcha,
            reg_store_region=reg_store_region,
            user_selected_region=user_selected_region,
        )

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
        self,
        *,
        force: bool = False,
        dsign_url: str | None = None,
        pubkey_b64: str | None = None,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        """Bootstrap or refresh ``device_token``/``dtoken_sign`` via iOS ``/service/2/dsign/``."""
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
            pubkey_b64=pubkey_b64,
            proxy=proxy,
            proxies=proxies,
            timeout=timeout,
        )

    def enroll(
        self,
        *,
        include_dc: bool = True,
        include_did_cert: bool = False,
        include_dsign: bool = False,
    ):
        """Mint a fresh iOS device (if needed) and run supported iOS enrollment.

        The hosted ``/v1/mssdk/build`` builder only produces Android 48.x MSSDK
        bodies, so iOS MSSDK steps (``get_seed``/``get_token``/``ri_report``)
        are reported as skipped instead of being sent to the iOS host. Set
        ``include_dsign=True`` to bootstrap ``device_token``/``dtoken_sign``
        via ``/service/2/dsign/`` when missing and ``device_id``/``install_id``
        exist (safe for authenticated imported sessions). For iOS,
        ``report.ready`` reflects the device-guard pair (``dtoken_sign_ok``).
        """
        from ..api.enrollment import Enrollment
        from ..errors import InvalidRequest
        from .register import register_device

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
                    "IOSClient.enroll() requires a signer when device registration is needed"
                )
            proxies = getattr(self.transport, "_proxy_list", None) or None
            proxy = (
                self.transport._next_proxy()
                if hasattr(self.transport, "_next_proxy")
                else (proxies[0] if proxies else None)
            )
            register_device(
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
                    res = self.refresh_device_guard()
                    dsign_step = (
                        "skipped"
                        if res.get("status") == "skipped"
                        else ("ok" if res.get("ok") else "failed")
                    )
                except Exception as exc:
                    dsign_step = f"error:{type(exc).__name__}"

        report = Enrollment(self.transport, self.mssdk).run(
            include_dc=include_dc,
            include_did_cert=include_did_cert,
        )
        if dsign_step is not None and hasattr(report, "steps"):
            report.steps["dsign"] = dsign_step
        return report

    def write_sticky(
        self,
        action: Any,
        verify: Any,
        *,
        attempts: int = 3,
    ):
        """Run a write and prove it persisted, re-enrolling between tries."""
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
    def from_file(cls, path: str | Path, **kwargs) -> "IOSClient":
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
    ) -> "IOSClient":
        """Build an IOSClient from SessionBundle, dict, file path, cookies, or raw sessionid."""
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
            is_async=False,
            client_kwargs=kwargs,
        )
        return cls(target_device, **resolved_kwargs)

    @classmethod
    def from_session_env(cls, path: str = "~/.secrets.env", **kwargs) -> "IOSClient":
        """Build a pure-HTTP iOS client from a captured session in an env file.

        Loads TIKTOK_IOS_* cookies + device_id/install_id (as written by
        frida/ios_session_extract.py) and signs requests as that device. Reads
        and normal writes (e.g. follow) work over plain HTTP; no device attached.
        """
        device = IOSDevice()
        device.load_session_env(path)
        return cls(device, **kwargs)
