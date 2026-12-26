"""W105-B: unique geo-consistent registration profiles (iOS 48.3.0 / Android 48.2.4)."""
from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tiktokflow.android import Device
from tiktokflow.core import (
    export_session,
    import_session,
    resolve_region,
)
from tiktokflow.core.geo import GeoProbeResult
from tiktokflow.core.registration_profile import (
    ANDROID_REGISTRATION_VERSION,
    COUNTRY_TIMEZONES,
    IOS_REGISTRATION_VERSION,
    RegistrationProfileFactory,
    create_registration_profile,
    find_shared_identities,
    identity_hashes,
    validate_device_profile,
)
from tiktokflow.ios import IOSDevice

_ZERO_IDFA = "00000000-0000-0000-0000-000000000000"


def _codes(issues, severity="error"):
    return [i.code for i in issues if i.severity == severity]


class TestFactoryUniqueness(unittest.TestCase):
    def test_100_ios_profiles_all_identity_fields_unique(self) -> None:
        devs = RegistrationProfileFactory("ios", region="PL").create_many(100)
        self.assertEqual(find_shared_identities(devs), {})
        self.assertEqual(len({d.device_id for d in devs}), 100)
        self.assertEqual(len({d.install_id for d in devs}), 100)
        self.assertEqual(len({d.openudid for d in devs}), 100)
        self.assertEqual(len({d.cdid for d in devs}), 100)
        self.assertEqual(len({d.clientudid for d in devs}), 100)
        self.assertEqual(len({d.idfv for d in devs}), 100)
        self.assertEqual(len({d.idfa for d in devs}), 100)
        self.assertEqual(len({d.mssdk.mssdk_id for d in devs}), 100)
        self.assertEqual(len({d.record.app_launch_time for d in devs}), 100)
        self.assertTrue(all(d.idfa != _ZERO_IDFA for d in devs))
        # no shared defaults: hardware/OS/carrier vary across the batch
        self.assertGreater(len({d.device_type for d in devs}), 1)
        self.assertGreater(len({d.os_version for d in devs}), 1)
        self.assertGreater(len({d.carrier for d in devs}), 1)
        self.assertTrue(all(d.hardware_info.hw_model for d in devs))
        for d in devs:
            self.assertEqual(_codes(validate_device_profile(d, expect_region="PL")), [])

    def test_100_android_profiles_all_identity_fields_unique(self) -> None:
        devs = RegistrationProfileFactory("android", region="PL").create_many(100)
        self.assertEqual(find_shared_identities(devs), {})
        self.assertEqual(len({d.device_id for d in devs}), 100)
        self.assertEqual(len({d.install_id for d in devs}), 100)
        self.assertEqual(len({d.openudid for d in devs}), 100)
        self.assertEqual(len({d.cdid for d in devs}), 100)
        self.assertEqual(len({d.clientudid for d in devs}), 100)
        self.assertEqual(len({d.google_aid for d in devs}), 100)
        self.assertEqual(len({d.mssdk.mssdk_id for d in devs}), 100)
        self.assertEqual(len({d.mssdk_seed for d in devs}), 100)
        self.assertEqual(len({d.last_install_time for d in devs}), 100)
        self.assertEqual(len({d.record.app_launch_time for d in devs}), 100)
        self.assertGreater(len({d.device_type for d in devs}), 1)
        self.assertGreater(len({d.os_version for d in devs}), 1)
        self.assertGreater(len({d.carrier for d in devs}), 1)
        for d in devs:
            self.assertEqual(_codes(validate_device_profile(d, expect_region="PL")), [])

    def test_default_factory_multi_region_sweep_clean(self) -> None:
        for plat in ("ios", "android"):
            for reg in ("PL", "GB", "US", "DE", "ID", "UA", "RU", "BR", "JP"):
                dev = RegistrationProfileFactory(plat, region=reg, seed=11).create()
                self.assertEqual(
                    validate_device_profile(dev, expect_region=reg), [],
                    f"{plat}/{reg}: {validate_device_profile(dev, expect_region=reg)}",
                )

    def test_deterministic_seed_reproduces_identical_profile(self) -> None:
        for plat in ("ios", "android"):
            a = RegistrationProfileFactory(plat, region="PL", seed="acct-0001").create()
            b = RegistrationProfileFactory(plat, region="PL", seed="acct-0001").create()
            self.assertEqual(a.to_dict(), b.to_dict())
            c = RegistrationProfileFactory(plat, region="PL", seed="acct-0002").create()
            self.assertNotEqual(identity_hashes(a), identity_hashes(c))
            self.assertEqual(find_shared_identities([a, c]), {})

    def test_same_factory_refuses_reusing_seed_or_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ledger = str(Path(td) / "device_ledger.json")
            f1 = RegistrationProfileFactory("ios", region="PL", seed="same", ledger_path=ledger)
            dev = f1.create()
            with self.assertRaises(ValueError):
                f1.create()  # same deterministic seed
            # New factory, same ledger: same seed is refused across processes.
            with open(ledger) as fh:
                text = fh.read()
            self.assertNotIn(dev.device_id, text)
            self.assertNotIn(dev.openudid, text)
            self.assertNotIn(dev.cdid, text)
            self.assertEqual(oct(Path(ledger).stat().st_mode & 0o777), "0o600")
            f2 = RegistrationProfileFactory("ios", region="PL", seed="same", ledger_path=ledger)
            with self.assertRaises(ValueError):
                f2.create()
            # A different seed with the same ledger is fine.
            dev2 = f2.create(seed="other")
            self.assertEqual(find_shared_identities([dev, dev2]), {})

    def test_overrides_and_invalid_ios_profiles(self) -> None:
        f = RegistrationProfileFactory("ios", region="PL")
        dev = f.create(seed=1, device_type="iPhone15,2", os_version="18.1", carrier="Play", mcc_mnc="26006")
        self.assertEqual(dev.device_type, "iPhone15,2")
        self.assertEqual(dev.os_version, "18.1")
        self.assertEqual(dev.carrier, "Play")
        self.assertEqual(dev.mcc_mnc, "26006")
        self.assertEqual(dev.hardware_info.hw_model, "D73AP")
        self.assertEqual(_codes(validate_device_profile(dev, expect_region="PL")), [])
        with self.assertRaises(ValueError):
            f.create(seed=2, device_type="iPhone9,4")  # legacy capture device
        with self.assertRaises(ValueError):
            f.create(seed=2, device_type="iPhone15,2", os_version="15.8.8")
        with self.assertRaises(ValueError):
            f.create(seed=2, device_type="iPhone10,3")  # no hardware spec
        with self.assertRaises(ValueError):
            f.create(seed=2, timezone_name="America/New_York")  # wrong country
        with self.assertRaises(ValueError):
            RegistrationProfileFactory("ios", region="XX")

    def test_overrides_and_invalid_android_profiles(self) -> None:
        f = RegistrationProfileFactory("android", region="ID")
        dev = f.create(seed=3, device_type="SM-A546B", os_version="15", carrier="Telkomsel", mcc_mnc="51010")
        self.assertEqual(dev.device_type, "SM-A546B")
        self.assertEqual(dev.device_brand, "samsung")
        self.assertEqual(dev.os_api, "35")
        self.assertEqual(dev.build_id, "AP3A.240905.015")
        self.assertEqual(dev.hardware_info.hw_model, "a54x")
        self.assertEqual(dev.soc, "exynos")
        self.assertEqual(dev.rom, "ONEUI")
        self.assertTrue(dev.rom_version)
        self.assertEqual(_codes(validate_device_profile(dev, expect_region="ID")), [])
        with self.assertRaises(ValueError):
            f.create(seed=4, device_type="Pixel 4")  # missing DEVICE_PROFILES entry
        with self.assertRaises(ValueError):
            f.create(seed=4, device_type="SM-A546B", os_version="12")  # not realistic for model
        with self.assertRaises(ValueError):
            f.create(seed=4, timezone_name="Europe/Warsaw")

    def test_create_registration_profile_helper(self) -> None:
        dev = create_registration_profile("android", "DE", seed=5)
        self.assertEqual(dev.app_version, ANDROID_REGISTRATION_VERSION)
        self.assertEqual(dev.region, "DE")
        self.assertEqual(_codes(validate_device_profile(dev, expect_region="DE")), [])
        ios = create_registration_profile("ios", "US", seed=5)
        self.assertEqual(ios.app_version, IOS_REGISTRATION_VERSION)
        self.assertEqual(_codes(validate_device_profile(ios, expect_region="US")), [])


