"""Web browser fingerprint profiles: desktop, mobile_ios, mobile_android + WebDeviceContext."""
from __future__ import annotations

import random
import string
from dataclasses import asdict, dataclass, field, fields
from typing import Any


def _from_dict(cls: type, data: Any) -> Any:
    if isinstance(data, cls):
        return data
    if not isinstance(data, dict):
        return cls()
    valid = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in valid})


@dataclass(frozen=True)
class WebProfile:
    variant: str
    user_agent: str
    impersonate: str
    sec_ch_ua: str
    sec_ch_ua_mobile: str
    sec_ch_ua_platform: str
    is_mobile: bool


@dataclass
class WebGPUInfo:
    renderer: str = "ANGLE (Apple, Apple M3 Pro, OpenGL 4.1)"
    vendor: str = "Google Inc. (Apple)"
    version: str = "WebGL 1.0 (OpenGL ES 2.0 Chromium)"
    shading_language_version: str = "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)"
    max_texture_size: int = 16384
    max_anisotropy: int = 16
    max_vertex_attribs: int = 16
    antialias: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "WebGPUInfo":
        return _from_dict(cls, data)


@dataclass
class WebNavigatorInfo:
    app_name: str = "Netscape"
    cookie_enabled: int = 1
    hardware_concurrency: int = 8
    max_touch_points: int = 0
    pdf_viewer_enabled: str = "true"
    product: str = "Gecko"
    product_sub: str = "20030107"
    vendor: str = "Google Inc."
    webdriver: str = "false"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "WebNavigatorInfo":
        return _from_dict(cls, data)


@dataclass
class WebMSSDKState:
    ms_token: str = ""
    token: str = ""
    verify_fp: str = ""
    csrf_token: str = ""
    nonce: str = ""
    encrypted_webid: str = ""
    version: str = "5.1.2"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "WebMSSDKState":
        return _from_dict(cls, data)


@dataclass
class WebDeviceContext:
    variant: str = "desktop"
    aid: str = "1459"
    device_id: str = ""
    canvas: int = 0
    screen_width: int = 1920
    screen_height: int = 1080
    color_depth: int = 24
    gpu: WebGPUInfo = field(default_factory=WebGPUInfo)
    navigator: WebNavigatorInfo = field(default_factory=WebNavigatorInfo)
    mssdk: WebMSSDKState = field(default_factory=WebMSSDKState)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "WebDeviceContext":
        if isinstance(data, cls):
            return data
        if not isinstance(data, dict):
            return cls()
        kwargs = {k: v for k, v in data.items() if k in {f.name for f in fields(cls)}}
        if isinstance(kwargs.get("gpu"), dict):
            kwargs["gpu"] = WebGPUInfo.from_dict(kwargs["gpu"])
        if isinstance(kwargs.get("navigator"), dict):
            kwargs["navigator"] = WebNavigatorInfo.from_dict(kwargs["navigator"])
        if isinstance(kwargs.get("mssdk"), dict):
            kwargs["mssdk"] = WebMSSDKState.from_dict(kwargs["mssdk"])
        return cls(**kwargs)


WEB_PROFILES: dict[str, WebProfile] = {
    "desktop": WebProfile(
        variant="desktop",
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/146.0.0.0 Safari/537.36"
        ),
        impersonate="chrome146",
        sec_ch_ua='"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
        sec_ch_ua_mobile="?0",
        sec_ch_ua_platform='"Windows"',
        is_mobile=False,
    ),
    "mobile_ios": WebProfile(
        variant="mobile_ios",
        user_agent=(
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Version/18.1 Mobile/15E148 Safari/604.1"
        ),
        impersonate="safari18_0_ios",
        sec_ch_ua="",
        sec_ch_ua_mobile="",
        sec_ch_ua_platform="",
        is_mobile=True,
    ),
    "mobile_android": WebProfile(
        variant="mobile_android",
        user_agent=(
            "Mozilla/5.0 (Linux; Android 15; SM-S928B) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/146.0.0.0 Mobile Safari/537.36"
        ),
        impersonate="chrome_android",
        sec_ch_ua='"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
        sec_ch_ua_mobile="?1",
        sec_ch_ua_platform='"Android"',
        is_mobile=True,
    ),
}


