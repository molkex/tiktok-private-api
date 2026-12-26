"""Save/load iOS 48.3.0 & Android 48.2.4 sessions across formats (offline example).

Run with: python examples/session_formats.py
No network, no real credentials — devices and tokens are synthetic.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from tiktokflow import (
    JsonAccountStore,
    SessionBundle,
    export_account_export,
    export_session,
    import_session,
    load_accounts,
    load_session,
    save_accounts,
    save_session,
    session_summary,
)
from tiktokflow.android.device import Device
from tiktokflow.core.telemetry import MSSDKState, SessionRecord
from tiktokflow.ios.device import IOSDevice


def synthetic_ios() -> IOSDevice:
    dev = IOSDevice(device_id="7111111111111111111", install_id="7222222222222222222", app_version="48.3.0", region="DE")
    dev.session_id = "synthetic-session"
    dev.token = "synthetic-xtt-token"
    dev.ts_sign = "ts.1.synthetic"
    dev.guard_priv_d = "ab" * 32
    dev.device_token = "synthetic-dtok"
    dev.dtoken_sign = "ts.1.synthetic-dtok"
    dev.mssdk = MSSDKState(version="05.03.05-alpha.2", dyn_version=5, f16_token="f16", f18_token="f18", f24_blob="f24", f32_token="f32")
    dev.record = SessionRecord(sign_count=3)
    dev.import_cookies(dev.cookie_string())
    return dev


def synthetic_android() -> Device:
    dev = Device(device_id="7333333333333333333", install_id="7444444444444444444", app_version="48.2.4", region="US")
    dev.session_id = "synthetic-session"
    dev.token = "synthetic-xtt-token"
    dev.ts_sign = "ts.1.synthetic"
    dev.guard_priv_d = "cd" * 32
    dev.mssdk = MSSDKState(version="05.03.05-alpha.2", dyn_version=6, f16_token="f16", f18_token="f18", f24_blob="f24", f32_token="f32")
    dev.record = SessionRecord(sign_count=3)
    dev.import_cookies(dev.cookie_string())
    return dev


def main() -> None:
    ios, android = synthetic_ios(), synthetic_android()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # 1) env (in-place ~/.secrets.env style, both platforms can coexist)
        ios.save_session_env(tmp / ".secrets.env")
        android.save_session_env(tmp / ".secrets.env")
        loaded_ios = IOSDevice(region="DE")
        loaded_ios.load_session_env(tmp / ".secrets.env")
        print("ios env dyn_version:", loaded_ios.dyn_version, "mssdk f16:", bool(loaded_ios.mssdk.f16_token))

        # 2) every format: save -> load -> rebuild device
        for fmt, name in (("json", "device.json"), ("bundle", "bundle.json"), ("env", "session.env"), ("account-export", "gg.json")):
            path = tmp / name
            save_session(ios, path, format=fmt, platform="ios")
            bundle = load_session(path)
            restored = bundle.to_device("ios")
            print(f"{fmt:15s} auth={restored.is_authenticated} token={bool(restored.token)} dyn={restored.dyn_version}")

        # 3) multi-account store + JsonAccountStore compatibility
        save_accounts({"ios": ios, "android": android}, tmp / "accounts.json")
        print("accounts:", {k: (v.platform, v.dyn_version) for k, v in load_accounts(tmp / "accounts.json").items()})
        store = JsonAccountStore(tmp / "store.json")
        store.save("ios", SessionBundle.from_device(ios))
        print("store:", store.list_ids(), "guard kept:", bool(store.load("ios").guard_priv_d))

        # 4) lc-account-export/1 doc (structure) — redacted summary only
        doc = export_account_export(ios, account={"username": "demo"})
        print("account-export format:", doc["export"]["format"], "defaults:", doc["export"]["defaults"]["count"])
        print("summary:", session_summary(import_session(export_session(ios, format="bundle"))))


if __name__ == "__main__":
    main()
