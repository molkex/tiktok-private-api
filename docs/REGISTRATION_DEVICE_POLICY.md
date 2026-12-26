# Registration device policy — unique device profiles for zero-device signups (iOS 48.3.0 / Android 48.2.4)

Date: 2026-12-27 (W105-B). Scope: `public-sdk` zero-device registration for
TikTok iOS 48.3.0 and Android 48.2.4. Redacted: no real device ids, cookies,
tokens, keys, emails, phones or proxy URLs are reproduced here; historical
states are referenced by field/hash only.

## 0. TL;DR rules

1. **One account = one fresh device profile.** Generate it with
   `RegistrationProfileFactory(platform, region).create()` (or
   `create_registration_profile(...)` / `for_proxy(...)`) and never reuse that
   profile for a second account.
2. **Never copy state between profiles.** `device_id`, `install_id`/`iid`,
   `openudid`, `cdid`, `clientudid`, `idfv`, `idfa`, `google_aid`,
   `mssdk_id`, `mssdk_seed`, `device_token`, `dtoken_sign`, `guard_priv_d`,
   `ttreq`, `odin_tt`, cookies, `f16`, `f18`, `f24`, `f32`, `dynamic_seed`,
   `dctoken`, `dc_at`, `record` counters, `dyn_version` are all per-device /
   per-account. A single shared field links the accounts.
3. **The device must match the egress IP / geo**: region = store country =
   proxy exit country; IANA timezone + live DST-aware offset from that
   country; language/locale for that country; carrier + MCC/MNC of a real
   carrier **in that country**; `sys_region`/`op_region`/`residence`/
   `current_region`/`pns_region` aligned; EU/EEA 48.x uses `store_idc=no1a`.
4. **Fresh device starts empty**: no cookies, no session, no `device_token`,
   no MSSDK tokens (`f16/f18/f24/f32`), no `record` counters, no prior
   `guard_priv_d`/`ts_sign`. `mssdk_id` is a fresh per-device UUID.
5. **MSSDK attestation must be earned per device**: `device_register` →
   (Android) `dyn_task`/`get_seed`/`ri_report`/`get_token`/`dsign` or
   (iOS) `dsign`/signer per-device synthesis. Never splice a captured
   `f24`/`f16`/`f32` from another account/device.
6. **Before every signup run `validate_device_profile(dev, expect_region=...)`**
   and require an empty list (or at least zero errors) — see checklist §5.

## 1. What was wrong in existing SDK defaults (audit)

`IOSDevice()` / `Device()` defaults are kept for backward compatibility, but
they are **not** safe as-is for zero-device signups without explicit fields:

| Area | Finding | Impact |
|---|---|---|
| Android carrier | `Device.__post_init__` picks `CARRIER_PROFILES` entries matching region; PL/UA/etc. are not in that list, so it falls back to `random.choice(CARRIER_PROFILES)` | PL devices received KZ/CA/FR/JP/DE/RU carriers (`40102`, `40177`, `302720`, `208010`, `440100`, `262020`, `25001`) with `carrier_region=PL`. Historical W102-B/W103-A states showed exactly this mismatch. |
| Android models | `DEVICE_PROFILES` has 20 models; `Pixel 4` exists only in `ANDROID_HARDWARE_SPECS`. Passing `device_type="Pixel 4"` leaves `device_brand="samsung"`, `soc="exynos"`, default res/dpi `1080x2400/420` while spec is `1080x2280/444` | W102-B `Pixel 4` states had brand/soc/res mismatch. |
| Android SoC/ROM | `SOC_MAP` only has a real entry for `SM-A346E`; every other Samsung gets `exynos`, Snapdragon Samsungs included; `rom_version` is empty | inconsistent hardware fingerprint |
| Android timezone | `Device(timezone_offset=0)` was treated as “unset” and `_timezone_offset` returned the stale `TZ_OFFSET` map (`Europe/London=3600` in winter) | GB/PT/IE devices in winter sent +3600 instead of 0. Fixed: property uses the stored offset; factory sets it after init; validator checks the wire value. |
| Android locale | `locale` is empty → `common_params()` sends bare language (`pl`) | matches genuine capture (`locale=en`); register body sends `pl_PL`. Leave as-is. |
| iOS idfa | `IOSDevice.idfa` defaults to `00000000-0000-0000-0000-000000000000` | **all 10 saved iOS live states shared the zero IDFA**. Zero IDFA is realistic (ATT denied) and not a unique identifier, but it carries no per-device entropy. Factory defaults to a unique UUID4 IDFA; `idfa="zero"` is available for ATT-denied realism. |
| iOS model / OS | random pool `iPhone16,2/15,3/15,2/14,5` × `18.1/17.6/18.0` can pair iPhone 16 with iOS 17.6; some `IPHONE_MODELS` entries lack `IPHONE_HARDWARE_SPECS` and fall back to `D73AP` | model↔OS and model↔hw_model mismatches when explicit model chosen. Factory uses only models with specs and per-model OS pools. |
| iOS legacy profile | `iPhone9,4` / iOS `15.8.8` / `D111AP` is the jailbroken capture device | W102-A attempt #1 used it; never use for zero-device signups. Factory rejects it. |
| iOS store_idc | default PL/DE/GB is `maliva`; live EU 48.x devices receive `store-idc=no1a` | Factory sets `no1a` for EU/EEA 48.x, `useast2a` (US), `alisg` (ID), etc. |
| iOS 48.3.0 common block | live capture keeps `carrier_region`/`mcc_mnc` **blank** in the 28-key `x-common-params-v2`; they only ride in the register query/body/headers | Factory leaves the internal explicit flags `False` so the common block stays realistic; register query/body carry country carrier+MCC. |
| iOS `W103-C` round-trip | `SessionBundle.apply_to()` called `_apply_region_defaults(force=True)` **after** setting `store_idc`, resetting `no1a` → `maliva` | Fixed in `core/session.py`: restore explicit bundle `store_idc` after region defaults. |
| audit false positive | `audit_device()` flagged any non-US device with `tz_offset=-14400` as `us_timezone_leak` (e.g. `America/Manaus`, `America/Santiago`) | Refined to US IANA zone names (or blank zone with `-14400`). |

