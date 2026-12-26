"""Versioned iOS app build profiles and device hardware/telemetry specs."""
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
class IOSBuild:
    app_version: str
    build_number: str
    os_api: str
    oec_cs_sdk_version: str
    oec_vc_sdk_version: str
    bdturing_sdk_version: str
    passport_sdk_version: str
    pba_encode: str
    impersonate: str = "safari18_0_ios"
    cronet_version: str = ""
    ttnet_version: str = ""
    mssdk_version: str = ""
    h5_sdk_version: str = ""
    release_build: str = ""


IOS_APP_VERSION = "48.0.0"
IOS_BUILD_NUMBER = "480032"

IOS_BUILDS: dict[str, IOSBuild] = {
    "48.3.0": IOSBuild(
        app_version="48.3.0",
        build_number="483034",
        os_api="18",
        oec_cs_sdk_version="v10.03.04_V67",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.5",
        passport_sdk_version="5.12.1",
        pba_encode="4020",
        impersonate="safari18_0_ios",
        cronet_version="0a4e76a8_2026-11-10",
        ttnet_version="4.2.243.30-tiktok",
        mssdk_version="v05.03.03-alpha.1-ov-iOS",
        h5_sdk_version="2.40.0",
        release_build="ec632cf_20243030",
    ),
    "48.2.0": IOSBuild(
        app_version="48.2.0",
        build_number="482000",
        os_api="18",
        oec_cs_sdk_version="v10.03.04_V67",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.4",
        passport_sdk_version="5.12.1",
        pba_encode="0020",
        impersonate="safari18_0_ios",
        cronet_version="0a4e76a8_2026-11-10",
        ttnet_version="4.2.243.30-tiktok",
        mssdk_version="v05.03.03-alpha.1-ov-iOS",
        h5_sdk_version="2.40.0",
        release_build="ec632cf_20243030",
    ),
    "48.0.0": IOSBuild(
        app_version="48.0.0",
        build_number="480032",
        os_api="18",
        oec_cs_sdk_version="v10.03.04_V67",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.4",
        passport_sdk_version="5.12.1",
        pba_encode="0020",
        impersonate="safari18_0_ios",
        cronet_version="0a4e76a8_2026-11-10",
        ttnet_version="4.2.243.30-tiktok",
        mssdk_version="v05.03.03-alpha.1-ov-iOS",
        h5_sdk_version="2.40.0",
        release_build="ec632cf_20243030",
    ),
    "47.1.0": IOSBuild(
        app_version="47.1.0",
        build_number="471044",
        os_api="18",
        oec_cs_sdk_version="v10.03.00_V65",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.4",
        passport_sdk_version="5.12.1",
        pba_encode="4020",
        impersonate="safari18_0_ios",
        cronet_version="b0471a77_2026-08-19",
        ttnet_version="4.2.243.27-tiktok",
        mssdk_version="v05.02.09-alpha.6-ov-iOS",
        h5_sdk_version="2.40.0",
        release_build="ec632cf_20243030",
    ),
    "47.9.0": IOSBuild(
        app_version="47.9.0",
        build_number="479014",
        os_api="18",
        oec_cs_sdk_version="v10.03.00_V65",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.4",
        passport_sdk_version="5.12.1",
        pba_encode="4020",
        impersonate="safari18_0_ios",
        cronet_version="0a4e76a8_2026-11-10",
        ttnet_version="4.2.243.30-tiktok",
        mssdk_version="v05.03.03-alpha.1-ov-iOS",
        h5_sdk_version="2.40.0",
        release_build="ec632cf_20243030",
    ),
    "46.7.3": IOSBuild(
        app_version="46.7.3",
        build_number="467030",
        os_api="18",
        oec_cs_sdk_version="v10.02.11_V34",
        oec_vc_sdk_version="3.2.7.i18n",
        bdturing_sdk_version="2.4.2.i18n",
        passport_sdk_version="5.12.1",
        pba_encode="0020",
        impersonate="safari18_0_ios",
        cronet_version="3a9f3ddf_2026-06-25",
        ttnet_version="4.2.243.24-tiktok",
        mssdk_version="v05.02.09-alpha.6-ov-iOS",
        h5_sdk_version="2.40.0",
        release_build="ec632cf_20243030",
    ),
}

