# iOS zero-device / jailbreak / emulator / debug audit (W100-B)

Date: 2026-12-26. Scope: `public-sdk` zero-device iOS profile + `private-core` X-Argus signer
defaults and `tools/ios_spoof/jb_hide.m`. Redacted: no tokens, cookies, device ids, keys or UDIDs
are reproduced here. No device/Frida runs were performed.

## 1. TL;DR

- The zero-device iOS **protocol/telemetry builder has no jailbreak, emulator or debugger field**:
  no UDID/ECID/serial/sandbox/boot-args/storage paths and no `sysctl` probe results are sent.
- One real wire-type defect was found and fixed: `/service/2/device_register/` sent
  `"is_jailbroken": false` / `"is_upgrade_user": false` (JSON booleans), while the genuine AppLog
  capture emits integer flags `0` (`header[is_jailbroken]=0`, `header[is_upgrade_user]=0`).
  Bool-vs-int mixing on AppLog header keys is an avoidable fingerprint mismatch.
- Zero-device defaults already exclude the capture-legacy jailbroken iPhone 7+ profile
  (`iPhone9,4` / iOS `15.8.8`); this is now documented and guarded by `audit_device()`.
- The remaining jailbreak risk is **not a field name** but **default values captured on the
  jailbroken, device-flagged iPhone 7+** and reused by the private signer for every zero-device
  iOS 48.3 request: `X-Argus f23` fallback `D111AP` + fixed `f2/f4/f5`, and static
  `f16/f18/f24/f32` session tokens. These live in `private-core` and are listed in §5 for a
  follow-up (not changed here).
- On-device `jb_hide.m` covered the known Dopamine/preboot/`sysctl`/`getenv` vectors but had gaps
  (`open/openat` defined but not hooked, `KERN_PROC_ALL` did not clear `P_TRACED`, no
  `sysctlbyname`/`kern.bootargs`, short DYLD list, IPv4-only frida port block, no dyld header/slide
  hiding). A safe patch is in `/private/tmp/w100b/jb_hide.m.patch`; it is not a complete stealth
  guarantee (see §6).

## 2. What actually goes on the wire (zero-device iOS)

### 2.1 `/service/2/device_register/`

- **JSON body `header`** (`tiktokflow/ios/register.py::_build_ios_register_payload`): `region`,
  `access`, `os_version`, `device_model`, `app_name`, `vendor_id` (= IDFV), `carrier`, `scene`,
  `sdk_version`, `custom` (`client_first_activation_time`, `build_number`, `is_pad`, `user_mode`,
  `app_region`, `filter_warn`, `priority_region`, `app_language`, `is_kids_mode`, `app_locale`,
  `user_period`, `web_ua`), `model_display_name`, `display_name`, `device_token`, `channel`,
  `app_region`, `auth_status`, `user_agent`, `idfa`, `os`, `tz_name`, `tz_offset`, `app_language`,
  `carrier_region`, `is_upgrade_user`, `mcc_mnc`, `aid`, `package`, `is_jailbroken`, `language`,
  `cdid`, `app_version`, `resolution`, `timezone`.
  - Device/JB-relevant keys: `device_model` / `model_display_name` (Apple identifier like
    `iPhone15,2`), `os_version` (17.6/18.0/18.1), `resolution`, `carrier`/`carrier_region`/`mcc_mnc`,
    `locale`/`tz_name`/`tz_offset`, vendor/ad IDs. No UDID, ECID, serial, sandbox state, boot-args,
    jailbreak path, `system_info` or `hardware_info` blob is sent.
  - `is_jailbroken` and `is_upgrade_user` are now integer `0` (was `false`).
- **Query** (`_build_ios_register_query`): `tt_data`, `aid`, `trigger_from`, `is_activated`,
  `version_code`, `language`, `app_name`, `app_version`, `op_region`, `carrier_region`,
  `residence`, `channel`, `mcc_mnc`, `tz_offset`, `device_id`, `sys_region`, `locale`,
  `screen_width`, `openudid`, `cdid`, `os_api`, `idfv`, `ac`, `os_version`, `app_language`,
  `tz_name`, `current_region`, `device_platform=iphone`, `build_number`, `device_type`, `idfa`,
  `cronet_version`, `ttnet_version`, `use_store_region_cookie`. No JB/emulator key.
