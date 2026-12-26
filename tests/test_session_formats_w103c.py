"""Round-trip tests for session save/load formats (W103-C).

Covers iOS 48.3.0 and Android 48.2.4 synthetic fixtures across:
flat device JSON, SessionBundle JSON, env file, lc-account-export/1,
multi-account store and raw cookie header. No real tokens/secrets are used.
"""
from __future__ import annotations

import base64
import json
import os
import plistlib
import stat
import tempfile
import unittest
from pathlib import Path

from tiktokflow import JsonAccountStore, SessionBundle
from tiktokflow.android.device import Device
from tiktokflow.core.fleet import bundle_from_device, bundle_to_dict
from tiktokflow.core.session_exchange import (
    ACCOUNT_EXPORT_FORMAT,
    SESSION_FORMATS,
    detect_format,
    env_to_bundle,
    export_account_export,
    export_accounts,
    export_session,
    format_env,
    import_account_export,
    import_accounts,
    import_session,
    load_accounts,
    load_session,
    save_accounts,
    save_session,
    session_summary,
)
from tiktokflow.core.telemetry import MSSDKState, SessionRecord
from tiktokflow.ios.device import IOSDevice

_SECRET_TOKEN = "xtt-synthetic-token-0001"
_SECRET_TS_SIGN = "ts.1.synthetic-sign-0001"
_SECRET_DTOKEN = "dtok-synthetic-0001"
_SECRET_DTOKEN_SIGN = "ts.1.synthetic-dtoken-sign-0001"
_SECRET_PRIV = "ab" * 32
_SECRET_SESSION = "sess-synthetic-0001"


class _CaptureSigner:
    def __init__(self) -> None:
        self.kwargs: dict = {}

    def sign(self, **kw):
        self.kwargs = kw
        return {"X-Argus": "stub-argus", "X-Gorgon": "stub-gorgon", "X-Ladon": "stub-ladon", "X-Khronos": "1"}, 1700000000


def make_ios_device() -> IOSDevice:
    dev = IOSDevice(
        device_id="7111111111111111111",
        install_id="7222222222222222222",
        app_version="48.3.0",
        region="DE",
        language="de",
        locale="de_DE",
        device_type="iPhone14,3",
        os_version="16.5",
        timezone_name="Europe/Berlin",
    )
    dev.session_id = _SECRET_SESSION
    dev.sid_tt = "sidtt-ios-1"
    dev.uid_tt = "uidtt-ios-1"
    dev.multi_sids = "uid:ios"
    dev.ttreq = "ttreq-ios-1"
    dev.odin_tt = "odin-ios-1"
    dev.msToken = "ms-ios-1"
    dev.d_ticket = "dt-ios-1"
    dev.cmpl_token = "cmpl-ios-1"
    dev.sid_guard = "sg-ios-1"
    dev.store_idc = "useastred"
    dev.store_country_code = "DE"
    dev.store_country_sign = "store-sign-ios-1"
    dev.pns_region = "DE|262|01"
    dev.sys_region = "DE"
    dev.op_region = "DE"
    dev.residence = "DE"
    dev.current_region = "DE"
    dev.content_language = "de"
    dev.carrier_region = "DE"
    dev.mcc_mnc = "26201"
    dev.token = _SECRET_TOKEN
    dev.ts_sign = _SECRET_TS_SIGN
    dev.device_token = _SECRET_DTOKEN
    dev.dtoken_sign = _SECRET_DTOKEN_SIGN
    dev.guard_priv_d = _SECRET_PRIV
    dev.opti_ut = "opti-ut-ios-1"
    dev.user_id = "99887766554433"
    dev.extra_info = {"tz_name": "Europe/Berlin", "custom_marker": "ios-x"}
    dev.hardware_info.battery_pct = 77.0
    dev.system_info.build_id = "20F66"
    dev.mssdk = MSSDKState(
        version="05.03.05-alpha.2",
        default_version="05.03.05",
        dynamic_version=4,
        dyn_version=5,
        f16_token="f16-ios-token",
        f18_token="f18-ios-token",
        f24_blob="f24-ios-blob",
        f32_token="f32-ios-token",
        mssdk_id="mssdk-id-ios",
        mssdk_id2="mssdk-id2-ios",
        token="mssdk-tok-ios",
        report_string="report-ios",
    )
    dev.record = SessionRecord(
        sign_count=11,
        report_count=3,
        setting_count=2,
        report_fail_count=1,
        report_success_count=2,
        action_incremental=4,
        app_launch_time=1700000000,
        app_usage=99,
        last_sign_time=1700000100,
    )
    dev.import_cookies(dev.cookie_string())
    return dev