IPHONE_MODELS: dict[str, tuple[str, int]] = {
    "iPhone9,1": ("750x1334", 326),    # iPhone 7
    "iPhone9,3": ("750x1334", 326),    # iPhone 7
    "iPhone9,2": ("1080x1920", 401),   # iPhone 7 Plus
    # Capture-legacy profile (live TikTok reported on the jailbroken iPhone 7+
    # used for W62/W69/W71/W72 captures). Never selected by
    # DEFAULT_RANDOM_IPHONE_MODELS; avoid it for zero-device profiles.
    "iPhone9,4": ("1242*2208", 401),   # iPhone 7 Plus (live TikTok reported)
    "iPhone10,1": ("750x1334", 326),   # iPhone 8
    "iPhone10,4": ("750x1334", 326),   # iPhone 8
    "iPhone10,2": ("1080x1920", 401),  # iPhone 8 Plus
    "iPhone10,5": ("1080x1920", 401),  # iPhone 8 Plus
    "iPhone10,3": ("1125x2436", 458),  # iPhone X
    "iPhone10,6": ("1125x2436", 458),  # iPhone X
    "iPhone11,8": ("828x1792", 326),   # iPhone XR
    "iPhone12,1": ("828x1792", 326),   # iPhone 11
    "iPhone13,2": ("1170x2532", 460),  # iPhone 12
    "iPhone14,5": ("1170x2532", 460),  # iPhone 13
    "iPhone14,7": ("1170x2532", 460),  # iPhone 14
    "iPhone15,2": ("1179x2556", 460),  # iPhone 14 Pro
    "iPhone15,3": ("1290x2796", 460),  # iPhone 14 Pro Max
    "iPhone16,1": ("1179x2556", 460),  # iPhone 15 Pro
    "iPhone16,2": ("1290x2796", 460),  # iPhone 15 Pro Max
    "iPhone17,1": ("1206x2622", 460),  # iPhone 16 Pro
    "iPhone17,2": ("1320x2868", 460),  # iPhone 16 Pro Max
}

IPHONE_HARDWARE_SPECS: dict[str, dict[str, Any]] = {
    "iPhone9,4": {
        "marketing_name": "iPhone 7 Plus",
        "hw_model": "D111AP",
        "chipset": "Apple A10 Fusion",
        "cpu_cores": 4,
        "cpu_max_freq": 2340000,
        "cpu_min_freq": 600000,
        "ram_gb": 3,
        "storage_gb": 128,
        "battery_capacity": 2900,
        "logical_width": 414,
        "logical_height": 736,
        "refresh_rate": 60,
        "physical_size": "5.5",
        "display_type": "Retina HD IPS LCD",
        "perf_level": 2,
        "perf_score": 5.42,
    },
    "iPhone10,1": {
        "marketing_name": "iPhone 8",
        "hw_model": "D20AP",
        "chipset": "Apple A11 Bionic",
        "cpu_cores": 6,
        "cpu_max_freq": 2390000,
        "cpu_min_freq": 800000,
        "ram_gb": 2,
        "storage_gb": 64,
        "battery_capacity": 1821,
        "logical_width": 375,
        "logical_height": 667,
        "refresh_rate": 60,
        "physical_size": "4.7",
        "display_type": "Retina HD IPS LCD",
        "perf_level": 3,
        "perf_score": 6.84,
    },
    "iPhone13,2": {
        "marketing_name": "iPhone 12",
        "hw_model": "D53gAP",
        "chipset": "Apple A14 Bionic",
        "cpu_cores": 6,
        "cpu_max_freq": 3100000,
        "cpu_min_freq": 1000000,
        "ram_gb": 4,
        "storage_gb": 128,
        "battery_capacity": 2815,
        "logical_width": 390,
        "logical_height": 844,
        "refresh_rate": 60,
        "physical_size": "6.1",
        "display_type": "Super Retina XDR OLED",
        "perf_level": 4,
        "perf_score": 9.85,
    },
    "iPhone14,5": {
        "marketing_name": "iPhone 13",
        "hw_model": "D17AP",
        "chipset": "Apple A15 Bionic",
        "cpu_cores": 6,
        "cpu_max_freq": 3230000,
        "cpu_min_freq": 1200000,
        "ram_gb": 4,
        "storage_gb": 128,
        "battery_capacity": 3227,
        "logical_width": 390,
        "logical_height": 844,
        "refresh_rate": 60,
        "physical_size": "6.1",
        "display_type": "Super Retina XDR OLED",
        "perf_level": 4,
        "perf_score": 10.65,
    },
    "iPhone15,2": {
        "marketing_name": "iPhone 14 Pro",
        "hw_model": "D73AP",
        "chipset": "Apple A16 Bionic",
        "cpu_cores": 6,
        "cpu_max_freq": 3460000,
        "cpu_min_freq": 2020000,
        "ram_gb": 6,
        "storage_gb": 256,
        "battery_capacity": 3200,
        "logical_width": 393,
        "logical_height": 852,
        "refresh_rate": 120,
        "physical_size": "6.1",
        "display_type": "Super Retina XDR OLED",
        "perf_level": 4,
        "perf_score": 11.98419952392578,
    },
    "iPhone15,3": {
        "marketing_name": "iPhone 14 Pro Max",
        "hw_model": "D74AP",
        "chipset": "Apple A16 Bionic",
        "cpu_cores": 6,
        "cpu_max_freq": 3460000,
        "cpu_min_freq": 2020000,
        "ram_gb": 6,
        "storage_gb": 256,
        "battery_capacity": 4323,
        "logical_width": 430,
        "logical_height": 932,
        "refresh_rate": 120,
        "physical_size": "6.7",
        "display_type": "Super Retina XDR OLED",
        "perf_level": 4,
        "perf_score": 12.14,
    },
    "iPhone16,1": {
        "marketing_name": "iPhone 15 Pro",
        "hw_model": "D83AP",
        "chipset": "Apple A17 Pro",
        "cpu_cores": 6,
        "cpu_max_freq": 3780000,
        "cpu_min_freq": 1820000,
        "ram_gb": 8,
        "storage_gb": 256,
        "battery_capacity": 3274,
        "logical_width": 393,
        "logical_height": 852,
        "refresh_rate": 120,
        "physical_size": "6.1",
        "display_type": "Super Retina XDR OLED",
        "perf_level": 5,
        "perf_score": 13.42,
    },
    "iPhone16,2": {
        "marketing_name": "iPhone 15 Pro Max",
        "hw_model": "D84AP",
        "chipset": "Apple A17 Pro",
        "cpu_cores": 6,
        "cpu_max_freq": 3780000,
        "cpu_min_freq": 1820000,
        "ram_gb": 8,
        "storage_gb": 256,
        "battery_capacity": 4422,
        "logical_width": 430,
        "logical_height": 932,
        "refresh_rate": 120,
        "physical_size": "6.7",
        "display_type": "Super Retina XDR OLED",
        "perf_level": 5,
        "perf_score": 13.68,
    },
    "iPhone17,1": {
        "marketing_name": "iPhone 16 Pro",
        "hw_model": "D93AP",
        "chipset": "Apple A18 Pro",
        "cpu_cores": 6,
        "cpu_max_freq": 4050000,
        "cpu_min_freq": 2000000,
        "ram_gb": 8,
        "storage_gb": 256,
        "battery_capacity": 3582,
        "logical_width": 402,
        "logical_height": 874,
        "refresh_rate": 120,
        "physical_size": "6.3",
        "display_type": "Super Retina XDR OLED",
        "perf_level": 5,
        "perf_score": 14.85,
    },
    "iPhone17,2": {
        "marketing_name": "iPhone 16 Pro Max",
        "hw_model": "D94AP",
        "chipset": "Apple A18 Pro",
        "cpu_cores": 6,
        "cpu_max_freq": 4050000,
        "cpu_min_freq": 2000000,
        "ram_gb": 8,
        "storage_gb": 512,
        "battery_capacity": 4685,
        "logical_width": 440,
        "logical_height": 956,
        "refresh_rate": 120,
        "physical_size": "6.9",
        "display_type": "Super Retina XDR OLED",
        "perf_level": 5,
        "perf_score": 15.10,
    },
}

