"""Version and build-code parity tests across iOS and Android builds."""
from __future__ import annotations

import unittest

from tiktokflow.android import Device
from tiktokflow.core.audit import audit_device
from tiktokflow.ios import IOSDevice
from tiktokflow.profiles.android import ANDROID_BUILDS
from tiktokflow.profiles.ios import IOS_BUILDS


class TestVersionParity(unittest.TestCase):
    def test_all_android_builds_audit_clean(self) -> None:
        self.assertIn("48.0.4", ANDROID_BUILDS)
        for ver, build in ANDROID_BUILDS.items():
            dev = Device(
                app_version=ver,
                version_code=build.version_code,
                manifest_version_code=build.manifest_version_code,
                region="US",
            )
            errors = [i for i in audit_device(dev) if i.severity == "error"]
            self.assertEqual(errors, [], f"Unexpected audit errors for Android {ver}: {errors}")

        dev_4804 = Device(app_version="48.0.4", region="US")
        self.assertEqual(dev_4804.version_code, "480004")
        self.assertEqual(dev_4804.manifest_version_code, "2024800040")

    def test_all_ios_builds_audit_clean(self) -> None:
        for ver, build in IOS_BUILDS.items():
            dev = IOSDevice(app_version=ver, region="US")
            self.assertEqual(dev.version_code, ver)
            self.assertEqual(dev.build_number, build.build_number)
            errors = [i for i in audit_device(dev) if i.severity == "error"]
            self.assertEqual(errors, [], f"Unexpected audit errors for iOS {ver}: {errors}")

    def test_mismatched_version_codes_trigger_audit_errors(self) -> None:
        bad_and = Device(
            app_version="48.0.4",
            version_code="460703",
            manifest_version_code="2024607030",
            region="US",
        )
        codes_and = {i.code for i in audit_device(bad_and) if i.severity == "error"}
        self.assertIn("android_version_code_mismatch", codes_and)

        bad_ios = IOSDevice(app_version="48.0.0", version_code="480032", region="US")
        codes_ios = {i.code for i in audit_device(bad_ios) if i.severity == "error"}
        self.assertIn("ios_version_code_mismatch", codes_ios)


if __name__ == "__main__":
    unittest.main()