class TestGeoConsistency(unittest.TestCase):
    def test_region_profiles_are_internally_consistent(self) -> None:
        for plat in ("ios", "android"):
            for reg in ("PL", "GB", "US", "DE", "ID"):
                dev = RegistrationProfileFactory(plat, region=reg, seed=21).create()
                prof = resolve_region(reg)
                self.assertEqual(dev.region, reg)
                self.assertEqual(dev.store_country_code, reg)
                self.assertEqual(dev.language, prof.language)
                self.assertIn(dev.timezone_name, COUNTRY_TIMEZONES[reg])
                self.assertEqual(dev.store_idc, "no1a" if reg != "ID" and reg != "US" else
                                 ("alisg" if reg == "ID" else "useast2a"))
                params = dev.common_params()
                wire_tz = params["tz_name"] if plat == "ios" else params["timezone_name"]
                wire_off = params["tz_offset"] if plat == "ios" else params["timezone_offset"]
                self.assertEqual(wire_tz, dev.timezone_name)
                self.assertEqual(int(wire_off), int(dev.timezone_offset))
                self.assertEqual(
                    int(dev.timezone_offset),
                    int(resolve_region(reg, tz_name=dev.timezone_name).tz_offset),
                )
                # Country carrier/mcc must not leak another country's MCC.
                self.assertIn(dev.mcc_mnc[:3], ("260", "234", "310", "311", "262", "510"))
                if plat == "ios":
                    self.assertEqual(dev.locale, prof.locale)
                    self.assertEqual(dev.sys_region, reg)
                    self.assertEqual(dev.pns_region, prof.pns_region)
                    # 48.3.0 live-captured common block keeps carrier_region/mcc blank
                    self.assertEqual(params["carrier_region"], "")
                    self.assertEqual(params["mcc_mnc"], "")
                else:
                    self.assertEqual(params["mcc_mnc"], dev.mcc_mnc)
                    self.assertEqual(params["carrier_region"], reg)

    def test_ios_register_wire_carries_carrier_and_mcc(self) -> None:
        from tiktokflow.ios.register import _build_ios_register_payload, _build_ios_register_query

        dev = RegistrationProfileFactory("ios", region="PL", seed=31).create()
        payload = _build_ios_register_payload(dev)
        query = _build_ios_register_query(dev)
        self.assertEqual(payload["header"]["carrier"], dev.carrier)
        self.assertEqual(payload["header"]["mcc_mnc"], dev.mcc_mnc)
        self.assertEqual(payload["header"]["tz_name"], "Europe/Warsaw")
        self.assertEqual(payload["header"]["device_model"], dev.device_type)
        self.assertEqual(query["mcc_mnc"], dev.mcc_mnc)
        self.assertEqual(query["openudid"], dev.openudid)
        self.assertEqual(query["idfv"], dev.idfv)
        self.assertEqual(query["idfa"], dev.idfa)
        self.assertEqual(query["cdid"], dev.cdid)
        self.assertNotEqual(query["idfa"], _ZERO_IDFA)

    def test_android_gb_winter_offset_zero_is_kept_on_wire(self) -> None:
        dev = RegistrationProfileFactory(
            "android", region="GB", seed=41, timezone_name="Europe/London",
        ).create()
        live = int(resolve_region("GB", tz_name="Europe/London").tz_offset)
        self.assertEqual(dev.timezone_offset, live)
        self.assertEqual(int(dev.common_params()["timezone_offset"]), live)
        self.assertEqual(_codes(validate_device_profile(dev, expect_region="GB")), [])

    def test_for_proxy_binds_country_timezone_carrier(self) -> None:
        geo = GeoProbeResult(
            ip="203.0.113.7",
            country_code="PL",
            tz_name="Europe/Warsaw",
            tz_offset="3600",
            region_profile=resolve_region("PL", tz_name="Europe/Warsaw"),
            isp="Orange Polska",
            carrier="Orange",
            mcc_mnc="26003",
        )
        with patch("tiktokflow.core.geo.detect_geo_from_proxy", return_value=geo):
            f = RegistrationProfileFactory.for_proxy("ios", "http://user:pass@127.0.0.1:1080", seed=51)
        self.assertEqual(f.region, "PL")
        dev = f.create()
        self.assertEqual(dev.region, "PL")
        self.assertEqual(dev.timezone_name, "Europe/Warsaw")
        self.assertEqual(dev.carrier, "Orange")
        self.assertEqual(dev.mcc_mnc, "26003")
        self.assertEqual(_codes(validate_device_profile(dev, expect_region="PL")), [])
        with patch("tiktokflow.core.geo.detect_geo_from_proxy", return_value=None):
            with self.assertRaises(ValueError):
                RegistrationProfileFactory.for_proxy("ios", "http://127.0.0.1:1")


