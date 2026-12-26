"""W106-C: reliable/consistent Android 48.2.4 device_register for factory profiles.

Live W106-A found that a fresh ``RegistrationProfileFactory`` Android profile
(non-empty ``rom_version`` like ``A546BXXU9CXK1`` + cookie ``store-idc=no1a``)
made ``/service/2/device_register`` answer HTTP 200 ``{}`` (device_id=0). The
old retry path in ``register_device`` then silently built a default
``Device(...)`` (48.0.4, empty store_idc/os/telemetry), which registered OK but
made ``send_email_code`` fail with error_code=6. Here we lock in:

* register-time normalization (rom_version="", cookie store-idc=maliva) while
  retaining app_version/os/build/carrier/telemetry on every attempt;
* retry on the SAME profile object (never a stripped default Device) and
  restore of rom_version/store_idc/raw cookies after success/failure;
* factory -> register -> passport envelope (48.2.4, store_idc=no1a) and
  W103-C session round-trips;
* pre-flight validation of register-wire incompatibilities;
* iOS retry keeps the same profile as well.
"""
from __future__ import annotations

import asyncio
import copy
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx

from tiktokflow.android.device import Device
from tiktokflow.android.register import register_device, register_device_async, resolve_register_url
from tiktokflow.core import export_session, import_session
from tiktokflow.core.network_policy import EgressInfo, validate_registration_profile
from tiktokflow.core.registration_profile import (
    REGISTER_WIRE_IDC,
    RegistrationProfileFactory,
    find_shared_identities,
    identity_hashes,
    prepare_for_register,
    register_wire_issues,
    restore_after_register,
    validate_device_profile,
)
from tiktokflow.ios import IOSDevice
from tiktokflow.ios.register import register_device as ios_register_device

_DEVICE_ID = "7723729516883592726"
_INSTALL_ID = "7723730291282741014"
_PL_EGRESS = EgressInfo(
    ip="203.0.113.7", country_code="PL",
    isp="Orange Polska", org="Orange Polska", asn="AS5617 Orange Polska",
    timezone="Europe/Warsaw", latency_ms=40,
)


def _resp(payload: dict, cookies: tuple[str, ...] = ()) -> httpx.Response:
    headers = [("content-type", "application/json")]
    headers.extend(("set-cookie", c) for c in cookies)
    return httpx.Response(200, json=payload, headers=headers)


def _ok_payload() -> dict:
    return {
        "device_id": int(_DEVICE_ID),
        "device_id_str": _DEVICE_ID,
        "install_id": int(_INSTALL_ID),
        "install_id_str": _INSTALL_ID,
        "new_user": 1,
        "server_time": 1700000000,
    }


class _FakeAndroidSigner:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def register(self, *, payload_json: str, query_string: str, cookie_string: str, **_kw):
        self.calls.append({
            "payload": json.loads(payload_json),
            "query": parse_qs(query_string),
            "query_string": query_string,
            "cookie": cookie_string,
        })
        return b"enc", {"X-Argus": "a", "X-Gorgon": "g"}, 1700000000


def _factory_android() -> Device:
    return RegistrationProfileFactory("android", region="PL", seed="w106c").create(
        device_type="SM-A546B", os_version="14",
    )


def _errors(issues) -> list[str]:
    return [i.code for i in issues if i.severity == "error"]