IOS_OS_BUILD_IDS: dict[str, str] = {
    "15.8.8": "19H390",
    "16.7.16": "20H392",
    "17.5.1": "21F90",
    "17.6": "21G80",
    "18.0": "22A3354",
    "18.1": "22B83",
}

# Zero-device defaults intentionally exclude capture-legacy iPhone9,4 (the
# jailbroken/device-flagged iPhone 7+ that produced the W62-W83 captures) and
# its iOS 15.8.8 build.
DEFAULT_RANDOM_IPHONE_MODELS: tuple[str, ...] = (
    "iPhone16,2",
    "iPhone15,3",
    "iPhone15,2",
    "iPhone14,5",
)

OS_VERSIONS = ["18.1", "17.6", "18.0"]


def resolve_iphone_hardware(device_type: str) -> tuple[str, int]:
    """Return `(resolution, dpi)` for a known iPhone model identifier."""
    return IPHONE_MODELS.get(device_type, ("1179x2556", 460))


def resolve_ios_os_api(os_version: str, default: str = "18") -> str:
    """Resolve TikTok's reported ``os_api`` for an iOS version string.

    Live iOS 48.0.0 capture on iOS 15.8.8 reports ``os_api=18`` rather than
    ``15``. Other numeric majors keep their major version until verified.
    """
    fallback = (default or "18").strip() or "18"
    major = os_version.split(".", 1)[0].strip() if os_version else ""
    if not major.isdigit() or major == "15":
        return fallback
    return major


def _parse_wh(resolution: str) -> tuple[int, int]:
    sep = "*" if "*" in resolution else "x"
    if sep in resolution:
        a, _, b = resolution.partition(sep)
        if a.isdigit() and b.isdigit():
            return int(a), int(b)
    return 1179, 2556