### 1.1 Historical live runs — linkage findings (redacted)

Snapshots analysed: W99-A, W99-C v1/v2, W99-F, W101-A, W101-C run1/run2,
W102-A a1/a2, W102-B, W103-A path1/path2, W96-D, W99-A. Values compared by
hash only.

| Linkage | What happened | Consequence |
|---|---|---|
| **Full device clone** | W103-A `path1` state == W99-A `state_after`: same `device_id`, `install_id`, `openudid`, `cdid`, `clientudid`, `google_aid`, `mssdk_id`, `f16`, `f24`, `f32`, `device_token`, `ttreq`, `odin_tt`, `app_launch_time`, sign counter | The W103-A path1 account is hard-linked to W99-A's account/device. Never reuse an exported state as a “fresh” seed. |
| **MSSDK-only clone** | W102-B `swap_f16`, `swap_old`, `live_state` kept fresh `device_id/openudid`, but carried `mssdk_id`, `f16`, `f24` (and `f32`) from W99-A | 4 attempts cross-linked to W99-A; `live_state` account banned `status_code=9` permanent after ~seconds. |
| **Foreign f24** | W102-A a2 used a genuine `f24` captured from a different real device/session while advertising fresh `device_id`/`iPhone15,2/18.1` | Passed `device_register` but links the new account to that other device/account; account suspended in ~4.5 s. |
| **Prod signer defaults** | Before W101-D, prod `/v1/sign` pinned `f16/f24/f32` to one real session (`f18` is a platform constant for 48.3.0; `f16/f24/f32` are not) | Every iOS 48.3.0 signup shared one MetaSec session. Ensure per-device values come from device enrollment or per-device synthesis, and no env override pins a capture session. |
| **Zero IDFA** | all iOS states had `idfa=00000000-…` | not a unique link by itself (ATT denied), but no entropy; factory now randomises. |
| **Same hardware everywhere** | 9/10 saved iOS states were `iPhone15,2` / iOS 18.1 / PL / Warsaw / Orange; W102-A a1 used legacy `iPhone9,4/15.8.8` | farm-like uniformity + legacy JB device. Factory varies model, OS, carrier, timezone per seed. |
| **Same proxy IP** | W99-F and W101-A shared one PL residential proxy id; W101-C run1/run2 shared another; W102-A used a third | accounts on the same IP are linkable at network level even with distinct devices. Use a fresh egress IP per account where possible. |
| **Synthetic f24** | W102-A: synthetic `f24` → `device_register` returns `device_id=0`; synthetic `f16/f32` with genuine `f24` passed | f24 is server-validated at device_register. Do not hand-craft/replace f24. |
| **Android 48.2.4 enroll** | W102-B/W103-A: fresh prod enroll returned empty f24 (`get_seed status 13`); own fresh f24 was rejected by `send_email_code`, old W99-A f24 was accepted | private-core signer blocker; never “fix” by borrowing another device's f24. |

