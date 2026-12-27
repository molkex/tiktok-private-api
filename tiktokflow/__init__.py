"""tiktok-private-api — Unofficial TikTok Private API SDK for Python."""
from __future__ import annotations

import os
import random
from typing import Any

from .core import (
    AccountStore,
    AsyncAccountFleet,
    AsyncHybridOracleClient,
    AuditIssue,
    CapabilityMatrix,
    ExecutionMode,
    GeoProbeResult,
    HardwareInfo,
    HybridOracleClient,
    JsonAccountStore,
    MemoryAccountStore,
    OracleJobResult,
    PlatformKind,
    PostgresAccountStore,
    QuotaStatus,
    RedisAccountStore,
    SessionBundle,
    apply_hardware_to_device,
    export_account_export,
    export_accounts,
    export_session,
    import_account_export,
    import_accounts,
    import_session,
    load_accounts,
    load_session,
    save_accounts,
    save_session,
    session_summary,
    audit_device,
    clear_geo_cache,
    detect_connected_device,
    detect_geo_from_proxy,
    live_utc_offset_seconds,
    merge_raw_cookies,
    resolve_region,
    RegistrationProfileFactory,
    create_registration_profile,
    find_shared_identities,
    identity_hashes,
    validate_device_profile,
)
from .core import (
    geo as _geo,
)
from .core import (
    hardware as _hardware,
)
from .errors import (
    AccountSuspendedError,
    AuthError,
    InvalidRequest,
    ManagedReadUnavailableError,
    QuotaExceededError,
    RateLimitError,
    ServerError,
    TikTokError,
    WebUnavailableError,
)

__version__ = "0.9.14"

SIGNING_SERVER_ENV = "TIKTOKFLOW_SIGNING_SERVER"
WEB_SIGNING_ENV = "TIKTOKFLOW_WEB_SIGNING"
DEFAULT_SIGNING_SERVER = "https://sign.54-38-243-162.nip.io"

_WEB_PLATFORM_VARIANTS = {
    "web_desktop": "desktop",
    "web_ios": "mobile_ios",
    "web_android": "mobile_android",
}


