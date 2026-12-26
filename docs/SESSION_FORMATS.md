# Session formats — save/load iOS & Android sessions (zero-device restart)

After email/phone registration or login, a TikTok session is device-bound. To
resume it on another host (no phone needed) you must persist **everything that
feeds signing and headers**, not just cookies: guard tokens, `x-tt-token`,
`ts_sign`, `device_token`/`dtoken_sign`, `guard_priv_d`, MSSDK state
(`f16`/`f18`/`f24`/`f32`/version/`dyn_version`), record counters, domain
selection, hardware/system/network telemetry, geo/locale and version
descriptors.

## Supported formats

| Format | What it is | iOS 48.3.0 | Android 48.2.4 | Losses before W103-C | Losses now |
|---|---|---|---|---|---|
| `json` | Flat device JSON (`IOSDevice.to_dict()` / `Device.to_dict()`) | lossless | lossless | iOS dropped `extra_info`; Android `from_dict` ignored `cookies`/`raw_cookie_header` and session fields | none |
| `bundle` | Canonical portable `tiktokflow.session/1` JSON (`SessionBundle.to_dict()`) | lossless | lossless | dropped `mssdk`, `record`, `domain_selection`, `hardware/system/network`, session scalars, build/geo extras | none |
| `env` | `KEY=VALUE` file (`TIKTOK_IOS_*` / `TIKTOK_ANDROID_*`) | lossless | lossless | saved only cookies/token/ts_sign/ids (iOS) or fewer (Android); `dyn_version`/mssdk/record/geo/telemetry lost; Android never saved `guard_priv_d`/`dtoken_sign`; stale guard aliases could shadow new values | none (aliases synced) |
| `account-export` | `lc-account-export/1` (iOS GG account export: `defaults`/`user`/`identity`/`export`/`session`/`keychain`) | lossless | best-effort (same schema + `_tiktokflow_state`) | format not supported at all | none for own exports; real GG docs keep token/ts_sign/guard/cookies/geo/extra_info |
| `store` | Multi-account JSON `{account_id: bundle_dict}` (`JsonAccountStore` layout) | lossless | lossless | same losses as `bundle` (incl. `save_all()` in fleet) | none |
| `cookies` | Raw Cookie header only | partial by design | partial by design | — | only cookies (no guard/token/device) — use for web-like injection only |

`/v1/sign` payloads (`X-Argus` inputs: `mssdk`, `record`, `guard_priv_d`,
`dyn_version`, tokens, ids), `common_params` / `common_params_v2` and headers
are byte-identical after every lossless round-trip (tested in
`tests/test_session_formats_w103c.py`).

## Python API

```python
from tiktokflow import (
    SessionBundle, export_session, import_session, load_session, save_session,
    export_account_export, import_account_export, export_accounts, import_accounts,
    save_accounts, load_accounts, session_summary,
)

# From a live device after registration/login:
dev.save_session_env("~/.secrets.env")            # iOS -> TIKTOK_IOS_*, Android -> TIKTOK_ANDROID_* + legacy
dev2 = IOSDevice(region="DE")                     # or Device(region="US")
dev2.load_session_env("~/.secrets.env")           # restores guard/mssdk/record/geo/... losslessly

# Any format:
save_session(dev, "session.bundle.json", format="bundle")
save_session(dev, "device.json", format="json")
save_session(dev, ".secrets.env", format="env")
save_session(dev, "gg_export.json", format="account-export", account={"username": "acc"})
save_session(dev, "accounts.json", format="store", account_id="main")

bundle = load_session("gg_export.json")           # auto-detects format
bundle = import_session(export_session(dev, format="bundle"))
device = bundle.to_device("ios", build="48.3.0")  # lossless signing state

# Multi-account:
save_accounts({"ios_acc": ios_dev, "android_acc": android_dev}, "accounts.json")
accounts = load_accounts("accounts.json")         # {id: SessionBundle}
store = JsonAccountStore("accounts.json")         # same layout, now lossless
store.save("ios_acc", SessionBundle.from_device(ios_dev))
```

`SessionBundle.from_device(device)` / `bundle.to_device(platform)` are
lossless: unknown platform-specific fields are kept in `bundle.device_state`.
`bundle_to_dict()` / `bundle_from_device()` in `tiktokflow.core.fleet` use the
same lossless path, so `JsonAccountStore`, `RedisAccountStore`,
`PostgresAccountStore` and `AsyncAccountFleet.save_all()` persist full signing
state too.

## CLI

```bash
# Convert any saved session into another format (output file is chmod 0600)
tiktokflow session export --in device.json --out session.env --format env
tiktokflow session export --in session.env --out bundle.json --format bundle
tiktokflow session export --in bundle.json --out gg.json --format account-export
tiktokflow session export --in bundle.json --out accounts.json --format store --account-id main
tiktokflow session import --in gg.json --out device-ios.json --format json --session-platform ios

# Redacted structural summary (never prints cookie/token/key values)
tiktokflow session info --in bundle.json
```

`import`/`export`/`convert` are aliases; `--format` is one of
`json|bundle|env|account-export|store|cookies`.