class TestAndroidRegisterSanitization(unittest.TestCase):
    def test_factory_profile_registers_first_try_with_register_safe_wire(self) -> None:
        dev = _factory_android()
        self.assertEqual(dev.app_version, "48.2.4")
        self.assertEqual(dev.os_version, "14")
        self.assertEqual(dev.rom_version, "A546BXXU9CXK1")
        self.assertEqual(dev.store_idc, "no1a")
        orig = {
            "rom_version": dev.rom_version, "store_idc": dev.store_idc,
            "carrier": dev.carrier, "mcc_mnc": dev.mcc_mnc,
            "lang": dev.language, "tz": dev.timezone_name, "tz_off": dev.timezone_offset,
            "openudid": dev.openudid, "cdid": dev.cdid, "clientudid": dev.clientudid,
            "google_aid": dev.google_aid, "mssdk_seed": dev.mssdk_seed,
            "last_install_time": dev.last_install_time,
            "launch": dev.record.app_launch_time, "ua": dev.user_agent,
        }
        signer = _FakeAndroidSigner()
        client = MagicMock()
        client.post.return_value = _resp(_ok_payload())

        out = register_device(dev, signer=signer, client=client)

        self.assertIs(out, dev)
        self.assertEqual(len(signer.calls), 1, "first attempt must already be register-safe")
        call = signer.calls[0]
        header = call["payload"]["header"]
        self.assertEqual(header["version_name"], "48.2.4")
        self.assertEqual(header["version_code"], 480204)
        self.assertEqual(header["os_version"], "14")
        self.assertEqual(header["os_api"], 34)
        self.assertEqual(header["device_model"], "SM-A546B")
        self.assertEqual(header["carrier"], orig["carrier"])
        self.assertEqual(header["mcc_mnc"], orig["mcc_mnc"])
        self.assertEqual(header["rom"], "ONEUI")
        self.assertEqual(header["rom_version"], "")
        self.assertEqual(call["query"]["version_name"], ["48.2.4"])
        self.assertEqual(call["query"]["os_version"], ["14"])
        self.assertIn(f"store-idc={REGISTER_WIRE_IDC}", call["cookie"])
        self.assertIn(f"tt-target-idc={REGISTER_WIRE_IDC}", call["cookie"])
        self.assertNotIn("store-idc=no1a", call["cookie"])
        self.assertIn("store-idc=maliva", call["cookie"])

        # Server ids assigned, profile fields restored for enroll/passport.
        self.assertEqual(out.device_id, _DEVICE_ID)
        self.assertEqual(out.install_id, _INSTALL_ID)
        self.assertTrue(out._registered)
        self.assertEqual(out.app_version, "48.2.4")
        self.assertEqual(out.os_version, "14")
        self.assertEqual(out.build_id, "UP1A.231005.007")
        self.assertEqual(out.rom_version, orig["rom_version"])
        self.assertEqual(out.store_idc, "no1a")
        for key in ("carrier", "mcc_mnc", "lang", "tz", "tz_off", "openudid", "cdid",
                    "clientudid", "google_aid", "mssdk_seed", "last_install_time", "ua"):
            attr = {"lang": "language", "tz": "timezone_name", "tz_off": "timezone_offset",
                    "launch": "record", "ua": "user_agent"}.get(key, key)
            got = out.record.app_launch_time if attr == "record" else getattr(out, attr)
            self.assertEqual(got, orig[key], key)
        self.assertEqual(_errors(validate_device_profile(out, expect_region="PL", fresh=False)), [])

    def test_retry_reuses_same_profile_never_default_4804(self) -> None:
        dev = _factory_android()
        signer = _FakeAndroidSigner()
        client = MagicMock()
        client.post.side_effect = [
            _resp({"device_id": 0, "install_id": 0, "server_time": 1700000000}),
            _resp({"device_id": 0, "install_id": 0}),
            _resp(_ok_payload()),
        ]
        with patch("tiktokflow.android.register.time.sleep") as sleep:
            out = register_device(dev, signer=signer, client=client, max_retries=4)

        self.assertIs(out, dev)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(len(signer.calls), 3)
        for idx, call in enumerate(signer.calls):
            header = call["payload"]["header"]
            self.assertEqual(header["version_name"], "48.2.4", f"attempt {idx}")
            self.assertEqual(header["version_code"], 480204, f"attempt {idx}")
            self.assertEqual(header["os_version"], "14", f"attempt {idx}")
            self.assertEqual(header["os_api"], 34, f"attempt {idx}")
            self.assertEqual(header["device_model"], "SM-A546B", f"attempt {idx}")
            self.assertEqual(header["rom_version"], "", f"attempt {idx}")
            self.assertEqual(call["query"]["version_name"], ["48.2.4"], f"attempt {idx}")
            self.assertIn("store-idc=maliva", call["cookie"], f"attempt {idx}")
            self.assertNotIn("store-idc=no1a", call["cookie"], f"attempt {idx}")
        self.assertEqual(out.app_version, "48.2.4")
        self.assertEqual(out.os_version, "14")
        self.assertEqual(out.store_idc, "no1a")
        self.assertEqual(out.rom_version, "A546BXXU9CXK1")
        self.assertEqual(out.device_id, _DEVICE_ID)

    def test_all_attempts_fail_restores_original_profile(self) -> None:
        dev = _factory_android()
        dev._raw_cookies = "install_id=123; store-idc=no1a; tt-target-idc=no1a"
        before = (dev.rom_version, dev.store_idc, dev._raw_cookies, dev.device_id, dev.mssdk_seed)
        signer = _FakeAndroidSigner()
        client = MagicMock()
        client.post.side_effect = [_resp({}), _resp({})]
        with patch("tiktokflow.android.register.time.sleep"):
            with self.assertRaises(RuntimeError):
                register_device(dev, signer=signer, client=client, max_retries=2)
        self.assertEqual(
            (dev.rom_version, dev.store_idc, dev._raw_cookies, dev.device_id, dev.mssdk_seed),
            before,
        )
        self.assertFalse(getattr(dev, "_registered", False))
        self.assertEqual(len(signer.calls), 2)
        # Raw cookie rewritten to maliva on the wire, restored afterwards.
        self.assertEqual(signer.calls[0]["cookie"],
                         "install_id=123; store-idc=maliva; tt-target-idc=maliva")
        self.assertIn("store-idc=maliva", signer.calls[1]["cookie"])

    def test_raw_cookie_no1a_is_rewritten_on_wire_and_restored(self) -> None:
        dev = _factory_android()
        dev._raw_cookies = "install_id=456; store-idc=no1a; tt-target-idc=no1a"
        signer = _FakeAndroidSigner()
        client = MagicMock()
        client.post.return_value = _resp(_ok_payload())

        out = register_device(dev, signer=signer, client=client)

        self.assertIs(out, dev)
        self.assertEqual(signer.calls[0]["cookie"],
                         "install_id=456; store-idc=maliva; tt-target-idc=maliva")
        self.assertEqual(out._raw_cookies, "install_id=456; store-idc=no1a; tt-target-idc=no1a")
        self.assertEqual(out.store_idc, "no1a")
        self.assertEqual(out.rom_version, "A546BXXU9CXK1")

    def test_plain_48_0_4_device_retry_keeps_4804(self) -> None:
        dev = Device(app_version="48.0.4", region="US", language="en")
        signer = _FakeAndroidSigner()
        client = MagicMock()
        client.post.side_effect = [_resp({}), _resp(_ok_payload())]
        with patch("tiktokflow.android.register.time.sleep"):
            out = register_device(dev, signer=signer, client=client, max_retries=2)
        self.assertIs(out, dev)
        self.assertEqual(out.app_version, "48.0.4")
        self.assertEqual(out.version_code, "480004")
        self.assertEqual(signer.calls[1]["payload"]["header"]["version_name"], "48.0.4")