- **Headers** (`_build_ios_register_headers`): `aid`, `sdk-version`, `content-type`,
  `user-agent`, `tt-request-time`, `passport-sdk-version`, `x-tt-dm-status`, `accept`,
  `x-tt-request-tag`, `x-tt-app-init-region`, `x-ss-dp`, `accept-encoding`, `x-ss-stub` plus
  signer headers (`x-argus`, `x-gorgon`, `x-ladon`, `x-khronos`). UA is the iOS Cronet form
  (`TikTok <ver> rv:<build> (iPhone; iOS <ver>; <lang>_<REGION>) Cronet`).
- **Signer extras** (`_register_sign_extras`): `hw_model`, `mssdk` state, `record` counters,
  `sign_count`, `mode=register`. Only `hw_model` reaches X-Argus `f23.1`; `mssdk`/`record` feed
  session/attestation fields.

### 2.2 X-Argus protobuf `f1..f36` (iOS 48.x, from `private-core/tiktokflow/signing/common/protobuf.py`)

| Field | Content | Device/JB relevance |
|---|---|---|
| f1/f2/f4/f6 | magic, version, aid `1233`, license id | platform constants |
| f3 | affine random word (48.3) | per-request |
| f5 | device_id | account/device link |
| f7/f8/f9/f10/f11 | app_version, SDK `v05.03.05-ov-iOS`, 48.x constants, 8-byte flags | platform profile |
| f12/f17 | `2 * unix_ts` | per-request |
| f13/f14 | SM3 digests of decoded body / query + `x-common-params-v2` | request binding |
| **f15** | record: `1=sign counter, 2=reports, 5=success, 6=actions, 7=2*launch_ts, 8=usage` | session activity; defaults tie all fresh devices to one captured session |
| **f16** | 25B MSSDK token | **static default from W71/W72 jailbroken iPhone 7+ session** |
| **f18** | 16B session id | **same static default** |
| f19 | 32B random nonce | per-request |
| f20/f21/f25/f28/f29/f30/f33 | mode/session constants (`"0"`, 738, 10, 1206, 540176, 6, 4) | session state; 540176 from capture session |
| **f23** | `{1=hw_model, 2=69654, 3=channel, 4=6389760, 5=31473680}` | **hw_model is Apple hardware code; fallback and f2/f4/f5 from jailbroken iPhone 7+ capture (`D111AP`)** |
| **f24** | 132B MSSDK blob | **static default from W71/W72 capture** |
| f26 | repeated tags: code default `(8, tag-8 nonce), (2016, 18B)`; live captures showed session tag `12` (W71/W72) and `4` (W83 publish) | session tag; code default 8 differs from both observed sessions |
| f27 | `2*launch_ts + 6` | session state |
| f31/f34/f35/f36 | 64/32-bit native bitfields | generated masks + random; no JB bits observed |
| **f32** | 27/28B MSSDK token | **static default from W71/W72 capture** |

No f-field is a jailbreak flag. JB evidence on a real device would arrive out-of-band in the app's
device-integrity/attestation report (`mssdk` / `ri/report`), which pure-HTTP does not produce.
The pure-HTTP risk is value reuse/consistency, not a literal `jailbroken` field.

### 2.3 `x-common-params-v2` (iOS 48.3, 28 keys, wire order)

`residence, device_id, os_version, iid, app_name, locale, sys_region, channel, op_region, os_api,
device_platform, tz_offset, app_language, carrier_region, build_number, aid, mcc_mnc, uoo,
content_language, current_region, app_version, ac, language, version_code, account_region,
screen_width, device_type, tz_name`. No JB/emulator/debug key; device identifiers are the same
Apple-like values as above (no openudid/cdid/idfv/idfa in this header, matching live 48.3.0).

### 2.4 Login / publish / dsign

- Passport login/register bodies reuse `common_params`/`common_params_v2`; no JB field.
- `POST /service/2/dsign/` JSON includes `model`, `properties_version=ios-1.0`,
  `device_properties` (SHA-256 of model/disk mount/disk size/resolution/memory size), `clientudid`,
  `idfa`. Hashes only; no paths, no JB strings.
- `create/aweme` form body carries device/app/region/editor fields; no JB key. Upload metadata is
  media metadata, not device integrity.
