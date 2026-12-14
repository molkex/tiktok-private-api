"""Auto-detection of locally attached physical iOS (ideviceinfo) and Android (adb) hardware."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

from ..profiles.ios import resolve_iphone_hardware


@dataclass(frozen=True)
class HardwareInfo:
    """Hardware identity read from a connected physical/emulated device."""

    platform: str  # "ios" | "android"
    device_type: str
    device_brand: str
    os_version: str
    os_api: str
    build_id: str
    resolution: str
    dpi: int


def detect_connected_ios(*, timeout: float = 2.0) -> HardwareInfo | None:
    """Inspect a USB-attached iOS device via `ideviceinfo` if available."""
    if not shutil.which("ideviceinfo"):
        return None
    try:
        proc = subprocess.run(
            ["ideviceinfo"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None

    kv: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        kv[k.strip()] = v.strip()

    product_type = kv.get("ProductType", "")
    os_version = kv.get("ProductVersion", "")
    if not product_type:
        return None
    resolution, dpi = resolve_iphone_hardware(product_type)
    major = os_version.split(".", 1)[0].strip() if os_version else ""
    os_api = major if major.isdigit() else "18"
    return HardwareInfo(
        platform="ios",
        device_type=product_type,
        device_brand="Apple",
        os_version=os_version,
        os_api=os_api,
        build_id=kv.get("BuildVersion", ""),
        resolution=resolution,
        dpi=dpi,
    )


def detect_connected_android(*, timeout: float = 2.0) -> HardwareInfo | None:
    """Inspect an online Android device/emulator via `adb` if available."""
    if not shutil.which("adb"):
        return None
    try:
        devs = subprocess.run(
            ["adb", "devices"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception:
        return None
    if devs.returncode != 0:
        return None
    has_online = any(
        line.strip().endswith("\tdevice") or line.strip().endswith(" device")
        for line in devs.stdout.splitlines()[1:]
        if line.strip()
    )
    if not has_online:
        return None

    try:
        proc = subprocess.run(
            [
                "adb",
                "shell",
                (
                    "echo model=$(getprop ro.product.model);"
                    "echo brand=$(getprop ro.product.brand);"
                    "echo ver=$(getprop ro.build.version.release);"
                    "echo sdk=$(getprop ro.build.version.sdk);"
                    "echo bid=$(getprop ro.build.id);"
                    "wm size; wm density"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None

    props: dict[str, str] = {}
    resolution = ""
    dpi = 0
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if "=" in line:
            k, _, v = line.partition("=")
            props[k.strip()] = v.strip()
        elif "Physical size:" in line or "Override size:" in line:
            resolution = line.split(":", 1)[1].strip()
        elif "Physical density:" in line or "Override density:" in line:
            try:
                dpi = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass

    model = props.get("model", "")
    if not model:
        return None
    return HardwareInfo(
        platform="android",
        device_type=model,
        device_brand=props.get("brand", ""),
        os_version=props.get("ver", ""),
        os_api=props.get("sdk", ""),
        build_id=props.get("bid", ""),
        resolution=resolution,
        dpi=dpi,
    )


def detect_connected_device(platform: str = "auto", *, timeout: float = 2.0) -> HardwareInfo | None:
    """Detect a connected physical/emulated iOS or Android device."""
    plat = (platform or "auto").strip().lower()
    if plat == "ios":
        return detect_connected_ios(timeout=timeout)
    if plat == "android":
        return detect_connected_android(timeout=timeout)
    return detect_connected_ios(timeout=timeout) or detect_connected_android(timeout=timeout)


def apply_hardware_to_device(device: Any, hw: HardwareInfo, *, overwrite: bool = False) -> None:
    """Apply detected HardwareInfo onto an IOSDevice or Android Device."""
    if hasattr(device, "set_hardware") and hw.platform == "ios":
        device.set_hardware(
            device_type=hw.device_type if (overwrite or not device.device_type) else "",
            os_version=hw.os_version if (overwrite or not device.os_version) else "",
            resolution=hw.resolution if (overwrite or not device.resolution) else "",
            dpi=hw.dpi if (hw.dpi and (overwrite or not getattr(device, "dpi", 0))) else None,
        )
        if hw.os_api and (overwrite or not getattr(device, "os_api", "")):
            device.os_api = hw.os_api
        return

    if hw.device_type and (overwrite or not getattr(device, "device_type", "")):
        device.device_type = hw.device_type
    if hw.device_brand and (overwrite or not getattr(device, "device_brand", "")):
        device.device_brand = hw.device_brand
    if hw.os_version and (overwrite or not getattr(device, "os_version", "")):
        device.os_version = hw.os_version
    if hw.os_api and (overwrite or not getattr(device, "os_api", "")):
        device.os_api = hw.os_api
    if hw.build_id and hasattr(device, "build_id") and (overwrite or not getattr(device, "build_id", "")):
        device.build_id = hw.build_id
    if hw.resolution and (overwrite or not getattr(device, "resolution", "")):
        device.resolution = hw.resolution
    if hw.dpi and (overwrite or not getattr(device, "dpi", 0)):
        device.dpi = hw.dpi
