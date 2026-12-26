"""Versioned Android app build profiles and device hardware/telemetry specs."""
from __future__ import annotations

import random
import time
import uuid
from dataclasses import dataclass, replace
from typing import Any

from ..core.constants import (
    TIKTOK_AID,
    TIKTOK_APP_NAME,
    TIKTOK_LITE_APP_ID,
    TIKTOK_LITE_APP_NAME,
    TIKTOK_LITE_PACKAGE,
    normalize_license_id,
)
from ..core.telemetry import (
    HardwareProfile,
    MSSDKState,
    NetworkProfile,
    SessionRecord,
    SystemProfile,
)


@dataclass(frozen=True)
class AndroidBuild:
    app_version: str
    version_code: str
    manifest_version_code: str
    channel: str
    oec_cs_sdk_version: str
    bdturing_sdk_version: str
    impersonate: str = "chrome_android"
    cronet_version: str = ""
    ttnet_version: str = ""
    quic_version: str = ""
    mssdk_version: str = ""
    passport_sdk_version: str = ""
    h5_sdk_version: str = ""
    release_build: str = ""
    aid: str = TIKTOK_AID
    app_name: str = TIKTOK_APP_NAME
    package_name: str = "com.zhiliaoapp.musically"
    app_variant: str = "standard"
    license_id: int | None = None


ANDROID_APP_VARIANTS = ("standard", "lite")
ANDROID_APP_VERSION = "48.0.4"

ANDROID_BUILDS: dict[str, AndroidBuild] = {
    "48.2.4": AndroidBuild(
        app_version="48.2.4",
        version_code="480204",
        manifest_version_code="2024802040",
        channel="googleplay",
        oec_cs_sdk_version="v10.03.00-ov-android_V65",
        bdturing_sdk_version="2.4.4",
        impersonate="chrome_android",
        cronet_version="0a4e76a8_2026-11-10",
        ttnet_version="4.2.243.64-tiktok",
        quic_version="c3b23989_2026-06-25",
        mssdk_version="v05.03.05-alpha.2-ov-android",
        passport_sdk_version="1",
        h5_sdk_version="2.40.0",
        release_build="ec632cf_20261110",
    ),
    "48.0.4": AndroidBuild(
        app_version="48.0.4",
        version_code="480004",
        manifest_version_code="2024800040",
        channel="googleplay",
        oec_cs_sdk_version="v10.03.00-ov-android_V65",
        bdturing_sdk_version="2.4.4",
        impersonate="chrome_android",
        cronet_version="0a4e76a8_2026-11-10",
        ttnet_version="4.2.243.64-tiktok",
        quic_version="c3b23989_2026-06-25",
        mssdk_version="v05.03.04-alpha.2-ov-android",
        passport_sdk_version="6031790",
        h5_sdk_version="2.40.0",
        release_build="ec632cf_20261110",
    ),
    "47.4.3": AndroidBuild(
        app_version="47.4.3",
        version_code="470403",
        manifest_version_code="2024704030",
        channel="googleplay",
        oec_cs_sdk_version="v10.03.00-ov-android_V65",
        bdturing_sdk_version="2.4.2.i18n",
        impersonate="chrome_android",
        cronet_version="eeeffe19_2026-08-31",
        ttnet_version="4.2.243.64-tiktok",
        quic_version="c3b23989_2026-06-25",
        mssdk_version="v05.03.02-alpha.6-ov-android",
        passport_sdk_version="6031790",
        h5_sdk_version="2.33.8",
        release_build="869be02_20261015",
    ),
    "46.7.3": AndroidBuild(
        app_version="46.7.3",
        version_code="460703",
        manifest_version_code="2024607030",
        channel="googleplay",
        oec_cs_sdk_version="v10.02.11-ov-android_V34",
        bdturing_sdk_version="2.4.2.i18n",
        impersonate="chrome_android",
        cronet_version="b0471a77_2026-08-19",
        ttnet_version="4.2.243.63-tiktok",
        quic_version="c3b23989_2026-06-25",
        mssdk_version="v05.02.09-alpha.6-ov-android",
        passport_sdk_version="6031790",
        h5_sdk_version="2.33.8",
        release_build="970275b_20260903",
    ),
}

