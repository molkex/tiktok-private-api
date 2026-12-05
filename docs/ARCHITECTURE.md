# Adaptive Magic Architecture (`tiktok-private-api`)

**Adaptive Magic** separates protocol mechanics, OS/build fingerprints, regional routing, and session state so no platform or GEO defaults leak across boundaries.

## Layer Overview

```text
tiktokflow/
├── __init__.py          # TikTokAPI() unified factory (android / ios / web / strict_audit)
├── core/
│   ├── region.py        # Single source of truth: RegionProfile, REGION_TABLE, IDC_BASE_URLS
│   ├── session.py       # SessionBundle: normalizes dict / JSON / .env / raw cookies -> device
│   ├── capabilities.py  # CapabilityMatrix: (PlatformKind, action) -> ExecutionMode
│   └── audit.py         # audit_device(), audit_web_headers() — zero-leak fingerprint linter
├── profiles/
│   ├── ios.py           # Versioned IOSBuild profiles (47.1.0, 47.9.0, 46.7.3) + hardware
│   ├── android.py       # Versioned AndroidBuild profiles (46.7.3)
│   └── web.py           # 3 WebProfile variants: desktop, mobile_ios, mobile_android
├── web/
│   └── client.py        # WebClient for desktop / mobile_ios / mobile_android
├── ios/                 # IOSDevice, IOSTransport, IOSClient (pure iOS fingerprint + IDC routing)
└── android/             # Device, AndroidTransport, AndroidClient, UploadAPI, domain APIs
```

## Core Invariants

1. **Single Source of Truth & Dynamic DST (`tiktokflow/core/region.py`, `tiktokflow/core/geo.py`)**
   - `REGION_TABLE` covers ~49 countries (`language`, `locale`, `accept_language`, `tz_name`, `pns_region`, `default_idc`), and `live_utc_offset_seconds()` computes live DST-aware offsets via stdlib `zoneinfo`.
   - `store-idc` (`alisg`, `maliva`, `useast2a`, `ycru`) maps directly to the regional API base URL via `resolve_idc_base_url()`, and `AndroidTransport._harvest_cookies()` dynamically switches `base_url` and merges fresh `Set-Cookie` / `x-tt-idc` / `x-tt-store-region` updates at runtime.
   - `auto_geo=True` probes the proxy egress IP via `detect_geo_from_proxy()` to adapt fresh devices to any country/timezone (~250 countries) and catches proxy-vs-session GEO mismatches under `strict_audit=True`.
   - Non-US devices never fall back to `America/New_York`, `-14400`, or GeoID `6252001`.

2. **Automatic Session Hydration (`SessionBundle`)**
   - Accepts `{device_id, install_id, cookies}`, flat `Device.to_dict()` JSONs, `.env` files, or raw `Cookie:` strings.
   - Automatically extracts `store-country-code` -> `region` and `store-idc` / `tt-target-idc` -> `store_idc`, then synchronizes timezone, locale, language, PNS GeoID, and regional API host.

3. **Versioned OS Profiles (`tiktokflow/profiles/`)**
   - `IOSBuild` pins `app_version`, `build_number`, `oec_cs_sdk_version`, `oec_vc_sdk_version`, `bdturing_sdk_version`, `passport_sdk_version`, `pba_encode`, and TLS `impersonate`.
   - `WebProfile` isolates `desktop` (Windows Chrome), `mobile_ios` (iPhone Safari, no `sec-ch-ua`), and `mobile_android` (Android Chrome Mobile).

4. **Zero-Leak Auditor (`audit_device`, `audit_web_headers`, `strict_audit=True`)**
   - Verifies iOS never leaks `android`, `linux`, `Build/UE1A`, or `googleplay`.
   - Verifies Android never leaks `iphone`, `ios`, or `App Store`.
   - Verifies non-US sessions never leak `6252001`, `America/New_York`, `-14400`, or wrong IDC hosts.
   - Verifies Web never leaks mobile headers (`x-ss-dp`, `x-argus`, `x-gorgon`, `x-ladon`).

## Capability Matrix (`CapabilityMatrix`)

| Action | Android | iOS | Web Desktop | Web Mobile (iOS/Android) |
|---|---|---|---|---|
| `feed`, `profile`, `search` | `pure_http` | `pure_http` | `pure_http` | `pure_http` |
| `unfollow` | `pure_http` | `pure_http` | `browser_runtime` | `browser_runtime` |
| `upload_storage` | `pure_http` | `pure_http` | `browser_runtime` | `unsupported` |
| `publish_video`, `publish_photo` | `device_bridge` | `pure_http` *(verify live)* | `browser_runtime` | `unsupported` |
| `follow`, `like`, `comment`, `collect` | `device_bridge` | `device_bridge` | `browser_runtime` | `browser_runtime` |
| `profile_edit` | `device_bridge` | `device_bridge` | `browser_runtime` | `unsupported` |
| `register_device` | `pure_http` | `device_bridge` | `unsupported` | `unsupported` |

## 3-Track Roadmap

1. **Android Track**
   - Pure-HTTP reads, `unfollow`, `device_register`, `upload_to_storage` + Frida device bridges for engagement.
   - Remaining: `publish` / `profile_edit` device bridge drivers, full registration pipeline, `AsyncUploadAPI` rewrite.
2. **iOS Track**
   - Native iOS fingerprint (`47.1.0` / `47.9.0`), `alisg` IDC routing, ImageX/VOD upload + `create/photo`.
   - Remaining: confirm zero-shadow `publish_photo` / `publish_video` with matching proxy, formalize `bridge_ios` (Crane + Frida session factory + HID engagement).
3. **Web Track (`desktop`, `mobile_ios`, `mobile_android`)**
   - Unified `WebClient` with 3 isolated browser profiles and cookie/region support.
   - Remaining: Playwright/CDP browser runtime pool for live *trusted* `msToken` (Desktop Studio upload + engagement without phones).