def make_android_device() -> Device:
    dev = Device(
        device_id="7333333333333333333",
        install_id="7444444444444444444",
        app_version="48.2.4",
        region="US",
        language="en",
        device_type="Pixel 7",
        os_version="14",
    )
    dev.session_id = _SECRET_SESSION
    dev.sid_tt = "sidtt-and-1"
    dev.uid_tt = "uidtt-and-1"
    dev.multi_sids = "uid:and"
    dev.ttreq = "ttreq-and-1"
    dev.odin_tt = "odin-and-1"
    dev.msToken = "ms-and-1"
    dev.d_ticket = "dt-and-1"
    dev.cmpl_token = "cmpl-and-1"
    dev.sid_guard = "sg-and-1"
    dev.ttwid = "ttwid-and-1"
    dev.store_idc = "useast1a"
    dev.store_country_code = "US"
    dev.token = _SECRET_TOKEN
    dev.ts_sign = _SECRET_TS_SIGN
    dev.device_token = _SECRET_DTOKEN
    dev.dtoken_sign = _SECRET_DTOKEN_SIGN
    dev.guard_priv_d = _SECRET_PRIV
    dev.opti_ut = "opti-ut-and-1"
    dev.bd_client_key = "bd-client-key-and-1"
    dev.user_id = "11223344556677"
    dev.hardware_info.battery_pct = 55.0
    dev.system_info.build_id = "UQ1A.240205.004"
    dev.mssdk = MSSDKState(
        version="05.03.05-alpha.2",
        default_version="05.03.05",
        dynamic_version=4,
        dyn_version=6,
        f16_token="f16-and-token",
        f18_token="f18-and-token",
        f24_blob="f24-and-blob",
        f32_token="f32-and-token",
        mssdk_id="mssdk-id-and",
        mssdk_id2="mssdk-id2-and",
        token="mssdk-tok-and",
        report_string="report-and",
    )
    dev.record = SessionRecord(
        sign_count=21,
        report_count=7,
        setting_count=3,
        report_fail_count=2,
        report_success_count=5,
        action_incremental=9,
        app_launch_time=1700000001,
        app_usage=199,
        last_sign_time=1700000200,
    )
    dev.import_cookies(dev.cookie_string())
    return dev


_DYNAMIC_HEADERS = frozenset({
    "x-tt-trace-id", "X-SS-REQ-TICKET", "tt-request-time",
    "x-metasec-tspk-task-id", "x-tt-request-tag",
})
_DYNAMIC_COMMON = frozenset({"ts", "_rticket"})


def signing_snapshot(dev) -> dict:
    """Capture everything that feeds X-Argus/common_params/headers."""
    from tiktokflow.android.transport import AndroidTransport
    from tiktokflow.ios.transport import IOSTransport

    transport_cls = IOSTransport if isinstance(dev, IOSDevice) else AndroidTransport
    signer = _CaptureSigner()
    transport = transport_cls(device=dev, signer=signer)
    transport._sign_and_guard(
        query_string="aid=1233&device_id=" + dev.device_id,
        body=None,
        path="/aweme/v1/feed/",
        method="GET",
    )
    # Undo the transport's record.bump_sign() side effect so snapshots of the
    # original and the restored device are directly comparable.
    if dev.record is not None:
        dev.record.sign_count = max(0, dev.record.sign_count - 1)
        dev.record.last_sign_time = 1700000100 if isinstance(dev, IOSDevice) else 1700000200
    headers = {
        k: v for k, v in dev.headers().items()
        if k not in _DYNAMIC_HEADERS
    }
    common = {
        k: v for k, v in dev.common_params().items()
        if k not in _DYNAMIC_COMMON
    }
    return {
        "sign_kwargs": signer.kwargs,
        "headers": headers,
        "common": common,
        "cookie_string": dev.cookie_string(),
    }


def _assert_lossless(test: unittest.TestCase, original: dict, restored: dict) -> None:
    for key in ("headers", "common", "cookie_string"):
        test.assertEqual(original[key], restored[key], f"{key} differs after round-trip")
    orig_kw, got_kw = original["sign_kwargs"], restored["sign_kwargs"]
    test.assertEqual(sorted(orig_kw), sorted(got_kw))
    for key in orig_kw:
        test.assertEqual(orig_kw[key], got_kw[key], f"sign kwarg {key!r} differs after round-trip")