ANDROID_HARDWARE_SPECS: dict[str, dict[str, Any]] = {
    "SM-S928B": {
        "marketing_name": "Galaxy S24 Ultra",
        "hw_model": "e3q",
        "chipset": "Snapdragon 8 Gen 3",
        "cpu_cores": 8,
        "cpu_max_freq": 3390000,
        "cpu_min_freq": 691200,
        "ram_gb": 12,
        "storage_gb": 256,
        "battery_capacity": 5000,
        "res": "1440x3120",
        "dpi": 510,
        "refresh_rate": 120,
        "physical_size": "6.8",
        "display_type": "Dynamic AMOLED 2X",
        "perf_level": 5,
        "perf_score": 13.1,
    },
    "SM-S926B": {
        "marketing_name": "Galaxy S24+",
        "hw_model": "e2s",
        "chipset": "Exynos 2400",
        "cpu_cores": 10,
        "cpu_max_freq": 3210000,
        "cpu_min_freq": 600000,
        "ram_gb": 12,
        "storage_gb": 256,
        "battery_capacity": 4900,
        "res": "1080x2340",
        "dpi": 393,
        "refresh_rate": 120,
        "physical_size": "6.7",
        "display_type": "Dynamic AMOLED 2X",
        "perf_level": 5,
        "perf_score": 12.2,
    },
    "SM-A346E": {
        "marketing_name": "Galaxy A34 5G",
        "hw_model": "a34x",
        "chipset": "MediaTek Dimensity 1080",
        "cpu_cores": 8,
        "cpu_max_freq": 2600000,
        "cpu_min_freq": 500000,
        "ram_gb": 8,
        "storage_gb": 128,
        "battery_capacity": 5000,
        "res": "1080x2340",
        "dpi": 450,
        "refresh_rate": 120,
        "physical_size": "6.6",
        "display_type": "Super AMOLED",
        "perf_level": 3,
        "perf_score": 7.4,
    },
    "Pixel 9 Pro": {
        "marketing_name": "Pixel 9 Pro",
        "hw_model": "caiman",
        "chipset": "Google Tensor G4",
        "cpu_cores": 8,
        "cpu_max_freq": 3100000,
        "cpu_min_freq": 700000,
        "ram_gb": 16,
        "storage_gb": 256,
        "battery_capacity": 4700,
        "res": "1280x2856",
        "dpi": 489,
        "refresh_rate": 120,
        "physical_size": "6.3",
        "display_type": "LTPO OLED",
        "perf_level": 4,
        "perf_score": 11.4,
    },
    "Pixel 9": {
        "marketing_name": "Pixel 9",
        "hw_model": "tokay",
        "chipset": "Google Tensor G4",
        "cpu_cores": 8,
        "cpu_max_freq": 3100000,
        "cpu_min_freq": 700000,
        "ram_gb": 12,
        "storage_gb": 128,
        "battery_capacity": 4700,
        "res": "1080x2424",
        "dpi": 422,
        "refresh_rate": 120,
        "physical_size": "6.3",
        "display_type": "OLED",
        "perf_level": 4,
        "perf_score": 11.1,
    },
    "Pixel 8": {
        "marketing_name": "Pixel 8",
        "hw_model": "shiba",
        "chipset": "Google Tensor G3",
        "cpu_cores": 9,
        "cpu_max_freq": 2910000,
        "cpu_min_freq": 600000,
        "ram_gb": 8,
        "storage_gb": 128,
        "battery_capacity": 4575,
        "res": "1080x2400",
        "dpi": 428,
        "refresh_rate": 120,
        "physical_size": "6.2",
        "display_type": "OLED",
        "perf_level": 4,
        "perf_score": 9.8,
    },
    "Pixel 4": {
        "marketing_name": "Pixel 4",
        "hw_model": "flame",
        "chipset": "Snapdragon 855",
        "cpu_cores": 8,
        "cpu_max_freq": 2840000,
        "cpu_min_freq": 576000,
        "ram_gb": 6,
        "storage_gb": 64,
        "battery_capacity": 2800,
        "res": "1080x2280",
        "dpi": 444,
        "refresh_rate": 90,
        "physical_size": "5.7",
        "display_type": "P-OLED",
        "perf_level": 3,
        "perf_score": 7.1,
    },
    "SM-S916B": {
        "marketing_name": "Galaxy S23+",
        "hw_model": "dm2q",
        "chipset": "Snapdragon 8 Gen 2",
        "cpu_cores": 8,
        "cpu_max_freq": 3360000,
        "cpu_min_freq": 691200,
        "ram_gb": 8,
        "storage_gb": 256,
        "battery_capacity": 4700,
        "res": "1080x2340",
        "dpi": 393,
        "refresh_rate": 120,
        "physical_size": "6.6",
        "display_type": "Dynamic AMOLED 2X",
        "perf_level": 5,
        "perf_score": 11.8,
    },
    "SM-S921B": {
        "marketing_name": "Galaxy S24",
        "hw_model": "e1s",
        "chipset": "Exynos 2400",
        "cpu_cores": 10,
        "cpu_max_freq": 3210000,
        "cpu_min_freq": 600000,
        "ram_gb": 8,
        "storage_gb": 128,
        "battery_capacity": 4000,
        "res": "1080x2340",
        "dpi": 402,
        "refresh_rate": 120,
        "physical_size": "6.2",
        "display_type": "Dynamic AMOLED 2X",
        "perf_level": 5,
        "perf_score": 11.9,
    },
    "SM-G998B": {
        "marketing_name": "Galaxy S21 Ultra 5G",
        "hw_model": "p3s",
        "chipset": "Exynos 2100",
        "cpu_cores": 8,
        "cpu_max_freq": 2910000,
        "cpu_min_freq": 520000,
        "ram_gb": 12,
        "storage_gb": 256,
        "battery_capacity": 5000,
        "res": "1440x3200",
        "dpi": 515,
        "refresh_rate": 120,
        "physical_size": "6.8",
        "display_type": "Dynamic AMOLED 2X",
        "perf_level": 4,
        "perf_score": 9.6,
    },
    "SM-A546B": {
        "marketing_name": "Galaxy A54 5G",
        "hw_model": "a54x",
        "chipset": "Exynos 1380",
        "cpu_cores": 8,
        "cpu_max_freq": 2400000,
        "cpu_min_freq": 500000,
        "ram_gb": 8,
        "storage_gb": 128,
        "battery_capacity": 5000,
        "res": "1080x2400",
        "dpi": 403,
        "refresh_rate": 120,
        "physical_size": "6.4",
        "display_type": "Super AMOLED",
        "perf_level": 3,
        "perf_score": 7.9,
    },
    "SM-A356B": {
        "marketing_name": "Galaxy A35 5G",
        "hw_model": "a35x",
        "chipset": "Exynos 1380",
        "cpu_cores": 8,
        "cpu_max_freq": 2400000,
        "cpu_min_freq": 500000,
        "ram_gb": 8,
        "storage_gb": 128,
        "battery_capacity": 5000,
        "res": "1080x2340",
        "dpi": 401,
        "refresh_rate": 120,
        "physical_size": "6.6",
        "display_type": "Super AMOLED",
        "perf_level": 3,
        "perf_score": 7.8,
    },
    "SM-A156B": {
        "marketing_name": "Galaxy A15 5G",
        "hw_model": "a15x",
        "chipset": "MediaTek Dimensity 6100+",
        "cpu_cores": 8,
        "cpu_max_freq": 2200000,
        "cpu_min_freq": 500000,
        "ram_gb": 4,
        "storage_gb": 128,
        "battery_capacity": 5000,
        "res": "1080x2400",
        "dpi": 393,
        "refresh_rate": 90,
        "physical_size": "6.5",
        "display_type": "Super AMOLED",
        "perf_level": 3,
        "perf_score": 6.4,
    },
    "Pixel 8 Pro": {
        "marketing_name": "Pixel 8 Pro",
        "hw_model": "husky",
        "chipset": "Google Tensor G3",
        "cpu_cores": 9,
        "cpu_max_freq": 2910000,
        "cpu_min_freq": 600000,
        "ram_gb": 12,
        "storage_gb": 256,
        "battery_capacity": 5050,
        "res": "1344x2992",
        "dpi": 489,
        "refresh_rate": 120,
        "physical_size": "6.7",
        "display_type": "LTPO OLED",
        "perf_level": 4,
        "perf_score": 10.3,
    },
    "Pixel 7": {
        "marketing_name": "Pixel 7",
        "hw_model": "panther",
        "chipset": "Google Tensor G2",
        "cpu_cores": 8,
        "cpu_max_freq": 2850000,
        "cpu_min_freq": 500000,
        "ram_gb": 8,
        "storage_gb": 128,
        "battery_capacity": 4355,
        "res": "1080x2400",
        "dpi": 416,
        "refresh_rate": 90,
        "physical_size": "6.3",
        "display_type": "AMOLED",
        "perf_level": 4,
        "perf_score": 9.1,
    },
    "Pixel 7a": {
        "marketing_name": "Pixel 7a",
        "hw_model": "lynx",
        "chipset": "Google Tensor G2",
        "cpu_cores": 8,
        "cpu_max_freq": 2850000,
        "cpu_min_freq": 500000,
        "ram_gb": 8,
        "storage_gb": 128,
        "battery_capacity": 4385,
        "res": "1080x2400",
        "dpi": 429,
        "refresh_rate": 90,
        "physical_size": "6.1",
        "display_type": "OLED",
        "perf_level": 4,
        "perf_score": 8.9,
    },
    "OnePlus 12": {
        "marketing_name": "OnePlus 12",
        "hw_model": "OP5929L1",
        "chipset": "Snapdragon 8 Gen 3",
        "cpu_cores": 8,
        "cpu_max_freq": 3300000,
        "cpu_min_freq": 691200,
        "ram_gb": 16,
        "storage_gb": 256,
        "battery_capacity": 5400,
        "res": "1440x3168",
        "dpi": 525,
        "refresh_rate": 120,
        "physical_size": "6.82",
        "display_type": "LTPO AMOLED",
        "perf_level": 5,
        "perf_score": 13.0,
    },
    "CPH2581": {
        "marketing_name": "OnePlus 12R",
        "hw_model": "OP594DL1",
        "chipset": "Snapdragon 8 Gen 2",
        "cpu_cores": 8,
        "cpu_max_freq": 3200000,
        "cpu_min_freq": 691200,
        "ram_gb": 16,
        "storage_gb": 256,
        "battery_capacity": 5500,
        "res": "1264x2780",
        "dpi": 450,
        "refresh_rate": 120,
        "physical_size": "6.78",
        "display_type": "LTPO4 AMOLED",
        "perf_level": 5,
        "perf_score": 11.7,
    },
    "22101316G": {
        "marketing_name": "Redmi Note 12 Pro 5G",
        "hw_model": "ruby",
        "chipset": "MediaTek Dimensity 1080",
        "cpu_cores": 8,
        "cpu_max_freq": 2600000,
        "cpu_min_freq": 500000,
        "ram_gb": 8,
        "storage_gb": 256,
        "battery_capacity": 5000,
        "res": "1440x3200",
        "dpi": 522,
        "refresh_rate": 120,
        "physical_size": "6.67",
        "display_type": "AMOLED",
        "perf_level": 3,
        "perf_score": 7.5,
    },
    "2312DRA50G": {
        "marketing_name": "Redmi Note 13 Pro 5G",
        "hw_model": "garnet",
        "chipset": "Snapdragon 7s Gen 2",
        "cpu_cores": 8,
        "cpu_max_freq": 2400000,
        "cpu_min_freq": 691200,
        "ram_gb": 8,
        "storage_gb": 256,
        "battery_capacity": 5100,
        "res": "1220x2712",
        "dpi": 446,
        "refresh_rate": 120,
        "physical_size": "6.67",
        "display_type": "AMOLED",
        "perf_level": 4,
        "perf_score": 8.2,
    },
    "V2254A": {
        "marketing_name": "vivo X90 Pro+",
        "hw_model": "PD2227",
        "chipset": "Snapdragon 8 Gen 2",
        "cpu_cores": 8,
        "cpu_max_freq": 3200000,
        "cpu_min_freq": 691200,
        "ram_gb": 12,
        "storage_gb": 256,
        "battery_capacity": 4700,
        "res": "1260x2800",
        "dpi": 480,
        "refresh_rate": 120,
        "physical_size": "6.78",
        "display_type": "LTPO4 AMOLED",
        "perf_level": 5,
        "perf_score": 12.0,
    },
}