## 2. Fresh-device rules (`RegistrationProfileFactory`)

```python
from tiktokflow import (
    RegistrationProfileFactory, create_registration_profile,
    validate_device_profile, find_shared_identities,
)

fac = RegistrationProfileFactory("ios", region="PL", ledger_path="~/.tiktokflow/device_ledger.json")
dev = fac.create()                       # fresh unique iOS 48.3.0 profile
dev = fac.create(device_type="iPhone15,2", os_version="18.1")   # optional overrides
# Android 48.2.4:
and_dev = RegistrationProfileFactory("android", region="DE").create()
# Bind to a proxy's real geo (probes exit IP):
fac2 = RegistrationProfileFactory.for_proxy("ios", proxy_url, seed=None)
# Deterministic (tests/dry-run only):
same = create_registration_profile("ios", "US", seed="acct-0001")

assert validate_device_profile(dev, expect_region="PL") == []
```

- `seed=None` (default) draws OS entropy → globally unique. `seed=<str/int>`
  is deterministic and byte-identical for the same seed.
- The same factory instance tracks all issued identity hashes; a hash-only
  ledger (`0600`, contains sha256 prefixes only, never raw ids) enforces the
  same across processes. Re-using a seed or any id value raises `ValueError`.
- `for_proxy()` derives region, timezone, carrier and MCC/MNC from the egress
  IP (ISP→carrier when recognised, else country default).
- Validation-clean on every region in `REGION_TABLE` for both platforms.

### 2.1 Unique per-device fields (must differ across accounts)

| iOS 48.3.0 | Android 48.2.4 | Format |
|---|---|---|
| `device_id` | `device_id` | 19 digits, first non-zero (server returns its own after register) |
| `install_id` = `iid` | `install_id` = `iid` | 19 digits, ≠ `device_id` |
| `openudid` | `openudid` | iOS 40 lowercase hex; Android 16 lowercase hex |
| `cdid` | `cdid` | iOS UUID uppercase; Android UUID lowercase |
| `clientudid` | `clientudid` | same case rule |
| `idfv` | — | UUID uppercase |
| `idfa` | — | UUID uppercase (or explicit zero = ATT denied) |
| — | `google_aid` | UUID lowercase |
| `mssdk.mssdk_id` | `mssdk.mssdk_id` | fresh UUID |
| — | `mssdk_seed` | 8 hex = `pack(">I", last_install_time)` |
| — | `last_install_time` | unique seconds, 1 h – 30 d in the past |
| — | `app_launch_time` (record) | unique, between install and now |
| `hardware_info` randoms | `hardware_info` randoms | RAM/disk avail, battery %, temp, brightness, boot time, local IP |

Session/attestation fields (`device_token`, `dtoken_sign`, `guard_priv_d`,
`token`, `ts_sign`, `ttreq`, `odin_tt`, cookies, `msToken`, `sid_guard`,
`d_ticket`, `cmpl_token`, `ttwid`, `mssdk.f16/f18/f24/f32`, `dynamic_seed`,
`dctoken`, `dc_at`, `record.sign_count/report_count/setting_count/...`) are
**empty/zero** on a fresh profile and are filled only by that device's own
`device_register`/signing flow. `dyn_version` stays `None` until per-device
MSSDK enrollment.

`identity_hashes(dev)` returns `{field: sha256(field:value)[:16]}`;
`find_shared_identities([dev1, dev2, ...])` lists every field shared by more
than one profile. Shared zero IDFA and fresh-derived cookies
(`install_id`, `store-country-code`, `store-idc`, `tt-target-idc`) are not
counted as links.

### 2.2 Geo-consistent fields (derived from country / proxy exit)