class TestAndroidRegisterAsync(unittest.IsolatedAsyncioTestCase):
    async def test_async_retry_preserves_factory_profile(self) -> None:
        dev = _factory_android()
        signer = _FakeAndroidSigner()
        client = MagicMock()
        client.post = AsyncMock(side_effect=[_resp({}), _resp(_ok_payload())])
        with patch("tiktokflow.android.register.asyncio.sleep", new=AsyncMock()):
            out = await register_device_async(dev, signer=signer, client=client, max_retries=2)
        self.assertIs(out, dev)
        self.assertEqual(out.app_version, "48.2.4")
        self.assertEqual(out.os_version, "14")
        self.assertEqual(out.store_idc, "no1a")
        self.assertEqual(out.rom_version, "A546BXXU9CXK1")
        self.assertEqual(out.device_id, _DEVICE_ID)
        self.assertEqual(len(signer.calls), 2)
        for call in signer.calls:
            self.assertEqual(call["payload"]["header"]["version_name"], "48.2.4")
            self.assertEqual(call["payload"]["header"]["rom_version"], "")
            self.assertIn("store-idc=maliva", call["cookie"])


class TestFactoryRegisterPassportFlow(unittest.TestCase):
    def test_factory_register_then_passport_envelope_and_roundtrip(self) -> None:
        dev = _factory_android()
        signer = _FakeAndroidSigner()
        client = MagicMock()
        client.post.return_value = _resp(_ok_payload())
        out = register_device(dev, signer=signer, client=client)

        # 48.2.4 passport envelope after register (store_idc restored to no1a).
        params = out.common_params()
        self.assertEqual(params["passport-sdk-version"], "1")
        self.assertEqual(params["support_webview"], "1")
        self.assertEqual(params["reg_store_region"], "pl")
        self.assertEqual(params["user_selected_region"], "0")
        self.assertIn("/480204 ", out.user_agent)
        cookie = out.cookie_string()
        self.assertIn("store-idc=no1a", cookie)
        self.assertIn("tt-target-idc=no1a", cookie)
        self.assertNotIn("store-idc=maliva", cookie)
        self.assertEqual(urlsplit(resolve_register_url(out)).netloc, "log16-normal-no1a.tiktokv.eu")

        # W103-C session round-trip keeps the registered 48.2.4 profile + no1a.
        ids0 = identity_hashes(out)
        params0 = {k: v for k, v in params.items() if k not in ("_rticket", "ts")}
        for fmt in ("json", "bundle", "env", "account-export"):
            payload = export_session(out, format=fmt)
            restored = import_session(payload, format="auto").to_device("android", build=out.app_version)
            self.assertEqual(identity_hashes(restored), ids0, fmt)
            self.assertEqual(restored.app_version, "48.2.4", fmt)
            self.assertEqual(restored.os_version, "14", fmt)
            self.assertEqual(restored.store_idc, "no1a", fmt)
            self.assertEqual(restored.rom_version, "A546BXXU9CXK1", fmt)
            params1 = {k: v for k, v in restored.common_params().items() if k not in ("_rticket", "ts")}
            self.assertEqual(params1, params0, fmt)
            self.assertIn("store-idc=no1a", restored.cookie_string(), fmt)
            self.assertEqual(
                _errors(validate_device_profile(restored, expect_region="PL", fresh=False)), [], fmt
            )
        # A second factory profile stays unlinked from the registered one.
        other = RegistrationProfileFactory("android", region="PL", seed="w106c-other").create(
            device_type="SM-A546B", os_version="14",
        )
        self.assertEqual(find_shared_identities([out, other]), {})

    def test_passport_api_uses_restored_store_idc_after_register(self) -> None:
        from tiktokflow.api.passport import PassportAPI

        dev = _factory_android()
        signer = _FakeAndroidSigner()
        client = MagicMock()
        client.post.return_value = _resp(_ok_payload())
        out = register_device(dev, signer=signer, client=client)

        class _Transport:
            def __init__(self, device):
                self.device = device
                self.calls = []

            def post(self, path, **kw):
                self.calls.append(("POST", path, kw))
                return {"status_code": 0}

            def get(self, path, **kw):
                self.calls.append(("GET", path, kw))
                return {"status_code": 0}

        t = _Transport(out)
        PassportAPI(t).send_email_code(
            "a@b.test", scene="register", auto_captcha=False,
            reg_store_region="PL", user_selected_region=0,
        )
        _m, path, kw = t.calls[-1]
        self.assertIn("/passport/email/send_code/", path)
        self.assertEqual(kw["params"], {"reg_store_region": "pl", "user_selected_region": "0"})
        self.assertEqual(kw["headers"]["x-tt-bypass-dp"], "1")
        self.assertIn("store-idc=no1a", out.cookie_string())
        self.assertEqual(out.app_version, "48.2.4")