class TestFreshnessAndValidation(unittest.TestCase):
    def test_fresh_profile_has_no_captured_mssdk_or_session_state(self) -> None:
        for plat in ("ios", "android"):
            dev = RegistrationProfileFactory(plat, region="PL", seed=61).create()
            m = dev.mssdk
            for attr in ("token", "f16_token", "f18_token", "f24_blob", "f32_token",
                         "dynamic_seed", "dctoken", "dc_at", "lanusk", "report_string"):
                self.assertEqual(getattr(m, attr), "", f"{plat} mssdk.{attr}")
            self.assertEqual(dev.device_token, "")
            self.assertEqual(dev.session_id, "")
            self.assertEqual(dev.ttreq, "")
            self.assertEqual(dev.record.sign_count, 0)
            self.assertEqual(dev.record.report_count, 0)
            self.assertEqual(dev.record.action_incremental, 0)
            self.assertIsNone(dev.dyn_version)
            self.assertEqual(_codes(validate_device_profile(dev)), [])

    def test_validation_catches_copied_mssdk_session_and_guard_state(self) -> None:
        a = RegistrationProfileFactory("ios", region="PL", seed=71).create()
        b = RegistrationProfileFactory("ios", region="PL", seed=72).create()
        b.mssdk.f24_blob = "MDGk" + "A" * 128
        b.mssdk.f16_token = "A" * 25
        b.mssdk.dynamic_seed = "seed-from-other-account"
        b.session_id = "sess-from-other-account"
        b.device_token = "dtok-from-other-account"
        b.ttreq = "ttreq-from-other"
        b.record.sign_count = 5
        codes = _codes(validate_device_profile(b))
        self.assertIn("profile_not_fresh_mssdk", codes)
        self.assertIn("profile_not_fresh_session", codes)
        self.assertIn("profile_not_fresh_record", codes)
        b._raw_cookies = "sessionid=abc; sid_guard=xyz"
        self.assertIn("profile_not_fresh_cookies", _codes(validate_device_profile(b)))

    def test_shared_identity_detection_between_profiles(self) -> None:
        a = RegistrationProfileFactory("android", region="PL", seed=81).create()
        b = RegistrationProfileFactory("android", region="PL", seed=82).create()
        b.mssdk.f24_blob = "MDGl" + "B" * 128
        a.mssdk.f24_blob = "MDGl" + "B" * 128
        b.openudid = a.openudid
        b.cdid = a.cdid
        shared = find_shared_identities([a, b])
        self.assertEqual(shared["openudid"], [0, 1])
        self.assertEqual(shared["cdid"], [0, 1])
        self.assertEqual(shared["mssdk_f24_blob"], [0, 1])
        self.assertNotIn("device_id", shared)

    def test_validation_catches_geo_hardware_and_legacy_mismatches(self) -> None:
        # Android PL with a KZ carrier (the historical CARRIER_PROFILES fallback bug).
        dev = RegistrationProfileFactory("android", region="PL", seed=91).create()
        dev.carrier = "Kcell"
        dev.mcc_mnc = "40102"
        codes = _codes(validate_device_profile(dev, expect_region="PL"))
        self.assertIn("profile_carrier_mismatch", codes)

        # Timezone from another country.
        dev2 = RegistrationProfileFactory("ios", region="PL", seed=92).create()
        dev2.timezone_name = "America/New_York"
        codes2 = _codes(validate_device_profile(dev2, expect_region="PL"))
        self.assertIn("profile_timezone_mismatch", codes2)

        # EU 48.x device must use no1a, not maliva.
        dev3 = RegistrationProfileFactory("ios", region="PL", seed=93).create()
        dev3.store_idc = "maliva"
        codes3 = _codes(validate_device_profile(dev3, expect_region="PL"))
        self.assertIn("profile_store_idc_mismatch", codes3)

        # Legacy capture device profile (iPhone9,4 / iOS 15.8.8 / D111AP).
        legacy = IOSDevice(
            app_version="48.3.0", region="PL", device_type="iPhone9,4", os_version="15.8.8",
        )
        codes4 = _codes(validate_device_profile(legacy, expect_region="PL"))
        self.assertIn("profile_legacy_capture_device", codes4)
        self.assertIn("profile_ios_os_model_mismatch", codes4)

        # Pixel 4: no DEVICE_PROFILES entry -> Device defaults brand=samsung/soc=exynos.
        bad_pixel = Device(app_version="48.2.4", region="PL", device_type="Pixel 4", os_version="14")
        codes5 = _codes(validate_device_profile(bad_pixel, expect_region="PL"))
        self.assertIn("profile_android_model_unsupported", codes5)

        # Android with zero-length ids / duplicate ids.
        dev6 = RegistrationProfileFactory("android", region="US", seed=94).create()
        dev6.install_id = dev6.device_id
        dev6.iid = dev6.device_id
        codes6 = _codes(validate_device_profile(dev6, expect_region="US"))
        self.assertIn("profile_duplicate_ids", codes6)

    def test_ios_openudid_and_android_ids_formats(self) -> None:
        ios = RegistrationProfileFactory("ios", region="US", seed=101).create()
        self.assertRegex(ios.openudid, r"^[0-9a-f]{40}$")
        self.assertRegex(ios.cdid, r"^[0-9A-F-]{36}$")
        self.assertRegex(ios.idfv, r"^[0-9A-F-]{36}$")
        self.assertNotEqual(ios.cdid, ios.idfv)
        self.assertNotEqual(ios.device_id, ios.install_id)
        self.assertEqual(ios.iid, ios.install_id)
        andr = RegistrationProfileFactory("android", region="US", seed=101).create()
        self.assertRegex(andr.openudid, r"^[0-9a-f]{16}$")
        self.assertRegex(andr.device_id, r"^\d{19}$")
        self.assertRegex(andr.google_aid, r"^[0-9a-f-]{36}$")
        self.assertEqual(andr.mssdk_seed, struct.pack(">I", andr.last_install_time).hex())
        self.assertEqual(andr.iid, andr.install_id)
        self.assertNotEqual(andr.device_id, andr.install_id)
        self.assertEqual(len({andr.cdid, andr.clientudid, andr.google_aid}), 3)