| Field | iOS 48.3.0 | Android 48.2.4 |
|---|---|---|
| `region`, `store_country_code` | country code (e.g. `PL`) | same |
| `language`, `locale` | e.g. `pl` / `pl-PL` | `pl` / common params `locale=pl` |
| `timezone_name`, `timezone_offset` | IANA zone from country list + live DST offset; common block `tz_offset` | same; int seconds, `0` allowed (GB winter) |
| `carrier`, `mcc_mnc` | real carrier of that country (PL: Orange 26003 / Play 26006 / T‑Mobile.pl 26002 / Plus 26001; GB 23430/23415/23410/23420; DE 26201/26202/26203; US 310260/310410/311480; ID 51010/51001/51011/51089/51009) | same, sent in common params + register |
| `carrier_region` | country (in register query/header; common block blank for 48.3.0 parity) | country (`carrier_region_v2` = MCC) |
| `sys_region`, `op_region`, `residence`, `current_region` | country | `region` used for all four |
| `pns_region` | `resolve_region(country).pns_region` (`PL|798544|858787`) | headers from `resolve_region(region)` |
| `store_idc` / domains | `no1a` for EU/EEA 48.x, `useast2a` US, `alisg` ID, else region default | same |
| hardware | model from country pool; `hw_model` matches `IPHONE_HARDWARE_SPECS`; res/dpi from `IPHONE_MODELS`; OS from per-model pool | model from country pool ∩ `DEVICE_PROFILES`; brand/hw_model/res/dpi/SoC/ROM from specs; OS from per-model pool; `os_api`/`build_id` from `OS_VERSION_MAP` |
| UA | `TikTok 48.3.0 rv:483034 (iPhone; iOS <ver>; <lang>_<REGION>) Cronet` | `com.zhiliaoapp.musically/480204 (Linux; U; Android <ver>; <lang>_<REGION>; <model>; Build/<build_id>; Cronet/…; tt-ok/…)` |

## 3. Known pitfalls (do not miss)

1. **Never import another account's state as seed.** A saved state contains
   `device_id`/`openudid`/`cdid`/`clientudid`/`google_aid`/`mssdk`/`record`/
   cookies. Use it only for that account. To create a new account use a new
   factory profile.
2. **f24 is validated early** (`device_register` returns `device_id=0` for
   synthetic/invalid f24) and `send_email_code` checks it too. `f16/f18/f32`
   are less strictly validated but still link devices when reused. `f18` on
   iOS 48.3.0 is a platform constant; `f16/f24/f32` are per-session/device.
3. **`record` / X-Argus f15** carries `signCount`, `reportCount`,
   `settingCount`, `actionIncremental`, `appLaunchTime`, `appUsage`. Fresh
   devices must start at zero with a jittered launch time; never copy counters
   from a template/captured session (ties all devices to one session).
4. **`dyn_version` / MSSDK selector**: leave `None` on a fresh seed; the
   placeholder `dynamic_version=4` is not forwarded without a seed. Do not pin
   `k` from a capture.
5. **Device fingerprint vs IP mismatch**: device region/timezone/carrier/MCC
   must equal the proxy exit country. A PL device with KZ MCC, a Warsaw
   timezone on a US proxy, or `store_idc=maliva` on a live EU 48.x flow are
   detectable mismatches. Probe the proxy geo (`for_proxy` /
   `detect_geo_from_proxy`) before creating the profile; keep the same egress
   IP for the whole account lifecycle and use a fresh IP per account.
6. **iOS jailbreak / legacy capture device**: never use `iPhone9,4`, iOS
   `15.8.8`, resolution `1242*2208` or `hw_model=D111AP` for new accounts; keep
   `is_jailbroken=0` (int), no JB/emulator/debug strings in telemetry or UA
   (`audit_device()` checks this). `f23` numeric constants other than `hw_model`
   are still capture-derived — treat with care.
7. **iOS 48.3.0 wire shape**: 28-key `x-common-params-v2` keeps
   `carrier_region`/`mcc_mnc` blank; do not build the device with explicit
   carrier kwargs (factory manages the internal flags). `store-idc` cookie
   appears after register; EU 48.x devices live on `no1a` — set it in the
   factory and preserve it through W103-C round-trips.
8. **Android 48.2.4 wire**: `passport-sdk-version=1`, `support_webview=1`,
   `reg_store_region=<cc lowercase>`, `user_selected_region=0` in common
   params; headers `x-tt-bypass-dp: 1`, `passport-sdk-settings/sign:
   x-tt-token`; `skip_app_id=False`. Fresh prod enroll for 48.2.4 was broken
   in the signer (`get_seed` 13 / empty f24) — a server-side blocker, not a
   reason to clone f24.
   **Register-time fields (W106-A/W106-C):** `/service/2/device_register`
   returns HTTP 200 `{}` (`device_id=0`) if the Android request carries a
   non-empty `rom_version` (e.g. `A546BXXU9CXK1`) or a cookie
   `store-idc=no1a`. `register_device()` now normalizes both on the register
   request (`rom_version=""`, cookie `store-idc=maliva`), retries the SAME
   profile object (never a stripped default `Device`, which used to downgrade
   48.2.4→48.0.4 and cause `send_email_code error_code=6`) and restores
   `rom_version`/`store_idc` after register so enroll/passport keep 48.2.4 and
   `store_idc=no1a`. No manual clearing is needed; `register_wire_issues()`
   reports these fields in pre-flight (`validate_registration_profile` info).