class TestRegisterWireValidation(unittest.TestCase):
    def test_register_wire_issues_flags_factory_fields_and_clean_after_prepare(self) -> None:
        dev = _factory_android()
        codes = {i.code for i in register_wire_issues(dev)}
        self.assertEqual(codes, {
            "register_wire_rom_version_sanitized",
            "register_wire_store_idc_sanitized",
        })
        # validate_registration_profile surfaces them (info, ok stays true).
        report = validate_registration_profile(dev, egress=_PL_EGRESS)
        self.assertTrue(report.ok, report.errors)
        self.assertIn("register_wire_rom_version_sanitized", report.codes())
        self.assertIn("register_wire_store_idc_sanitized", report.codes())

        snap = prepare_for_register(dev)
        self.assertEqual(dev.rom_version, "")
        self.assertEqual(dev.store_idc, "maliva")
        self.assertIn("store-idc=maliva", dev.cookie_string())
        self.assertEqual(register_wire_issues(dev), [])
        restore_after_register(dev, snap)
        self.assertEqual(dev.rom_version, "A546BXXU9CXK1")
        self.assertEqual(dev.store_idc, "no1a")
        self.assertEqual(register_wire_issues(dev)[0].code, "register_wire_rom_version_sanitized")

    def test_raw_cookie_idc_mismatch_and_conflict_are_errors(self) -> None:
        dev = _factory_android()
        dev._raw_cookies = "install_id=1; store-idc=useast2a; tt-target-idc=useast2a"
        codes = _errors(validate_device_profile(dev, expect_region="PL"))
        self.assertIn("profile_raw_cookie_idc_mismatch", codes)
        self.assertIn("register_wire_raw_cookie_idc_sanitized",
                      {i.code for i in register_wire_issues(dev)})
        dev._raw_cookies = "install_id=1; store-idc=no1a; tt-target-idc=maliva"
        codes2 = _errors(validate_device_profile(dev, expect_region="PL"))
        self.assertIn("profile_raw_cookie_idc_conflict", codes2)
        # Consistent raw cookie (no1a on a no1a profile) is valid profile state;
        # register_device still rewrites it to maliva on the wire.
        dev._raw_cookies = "install_id=1; store-idc=no1a; tt-target-idc=no1a"
        self.assertEqual(_errors(validate_device_profile(dev, expect_region="PL")), [])
        self.assertIn("register_wire_raw_cookie_idc_sanitized",
                      {i.code for i in register_wire_issues(dev)})

    def test_ios_factory_profile_has_no_android_register_wire_issue(self) -> None:
        ios = RegistrationProfileFactory("ios", region="PL", seed="w106c-ios").create()
        self.assertEqual(register_wire_issues(ios), [])
        snap = prepare_for_register(ios)
        self.assertEqual(ios.store_idc, "no1a")  # iOS untouched
        restore_after_register(ios, snap)