def TikTokAPI(
    api_key: str = "",
    *,
    signing_server: str | None = None,
    platform: str = "android",
    proxy: str | None = None,
    proxies: list[str] | None = None,
    proxy_rotate: str = "round_robin",
    rate_limit: float | None = None,
    device: Any = None,
    timeout: float = 30.0,
    session: Any = None,
    build: str | None = None,
    region: str | None = None,
    web_variant: str = "desktop",
    strict_audit: bool = False,
    raise_on_block: bool = False,
    auto_geo: bool | None = None,
    auto_device: bool = False,
    device_model: str | None = None,
    os_version: str | None = None,
    language: str | None = None,
    locale: str | None = None,
    timezone: str | None = None,
    user_agent: str | None = None,
    oracle: Any | None = None,
    oracle_api_key: str = "",
    oracle_account: str = "",
    web_signer: Any | None = None,
):
    """Create a TikTok API client for Android, iOS, or Web (desktop/mobile_ios/mobile_android)."""
    plat = (platform or "android").strip().lower()

    if plat == "web" or plat in _WEB_PLATFORM_VARIANTS:
        from .web import WebClient

        variant = _WEB_PLATFORM_VARIANTS.get(plat, web_variant)

        eff_web_signer = web_signer
        web_sign_env = os.environ.get(WEB_SIGNING_ENV, "").strip().lower()
        web_sign_disabled = web_sign_env in ("0", "false", "no", "off")
        web_sign_enabled = web_sign_env in ("1", "true", "yes")
        if eff_web_signer is None and not web_sign_disabled and (
            web_sign_enabled
            or bool(api_key and api_key.strip())
            or bool(signing_server and signing_server.strip())
            or bool(os.environ.get(SIGNING_SERVER_ENV, "").strip())
        ):
            from .web.signer import RemoteWebSigner

            eff_web_signer = RemoteWebSigner(
                signing_server or os.environ.get(SIGNING_SERVER_ENV) or DEFAULT_SIGNING_SERVER,
                api_key,
                endpoint="/v1/web/sign",
                timeout=min(timeout, 10.0),
            )

        client = WebClient(
            variant=variant,
            web_signer=eff_web_signer,
            region=region or "",
            language=language,
            locale=locale,
            timezone=timezone,
            user_agent=user_agent,
            proxy=proxy,
            proxies=proxies,
            session=session,
            timeout=timeout,
            auto_geo=auto_geo,
            strict_audit=strict_audit,
            raise_on_block=raise_on_block,
        )
        if strict_audit:
            errors = [i for i in client.audit() if i.severity == "error"]
            if errors:
                raise InvalidRequest("; ".join(f"{i.code}: {i.message}" for i in errors))
        return client

    if plat not in ("android", "ios"):
        raise ValueError(
            f"Unsupported platform {platform!r}; expected 'android', 'ios', "
            "'web', 'web_desktop', 'web_ios', or 'web_android'"
        )

    from .transport.signer import RemoteSigner

    resolved_server = (
        signing_server
        or os.environ.get(SIGNING_SERVER_ENV)
        or DEFAULT_SIGNING_SERVER
    )
    signer = RemoteSigner(resolved_server, api_key, timeout=min(timeout, 10.0))

    probe: GeoProbeResult | None = None
    explicit_region = (region or "").strip().upper()
    device_provided = device is not None
    bundle = SessionBundle.from_any(session) if session is not None else None

    eff_proxy = proxy or (proxies[0] if proxies else None)
    should_probe_geo = (
        auto_geo is True
        or (
            auto_geo is None
            and bool(eff_proxy)
            and not device_provided
            and bundle is None
            and not explicit_region
        )
    )
    if should_probe_geo:
        probe = _geo.detect_geo_from_proxy(eff_proxy)

    detected_hw: HardwareInfo | None = None
    if auto_device and not device_provided and not device_model and not (bundle and bundle.device_type):
        detected_hw = _hardware.detect_connected_device(plat)

    resolved_oracle = (
        HybridOracleClient(oracle, api_key=oracle_api_key)
        if isinstance(oracle, str) and oracle.strip()
        else oracle
    )

    if plat == "ios":
        from .ios.client import IOSClient
        from .ios.device import IOSDevice
        from .profiles.ios import (
            DEFAULT_RANDOM_IPHONE_MODELS,
            OS_VERSIONS,
            get_ios_build,
        )

        eff_os_ver = (
            random.choice(OS_VERSIONS)
            if (os_version and os_version.strip().lower() == "random")
            else (os_version or "").strip()
        )

        if device is None:
            if bundle is not None:
                device = bundle.to_device("ios", build=build, region=region)
            else:
                b = get_ios_build(build)
                reg = explicit_region or (probe.country_code if probe else "")
                device = IOSDevice(
                    app_version=b.app_version,
                    version_code=b.app_version,
                    build_number=b.build_number,
                    manifest_version_code=b.build_number,
                    os_api=b.os_api,
                    region=reg,
                    store_country_code=reg,
                )
        elif bundle is not None:
            bundle.apply_to(device)

        if detected_hw is not None:
            apply_hardware_to_device(device, detected_hw, overwrite=True)

        if device_model:
            target_model = (
                random.choice(DEFAULT_RANDOM_IPHONE_MODELS)
                if device_model.strip().lower() == "random"
                else device_model.strip()
            )
            device.set_hardware(device_type=target_model, os_version=eff_os_ver)
        elif eff_os_ver:
            device.set_hardware(os_version=eff_os_ver)

        if probe is not None and not device_provided and session is None and not explicit_region:
            device.region = probe.country_code
            device.store_country_code = probe.country_code
            device._apply_region_defaults(force=True)
            device.timezone_name = probe.tz_name
            device.timezone_offset = probe.tz_offset
            if probe.carrier:
                device.carrier = probe.carrier
            if probe.mcc_mnc:
                device.mcc_mnc = probe.mcc_mnc
            if probe.region_profile.default_idc:
                device.store_idc = probe.region_profile.default_idc

        if explicit_region and (session is not None or device_provided):
            device.region = explicit_region
            device.store_country_code = explicit_region
            if getattr(device, "_raw_cookies", ""):
                device._raw_cookies = merge_raw_cookies(
                    device._raw_cookies, {"store-country-code": explicit_region.lower()}
                )
            device._apply_region_defaults(force=True)

        client = IOSClient(
            device,
            signer=signer,
            proxy=proxy,
            proxies=proxies,
            proxy_rotate=proxy_rotate,
            rate_limit=rate_limit,
            timeout=timeout,
            oracle=resolved_oracle,
            oracle_account=oracle_account,
        )
    else:
        from .android.client import AndroidClient
        from .android.device import (
            DEVICE_MODELS,
            DEVICE_PROFILES,
            OS_VERSION_MAP,
            Device,
        )
        from .profiles.android import get_android_build

        eff_os_ver = (
            random.choice(["14", "15", "16"])
            if (os_version and os_version.strip().lower() == "random")
            else (os_version or "").strip()
        )

        if device is None:
            if bundle is not None:
                device = bundle.to_device("android", build=build, region=region)
            else:
                ab = get_android_build(build)
                reg = explicit_region or (probe.country_code if probe else "")
                device = Device(
                    app_version=ab.app_version,
                    version_code=ab.version_code,
                    manifest_version_code=ab.manifest_version_code,
                    channel=ab.channel,
                    region=reg,
                    store_country_code=reg,
                )
        elif bundle is not None:
            bundle.apply_to(device)

        if detected_hw is not None:
            apply_hardware_to_device(device, detected_hw, overwrite=True)

        if device_model:
            chosen = (
                random.choice(DEVICE_MODELS)
                if device_model.strip().lower() == "random"
                else device_model.strip()
            )
            device.device_type = chosen
            prof = DEVICE_PROFILES.get(chosen)
            if prof:
                device.device_brand = prof.get("brand", device.device_brand)
                if prof.get("res"):
                    device.resolution = prof["res"]
                if prof.get("dpi"):
                    device.dpi = int(prof["dpi"])
        if eff_os_ver:
            device.os_version = eff_os_ver
            if eff_os_ver in OS_VERSION_MAP:
                device.os_api, device.build_id = OS_VERSION_MAP[eff_os_ver]

        if probe is not None and not device_provided and session is None and not explicit_region:
            device.region = probe.country_code
            device.store_country_code = probe.country_code
            device.language = probe.region_profile.language
            device.timezone_name = probe.tz_name
            device.timezone_offset = int(probe.tz_offset)
            if probe.carrier:
                device.carrier = probe.carrier
            if probe.mcc_mnc:
                device.mcc_mnc = probe.mcc_mnc
            if probe.region_profile.default_idc:
                device.store_idc = probe.region_profile.default_idc

        if explicit_region and (session is not None or device_provided):
            device.region = explicit_region
            device.store_country_code = explicit_region
            if getattr(device, "_raw_cookies", ""):
                device._raw_cookies = merge_raw_cookies(
                    device._raw_cookies, {"store-country-code": explicit_region.lower()}
                )
            reg_prof = resolve_region(explicit_region)
            device.language = reg_prof.language
            device.locale = reg_prof.locale
            device.timezone_name = reg_prof.tz_name
            device.timezone_offset = int(reg_prof.tz_offset)

        client = AndroidClient(
            device,
            signer=signer,
            proxy=proxy,
            proxies=proxies,
            proxy_rotate=proxy_rotate,
            rate_limit=rate_limit,
            timeout=timeout,
            oracle=resolved_oracle,
            oracle_account=oracle_account,
        )

    if language and language.strip():
        lang = language.strip()
        device.language = lang
        if not (locale and locale.strip()):
            device.locale = resolve_region(device.region, language=lang).locale
    if locale and locale.strip():
        device.locale = locale.strip()
    if timezone and timezone.strip():
        tz = timezone.strip()
        device.timezone_name = tz
        off = live_utc_offset_seconds(tz, fallback="0")
        if isinstance(getattr(device, "timezone_offset", ""), int):
            device.timezone_offset = int(off)
        else:
            device.timezone_offset = str(off)
    if user_agent and user_agent.strip():
        device.custom_user_agent = user_agent.strip()

    client.geo_probe = probe
    client.detected_hardware = detected_hw

    if strict_audit:
        if probe is not None:
            dev_reg = (getattr(client.device, "region", "") or "").upper()
            if dev_reg and dev_reg != probe.country_code.upper():
                raise InvalidRequest(
                    f"proxy_geo_mismatch: proxy IP {probe.ip} is in {probe.country_code}, "
                    f"but session/device region is {dev_reg}"
                )
        errors = [
            i
            for i in audit_device(client.device, base_url=client.transport.base_url)
            if i.severity == "error"
        ]
        if errors:
            raise InvalidRequest("; ".join(f"{i.code}: {i.message}" for i in errors))

    return client