def build_android_telemetry(
    device_type: str,
    os_version: str,
    os_api: str,
    region: str = "",
    carrier: str = "",
    mcc_mnc: str = "",
    *,
    build_id: str = "",
    cpu_abi: str = "arm64-v8a",
    resolution: str = "",
    dpi: int = 0,
    last_install_time: int = 0,
    app_version: str | None = None,
) -> tuple[HardwareProfile, SystemProfile, NetworkProfile, MSSDKState, SessionRecord]:
    """Build coherent Android Hardware/System/Network telemetry, MSSDKState, and SessionRecord."""
    spec = ANDROID_HARDWARE_SPECS.get(device_type) or ANDROID_HARDWARE_SPECS["SM-S928B"]
    res_str = resolution or spec["res"]
    eff_dpi = dpi or spec["dpi"]
    sep = "*" if "*" in res_str else "x"
    w_px, h_px = (1080, 2400)
    if sep in res_str:
        a, _, b = res_str.partition(sep)
        if a.isdigit() and b.isdigit():
            w_px, h_px = int(a), int(b)
    scale = max(1.0, eff_dpi / 160.0)

    ram_total = int(spec["ram_gb"] * 1024**3)
    ram_avail = int(ram_total * random.uniform(0.45, 0.78))
    storage_total = int(spec["storage_gb"] * 1000**3)
    storage_avail = int(storage_total * random.uniform(0.40, 0.85))
    now = time.time()

    hw = HardwareProfile(
        marketing_name=spec["marketing_name"],
        hw_model=spec["hw_model"],
        chipset=spec["chipset"],
        cpu_abi=cpu_abi or "arm64-v8a",
        cpu_cores=spec["cpu_cores"],
        cpu_max_freq=spec["cpu_max_freq"],
        cpu_min_freq=spec["cpu_min_freq"],
        ram_total=ram_total,
        ram_available=ram_avail,
        storage_total=storage_total,
        storage_available=storage_avail,
        battery_capacity=spec["battery_capacity"],
        battery_pct=round(random.uniform(35.0, 96.0), 1),
        battery_temp=round(random.uniform(24.0, 34.0), 1),
        is_charging=0,
        brightness=round(random.uniform(0.30, 0.80), 2),
        screen_width_px=w_px,
        screen_height_px=h_px,
        logical_width=int(round(w_px / scale)),
        logical_height=int(round(h_px / scale)),
        dpi=eff_dpi,
        refresh_rate=spec["refresh_rate"],
        physical_size=spec["physical_size"],
        display_type=spec["display_type"],
        perf_level=spec["perf_level"],
        perf_score=spec["perf_score"],
    )

    sys_prof = SystemProfile(
        os_name="Android",
        os_version=os_version or "14",
        os_api=os_api or "34",
        build_id=build_id or "UP1A.231005.007",
        bootloader="unknown",
        rom_compile_utc=1700000000,
        supported_features=["vulkan", "opengles3", "arm64"],
        os_boot_time=round((now - random.randint(1800, 86400 * 7)) * 1000, 3),
        last_install_time=last_install_time or int(now - random.randint(3600, 86400 * 30)),
        coreml=0,
    )

    net = NetworkProfile(
        interface="wlan0",
        local_ip=f"192.168.{random.randint(0, 3)}.{random.randint(12, 240)}",
        access="wifi",
        access_ac2="wifi",
        carrier=carrier,
        carrier_region=region.upper() if region else "",
        mcc_mnc=mcc_mnc,
        carrier_region_v2=mcc_mnc[:3] if len(mcc_mnc) >= 3 else "",
    )

    build_prof = get_android_build(app_version) if (not app_version or app_version in ANDROID_BUILDS) else ANDROID_BUILDS[ANDROID_APP_VERSION]
    mssdk = MSSDKState(
        default_version="v04.04.00-alpha.6-ov-android",
        version=build_prof.mssdk_version or "v05.03.02-alpha.6-ov-android",
        dynamic_version=4,
        mssdk_id=str(uuid.uuid4()),
    )

    record = SessionRecord(app_launch_time=int(now))
    return hw, sys_prof, net, mssdk, record