def build_ios_telemetry(
    device_type: str,
    os_version: str,
    region: str = "",
    carrier: str = "",
    mcc_mnc: str = "",
    *,
    app_version: str | None = None,
) -> tuple[HardwareProfile, SystemProfile, NetworkProfile, MSSDKState, SessionRecord]:
    """Build coherent iOS Hardware/System/Network telemetry, MSSDKState, and SessionRecord."""
    res, dpi = resolve_iphone_hardware(device_type)
    w_px, h_px = _parse_wh(res)
    spec = IPHONE_HARDWARE_SPECS.get(device_type) or IPHONE_HARDWARE_SPECS["iPhone15,2"]

    ram_total = int(spec["ram_gb"] * 1024**3)
    ram_avail = int(ram_total * random.uniform(0.55, 0.88))
    storage_total = int(spec["storage_gb"] * 1000**3)
    storage_avail = int(storage_total * random.uniform(0.42, 0.82))
    now = time.time()
    install_ts = int(now - random.randint(3600, 86400 * 30))

    hw = HardwareProfile(
        marketing_name=spec["marketing_name"],
        hw_model=spec["hw_model"],
        chipset=spec["chipset"],
        cpu_abi="arm64e",
        cpu_cores=spec["cpu_cores"],
        cpu_max_freq=spec["cpu_max_freq"],
        cpu_min_freq=spec["cpu_min_freq"],
        ram_total=ram_total,
        ram_available=ram_avail,
        storage_total=storage_total,
        storage_available=storage_avail,
        battery_capacity=spec["battery_capacity"],
        battery_pct=round(random.uniform(35.0, 96.0), 1),
        battery_temp=round(random.uniform(21.0, 31.5), 1),
        is_charging=0,
        brightness=round(random.uniform(0.25, 0.78), 2),
        screen_width_px=w_px,
        screen_height_px=h_px,
        logical_width=spec["logical_width"],
        logical_height=spec["logical_height"],
        dpi=dpi,
        refresh_rate=spec["refresh_rate"],
        physical_size=spec["physical_size"],
        display_type=spec["display_type"],
        perf_level=spec["perf_level"],
        perf_score=spec["perf_score"],
    )

    build_prof = get_ios_build(app_version)
    build_id = IOS_OS_BUILD_IDS.get(os_version, "22A3354")
    os_api = resolve_ios_os_api(os_version, build_prof.os_api or "18")
    sys_prof = SystemProfile(
        os_name="iOS",
        os_version=os_version,
        os_api=os_api,
        build_id=build_id,
        bootloader="iBoot",
        rom_compile_utc=1700000000,
        supported_features=["metal", "arkit", "truedepth", "hdr"],
        os_boot_time=round((now - random.randint(1800, 86400 * 7)) * 1000, 3),
        last_install_time=install_ts,
        coreml=1,
    )

    net = NetworkProfile(
        interface="en0",
        local_ip=f"192.168.{random.randint(0, 3)}.{random.randint(12, 240)}",
        access="wifi",
        access_ac2="wifi",
        carrier=carrier,
        carrier_region=region.upper() if region else "",
        mcc_mnc=mcc_mnc,
        carrier_region_v2=mcc_mnc[:3] if len(mcc_mnc) >= 3 else "",
    )

    mssdk = MSSDKState(
        default_version="v04.04.00-alpha.6-ov-iOS",
        version=build_prof.mssdk_version or "v05.03.03-alpha.1-ov-iOS",
        dynamic_version=4,
        mssdk_id=str(uuid.uuid4()),
    )

    record = SessionRecord(app_launch_time=int(now))
    return hw, sys_prof, net, mssdk, record


def get_ios_build(version: str | None = None) -> IOSBuild:
    """Return the versioned IOSBuild profile (defaults to 48.0.0)."""
    if not version:
        return IOS_BUILDS[IOS_APP_VERSION]
    if version in IOS_BUILDS:
        return IOS_BUILDS[version]
    default = IOS_BUILDS[IOS_APP_VERSION]
    digits = "".join(c for c in version if c.isdigit())
    return IOSBuild(
        app_version=version,
        build_number=digits.ljust(6, "0")[:6] or default.build_number,
        os_api=default.os_api,
        oec_cs_sdk_version=default.oec_cs_sdk_version,
        oec_vc_sdk_version=default.oec_vc_sdk_version,
        bdturing_sdk_version=default.bdturing_sdk_version,
        passport_sdk_version=default.passport_sdk_version,
        pba_encode=default.pba_encode,
        impersonate=default.impersonate,
        cronet_version=default.cronet_version,
        ttnet_version=default.ttnet_version,
        mssdk_version=default.mssdk_version,
        h5_sdk_version=default.h5_sdk_version,
        release_build=default.release_build,
    )