def _create_async_client(
    *,
    platform: str = "android",
    session: Any = None,
    api_key: str | None = None,
    signing_server: str | None = None,
    **kwargs: Any,
) -> Any:
    """Create an async platform client (used by ``AsyncAccountFleet`` to keep ``core`` OS-agnostic)."""
    plat = (platform or "android").strip().lower()
    if plat == "web" or plat in _WEB_PLATFORM_VARIANTS:
        from .web import AsyncWebClient

        variant = _WEB_PLATFORM_VARIANTS.get(plat, kwargs.pop("web_variant", "desktop"))
        return AsyncWebClient(variant=variant, session=session, **kwargs)

    if plat == "ios":
        from .ios.async_client import AsyncIOSClient

        return AsyncIOSClient.from_session(
            session if session is not None else SessionBundle(),
            api_key=api_key,
            signing_server=signing_server,
            **kwargs,
        )

    if plat == "android":
        from .android.async_client import AsyncAndroidClient

        return AsyncAndroidClient.from_session(
            session if session is not None else SessionBundle(),
            api_key=api_key,
            signing_server=signing_server,
            **kwargs,
        )

    raise ValueError(f"Unsupported async fleet platform: {platform!r}")


__all__ = [
    "AccountStore",
    "AccountSuspendedError",
    "AsyncAccountFleet",
    "AsyncHybridOracleClient",
    "AsyncWebClient",
    "AuditIssue",
    "AuthError",
    "CapabilityMatrix",
    "DEFAULT_SIGNING_SERVER",
    "ExecutionMode",
    "GeoProbeResult",
    "HardwareInfo",
    "HybridOracleClient",
    "InvalidRequest",
    "JsonAccountStore",
    "ManagedReadUnavailableError",
    "MemoryAccountStore",
    "OracleJobResult",
    "PlatformKind",
    "PostgresAccountStore",
    "QuotaExceededError",
    "QuotaStatus",
    "RateLimitError",
    "RedisAccountStore",
    "SIGNING_SERVER_ENV",
    "ServerError",
    "SessionBundle",
    "export_account_export",
    "export_accounts",
    "export_session",
    "import_account_export",
    "import_accounts",
    "import_session",
    "load_accounts",
    "load_session",
    "save_accounts",
    "save_session",
    "session_summary",
    "TikTokAPI",
    "TikTokError",
    "WebClient",
    "WebUnavailableError",
    "audit_device",
    "RegistrationProfileFactory",
    "create_registration_profile",
    "find_shared_identities",
    "identity_hashes",
    "validate_device_profile",
    "clear_geo_cache",
    "detect_connected_device",
    "detect_geo_from_proxy",
]


def __getattr__(name: str) -> Any:
    if name in ("WebClient", "AsyncWebClient"):
        from . import web

        return getattr(web, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