class TestIOSRegisterRetryParity(unittest.TestCase):
    def test_ios_retry_keeps_same_factory_profile(self) -> None:
        dev = RegistrationProfileFactory("ios", region="PL", seed="w106c-ios2").create()
        self.assertEqual(dev.app_version, "48.3.0")
        self.assertEqual(dev.store_idc, "no1a")

        signer = MagicMock()
        signer.ttencrypt.return_value = b"enc"
        signer.sign.return_value = ({"x-argus": "a", "x-gorgon": "g"}, 1700000000)
        client = MagicMock()
        client.post.side_effect = [
            _resp({"device_id": "0", "install_id": "0"}),
            _resp({"device_id_str": _DEVICE_ID, "install_id_str": _INSTALL_ID,
                   "device_token": "dtok"}),
        ]
        before = copy.deepcopy({
            "ids": identity_hashes(dev), "store_idc": dev.store_idc,
            "app_version": dev.app_version, "model": dev.device_type,
            "os": dev.os_version,
        })
        with patch("tiktokflow.ios.register.time.sleep"):
            out = ios_register_device(dev, signer=signer, client=client, max_retries=2)
        self.assertIs(out, dev)
        self.assertEqual(out.device_id, _DEVICE_ID)
        self.assertEqual(out.install_id, _INSTALL_ID)
        self.assertEqual(out.app_version, "48.3.0")
        self.assertEqual(out.store_idc, "no1a")
        self.assertEqual(out.device_type, before["model"])
        self.assertEqual(out.os_version, before["os"])
        self.assertEqual(signer.ttencrypt.call_count, 2)
        for call in signer.ttencrypt.call_args_list:
            raw = json.loads(call.args[0].decode("utf-8"))
            self.assertEqual(raw["header"]["os_version"], before["os"])
            self.assertEqual(raw["header"]["device_model"], before["model"])
        self.assertIsInstance(dev, IOSDevice)


if __name__ == "__main__":
    unittest.main()
