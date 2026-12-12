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

    def enroll(
        self, *, include_dc: bool = True, include_did_cert: bool = False,
    ):
        """Mint a fresh iOS device (if needed) and run the MSSDK cold-start cycle."""
        from ..api.enrollment import Enrollment
        from ..errors import InvalidRequest
        from .register import register_device

        if not self.device.device_id or self.device.device_id == "0":
            if self._signer is None:
                raise InvalidRequest(
                    "IOSClient.enroll() requires a signer when device_id is empty"
                )
            register_device(
                self.device,
                signer=self._signer,
                proxy=getattr(self.transport, "_proxy", None),
            )

        return Enrollment(self.transport).run(
            include_dc=include_dc,
            include_did_cert=include_did_cert,
        )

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
    def from_session(cls, session: Any, *, build: str | None = None, **kwargs) -> "IOSClient":
        """Build an IOSClient directly from a SessionBundle, dict, file path, or cookie string."""
        from ..core.session import SessionBundle

        device = SessionBundle.from_any(session).to_device("ios", build=build)
        return cls(device, **kwargs)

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