- Hosted `/v1/mssdk/build` is explicitly refused for iOS devices (`api/mssdk.py`), so the Android
  MSSDK builder/device snapshot is not sent to iOS hosts.

### 2.5 `IOSDevice` / `build_ios_telemetry` defaults

Default models are `iPhone16,2, iPhone15,3, iPhone15,2, iPhone14,5`; default OS versions are
`18.1, 17.6, 18.0`. All have hardware specs (`hw_model`, chipset, CPU, RAM/storage, display, dpi,
logical size) and `system_info`: `os_name=iOS`, `bootloader=iBoot`, `cpu_abi=arm64e`, iOS build id
map (`22A3354/22B83/21G80/21F90/20H392/19H390`), `coreml=1`. No Android/Linux/emulator markers.
Locale/timezone/carrier/mcc come from `core/region.py` and are region-consistent under
`audit_device()`.

Known non-JB consistency caveats (not changed): `IPHONE_MODELS` has 11 models without
`IPHONE_HARDWARE_SPECS` entries (e.g. `iPhone10,3`, `iPhone12,1`); those fall back to the
`iPhone15,2` hardware spec (`D73AP`), which mismatches the model identifier if selected explicitly.
Zero-device random defaults never hit this. `SystemProfile.rom_compile_utc` is a fixed 2023
timestamp for every OS version. These are spoof-consistency issues, not JB leaks.

## 3. Fixes applied (public-sdk worktree)

- `tiktokflow/ios/register.py`: `is_jailbroken: 0`, `is_upgrade_user: 0` (integer AppLog flags).
- `tiktokflow/core/audit.py`: `audit_device()` now fails on iOS jailbreak markers
  (`ios_jailbreak_leak`), emulator/simulator markers (`ios_emulator_leak`), debug markers
  (`ios_debug_leak`), non-Apple `device_type` (`ios_device_model_invalid`), non-iOS
  `system_info.os_name` (`ios_os_name_invalid`), and warns when `hardware_info.hw_model` is empty
  (`ios_hw_model_missing`, because X-Argus f23 would fall back to the capture default).
- `tiktokflow/profiles/ios.py`: documented `iPhone9,4` as capture-legacy from the jailbroken
  iPhone 7+ and excluded it / iOS 15.8.8 from zero-device defaults.
- `tests/test_ios_jailbreak_audit.py`: regression coverage for register flag types, marker-free
  register payload/query/headers/sign extras, clean common params/headers, audit false positives
  and detections.
- This document.

## 4. `jb_hide.m` (on-device) audit and patch

Covered before patch: stat/stat64/lstat/lstat64/access/faccessat/fopen/opendir/realpath/
statfs/statfs64 → ENOENT for Dopamine/`/var/jb`/Cydia/Sileo/Substrate/ElleKit/Frida/`/bin/sh`/
sshd/etc.; `sysctl` P_TRACED clear for `KERN_PROC_PID`, process-name renaming for `KERN_PROC_ALL`;
`getenv` for `DYLD_INSERT_LIBRARIES`/`DYLD_IMAGE_SUFFIX`; `ptrace(PT_DENY_ATTACH)`; `getppid`→1;
`connect` block for IPv4 Frida/SSH ports; `_dyld_get_image_name`; `canOpenURL` scheme hiding;
VPN interface/proxy `__SCOPED__` hiding; locale/timezone/carrier/storefront/IDFV spoofs.

Gaps found and patched (patch file `/private/tmp/w100b/jb_hide.m.patch`, syntax-checked with
`clang -fsyntax-only`; **not compiled/installed**):

- `hook_open` existed but was never installed; added `open`, `open$UNIX2003`, `openat`,
  `openat$UNIX2003`, `fstatat`, `fstatat$INODE64`, `realpath`, `stat$INODE64`/`lstat$INODE64`/
  `statfs$INODE64`.
- `sysctl(KERN_PROC_ALL)` renamed processes but did not clear `P_TRACED` for all entries; added a
  shared kinfo scrubber used by `KERN_PROC_ALL` and `KERN_PROC_PID`, plus `sysctlbyname`
  (`kern.proc.all`, `kern.proc.pid`).
