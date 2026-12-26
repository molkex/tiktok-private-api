"""W100-B: zero-device iOS profile must not carry jailbreak/emulator/debug tells."""
from __future__ import annotations

import json
import unittest

from tiktokflow.core.audit import audit_device
from tiktokflow.core.telemetry import SystemProfile
from tiktokflow.ios import IOSDevice
from tiktokflow.ios.register import (
    _build_ios_register_headers,
    _build_ios_register_payload,
    _build_ios_register_query,
    _register_sign_extras,
)
from tiktokflow.profiles.ios import (
    DEFAULT_RANDOM_IPHONE_MODELS,
    IPHONE_HARDWARE_SPECS,
    OS_VERSIONS,
)

_MARKERS = (
    "jailbreak", "jailbroken", "cydia", "sileo", "dopamine", "unc0ver",
    "checkra1n", "trollstore", "frida", "substrate", "libhooker", "ellekit",
    "/var/jb", "emulator", "simulator", "sdk_gphone", "xcode", "debugger",
)


class TestZeroDeviceIOSProfileClean(unittest.TestCase):
    def test_default_models_and_os_avoid_capture_legacy_jb_device(self) -> None:
        self.assertNotIn("iPhone9,4", DEFAULT_RANDOM_IPHONE_MODELS)
        self.assertNotIn("15.8.8", OS_VERSIONS)
        for model in DEFAULT_RANDOM_IPHONE_MODELS:
            self.assertIn(model, IPHONE_HARDWARE_SPECS, model)

    def test_register_flags_are_integer_zero_not_json_booleans(self) -> None:
        for region, lang in (("US", "en"), ("PL", "pl"), ("DE", "de")):
            for model in DEFAULT_RANDOM_IPHONE_MODELS:
                for os_ver in OS_VERSIONS:
                    dev = IOSDevice(device_type=model, os_version=os_ver, region=region, language=lang)
                    payload = _build_ios_register_payload(dev)
                    header = payload["header"]
                    self.assertEqual(header["is_jailbroken"], 0)
                    self.assertEqual(header["is_upgrade_user"], 0)
                    self.assertIs(type(header["is_jailbroken"]), int)
                    self.assertIs(type(header["is_upgrade_user"]), int)
                    raw = json.dumps(payload, separators=(",", ":"))
                    self.assertIn('"is_jailbroken":0', raw)
                    self.assertNotIn('"is_jailbroken":false', raw)
                    self.assertNotIn('"is_upgrade_user":false', raw)

                    self.assertEqual(dev.system_info.os_name, "iOS")
                    self.assertEqual(dev.system_info.bootloader, "iBoot")
                    self.assertEqual(dev.hardware_info.cpu_abi, "arm64e")
                    self.assertTrue(dev.hardware_info.hw_model)
                    self.assertRegex(dev.device_type, r"^(iPhone|iPad|iPod)\d+,\d+$")
                    self.assertTrue(dev.carrier)
                    self.assertRegex(dev.mcc_mnc, r"^\d{5,6}$")
                    self.assertTrue(dev.locale.startswith(lang))
                    self.assertTrue(dev.timezone_name)
                    self.assertGreater(dev.hardware_info.ram_total, 0)
                    self.assertGreater(dev.hardware_info.storage_total, 0)

    def test_register_query_headers_and_sign_extras_have_no_jb_or_debug_terms(self) -> None:
        for region, lang in (("US", "en"), ("PL", "pl"), ("RU", "ru")):
            dev = IOSDevice(region=region, language=lang)
            payload = _build_ios_register_payload(dev)
            query = _build_ios_register_query(dev)
            headers = _build_ios_register_headers(dev, b"enc", {"x-argus": "sig"})
            extras = _register_sign_extras(dev)
            blob = json.dumps(
                {"payload": payload, "query": query, "headers": headers, "extras": extras},
                ensure_ascii=False,
                default=str,
            ).lower()
            # The wire key ``is_jailbroken`` itself is expected (value 0); no
            # jailbreak term may appear in any other key/value.
            blob = blob.replace('"is_jailbroken"', '"jail_flag"')
            for marker in _MARKERS:
                self.assertNotIn(marker, blob, f"{region}/{lang} leaked {marker!r}")
            self.assertEqual(query["device_platform"], "iphone")
            self.assertEqual(payload["header"]["os"], "iOS")
            self.assertEqual(payload["header"]["package"], "com.zhiliaoapp.musically")
            # The hardware code sent to X-Argus f23.1 must match the selected iPhone.
            self.assertEqual(extras["hw_model"], dev.hardware_info.hw_model)
            self.assertIn(dev.hardware_info.hw_model, {s["hw_model"] for s in IPHONE_HARDWARE_SPECS.values()})

    def test_common_params_and_headers_do_not_expose_jailbreak_flag(self) -> None:
        for build in ("48.0.0", "48.3.0"):
            dev = IOSDevice(app_version=build, region="PL", language="pl")
            params = dev.common_params()
            hdrs = dev.headers(method="POST")
            blob = json.dumps({"params": params, "headers": hdrs}, default=str).lower()
            self.assertNotIn("jailbreak", blob)
            self.assertNotIn("jailbroken", blob)
            self.assertNotIn("is_jailbroken", blob)

    def test_audit_clean_for_default_ios_devices(self) -> None:
        for region in ("US", "PL", "DE", "UA"):
            for build in ("48.0.0", "48.3.0"):
                dev = IOSDevice(app_version=build, region=region)
                self.assertEqual(audit_device(dev), [], f"{region}/{build}")


class TestIOSJailbreakAuditDetectsLeaks(unittest.TestCase):
    def test_detects_jb_marker_in_telemetry(self) -> None:
        dev = IOSDevice(region="US")
        dev.system_info = SystemProfile(os_name="iOS", supported_features=["/var/jb"])
        codes = {i.code for i in audit_device(dev) if i.severity == "error"}
        self.assertIn("ios_jailbreak_leak", codes)

    def test_detects_emulator_and_debug_markers(self) -> None:
        dev = IOSDevice(region="US")
        dev.hardware_info.chipset = "Apple A16 (sdk_gphone64_arm64 emulator)"
        codes = {i.code for i in audit_device(dev) if i.severity == "error"}
        self.assertIn("ios_emulator_leak", codes)

        dev2 = IOSDevice(region="US")
        dev2.custom_user_agent = "TikTok 48.0.0 (iPhone; iOS 18.0; debugger) Cronet"
        codes2 = {i.code for i in audit_device(dev2) if i.severity == "error"}
        self.assertIn("ios_debug_leak", codes2)

    def test_detects_non_apple_device_model_and_os_name(self) -> None:
        dev = IOSDevice(region="US")
        dev.device_type = "sdk_gphone64_arm64"
        dev.system_info = SystemProfile(os_name="Android")
        codes = {i.code for i in audit_device(dev) if i.severity == "error"}
        self.assertIn("ios_device_model_invalid", codes)
        self.assertIn("ios_os_name_invalid", codes)

    def test_warns_when_hw_model_missing_for_signer_f23(self) -> None:
        dev = IOSDevice(region="US")
        dev.hardware_info.hw_model = ""
        codes = {i.code for i in audit_device(dev) if i.severity == "warning"}
        self.assertIn("ios_hw_model_missing", codes)


if __name__ == "__main__":
    unittest.main()