class TestRoundTripAllFormats(unittest.TestCase):
    def _roundtrip(self, platform: str, fmt: str) -> None:
        dev = make_ios_device() if platform == "ios" else make_android_device()
        baseline = signing_snapshot(dev)
        text = export_session(dev, format=fmt)
        self.assertIsInstance(text, str)
        self.assertEqual(detect_format(text), fmt)
        bundle = import_session(text, platform=platform)
        self.assertEqual(bundle.platform, platform)
        restored_dev = bundle.to_device(platform)
        self.assertEqual(restored_dev.device_id, dev.device_id)
        self.assertEqual(restored_dev.install_id, dev.install_id)
        self.assertTrue(restored_dev.is_authenticated)
        self.assertEqual(restored_dev.token, _SECRET_TOKEN)
        self.assertEqual(restored_dev.ts_sign, _SECRET_TS_SIGN)
        self.assertEqual(restored_dev.device_token, _SECRET_DTOKEN)
        self.assertEqual(restored_dev.dtoken_sign, _SECRET_DTOKEN_SIGN)
        self.assertEqual(restored_dev.guard_priv_d, _SECRET_PRIV)
        self.assertEqual(restored_dev.dyn_version, dev.dyn_version)
        self.assertEqual(restored_dev.mssdk.to_dict(), dev.mssdk.to_dict())
        self.assertEqual(restored_dev.record.to_dict(), dev.record.to_dict())
        self.assertEqual(restored_dev.domain_selection.to_dict(), dev.domain_selection.to_dict())
        self.assertEqual(restored_dev.hardware_info.to_dict(), dev.hardware_info.to_dict())
        self.assertEqual(restored_dev.system_info.to_dict(), dev.system_info.to_dict())
        self.assertEqual(restored_dev.network_info.to_dict(), dev.network_info.to_dict())
        _assert_lossless(self, baseline, signing_snapshot(restored_dev))

    def test_ios_483_all_formats_lossless(self) -> None:
        for fmt in ("json", "bundle", "env", "account-export"):
            with self.subTest(fmt=fmt):
                self._roundtrip("ios", fmt)

    def test_android_4824_all_formats_lossless(self) -> None:
        for fmt in ("json", "bundle", "env", "account-export"):
            with self.subTest(fmt=fmt):
                self._roundtrip("android", fmt)

    def test_mssdk_f_tokens_and_dyn_version_survive_every_format(self) -> None:
        for platform, factory, dyn in (("ios", make_ios_device, 5), ("android", make_android_device, 6)):
            for fmt in ("json", "bundle", "env", "account-export"):
                with self.subTest(platform=platform, fmt=fmt):
                    bundle = import_session(export_session(factory(), format=fmt), platform=platform)
                    mssdk = bundle.mssdk or {}
                    self.assertEqual(mssdk.get("dyn_version"), dyn)
                    for key, prefix in (
                        ("f16_token", "f16"), ("f18_token", "f18"),
                        ("f24_blob", "f24"), ("f32_token", "f32"),
                    ):
                        self.assertTrue(str(mssdk.get(key, "")).startswith(prefix), key)
                    self.assertEqual((bundle.record or {}).get("sign_count") in (11, 21), True)
                    self.assertTrue((bundle.domain_selection or {}).get("normal"))

    def test_cookies_format_roundtrip_is_partial_cookie_header_only(self) -> None:
        for platform, factory in (("ios", make_ios_device), ("android", make_android_device)):
            with self.subTest(platform=platform):
                dev = factory()
                text = export_session(dev, format="cookies")
                self.assertTrue(text.startswith("install_id="))
                self.assertEqual(text, dev.cookie_string())
                bundle = import_session(text, platform=platform)
                self.assertEqual(bundle.session_id, _SECRET_SESSION)
                self.assertEqual(bundle.store_idc, dev.store_idc)
                self.assertFalse(bundle.token)
                self.assertIsNone(bundle.mssdk)

    def test_save_and_load_session_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for platform, factory in (("ios", make_ios_device), ("android", make_android_device)):
                dev = factory()
                baseline = signing_snapshot(dev)
                for fmt, name in (("json", "dev.json"), ("bundle", "b.json"), ("env", "s.env"), ("account-export", "gg.json")):
                    with self.subTest(platform=platform, fmt=fmt):
                        out = Path(td) / f"{platform}-{name}"
                        written = save_session(dev, out, format=fmt, platform=platform)
                        self.assertEqual(written, out)
                        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
                        bundle = load_session(out, platform=platform)
                        restored_dev = bundle.to_device(platform)
                        _assert_lossless(self, baseline, signing_snapshot(restored_dev))

    def test_save_session_auto_format_by_extension(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dev = make_ios_device()
            env_out = save_session(dev, Path(td) / "auto.env")
            self.assertIn("TIKTOK_IOS_COOKIE_STRING=", env_out.read_text())
            bundle_out = save_session(dev, Path(td) / "auto.json")
            self.assertEqual(json.loads(bundle_out.read_text())["schema"], "tiktokflow.session/1")


class TestEnvFormat(unittest.TestCase):
    def test_env_contains_full_ios_key_set(self) -> None:
        text = format_env(make_ios_device(), platform="ios")
        keys = {line.split("=", 1)[0] for line in text.splitlines()}
        for prefix in ("TIKTOK_IOS_",):
            for suffix in (
                "COOKIE_STRING", "X_TT_TOKEN", "GUARD_XTT_TOKEN", "TS_SIGN",
                "GUARD_TS_SIGN", "DEVICE_TOKEN", "DTOKEN_SIGN", "BDTG_PRIV_D",
                "DEVICE_ID", "INSTALL_ID", "REGION", "STORE_COUNTRY_CODE",
                "STORE_IDC", "STORE_COUNTRY_SIGN", "APP_VERSION", "BUILD_NUMBER",
                "DEVICE_TYPE", "OS_VERSION", "RESOLUTION", "DPI", "LANGUAGE",
                "LOCALE", "CONTENT_LANGUAGE", "TZ_NAME", "TZ_OFFSET",
                "CARRIER_REGION", "MCC_MNC", "SYS_REGION", "OP_REGION",
                "RESIDENCE", "CURRENT_REGION", "PNS_REGION", "OPENUDID", "CDID",
                "IDFV", "USER_AGENT", "OPT I_UT".replace(" ", ""), "MSSDK_JSON",
                "RECORD_JSON", "DOMAIN_SELECTION_JSON", "HARDWARE_JSON",
                "SYSTEM_JSON", "NETWORK_JSON", "EXTRA_INFO_JSON",
                "DEVICE_STATE_JSON", "DYN_VERSION",
            ):
                self.assertIn(prefix + suffix, keys)
        self.assertIn("TK_IOS_DEVICE_ID", keys)
        self.assertNotIn("ab" * 32, json.dumps(session_summary(import_session(text, format="env"))))

    def test_env_contains_full_android_key_set_and_legacy_aliases(self) -> None:
        text = format_env(make_android_device(), platform="android")
        keys = {line.split("=", 1)[0] for line in text.splitlines()}
        for prefix in ("TIKTOK_ANDROID_",):
            for suffix in (
                "COOKIE_STRING", "X_TT_TOKEN", "TS_SIGN", "ECDSA_PRIVATE_KEY",
                "DEVICE_TOKEN", "DTOKEN_SIGN", "DEVICE_ID", "INSTALL_ID",
                "MSSDK_JSON", "RECORD_JSON", "DYN_VERSION", "OPTI_UT",
                "BD_CLIENT_KEY", "ROI".replace("ROI", "REGION"),
            ):
                self.assertIn(prefix + suffix, keys)
        for legacy in (
            "TIKTOK_COOKIE_STRING", "TIKTOK_X_TT_TOKEN", "TIKTOK_TS_SIGN",
            "TIKTOK_ECDSA_PRIVATE_KEY", "TIKTOK_DEVICE_TOKEN",
            "TIKTOK_DTOKEN_SIGN", "TIKTOK_OPTI_UT", "TIKTOK_BD_CLIENT_KEY",
            "TK_DEVICE_ID", "TK_INSTALL_ID",
        ):
            self.assertIn(legacy, keys)

    def test_env_save_in_place_keeps_other_platform_and_syncs_ios_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".secrets.env"
            env_path.write_text(
                "SOME_OTHER_KEY=keep-me\n"
                "TIKTOK_IOS_GUARD_TICKET=stale-ticket\n"
                "kTTAccountTokenGuardXTTToken=stale-ktt-xtt\n"
                "kTTAccountTokenGuardTsSign=stale-ktt-ts\n"
                "kTTAccountTokenGuardPrivD=stale-ktt-priv\n"
                "TIKTOK_IOS_SAFEMODE_CACHE_DEVICE_ID=stale-device\n",
                encoding="utf-8",
            )
            ios = make_ios_device()
            android = make_android_device()
            ios_base = signing_snapshot(ios)
            android_base = signing_snapshot(android)
            ios.save_session_env(str(env_path))
            android.save_session_env(str(env_path))
            content = env_path.read_text(encoding="utf-8")
            self.assertIn("SOME_OTHER_KEY=keep-me", content)
            self.assertNotIn("stale-", content)
            self.assertIn(f"kTTAccountTokenGuardXTTToken={_SECRET_TOKEN}", content)
            self.assertIn(f"kTTAccountTokenGuardTsSign={_SECRET_TS_SIGN}", content)
            self.assertIn(f"kTTAccountTokenGuardPrivD={_SECRET_PRIV}", content)
            self.assertIn(f"TIKTOK_IOS_SAFEMODE_CACHE_DEVICE_ID={ios.device_id}", content)
            self.assertIn("TIKTOK_ANDROID_COOKIE_STRING=", content)
            self.assertIn("TIKTOK_COOKIE_STRING=", content)
            self.assertIn("TIKTOK_IOS_COOKIE_STRING=", content)
            self.assertEqual(stat.S_IMODE(os.stat(env_path).st_mode), 0o600)

            # Fresh devices load their own platform slice losslessly.
            ios_loaded = IOSDevice(region="DE")
            ios_loaded.load_session_env(str(env_path))
            android_loaded = Device(region="US")
            android_loaded.load_session_env(str(env_path))
            _assert_lossless(self, ios_base, signing_snapshot(ios_loaded))
            _assert_lossless(self, android_base, signing_snapshot(android_loaded))
            self.assertEqual(ios_loaded.device_id, ios.device_id)
            self.assertEqual(android_loaded.device_id, android.device_id)
            self.assertEqual(ios_loaded.dyn_version, 5)
            self.assertEqual(android_loaded.dyn_version, 6)

            bundle = SessionBundle.from_file(env_path)
            self.assertEqual(bundle.platform, "ios")
            self.assertEqual(bundle.mssdk["f24_blob"], "f24-ios-blob")
            android_bundle = SessionBundle.from_file(env_path, platform="android")
            self.assertEqual(android_bundle.mssdk["f24_blob"], "f24-and-blob")

    def test_legacy_android_env_still_loads(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / "legacy.env"
            env_path.write_text(
                "TIKTOK_COOKIE_STRING=sessionid=legacy-sid; sid_tt=legacy-st; store-idc=useast1a\n"
                "TIKTOK_X_TT_TOKEN=legacy-xtt\n"
                "TIKTOK_TS_SIGN=ts.1.legacy\n"
                "TIKTOK_ECDSA_PRIVATE_KEY=" + "cd" * 32 + "\n"
                "TIKTOK_DEVICE_TOKEN=legacy-dtok\n"
                "TIKTOK_DTOKEN_SIGN=ts.1.legacy-dtok\n"
                "TK_DEVICE_ID=7001\n"
                "TK_INSTALL_ID=7002\n",
                encoding="utf-8",
            )
            dev = Device(region="US")
            dev.load_session_env(str(env_path))
            self.assertEqual(dev.device_id, "7001")
            self.assertEqual(dev.install_id, "7002")
            self.assertEqual(dev.session_id, "legacy-sid")
            self.assertEqual(dev.token, "legacy-xtt")
            self.assertEqual(dev.ts_sign, "ts.1.legacy")
            self.assertEqual(dev.guard_priv_d, "cd" * 32)
            self.assertEqual(dev.device_token, "legacy-dtok")
            self.assertEqual(dev.dtoken_sign, "ts.1.legacy-dtok")
            # iOS loader falls back to legacy keys when the file has no iOS session.
            ios = IOSDevice(region="DE")
            ios.load_session_env(str(env_path))
            self.assertEqual(ios.session_id, "legacy-sid")
            self.assertEqual(ios.token, "legacy-xtt")

    def test_env_missing_file_is_noop(self) -> None:
        dev = make_ios_device()
        before = dev.to_dict()
        dev.load_session_env("/nonexistent/path/.secrets.env")
        self.assertEqual(dev.to_dict(), before)

    def test_env_parse_env_text_and_platform_detection(self) -> None:
        secrets = {"TIKTOK_IOS_COOKIE_STRING": "sessionid=a", "TIKTOK_IOS_X_TT_TOKEN": "tok"}
        self.assertEqual(env_to_bundle(secrets).platform, "ios")
        android = {"TIKTOK_ANDROID_COOKIE_STRING": "sessionid=b"}
        self.assertEqual(env_to_bundle(android).platform, "android")
        self.assertEqual(env_to_bundle(secrets, platform="android").platform, "android")


def _encode_gg(value) -> str:
    return base64.b64encode(plistlib.dumps([value], fmt=plistlib.FMT_BINARY)).decode("ascii")


def make_gg_doc() -> dict:
    """Synthetic lc-account-export/1 document matching the real GG schema."""
    extra_info = {
        "device_id": "7111111111111111111",
        "iid": "7222222222222222222",
        "cdid": "CDID-SYNTH-0001",
        "openudid": "OPENUDID-SYNTH-0001",
        "idfv": "IDFV-SYNTH-0001",
        "idfa": "00000000-0000-0000-0000-000000000000",
        "device_type": "iPhone14,3",
        "os_version": "16.5",
        "os_api": "16",
        "version_code": "48.3.0",
        "app_version": "48.3.0",
        "build_number": "483001",
        "channel": "App Store",
        "language": "de",
        "app_language": "de",
        "locale": "de_DE",
        "content_language": "de",
        "tz_name": "Europe/Berlin",
        "tz_offset": "3600",
        "sys_region": "DE",
        "op_region": "DE",
        "residence": "DE",
        "current_region": "DE",
        "carrier_region": "DE",
        "mcc_mnc": "26201",
        "account_region": "de",
    }
    cookie_header = (
        f"sessionid={_SECRET_SESSION}; sid_tt=sidtt-gg; uid_tt=uidtt-gg; "
        "multi_sids=uid:gg; install_id=7222222222222222222; sid_guard=sg-gg; "
        "store-idc=useastred; store-country-code=de; ttreq=ttreq-gg; odin_tt=odin-gg"
    )
    values = {
        "kTTAccountTokenGuardXTTToken": _encode_gg(_SECRET_TOKEN),
        "kTTAccountTokenGuardTsSign": _encode_gg(
            json.dumps({"ticket": "ticket-synthetic", "ts_sign": _SECRET_TS_SIGN})
        ),
        "kBDTGCachedReePrivateKey": _encode_gg(bytes.fromhex(_SECRET_PRIV)),
        "safemode_cache_device_id": _encode_gg("7111111111111111111"),
        "safemode_cache_install_id": _encode_gg("7222222222222222222"),
        "safemode_cache_region": _encode_gg("DE"),
        "PNSRegionHeader": _encode_gg(b"DE|262|01"),
        "kTTInstallAppRegion": _encode_gg("de"),
        "kTTInstallAppLaunguage": _encode_gg("de"),
        "kTTInstallAppVersion": _encode_gg("48.3.0"),
        "kTTInstallServiceAppVersion": _encode_gg("48.3.0"),
        "kTTInstallServiceChannel": _encode_gg("App Store"),
        "extra_info": _encode_gg(json.dumps(extra_info, separators=(",", ":"))),
        "unrelated_setting": _encode_gg("x" * 60),
    }
    cookies = [
        {"domain": ".tiktok.com", "secure": True, "httpOnly": True, "value": _SECRET_SESSION, "path": "/", "name": "sessionid", "expires": 0},
        {"domain": ".tiktokv.com", "secure": True, "httpOnly": False, "value": "useastred", "path": "/", "name": "store-idc", "expires": 0},
    ]
    return {
        "user_id": 99887766554433,
        "userID": "99887766554433",
        "username": "synthetic_user",
        "email": "user@example.invalid",
        "password": "",
        "birthday": "1990-01-01",
        "region": "DE",
        "idfv": "IDFV-SYNTH-0001",
        "ts": 1700000000.0,
        "identity": {"device_id": "7111111111111111111", "iid": "7222222222222222222", "cdid": "CDID-SYNTH-0001"},
        "twofa_secret": None,
        "export": {
            "ok": True,
            "exported_at": 1700000000,
            "format": ACCOUNT_EXPORT_FORMAT,
            "defaults": {"count": len(values), "values": values, "bundle_id": "com.zhiliaoapp.musically"},
            "session": {
                "cookies": cookies,
                "cookie_header": cookie_header,
                "count": len(cookies),
                "ok": True,
                "key_cookies": {
                    "uid_tt": "uidtt-gg", "sid_tt": "sidtt-gg", "sessionid": _SECRET_SESSION,
                    "sessionid_ss": _SECRET_SESSION, "install_id": "7222222222222222222",
                    "ttreq": "ttreq-gg", "store-idc": "useastred", "multi_sids": "uid:gg",
                    "odin_tt": "odin-gg", "sid_guard": "sg-gg",
                },
            },
            "bytedance": {"deviceID": "7111111111111111111", "installID": "7222222222222222222"},
            "keychain": [{
                "account": "x-tt-token", "accessible": "ck", "class": "genp",
                "service": "TTAExtensionToken",
                "value_b64": base64.b64encode(_SECRET_TOKEN.encode()).decode("ascii"),
            }],
        },
    }


class TestAccountExportFormat(unittest.TestCase):
    def test_import_gg_schema_document(self) -> None:
        doc = make_gg_doc()
        self.assertIsInstance(doc["export"]["defaults"]["values"]["kTTAccountTokenGuardXTTToken"], str)
        bundle = import_session(json.dumps(doc))
        self.assertEqual(bundle.platform, "ios")
        self.assertEqual(bundle.device_id, "7111111111111111111")
        self.assertEqual(bundle.install_id, "7222222222222222222")
        self.assertEqual(bundle.token, _SECRET_TOKEN)
        self.assertEqual(bundle.ts_sign, _SECRET_TS_SIGN)
        self.assertEqual(bundle.guard_priv_d, _SECRET_PRIV)
        self.assertEqual(bundle.pns_region, "DE|262|01")
        self.assertEqual(bundle.region, "DE")
        self.assertEqual(bundle.store_idc, "useastred")
        self.assertEqual(bundle.cdid, "CDID-SYNTH-0001")
        self.assertEqual(bundle.openudid, "OPENUDID-SYNTH-0001")
        self.assertEqual(bundle.idfv, "IDFV-SYNTH-0001")
        self.assertEqual(bundle.app_version, "48.3.0")
        self.assertEqual(bundle.language, "de")
        self.assertEqual(bundle.tz_name, "Europe/Berlin")
        self.assertEqual(bundle.extra_info.get("account_region"), "de")
        self.assertEqual(bundle.session_id, _SECRET_SESSION)
        dev = bundle.to_device("ios")
        self.assertTrue(dev.is_authenticated)
        self.assertEqual(dev.headers()["x-tt-token"], _SECRET_TOKEN)
        self.assertIn("sessionid=" + _SECRET_SESSION, dev.cookie_string())
        self.assertEqual(dev.pns_region, "DE|262|01")
        self.assertEqual(dev.guard_priv_d, _SECRET_PRIV)

    def test_export_structure_matches_lc_account_export_1(self) -> None:
        doc = export_account_export(make_ios_device(), account={"username": "x", "email": "e@example.invalid"})
        self.assertEqual(doc["export"]["format"], ACCOUNT_EXPORT_FORMAT)
        for key in ("user_id", "userID", "username", "email", "password", "birthday", "region", "idfv", "ts", "identity", "twofa_secret", "export"):
            self.assertIn(key, doc)
        self.assertEqual(set(doc["identity"]), {"device_id", "iid", "cdid"})
        export = doc["export"]
        for key in ("ok", "exported_at", "format", "defaults", "session", "bytedance", "keychain"):
            self.assertIn(key, export)
        self.assertEqual(set(export["bytedance"]), {"deviceID", "installID"})
        self.assertEqual(export["session"]["count"], len(export["session"]["cookies"]))
        self.assertIn("cookie_header", export["session"])
        self.assertTrue(export["session"]["key_cookies"]["sessionid"])
        entry = export["session"]["cookies"][0]
        self.assertEqual(set(entry), {"domain", "secure", "httpOnly", "value", "path", "name", "expires"})
        kc = export["keychain"][0]
        self.assertEqual(set(kc), {"account", "accessible", "class", "service", "value_b64"})
        self.assertEqual(base64.b64decode(kc["value_b64"]).decode(), _SECRET_TOKEN)
        # Defaults values are base64-encoded binary plists wrapping a 1-element list (GG schema).
        token_val = export["defaults"]["values"]["kTTAccountTokenGuardXTTToken"]
        decoded = plistlib.loads(base64.b64decode(token_val))
        self.assertEqual(decoded, [_SECRET_TOKEN])
        # Synthesized export can be re-imported with the real-schema importer.
        again = import_account_export(doc)
        self.assertEqual(again.token, _SECRET_TOKEN)
        self.assertEqual(again.ts_sign, _SECRET_TS_SIGN)
        self.assertEqual(again.guard_priv_d, _SECRET_PRIV)
        self.assertEqual(again.device_id, "7111111111111111111")
        self.assertEqual(again.mssdk.get("f16_token"), "f16-ios-token")
        self.assertEqual(again.mssdk.get("dyn_version"), 5)

    def test_export_then_import_is_lossless_and_stable(self) -> None:
        dev = make_ios_device()
        baseline = signing_snapshot(dev)
        doc = export_account_export(dev, account={"user_id": "99887766554433"})
        restored = import_account_export(doc).to_device("ios")
        _assert_lossless(self, baseline, signing_snapshot(restored))
        doc2 = export_account_export(restored)
        for d in (doc, doc2):
            d["ts"] = 0.0
            d["export"]["exported_at"] = 0
        self.assertEqual(doc, doc2)

    def test_account_export_detected_from_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "gg_export.json"
            path.write_text(json.dumps(make_gg_doc()), encoding="utf-8")
            self.assertEqual(detect_format(path.read_text()), "account-export")
            bundle = SessionBundle.from_file(path)
            self.assertEqual(bundle.token, _SECRET_TOKEN)
            bundle2 = SessionBundle.from_any(json.loads(path.read_text()))
            self.assertEqual(bundle2.device_id, "7111111111111111111")


class TestMultiAccountStore(unittest.TestCase):
    def test_store_roundtrip_lossless_for_both_platforms(self) -> None:
        ios, android = make_ios_device(), make_android_device()
        ios_base, android_base = signing_snapshot(ios), signing_snapshot(android)
        accounts = {"ios_acc": ios, "android_acc": android}
        text = export_accounts(accounts)
        self.assertEqual(detect_format(text), "store")
        bundles = import_accounts(text)
        self.assertEqual(sorted(bundles), ["android_acc", "ios_acc"])
        self.assertEqual(bundles["ios_acc"].platform, "ios")
        self.assertEqual(bundles["android_acc"].platform, "android")
        _assert_lossless(self, ios_base, signing_snapshot(bundles["ios_acc"].to_device("ios")))
        _assert_lossless(self, android_base, signing_snapshot(bundles["android_acc"].to_device("android")))
        self.assertEqual(bundles["ios_acc"].mssdk["f24_blob"], "f24-ios-blob")
        self.assertEqual(bundles["android_acc"].mssdk["f24_blob"], "f24-and-blob")

    def test_save_and_load_accounts_file_0600(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "accounts.json"
            save_accounts({"a1": make_ios_device(), "a2": make_android_device()}, path)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            loaded = load_accounts(path)
            self.assertEqual(sorted(loaded), ["a1", "a2"])
            self.assertEqual(loaded["a2"].device_token, _SECRET_DTOKEN)

    def test_json_account_store_roundtrip_is_lossless(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "store.json"
            store = JsonAccountStore(path)
            ios, android = make_ios_device(), make_android_device()
            ios_base = signing_snapshot(ios)
            store.save("ios_acc", bundle_from_device(ios))
            store.save("android_acc", bundle_from_device(android))
            listed = store.list_ids()
            self.assertEqual(sorted(listed), ["android_acc", "ios_acc"])
            loaded = store.load("ios_acc")
            self.assertEqual(loaded.platform, "ios")
            self.assertEqual(loaded.mssdk.get("dyn_version"), 5)
            self.assertEqual(loaded.record.get("sign_count"), 11)
            _assert_lossless(self, ios_base, signing_snapshot(loaded.to_device("ios")))
            # Same file reads through the generic accounts loader.
            bundles = load_accounts(path)
            self.assertEqual(sorted(bundles), ["android_acc", "ios_acc"])
            self.assertEqual(bundles["android_acc"].mssdk.get("dyn_version"), 6)
            # bundle_to_dict/bundle_from_device helpers stay lossless.
            as_dict = bundle_to_dict(bundle_from_device(android))
            self.assertEqual(as_dict["schema"], "tiktokflow.session/1")
            self.assertEqual(SessionBundle.from_dict(as_dict).guard_priv_d, _SECRET_PRIV)

    def test_load_session_single_account_store_and_error_on_multi(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "accounts.json"
            save_accounts({"only": make_ios_device()}, path)
            self.assertEqual(load_session(path).token, _SECRET_TOKEN)
            save_accounts({"a": make_ios_device(), "b": make_android_device()}, path)
            with self.assertRaises(ValueError):
                load_session(path)


class TestBackwardCompatibilityAndRedaction(unittest.TestCase):
    def test_old_bundle_from_dict_payload_still_works(self) -> None:
        bundle = SessionBundle.from_dict({
            "device_id": "7001",
            "install_id": "7002",
            "cookies": {"sessionid": "sid-old", "store-idc": "useastred"},
            "region": "DE",
            "token": "xtt-old",
            "ts_sign": "ts.1.old",
            "guard_priv_d": "11" * 32,
        })
        self.assertEqual(bundle.session_id, "sid-old")
        self.assertEqual(bundle.store_country_code, "DE")
        self.assertEqual(bundle.platform, "")
        dev = bundle.to_device("ios", build="48.3.0")
        self.assertTrue(dev.is_authenticated)
        self.assertEqual(dev.token, "xtt-old")
        self.assertEqual(dev.guard_priv_d, "11" * 32)
        # to_dict output loads back through the legacy from_dict path.
        again = SessionBundle.from_dict(SessionBundle.from_dict(bundle.to_dict()).to_dict())
        self.assertEqual(again.to_dict(), bundle.to_dict())

    def test_flat_device_json_import_without_raw_cookies(self) -> None:
        dev = make_ios_device()
        dev._raw_cookies = ""
        payload = dev.to_dict()
        self.assertEqual(payload.get("_raw_cookies"), "")
        bundle = SessionBundle.from_dict(payload)
        self.assertEqual(bundle.session_id, _SECRET_SESSION)
        restored = bundle.to_device("ios")
        self.assertTrue(restored.is_authenticated)
        self.assertIn("sessionid=" + _SECRET_SESSION, restored.cookie_string())
        self.assertEqual(restored.mssdk.dyn_version, 5)

    def test_android_device_from_dict_hydrates_cookies_header(self) -> None:
        dev = Device.from_dict({
            "device_id": "7001",
            "install_id": "7002",
            "region": "US",
            "raw_cookie_header": "sessionid=sid-h; store-idc=useast1a",
            "token": "tok-h",
        })
        self.assertEqual(dev.session_id, "sid-h")
        self.assertEqual(dev.store_idc, "useast1a")
        self.assertEqual(dev.token, "tok-h")

    def test_detect_format_matrix(self) -> None:
        ios = make_ios_device()
        self.assertEqual(detect_format(export_session(ios, format="json")), "json")
        self.assertEqual(detect_format(export_session(ios, format="bundle")), "bundle")
        self.assertEqual(detect_format(export_session(ios, format="env")), "env")
        self.assertEqual(detect_format(export_session(ios, format="account-export")), "account-export")
        self.assertEqual(detect_format(export_session(ios, format="store")), "store")
        self.assertEqual(detect_format(export_session(ios, format="cookies")), "cookies")
        self.assertEqual(detect_format(json.dumps(make_gg_doc())), "account-export")
        for fmt in SESSION_FORMATS:
            self.assertIn(fmt, SESSION_FORMATS)

    def test_redacted_summary_contains_no_secret_values(self) -> None:
        for platform, factory in (("ios", make_ios_device), ("android", make_android_device)):
            bundle = SessionBundle.from_device(factory(), platform=platform)
            summary = session_summary(bundle)
            blob = json.dumps(summary, ensure_ascii=False)
            for secret in (
                _SECRET_TOKEN, _SECRET_TS_SIGN, _SECRET_DTOKEN, _SECRET_DTOKEN_SIGN,
                _SECRET_PRIV, _SECRET_SESSION, bundle.device_id, bundle.install_id,
                "f16-ios-token", "f24-and-blob",
            ):
                self.assertNotIn(secret, blob)
            self.assertTrue(summary["authenticated"])
            self.assertTrue(summary["has_token"])
            self.assertTrue(summary["has_guard_priv_d"])
            self.assertIsNotNone(summary["dyn_version"])

    def test_import_session_accepts_path_and_cookie_string(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "b.json"
            save_session(make_ios_device(), path, format="bundle")
            bundle = import_session(path)
            self.assertEqual(bundle.token, _SECRET_TOKEN)
            cookie_bundle = import_session("sessionid=abc; sid_tt=def; store-idc=useastred")
            self.assertEqual(cookie_bundle.session_id, "abc")
            self.assertEqual(cookie_bundle.store_idc, "useastred")
            env_text = format_env(make_android_device(), platform="android")
            self.assertEqual(import_session(env_text, format="auto", platform="android").platform, "android")


if __name__ == "__main__":
    unittest.main()