- Added `sysctlbyname("kern.bootargs")` neutralization (rootless boot-args can reveal `amfi`/`-v`).
- Expanded `getenv` DYLD list (LIBRARY_PATH/FRAMEWORK_PATH/FALLBACK/PRINT/SHARED_REGION/ROOT_PATH/etc.).
- `connect`: added IPv6 `::1` loopback and ports 27043/27053/44.
- Added `_dyld_get_image_header` / `_dyld_get_image_vmaddr_slide` hiding alongside image name.
- Expanded path needles (jailbreak/jbroot/libroot/libjailbreak/ellekit/newterm/openssh/ldid/
  checkra1n/palera1n/unc0ver/trollstore/eksafemode/etc.) and URL schemes (havoc/lenza/installer/
  newterm/procursus/frida/objection).
- Hook table grown 48→64.

Residual gaps (not patched, documented for on-device):

- System-proxy detection: `CFNetworkCopySystemProxySettings` only strips VPN `__SCOPED__` utun
  entries; top-level `HTTPEnable/HTTPProxy/HTTPSProxy` from `scutil` remain visible. Do **not**
  blindly clear them on the farm because TikTok may read this API for its own proxy routing
  (W83 relay depends on the system proxy); test with tunnel/VPN instead.
- `proc_pidinfo`/`proc_bsdinfo` flags, `sandbox_check`, `LSApplicationWorkspace` app listing,
  `dladdr`/`dl_iterate_phdr`/loaded-image enumeration via `dyld_all_image_infos`, Objective-C
  runtime class/method inspection, and kernel/file-system artifacts not in the path list are not
  covered.
- In-process Frida gadgets/agents and custom-signed binaries still change dyld/TLS/code-signing
  state that file hooks cannot hide; and `jb_hide.dylib` itself is injected by ElleKit, which
  leaves jailbreak process state if TikTok inspects lower-level ports beyond the hooks.
- `jb_hide.json` and the dylib remain under `/var/jb/...`; if TikTok reads raw files via an
  un-hooked syscall (`__open`, `openbyid`, `getattrlist`, `statx`-style) the path hooks are bypassed.
- The on-device install path (`ios_provision.py` / `tt_inst` / `/var/mobile/Media/...`) itself lives
  outside TikTok's sandbox, but a decompiled/re-signed IPA or plain `tt_inst` install changes the
  code-signing team/bundle environment; prefer stock App Store install when possible.

## 5. Recommendations for the private signer (zero-device)

1. **Do not reuse capture-session tokens as global defaults.** `IOS_483_DEFAULT_F16_TOKEN`,
   `F18`, `F24`, `F32` (and `f29=540176`, `f26` session tag, `f23 f2/f4/f5`) are copied from
   W71/W72 tokens captured on the jailbroken iPhone 7+ (and `IOS_483_DEFAULT_HW_MODEL="D111AP"` is
   that iPhone 7 Plus). Every zero-device 48.3 request with empty mssdk state signs with the same
   session values → all devices are linkable to one jailbroken capture session. Source fresh
   per-device values from dsign/`ri/report`/mssdk responses or rotate/omit session fields.
2. **Make `f23` consistent with the actual model.** Public-sdk now always sends `hw_model` for
   `IOSDevice` (`hardware_info.hw_model`), so f23.1 matches `iPhone15,2 → D73AP` etc. But
   f23.2/f23.4/f23.5 are still the iPhone 7 Plus capture constants (`69654 / 6389760 / 31473680`)
   for every model, and an empty `hw_model` still falls back to `D111AP`. Capture at least one
   genuine non-jailbroken iPhone on a current model/OS to validate per-model f23 values before
   using them as defaults.
3. **Capture a genuine non-jailbroken iPhone baseline.** All available raw/decoded Argus captures
   (W62, W66, W69–W83, `frida/captures/ios_device_register_body.txt`, exported session) are from
   the same jailbroken iPhone 7+ (some with `jb_hide`/Frida/safe-mode history). There is no
   clean-device raw capture in either repo, so the comparison "genuine non-JB vs our iPhone" is
   currently not possible byte-for-byte; at minimum record one clean-device register + 48.3
   signed request (redacted) as the reference.
4. **Keep zero-device profiles off the flagged device profile**: do not use `iPhone9,4` /
   iOS `15.8.8` / resolution `1242*2208` (the capture device) for new zero-device signups, and
   avoid importing that phone's exported JSON (`extra_info`, `device_properties`) into fresh
   accounts. `audit_device()` now flags non-Apple/invalid models and marker leaks.