class TestRoundTripW103C(unittest.TestCase):
    def test_export_import_formats_are_lossless_for_factory_profiles(self) -> None:
        for plat in ("ios", "android"):
            for reg in ("PL", "US", "GB", "DE", "ID"):
                dev = RegistrationProfileFactory(plat, region=reg, seed="rt-" + reg).create()
                ids0 = identity_hashes(dev)
                params0 = {k: v for k, v in dev.common_params().items() if k not in ("_rticket", "ts")}
                ua0 = dev.user_agent
                for fmt in ("json", "bundle", "env", "account-export"):
                    payload = export_session(dev, format=fmt)
                    bundle = import_session(payload, format="auto")
                    restored = bundle.to_device(plat, build=dev.app_version)
                    self.assertEqual(identity_hashes(restored), ids0, f"{plat}/{reg}/{fmt}")
                    params1 = {k: v for k, v in restored.common_params().items() if k not in ("_rticket", "ts")}
                    self.assertEqual(params1, params0, f"{plat}/{reg}/{fmt}")
                    self.assertEqual(restored.user_agent, ua0)
                    self.assertEqual(restored.store_idc, dev.store_idc)
                    self.assertEqual(
                        validate_device_profile(restored, expect_region=reg), [],
                        f"{plat}/{reg}/{fmt}",
                    )

    def test_default_device_constructors_unchanged(self) -> None:
        ios = IOSDevice()
        self.assertEqual(ios.app_version, "48.0.0")
        self.assertEqual(ios.idfa, _ZERO_IDFA)
        self.assertEqual(ios.region, "")
        ios_pl = IOSDevice(region="PL")
        self.assertEqual(ios_pl.store_idc, "maliva")  # default IOSDevice untouched
        self.assertEqual(ios_pl.idfa, _ZERO_IDFA)
        andr = Device()
        self.assertEqual(andr.app_version, "48.0.4")
        self.assertEqual(andr.region, "US")
        self.assertEqual(andr.version_code, "480004")
        # Factory is opt-in: its profiles differ from bare defaults.
        fac = RegistrationProfileFactory("ios", region="PL", seed=1).create()
        self.assertEqual(fac.store_idc, "no1a")
        self.assertEqual(fac.app_version, "48.3.0")
        self.assertNotEqual(fac.idfa, _ZERO_IDFA)


if __name__ == "__main__":
    unittest.main()