def get_web_profile(variant: str = "desktop") -> WebProfile:
    """Return a WebProfile for `desktop`, `mobile_ios`, or `mobile_android`."""
    key = (variant or "desktop").strip().lower()
    aliases = {
        "web": "desktop",
        "web_desktop": "desktop",
        "web_ios": "mobile_ios",
        "ios": "mobile_ios",
        "web_android": "mobile_android",
        "android": "mobile_android",
    }
    key = aliases.get(key, key)
    if key not in WEB_PROFILES:
        raise ValueError(f"Unknown web variant {variant!r}; expected one of {sorted(WEB_PROFILES)}")
    return WEB_PROFILES[key]


def _random_verify_fp() -> str:
    chars = string.ascii_letters + string.digits
    return "verify_" + "".join(random.choices(chars, k=32))


def build_web_device(variant: str = "desktop", *, aid: str = "1459") -> WebDeviceContext:
    """Generate a coherent WebDeviceContext with GPU, Navigator, canvas, and MSSDK slots."""
    prof = get_web_profile(variant)
    did = "".join(random.choices(string.digits, k=19))
    canvas_val = random.randint(100000000, 999999999)
    mssdk = WebMSSDKState(verify_fp=_random_verify_fp())

    if prof.variant == "mobile_ios":
        return WebDeviceContext(
            variant=prof.variant,
            aid=str(aid),
            device_id=did,
            canvas=canvas_val,
            screen_width=393,
            screen_height=852,
            color_depth=24,
            gpu=WebGPUInfo(
                renderer="Apple GPU",
                vendor="Apple Inc.",
                version="WebGL 1.0",
                shading_language_version="WebGL GLSL ES 1.0 (1.0)",
                max_texture_size=4096,
                max_anisotropy=16,
                max_vertex_attribs=16,
                antialias=1,
            ),
            navigator=WebNavigatorInfo(
                hardware_concurrency=6,
                max_touch_points=5,
                pdf_viewer_enabled="true",
                vendor="Apple Computer, Inc.",
            ),
            mssdk=mssdk,
        )

    if prof.variant == "mobile_android":
        return WebDeviceContext(
            variant=prof.variant,
            aid=str(aid),
            device_id=did,
            canvas=canvas_val,
            screen_width=412,
            screen_height=915,
            color_depth=24,
            gpu=WebGPUInfo(
                renderer="ANGLE (Qualcomm, Adreno (TM) 750, OpenGL ES 3.2)",
                vendor="Google Inc. (Qualcomm)",
                version="WebGL 1.0 (OpenGL ES 2.0 Chromium)",
                shading_language_version="WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)",
                max_texture_size=16384,
                max_anisotropy=16,
                max_vertex_attribs=32,
                antialias=1,
            ),
            navigator=WebNavigatorInfo(
                hardware_concurrency=8,
                max_touch_points=5,
                pdf_viewer_enabled="false",
                vendor="Google Inc.",
            ),
            mssdk=mssdk,
        )

    return WebDeviceContext(
        variant=prof.variant,
        aid=str(aid),
        device_id=did,
        canvas=canvas_val,
        screen_width=1920,
        screen_height=1080,
        color_depth=24,
        gpu=WebGPUInfo(
            renderer="ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)",
            vendor="Google Inc. (NVIDIA)",
            version="WebGL 1.0 (OpenGL ES 2.0 Chromium)",
            shading_language_version="WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)",
            max_texture_size=16384,
            max_anisotropy=16,
            max_vertex_attribs=16,
            antialias=1,
        ),
        navigator=WebNavigatorInfo(
            hardware_concurrency=12,
            max_touch_points=0,
            pdf_viewer_enabled="true",
            vendor="Google Inc.",
        ),
        mssdk=mssdk,
    )