9. **W103-C formats**: `export_session`/`import_session` (json/bundle/env/
   account-export/store) round-trip factory profiles losslessly: identity
   hashes, UA and non-timestamp common params are identical and validation
   stays clean. Exported `account-export`/env files contain secrets by design
   (`0600`, never commit/log).
10. **Multi-account on one device (deliberate strategy, not covered by the
    factory)**: do not rotate device identifiers between accounts on the same
    physical device — that is more suspicious. Instead keep one persisted
    device state, add accounts via the app's in-app account switch/`multi_sids`
    while preserving that device's identity, cookies, MSSDK and record; never
    mix another account's cookie/guard with this device; expect device-level
    bans to propagate to all accounts on that device. For separate zero-device
    accounts always use a fresh factory profile + fresh egress IP.

## 4. Factory API summary

`tiktokflow.core.registration_profile` (re-exported from `tiktokflow` and
`tiktokflow.core`):

- `RegistrationProfileFactory(platform, region, *, seed=None, app_version=None,
  device_type=None, os_version=None, language=None, timezone_name=None,
  carrier=None, mcc_mnc=None, store_idc=None, idfa=None, ledger_path=None)`
  - `.create(**overrides)` → `IOSDevice` (default `48.3.0`) / `Device` (default `48.2.4`)
  - `.create_many(n)` → mutually distinct profiles
  - `for_proxy(platform, proxy, *, timeout=5.0, **kwargs)` → geo-bound factory
- `create_registration_profile(platform, region, *, seed=None, **kwargs)`
- `validate_device_profile(device, *, platform=None, expect_region=None, fresh=True)`
  → `list[AuditIssue]` (`severity`, `code`, `message`)
- `identity_hashes(device)`, `find_shared_identities(devices)`
- Constants: `IOS_REGISTRATION_VERSION="48.3.0"`,
  `ANDROID_REGISTRATION_VERSION="48.2.4"`, `COUNTRY_CARRIERS`,
  `COUNTRY_TIMEZONES`.

Validation covers: all `audit_device()` checks; ID formats/duplicates;
platform, app version/build/version_code/os_api; model↔hw_model↔resolution↔dpi
↔OS; SoC/ROM coherence; region/store/language/locale/timezone+offset (field
and wire); carrier MCC belongs to country; PNS/sys/op/residence/current;
store_idc + domain host; UA format; fresh-state (no session/guard/cookies/
MSSDK tokens, zero record counters, fresh `mssdk_id`, `dyn_version=None`).

## 5. Pre-registration checklist

1. Pick a fresh proxy/egress IP (residential/mobile, country = target) and
   keep it for the whole flow. Never reuse an IP that already registered an
   account.
2. `fac = RegistrationProfileFactory.for_proxy(platform, proxy, ledger_path=...)`
   or `RegistrationProfileFactory(platform, region=..., seed=None)`.
3. `dev = fac.create()`; optionally pin `device_type`/`os_version` from the
   country pool (no legacy models, no out-of-pool OS).
4. `issues = validate_device_profile(dev, expect_region=region)` → must be
   `[]` (no errors; fix warnings before production).
5. Cross-check against any saved states you already have:
   `find_shared_identities([new_dev, *existing_devs]) == {}`.
6. Confirm fresh state: `dev.mssdk.f16_token/f18_token/f24_blob/f32_token == ""`,
   `dev.record.sign_count == 0`, `dev.session_id == ""`, `dev.device_token == ""`.
7. Run `device_register` (factory profile needs no rom_version/store_idc
   workaround: `register_device` applies and restores the register-safe wire
   automatically); then per-device MSSDK/dsign enrollment: verify the
   resulting `f16/f24/f32` and `mssdk_id` are this device's own (decode one
   X-Argus sample; no env-default capture session, no other device's values).
   Save with W103-C bundle/json/env (mode 0600) as that account's exclusive
   state.
8. After signup, persist the whole state losslessly; never copy individual
   identifiers/MSSDK/cookies into a new seed.