def build_android_lite_profile(
    *,
    app_version: str,
    version_code: str,
    manifest_version_code: str,
    channel: str = "googleplay",
    oec_cs_sdk_version: str = "",
    bdturing_sdk_version: str = "",
    license_id: int | str | None = None,
    impersonate: str = "chrome_android",
    cronet_version: str = "",
    ttnet_version: str = "",
    quic_version: str = "",
    mssdk_version: str = "",
    passport_sdk_version: str = "",
    h5_sdk_version: str = "",
    release_build: str = "",
) -> AndroidBuild:
    """Build an opt-in :class:`AndroidBuild` scaffold for TikTok Lite (``aid=1340``).

    No unverified Lite build numbers or ``license_id`` are bundled. Callers must
    supply verified ``app_version`` / ``version_code`` / ``manifest_version_code``
    values. ``license_id`` defaults to ``None`` unless explicitly provided;
    note that signing ``aid=1340`` requests on ``/v1/sign`` requires an
    explicit verified ``license_id`` from the caller rather than relying on
    standard ``aid=1233`` defaults.
    """
    eff_version = str(app_version or "").strip()
    eff_version_code = str(version_code or "").strip()
    eff_manifest_code = str(manifest_version_code or "").strip()
    if not eff_version or not eff_version_code or not eff_manifest_code:
        raise ValueError(
            "build_android_lite_profile requires non-empty app_version, "
            "version_code, and manifest_version_code"
        )
    eff_license_id: int | None = None
    if license_id is not None and license_id != "":
        eff_license_id = normalize_license_id(license_id)
    return AndroidBuild(
        app_version=eff_version,
        version_code=eff_version_code,
        manifest_version_code=eff_manifest_code,
        channel=channel,
        oec_cs_sdk_version=oec_cs_sdk_version,
        bdturing_sdk_version=bdturing_sdk_version,
        impersonate=impersonate,
        cronet_version=cronet_version,
        ttnet_version=ttnet_version,
        quic_version=quic_version,
        mssdk_version=mssdk_version,
        passport_sdk_version=passport_sdk_version,
        h5_sdk_version=h5_sdk_version,
        release_build=release_build,
        aid=TIKTOK_LITE_APP_ID,
        app_name=TIKTOK_LITE_APP_NAME,
        package_name=TIKTOK_LITE_PACKAGE,
        app_variant="lite",
        license_id=eff_license_id,
    )


