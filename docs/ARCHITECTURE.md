# Adaptive Magic Architecture (`tiktok-private-api`)

**Adaptive Magic** separates protocol mechanics, OS/build fingerprints, regional routing, and session state so no platform or GEO defaults leak across boundaries.

## Layer Overview

```text
tiktokflow/
├── __init__.py          # TikTokAPI() unified factory (android / ios / web / strict_audit)
├── core/
│   ├── constants.py     # Shared mobile constants (TIKTOK_AID, API_BASE, SEARCH_BASE, DEVICE_REGISTER_URL)
│   ├── region.py        # Single source of truth: RegionProfile, REGION_TABLE, DEFAULT_CARRIERS, IDC_BASE_URLS
│   ├── geo.py           # detect_geo_from_proxy(), match_carrier_from_isp() (live IP -> geo + carrier/mcc_mnc)
│   ├── hardware.py      # detect_connected_ios(), detect_connected_android()
│   ├── session.py       # SessionBundle: normalizes dict / JSON / .env / raw cookies -> device (+ guard_priv_d)
│   ├── capabilities.py  # CapabilityMatrix: (PlatformKind, action) -> ExecutionMode
│   ├── audit.py         # audit_device(), audit_web_headers() — zero-leak fingerprint linter
│   ├── media_meta.py    # Pure-Python JPEG EXIF/APP1 & MP4/MOV ISO BMFF metadata inspect/strip/align
│   ├── ratelimit.py     # Token-bucket RateLimiter (OS-agnostic)
│   ├── proto_decode.py  # Response protobuf decoders (OS-agnostic)
│   └── crypto/          # ProtoBuf wire encoder
├── profiles/
│   ├── ios.py           # Versioned IOSBuild profiles (48.2.0 / 482000, 48.0.0 / 480032, 47.9.0, 47.1.0; OS builds incl. iOS 16.7.16 / 20H392)
│   ├── android.py       # Versioned AndroidBuild profiles (48.0.4, 47.4.3, 46.7.3) + build_android_lite_profile (aid=1340 scaffold)
│   └── web.py           # 3 WebProfile variants: desktop, mobile_ios, mobile_android
├── transport/
│   ├── base.py          # MobileTransport (HTTP/2, curl_cffi write bypass, IDC routing, header dedup, optional aid/license_id forwarding)
│   ├── async_base.py    # AsyncMobileTransport
│   └── signer.py        # RemoteSigner, AsyncRemoteSigner (optional aid/license_id on /v1/sign)
├── api/                 # 13 shared transport-agnostic endpoint APIs + async_endpoints.py + live_ws.py (AsyncLiveStreamClient, LiveEvent)
├── ios/                 # Pure iOS: IOSDevice, IOSTransport, IOSClient, AsyncIOSTransport, AsyncIOSClient, dsign.py (/service/2/dsign/)
├── android/             # Pure Android: Device, AndroidTransport, AndroidClient, AsyncAndroid*, register.py, fleet.py + compat shims
└── web/                 # Pure Web: WebClient (desktop / mobile_ios / mobile_android) + scraper.py (no ios/android imports)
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
   - `IOSBuild` pins `app_version`, `build_number`, `oec_cs_sdk_version`, `oec_vc_sdk_version`, `bdturing_sdk_version`, `passport_sdk_version`, `pba_encode`, and TLS `impersonate` (including `48.2.0` / `482000` and `IOS_OS_BUILD_IDS["16.7.16"] = "20H392"`).
   - `AndroidBuild` defaults to standard TikTok (`aid="1233"`). `build_android_lite_profile(...)` provides an opt-in scaffold for TikTok Lite (`aid="1340"`, `com.zhiliaoapp.musically.go`) without bundling unverified build codes or `license_id`; `RemoteSigner.sign` / `AsyncRemoteSigner.sign` and transports forward optional `aid` and `license_id` only when explicitly provided.
   - `WebProfile` isolates `desktop` (Windows Chrome), `mobile_ios` (iPhone Safari, no `sec-ch-ua`), and `mobile_android` (Android Chrome Mobile).

4. **Device Guard Bootstrap, VOD Resilience & Live WebSockets**
   - **iOS `/service/2/dsign/` (`tiktokflow/ios/dsign.py`):** `IOSClient` / `AsyncIOSClient` expose `client.refresh_device_guard()` and opt-in `enroll(include_dsign=True)` to mint `device_token` + `dtoken_sign` via `RemoteSigner` while preserving existing `guard_priv_d` / `ts_sign` credentials (`save_session_env()` keeps `TIKTOK_IOS_GUARD_XTT_TOKEN` and `kTTAccountTokenGuard*` aliases synced).
   - **VOD `30413` multi-node fallback (`UploadAPI` / `AsyncUploadAPI`):** `upload_video` tries all `UploadNodes` / `UploadHosts` / `StoreInfos` from `ApplyUploadInner` (non-`tos-quic-*` hosts first), retries once (`0.25s`) and falls back across clusters on `30413` (`video not found`), strictly validates PUT JSON responses (`_parse_put_object_response`), and forwards `uploadRegion` from `authkey`.
   - **Live WebSocket client (`tiktokflow/api/live_ws.py`):** `AsyncLiveStreamClient` and `LiveEvent` (re-exported from `tiktokflow.api.live`) decode Webcast `PushFrame` / `WebcastResponse` protobuf frames (raw and gzip) using pure Python stdlib; `pip install websockets` is imported lazily only for live connections, and `tiktokflow live-decode` decodes frames offline.

5. **Zero-Leak Auditor (`audit_device`, `audit_web_headers`, `strict_audit=True`)**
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
| `publish_video`, `publish_photo` | `device_bridge` | `device_bridge` | `browser_runtime` | `unsupported` |
| `follow`, `like`, `comment`, `collect` | `device_bridge` | `device_bridge` | `browser_runtime` | `browser_runtime` |
| `profile_edit` | `device_bridge` | `device_bridge` | `browser_runtime` | `unsupported` |
| `register_device` | `pure_http` | `device_bridge` | `unsupported` | `unsupported` |

## 3-Track Roadmap

1. **Android Track**
   - Pure-HTTP reads, `unfollow`, `device_register`, `upload_to_storage` + Frida device bridges for engagement.
   - Remaining: `publish` / `profile_edit` device bridge drivers, full registration pipeline, `AsyncUploadAPI` rewrite.
2. **iOS Track**
   - Native iOS fingerprint (`47.1.0` / `47.9.0`), `alisg` IDC routing, ImageX/VOD upload + photo `create/aweme`.
   - Remaining: confirm zero-shadow `publish_photo` / `publish_video` with matching proxy, formalize `bridge_ios` (Crane + Frida session factory + HID engagement).
3. **Web Track (`desktop`, `mobile_ios`, `mobile_android`)**
   - Unified `WebClient` with 3 isolated browser profiles and cookie/region support.
   - Remaining: Playwright/CDP browser runtime pool for live *trusted* `msToken` (Desktop Studio upload + engagement without phones).
