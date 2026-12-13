"""Versioned Android app build profiles and device hardware/telemetry specs."""
from __future__ import annotations

import random
import time
import uuid
from dataclasses import dataclass
from typing import Any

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


ANDROID_APP_VERSION = "48.0.4"

ANDROID_BUILDS: dict[str, AndroidBuild] = {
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


def get_android_build(version: str | None = None) -> AndroidBuild:
    """Return the versioned AndroidBuild profile (defaults to 48.0.4)."""
    if not version or version in ANDROID_BUILDS:
        return ANDROID_BUILDS[version or ANDROID_APP_VERSION]
    raise ValueError(f"Unknown Android build {version!r}; available: {sorted(ANDROID_BUILDS)}")