def get_android_build(
    version: str | None = None,
    *,
    app_variant: str = "standard",
    license_id: int | str | None = None,
) -> AndroidBuild:
    """Return the versioned :class:`AndroidBuild` profile (defaults to 48.0.4).

    Set ``app_variant="lite"`` only via :func:`build_android_lite_profile`,
    which requires explicit verified Lite build codes and leaves
    ``license_id=None`` unless supplied (``aid=1340`` requires an explicit
    verified ``license_id`` on ``/v1/sign``).
    """
    variant = str(app_variant or "standard").strip().lower()
    if variant == "lite":
        raise ValueError(
            "No bundled verified TikTok Lite (aid=1340) build profile is included; "
            "use build_android_lite_profile(app_version=..., version_code=..., "
            "manifest_version_code=..., license_id=...) and supply an explicit verified "
            "license_id for /v1/sign."
        )
    if variant != "standard":
        raise ValueError(
            f"Unknown Android app_variant {app_variant!r}; available: {ANDROID_APP_VARIANTS}"
        )
    if not version or version in ANDROID_BUILDS:
        build = ANDROID_BUILDS[version or ANDROID_APP_VERSION]
        if license_id is not None and license_id != "":
            return replace(build, license_id=normalize_license_id(license_id))
        return build
    raise ValueError(f"Unknown Android build {version!r}; available: {sorted(ANDROID_BUILDS)}")