## Env keys

Per platform (`P` = `TIKTOK_IOS_` or `TIKTOK_ANDROID_`):

- Session/guard: `P COOKIE_STRING`, `P X_TT_TOKEN`, `P TS_SIGN`,
  `P DEVICE_TOKEN`, `P DTOKEN_SIGN`, `P DEVICE_ID`, `P INSTALL_ID`,
  `P BDTG_PRIV_D` (iOS) / `P ECDSA_PRIVATE_KEY` (Android), `P DYN_VERSION`.
  iOS also writes `P GUARD_XTT_TOKEN` and `P GUARD_TS_SIGN` (and syncs legacy
  `TIKTOK_IOS_GUARD_TICKET`, `TIKTOK_IOS_GUARD_PRIV_D`, `TIKTOK_IOS_REE_PRIV_D`,
  `kTTAccountTokenGuard*` aliases when present).
- Device/geo: `REGION`, `STORE_COUNTRY_CODE`, `STORE_IDC`, `STORE_COUNTRY_SIGN`,
  `APP_VERSION`, `BUILD_NUMBER`, `VERSION_CODE`, `MANIFEST_VERSION_CODE`,
  `DEVICE_TYPE`, `OS_VERSION`, `OS_API`, `RESOLUTION`, `DPI`, `LANGUAGE`,
  `LOCALE`, `CONTENT_LANGUAGE`, `TZ_NAME`, `TZ_OFFSET`, `CARRIER`,
  `CARRIER_REGION`, `MCC_MNC`, `SYS_REGION`, `OP_REGION`, `RESIDENCE`,
  `CURRENT_REGION`, `PNS_REGION`, `OPENUDID`, `CDID`, `IDFV`, `CLIENTUDID`,
  `IDFA`, `USER_AGENT`, `CHANNEL`, `DEVICE_BRAND`, `USER_ID`, `OPTI_UT`,
  `BD_CLIENT_KEY`, `BUILD_ID`, `ROM`, `ROM_VERSION`, `CPU_ABI`, `CPU_ABILIST`,
  `SOC`, `GOOGLE_AID`, `MSSDK_SEED`, `LAST_INSTALL_TIME`.
- JSON blobs: `MSSDK_JSON` (f16/f18/f24/f32/version/`dyn_version`/ids),
  `RECORD_JSON`, `DOMAIN_SELECTION_JSON`, `HARDWARE_JSON`, `SYSTEM_JSON`,
  `NETWORK_JSON`, `EXTRA_INFO_JSON`, `DEVICE_STATE_JSON`.
- Android additionally writes legacy `TIKTOK_COOKIE_STRING`, `TIKTOK_X_TT_TOKEN`,
  `TIKTOK_TS_SIGN`, `TIKTOK_ECDSA_PRIVATE_KEY`, `TIKTOK_DEVICE_TOKEN`,
  `TIKTOK_DTOKEN_SIGN`, `TIKTOK_OPTI_UT`, `TIKTOK_BD_CLIENT_KEY`,
  `TK_DEVICE_ID`, `TK_INSTALL_ID`; iOS keeps `TK_IOS_DEVICE_ID` /
  `TK_IOS_INSTALL_ID`. Existing loaders keep working; env files with both
  platforms stay separated.

## `lc-account-export/1` details

Real GG exports store `export.defaults.values` as base64-encoded binary plists
of a 1-element list (`[value]`). Notable keys:

| Key | Decoded value | Bundle field |
|---|---|---|
| `kTTAccountTokenGuardXTTToken` | string | `token` |
| `kTTAccountTokenGuardTsSign` | JSON string `{"ticket", "ts_sign"}` | `ts_sign` (unwrapped) |
| `kBDTGCachedReePrivateKey` | raw bytes (32) | `guard_priv_d` (hex) |
| `PNSRegionHeader` | bytes | `pns_region` |
| `safemode_cache_device_id` / `_install_id` / `_region` | string | `device_id` / `install_id` / `region` |
| `extra_info` | JSON string | `extra_info` + geo/build/locale fields |
| `export.session.cookie_header` / `cookies` / `key_cookies` | raw header + entries | `cookies`, `raw_cookie_header` |
| `export.bytedance.deviceID` / `installID`, `identity.*` | strings | ids fallback |
| `export.keychain[service=TTAExtensionToken, account=x-tt-token]` | base64 ascii | `token` fallback |

Exporting writes the same structure (plus a lossless `_tiktokflow_state`
defaults entry that third-party readers ignore, and `_tf_*` markers in
`extra_info` for iOS explicit carrier/mcc flags). Importing a real GG document
without `_tiktokflow_state` still restores everything the format carries
(`mssdk`/`record`/`dyn_version` are absent in GG docs and use fresh profile
defaults until the first live sign response fills them).

## Security

- `save_session` / `save_accounts` / `save_session_env` write atomically with
  mode `0600`; never commit session files or `~/.secrets.env`.
- `session_summary()` / `tiktokflow session info` are redacted (masked ids,
  booleans/lengths, no cookie/token/key values).
- `format_env` / `export_session` return secrets by design — do not log them.
