# Changelog

All notable changes to `tiktok-private-api` are documented in this file.

## [0.9.14] - 2026-12-27

### Added
- **`WebClient` / `AsyncWebClient` comment diagnostics & session-aware reads (`web/client.py`, `web/async_client.py`):** `publish_comment()` now annotates responses with `persisted: bool`, `comment_id: str | None`, and safe gate/captcha diagnostics (`log_id`, `ticket_guard_result`, `orcas_res`, challenge classification) instead of silently succeeding on empty HTTP 200 write-gate drops; `comments()` and `comment_replies()` gain opt-in `use_session: bool = False` for cookie/signer reads.

### Fixed
- **`AsyncUserAPI` write-signing parity (`api/async_endpoints.py`):** `_commit_user()` (`set_nickname`, `set_signature`, `set_unique_id`) and `upload_avatar()` now pass `write=True` matching sync `UserAPI` (required by `examples/bulk_profile_edit.py` on iOS `48.3.0`). **Live-verified** on prod (`AsyncIOSClient.user.set_signature()` → `status_code=0`).

## [0.9.13] - 2026-12-27

### Added
- **Camera creation preset & MP4 metadata probing (`api/upload.py`, `api/async_endpoints.py`):** added first-class `creation_source="camera"` (`"shoot"` / `"gallery"` / `"upload"`) for `upload_video`, `upload_photo`, and `LivePhotoSlide` (`original=1`, `beautify_used=1`, `all_creation_used_functions="beautify_used"`, `now_media_type="photo"|"video"`, `countdown_list="[0]"`, configurable `include_imagex_context` and `is_pgc`); added pure-Python ISO BMFF `probe_video_metadata()` parsing real `width`/`height` (including 90°/270° rotation) and `file_fps` from `tkhd`/`mdhd`/`stts`. **Live-verified** against prod on iOS `48.3.0` (`create/photo` and 24 fps `create/aweme`, both `status_code=0`).
- **Lossless 6-format session exchange & CLI (`core/session_exchange.py`, `core/session.py`, `core/fleet.py`, `cli.py`, `ios/device.py`, `android/device.py`):** `SessionBundle` now captures full signing state (`mssdk` `f16`/`f18`/`f24`/`f32`/version/`dyn_version`, `record`, `domain_selection`, hardware/system/network profiles, `extra_info`, `device_state`). Added `export_session`, `import_session`, `save_session`, `load_session`, `export_account_export`, `import_account_export`, `export_accounts`, `import_accounts`, `save_accounts`, `load_accounts`, and redacted `session_summary` covering `json` (flat device), `bundle` (`tiktokflow.session/1`), `env` (`TIKTOK_IOS_*`/`TIKTOK_ANDROID_*` with synced aliases), `account-export` (`lc-account-export/1`), `store` (`JsonAccountStore`-compatible), and partial `cookies`. Added CLI `tiktokflow session export|import|convert|info` with atomic `0600` writes. Documented in `docs/SESSION_FORMATS.md` and `examples/session_formats.py`.
- **`RegistrationProfileFactory` & device hygiene (`core/registration_profile.py`, `core/audit.py`):** added `RegistrationProfileFactory` (including `for_proxy(...)`), `create_registration_profile()`, `validate_device_profile()`, `identity_hashes()`, `find_shared_identities()`, and a hash-only `0600` ledger to generate unique per-device iOS `48.3.0` and Android `48.2.4` profiles aligned to country/proxy geo with empty fresh session/MSSDK state. Documented in `docs/REGISTRATION_DEVICE_POLICY.md`.
- **Registration IP / egress policy helpers (`core/network_policy.py`):** added `probe_egress()`, `validate_registration_profile()`, `align_device_to_egress()`, `ProxyPool` (hash-only `0600` ledger, single account per egress IP hash, cooldown), and redaction helpers (`mask_ip`, `mask_proxy_url`, `proxy_fingerprint`, `ip_hash`). Documented in `docs/REGISTRATION_IP_POLICY.md` and `examples/registration_ip_policy.py`.
- **Android `48.2.4` phone signup flow (`api/registration.py`, `api/passport.py`, `api/async_endpoints.py`):** added `register_phone_account_48()` (`send_sms_code(scene="register")` -> wait for SMS code -> `mobile_register()` -> optional suspension probe) with Android `48.2.4` passport wire headers/params parity.
- **iOS `48.3.0` mobile-only registration endpoints (`api/passport.py`, `api/async_endpoints.py`, `ios/client.py`):** added `send_sms_code()` `48.3.0` parity (`reg_store_region`, `user_selected_region`, `auto_captcha`) plus sync and async `check_mobile_code48()` and `sms_login_continue()`.
- **Core dependency (`pyproject.toml`):** added `cryptography>=42` for the Android `/service/2/dsign/` P-256 guard keypair (`tiktokflow.android.dsign`).
- **HeroSMS email activation mailbox (`core/mailbox.py`, re-exported from `tiktokflow.core`):** `HeroSmsMailbox` talks to the HeroSMS Email API (`HERO_SMS_API_KEY` / `api_key=`), extracts 6-digit verification codes even when TikTok splits digits across styled `<span>` elements, masks emails/codes in logs, tracks status/cost/retries, reuses an existing activation via `activation_id=...`, and refuses accidental purchases with `purchase=False`. Constructing it without `activation_id` buys an email activation and charges the HeroSMS balance.
- **Android `48.2.4` build profile (`profiles/android.py`, `api/mssdk.py`):** added `ANDROID_BUILDS["48.2.4"]` (`version_code="480204"`, `manifest_version_code="2024802040"`, MSSDK `v05.03.05-alpha.2-ov-android`, `passport_sdk_version="1"`, bdturing `2.4.4`, Cronet/TTNet/QUIC versions) and an SDK-version resolver that selects MSSDK `05.03.05` (`MSSDK_VERSION_CODE_482="84084000"`) for app versions `>= 48.2` / MSSDK `05.03.05`.
- **Android pure-HTTP dsign device-guard bootstrap (`android/dsign.py`, `AndroidClient` / `AsyncAndroidClient`):** `refresh_device_guard()` and `enroll(include_dsign=True)` populate `device_token` / `dtoken_sign` / `guard_priv_d` via `POST /service/2/dsign/` while preserving existing guard credentials; EU/EEA devices default to the `no1a` EU IDC with `log16-normal-no1a.tiktokv.eu` applog/register and `mssdk16-normal-no1a.tiktokv.eu` hosts (`core/region.py`, `android/register.py::resolve_register_url`, `android/device.py`).
- **Phone-bind flow for the 2100 phone gate (`api/passport.py`, `api/async_endpoints.py`, `api/registration.py`):** `send_phone_bind_code()` (`type=42`), `conditional_bind_login()`, `bind_mobile()`, `bind_phone_conditional()`, `PhoneBindResult`, and `RegistrationResult.phone_gate` / `phone_verified` / `suspended` / `suspension`. Implemented from live/decompiled 48.x flow; live status: Android `48.2.4` zero-device email signup succeeded, while iOS `48.3.0` email-only signup is still risk-banned (`status_code=9`) and iOS does not return the `2100` phone gate (account suspends in ~4–5 s).
- **Account suspension / standing toolkit (`core/account_standing.py`, `errors.AccountSuspendedError`, `api/user.py`):** `AccountSuspendedError` (subclass of `AuthError` + `InvalidRequest`, `code="9"`, carries `status_msg`/`log_id`), `is_suspended_response`, `suspended_info`, `raise_if_suspended`, `parse_account_status`, `parse_ban_detail`, `summarize_suspension`; `UserAPI.account_status()` now sends a signed (`full_sign=True`) request, new `UserAPI.ban_detail()` and `UserAPI.suspension_status()` / async equivalents; registration runs a read-only post-signup probe (`check_suspension=True`) and classifies `status_code=9` as `error_class="account_suspended"`. Documented in `docs/ACCOUNT_SUSPENSION.md`.
- **`dyn_version` / `k` selector propagation (`api/mssdk.py`, `transport/signer.py`, `android/device.py`, `ios/device.py`, `core/telemetry.py`):** `MSSDKState.dyn_version` (int `1..8`) is parsed from the MSSDK seed response (`dyn_version`/`dynamic_version`/`version`); `RemoteSigner.sign(..., dyn_version=...)` / `AsyncRemoteSigner.sign(..., k=...)` validate and forward `argus_proto.dyn_version` to the signing server.
- **iOS jailbreak / emulator audit (`core/audit.py`, `docs/IOS_JAILBREAK_AUDIT.md`):** `audit_device()` flags `ios_jailbreak_leak`, `ios_emulator_leak`, `ios_debug_leak`, invalid Apple model identifiers, non-iOS `system_info.os_name`, and warns on empty `hardware_info.hw_model`; `/service/2/device_register/` now sends integer `is_jailbroken: 0` / `is_upgrade_user: 0` AppLog flags; `iPhone9,4` / iOS `15.8.8` documented as capture-legacy and excluded from zero-device defaults.
- **iOS `48.3.0` passport AccountSDK parity (`api/passport.py`, `api/async_endpoints.py`):** sends the AccountSDK/passport query params (`support_webview`, `multi_login`, `from_accountsdk`, `app_id`, `ssmix`, `install_id`, `resolution`) and headers (`passport-sdk-settings`, `passport-sdk-sign`, `passport-sdk-serializer`, `x-ss-dp`, `x-bd-kmsv`, `x-tt-store-region(-src)`, `x-tt-trace-id`), keeps iOS device-guard headers on generic passport calls, and `verify_age()` now sends `POST` with an empty body (`is_guest=false`, `birthday_confidence=0`).

### Fixed
- **Upload video `tracking_events` override (`api/upload.py`, `api/async_endpoints.py`):** `apply_creation_source_overrides()` now updates `content_source` in place on video-shaped `tracking_events` without injecting `record_result` or dropping `music_id`/`prop_selected_from`/`last_group_id`. **Live-verified** on iOS `48.3.0`.
- **iOS `from_session` original device & `store_idc` preservation (`ios/device.py`, `core/session.py`, `core/fleet.py`):** `import_cookies()` and `from_session()` no longer reset `store_idc` (including mixed-case `US-EastRed` → `us-eastred` → `api16-normal-useastred.tiktokv.eu`) back to `maliva`, and preserve original `device_id`, `install_id`, `app_version`, `build_number`, and `os_version` when `build=` is omitted. **Live-verified** on an imported DE/`us-eastred` iOS `48.3.0` session (`profile_self` `status_code=0`).
- **Android `48.2.4` `register_device` reliability (`android/register.py`, `core/registration_profile.py`, `core/network_policy.py`):** added `prepare_for_register()`, `restore_after_register()`, `register_wire_issues()`, `RegisterWireSnapshot`, and `REGISTER_WIRE_IDC`; `register_device()` now normalizes `rom_version` (`""`) and cookie `store-idc` (`maliva`) for `/service/2/device_register`, restores both afterward for enroll/passport, and retries using the exact same profile object instead of downgrading to a default `Device`.
- **MSSDK `get_seed` dynamic tag parsing (`api/mssdk.py`):** derives `dyn_version` (`k` in `1..8`) from the `get_seed` plaintext field-2 `tag/2` byte (with legacy varint fallback), fixing fresh Android `48.2.4` `send_email_code` error `6` when the seed tag differs from default `8`.
- **Android `48.2.4` passport/phone wire parity (`api/passport.py`, `api/async_endpoints.py`, `android/device.py`):** sends Android `48.2.4` passport headers/params (`skip_app_id=False`, `passport-sdk-version`, `x-tt-bypass-dp`, `reg_store_region`, `user_selected_region`), falls back to the region profile carrier when a region is absent from `CARRIER_PROFILES`, and preserves `timezone_offset=0` (e.g. `Europe/London` winter) instead of treating it as unset.
- **Session round-trip & timezone audit (`core/session.py`, `core/audit.py`):** `SessionBundle.apply_to()` restores explicit `store_idc` (e.g. `no1a` for EU `48.x` devices) after applying region defaults; `audit_device()` narrows `us_timezone_leak` to US IANA zones (or blank zone with `-14400`).
- **EU regional passport host & signup headers (`api/passport.py`, `core/region.py`, `transport/base.py`, `transport/async_base.py`):** `_passport_base_for()` routes EU/EEA devices (and `no1a`/`eu-ttp` IDC) to `https://api16-normal-no1a.tiktokv.eu`; empty-body responses keep `_http_status` / `_headers`; `send_email_code()` keeps `aid` on iOS `48.3`; `x-tt-token` is captured from response headers into `device.token` so authenticated calls no longer look logged-out.
- **Signup flow parity (`api/passport.py`, `api/registration.py`):** `email_code_login()` XOR-mixes both `email` and `code` when `mix_mode=1`; `record_consent()` sends the real consent payload (`records` JSON with flow/coll_point_id/entity_key/status + `sdk_version="2.7.4.4"` + `sdk_name=pns_consent_sdk`) as gzip form body with `x-ss-stub=MD5(plaintext)`; `send_email_code()` / `register_verify_login()` forward `reg_store_region` / `user_selected_region`; normal signup branch `1011` + `email_code_key` is no longer treated as fatal; iOS `48.3` enrollment enables dsign (`include_dsign=True`).
- **Android X-Argus `hw_model` (`transport/base.py`, `transport/async_base.py`):** Android sends `Build.MODEL` (`device_type`, e.g. `Pixel 4` / `SM-A546B`) as signer `hw_model` (f23.1) instead of the SoC codename; iOS keeps its hardware identifier.
- **Async consent constant reuse (`api/async_endpoints.py`):** `AsyncPassportAPI.record_consent()` now defaults to the shared `CONSENT_SDK_VERSION` constant instead of repeating the version literal, keeping the release-hygiene IPv4 scan clean.

## [0.9.12] - 2026-12-26

### Added
- **Pure-HTTP Live room discovery (`api/live_ws.py`, re-exported in `api/live.py`):** added `WebLiveRoom`, `parse_web_room`, `parse_web_feed`, `discover_web_rooms`, and `async_discover_web_rooms` backed by `https://webcast.tiktok.com/webcast/feed/` — no browser, cookies, or signing required. **Live-verified** via GB/PL proxy (9–13 live rooms with `room_id`, `unique_id`, and FLV/RTMP pull URLs).

### Fixed
- **DMAPI / AsyncDMAPI live inbox (`api/dm.py`, `api/async_endpoints.py`):** switched `conversations()`, `unread_count()`, `stranger_conversations()`, `conversation_detail()`, and `messages()` from legacy `GET` calls (`200001`) to `POST` ByteDance IM `Request` protobuf envelopes (`cmd=203`, `cmd=1001`, `cmd=608`, `cmd=301`). All five read-only DM inbox methods are **live-verified `HTTP 200 / status_code=0 OK`** against prod + PL proxy (sync & async).

## [0.9.11] - 2026-12-26

### Added
- **Live WebSocket client (`api/live_ws.py`):** `AsyncLiveStreamClient` now supports `proxy`, `cookies`, `headers` forwarding (`additional_headers`/`extra_headers` + `proxy=` on `websockets>=14`), `encode_enter_room_frame(...)`, and opt-in `send_enter_room=True` / `enter_room_frame=` on connect and reconnect. Live-verified against `webcast-ws.tiktok.com` via residential GB proxy (20 live `chat`/`like`/`member`/`viewer_count` events without custom wrappers).
- **Docs & example:** updated `README.md` and `STATUS.md` for `v0.9.10+` and added runnable `examples/ios_publish_and_idv.py` with `--dry-run`.

### Fixed
- **DMAPI / IM protobuf status parsing (`core/proto_decode.py`, `transport/base.py`, `api/dm.py`, `api/async_endpoints.py`):** IM protobuf responses carrying server status in field 3 / message in field 4 / log_id in field 7 (e.g. `200001`) are no longer masked as `status_code=0`, and protobuf responses now preserve `_http_status`, scrubbed `_headers`, and `log_id`. Live-verified against prod + PL proxy.
- **iOS session & IDC routing (`core/region.py`, `core/session.py`, `ios/device.py`):** hyphenated `store_idc` values such as `us-eastred` now resolve to `https://api16-normal-useastred.tiktokv.eu` in `IDC_BASE_URLS` / `resolve_idc_base_url` / `resolve_domain_selection`; `unwrap_ts_sign()` automatically unwraps JSON-wrapped `ts_sign` exports in `IOSDevice.from_dict`, `SessionBundle`, and `load_session_env`; added `PNSRegionHeader` alias for `pns_region`. Live-verified on an imported DE/useastred iOS session (`profile_self` `status_code=0`).

## [0.9.10] - 2026-12-26

### Added
- **iOS `48.3.0` Passport IDV completion flow (`api/passport.py`, `api/async_endpoints.py`):** `idv_factors()` / `idv_factor()` helpers, `build_idv_authenticate_payload()` (send/verify code, password, PIN, TOTP, questions, OAuth, extra params), `PassportAPI.idv_authenticate()` / `AsyncPassportAPI.idv_authenticate()` (`POST /passport/aaas/authenticate/`), and parameterizable `replay_login()` after `need_replay`. Sync + async with mocked tests.

## [0.9.9] - 2026-12-26

### Added
- **iOS `upload_photo(..., gzip_body=True)` (sync + async):** opt-in gzip body for 48.3.0 photo create with `x-bd-content-encoding: gzip` only, plain-body signing and `X-SS-STUB=MD5(plain)`; default remains plain. Live-verified against prod (`status_code=0`, `bd-tt-error-code=0`).

### Fixed
- **iOS session/region consistency (`ios/device.py`, `core/session.py`):** `IOSDevice.from_dict` now hydrates store (`store-country-code` / `extra_info.account_region`), timezone, language/content, split geo fields (`sys/op/residence/current`), cookie session (`x-tt-store-region-src=uid`), `store_country_sign`, and UA; `SessionBundle` preserves/applies split geo/content/PNS/sign; `common_params_v2` keeps `/` literal (469 B matching live 48.3.0).

## [0.9.8] - 2026-12-26

### Added
- **iOS `48.3.0` Passport IDV (`2135`) handling (`api/passport.py`, `api/async_endpoints.py`, `errors.py`):** parses `x-tt-verify-idv-decision-conf` (available factors, `passport_ticket`, `need_replay`, in-app `web_url`), attaches normalized `resp["idv"]` and logs a redacted warning; adds `IdentityVerificationRequired`, `PassportAPI.raise_if_idv()` / `AsyncPassportAPI.raise_if_idv()`, and read-only `idv_challenges()` (`GET /passport/aaas/challenges/`). Error `2135` is explicitly excluded from captcha detection.

## [0.9.7] - 2026-12-26

### Fixed
- **iOS `48.3.0` Passport login `1011 Account doesn't exist` (`api/passport.py`, `api/async_endpoints.py`):** keep `aid`/`app_name` in the query and `aid` in X-Argus on live 48.3.0 login requests instead of setting `skip_app_id=True`. Existing Android, iOS 48.0/48.2, and mock paths are unchanged.

## [0.9.6] - 2026-12-26

### Added
- **iOS `48.3.0` write wire parity (`689eca8`):** `x-common-params-v2`, `gzip` write bodies, and form body serialization matching live iOS `48.3.0` writes.

### Fixed
- **iOS session import & IDC routing (`db4301d`):** read `raw_cookie_header` during session import and added `useastred` IDC mapping in `core/region.py`.
- **iOS `48.3.0` publish `403` (`transport/base.py`, `ios/device.py`, `core/region.py`):** removed the spurious `rpc-persist-pyxis-policy-1` header from 48.3.0 write requests (genuine creates only send `rpc-persist-pyxis-policy-v-tnc`) and added `IOSDevice.set_network_region()` / `from_session(network_region=...)` to align `residence` / `current_region` / `sys_region` / PNS with the proxy egress country without changing the store region. Updated PL PNS to `PL|798544|858787`.
- **`VideoAPI.delete()` / `AsyncVideoAPI.delete()` (`api/video.py`, `api/async_endpoints.py`):** now uses the write path (`write=True`) and sends `delete_type=1` to match live iOS `48.3.0` deletes.

## [0.9.5] - 2026-12-26

### Added
- **Multi-account OAuth DirectPost publisher (`api/direct_post_oauth.py`):** refresh-token flow (sync/async), JSON token store (`0600` + secret masking), account selection/auto-refresh with rotation, publish retries, status polling, and `DirectPostQueue` / `AsyncDirectPostQueue`; CLI `direct-post-accounts` + `--account`/`--accounts-file`; MCP `account`/`accounts_file` on direct-post tools.
- **iOS `48.3.0` live wire parity:** live common params (32 keys, search-stream 28), RU PNS `RU|2017370|524894`, `content_language`, `tt-request-time`, `X-SS-Cookie`, `x-ttnet-request-api-type`, `x-metasec-*`, `pns-att-enable=""`, `x-tt-request-tag: n=0`; `SearchAPI.general_stream()` / `general(endpoint="auto"|"legacy"|"stream")` using `POST /aweme/v2/search/general/stream/` with legacy fallback.

## [0.9.4] - 2026-12-26

### Added
- **iOS `48.3.0` build profile (`profiles/ios.py`):** added `IOS_BUILDS["48.3.0"]` (`build_number="483034"`) calibrated to live iOS `48.3.0` capture (`os_api="18"`, `oec_cs_sdk_version="v10.03.04_V67"`, `oec_vc_sdk_version="3.2.7.i18n"`, `bdturing_sdk_version="2.4.5"`, `passport_sdk_version="5.12.1"`, `pba_encode="4020"`, `impersonate="safari18_0_ios"`). `IOS_APP_VERSION` stays `"48.0.0"` for backwards compatibility; `get_ios_build("48.3.0")` and `IOSDevice(app_version="48.3.0")` work seamlessly.
- **Opt-in `video_parity` & `gzip_body` for uploads (`upload.py`, `async_endpoints.py`, `transport/`):** added opt-in video payload parity options and gzip-compressed upload transport support (`0c14482`).
- **Opt-in `photo_payload_mode="v084"` for iOS `/aweme/v1/create/photo/` (`upload.py`, `async_endpoints.py`):** enables A/B comparison against pre-v0.8.5 iOS photo publish payloads (`9bb5e36`).
- **`create_endpoint` override for `upload_video` (`upload.py`, `async_endpoints.py`):** added explicit `create_endpoint` override support for video creation requests (`d905473`).

### Fixed
- **Async upload write routing (`async_endpoints.py`):** passed `write=True` in `AsyncUploadAPI.upload_video` and `AsyncUploadAPI.upload_photo` (`d905473`).
- **iOS `enroll()` MSSDK skip (`enrollment.py`, `mssdk.py`, `ios/`):** iOS enrollment now cleanly skips Android-only MSSDK steps (`0c14482`).
- **iOS 48.x live-capture parity (`profiles/ios.py`, `ios/device.py`, `ios/dsign.py`, `core/bdturing.py`):** aligned `pba_encode="0020"` and `oec-cs-sdk-version="v10.03.04_V67"`, fixed `iPhone9,4` resolution to `"1242*2208"`, added `resolve_ios_os_api()` (mapping iOS 15 to `os_api="18"`), split region fields (`sys_region`, `op_region`, `residence`, `current_region`), `store-country-sign` preservation across import/update/round-trip, `dtoken` alias fallback in `parse_dsign_response()`, and auto-48 `bdturing` selection via `use_48=None` (`939a914`).

## [0.9.3] - 2026-12-25

### Added
- **iOS Live Photo carousels (`upload.py`, `async_endpoints.py`, `api/__init__.py`):** `UploadAPI.upload_photo()` and `AsyncUploadAPI.upload_photo()` now accept Apple `.pvt` bundles (`HEIC` + `MOV` + `metadata.plist`), `(still, motion)` tuples, `LivePhotoSlide` objects, or mappings with `still`/`motion` alongside normal static slides — including mixed carousels (e.g., 2 static photos + Live Photo slide 3) while preserving `music_id` and keeping static slides unchanged (zero VOD calls). Added pure-Python ISO BMFF `moov/mvhd` duration parsing, HEIC conversion fallback (`pillow_heif`+`PIL` → `sips` → `ffmpeg`), `live_photo_authorization2` VOD credential selection (with `authorization2` fallback and `100029` retry preservation), `LIVE_PHOTO_TYPE_{STATIC,LIVE,LOOP}`, `LIVE_PHOTO_ORIGINAL_{UPLOAD,SHOOT}`, `parse_pvt_bundle`, `inspect_live_photo_aweme`, and `verify_live_photo_slide`.
- **iOS Live Photo carousel example:** added `examples/ios_live_photo_carousel.py` demonstrating pure-HTTP `IOSClient.from_session(...)` / `AsyncIOSClient.from_session(...)` usage without `enroll()` or `refresh_device_guard()`, plus post-publish `verify_live_photo_slide` verification.

### Fixed
- **Restored `/aweme/v1/create/photo/` default for iOS (`upload.py`, `async_endpoints.py`):** restored `CREATE_PHOTO = "/aweme/v1/create/photo/"` as the default iOS photo publish endpoint (fixing `tt_orcas_res: 1` / `_write_bypass_failed` after aliasing to `CREATE_AWEME`). Android remains on `/aweme/v1/create/aweme/`, and explicit `create_endpoint` overrides are supported. Cover `LivePhotoStruct` omits `live_photo_type` to match app payloads.

## [0.9.2] - 2026-12-25

### Fixed
- **Zero-dependency protobuf decoding (`proto_decode.py`):** replaced `google.protobuf.internal.decoder._DecodeVarint` with a pure-Python `_decode_varint` decoder so fresh `pip install tiktok-private-api` installations work without `protobuf` installed.
- **EU/EEA & regional Search host routing (`region.py`, `search.py`, `async_endpoints.py`):** added `resolve_search_base_url()` and regional `search` hosts (`eu-ttp` / EU countries → `https://search16-normal-no1a.tiktokv.eu`, `alisg` → `https://search16-normal-c-alisg.tiktokv.com`) so EU devices no longer receive HTTP 403 from `search.tiktokv.com` (live-verified `search.suggestions` on `DE`, and real login-gate `code=2483` on `general/search/single`). Also forwarded the client `proxy` into web fallbacks in `search.videos` / `search.hashtag_search`.
- **`RemoteWebSigner` default endpoint (`web/signer.py`):** switched default `endpoint` from legacy `/algorithm/signature` (404) to `/v1/web/sign` (live-verified) and added `X-SDK-Version` header.
- **`DMAPI` / `AsyncDMAPI` response parsing (`dm.py`, `async_endpoints.py`):** unwrapped `decode_generic()["_raw"]` list values in `send()` (fixing `conversation_short_id` & `ticket` extraction), checked inner `SendMessageResponseBody.status` in `ok`, and passed `proto_mode="generic"` in `cloud_token()`.

### Added
- **Zero-device OAuth Direct Post example:** added `examples/direct_post_publish.py` with offline unit tests and synchronized `README.md` / `SKILL.md` / `llms.txt` / `STATUS.md`.

## [0.9.1] - 2026-12-25

### Added
- **DirectPostAPI OAuth in CLI & MCP:** added `tiktokflow direct-post-creator-info`, `direct-post-status`, `direct-post-publish` and MCP tools `direct_post_creator_info`, `direct_post_status`, `direct_post_publish` (26 tools total).
- **ShopAPI CLI + `[live]` extra:** added `shop-search`, `shop-product`, `shop-reviews`, `shop-seller`, `shop-seller-products` commands, `[live]` optional extra (`websockets>=12.0`), and runnable examples `shop_catalog_export.py` / `live_stream_monitor.py`.
- **GitHub Actions CI + PEP 561:** added `.github/workflows/ci.yml` (ruff, pytest 3.11–3.13, build verification) and `tiktokflow/py.typed`.
- **`X-SDK-Version` telemetry header:** `RemoteSigner` / `AsyncRemoteSigner` send `X-SDK-Version`; iOS enrollment errors preserve MSSDK HTTP diagnostics.
- **bdturing 48.x Whirl/Rotate solver:** added `solve_whirl` / `gen_trajectory_whirl`; `PassportAPI` captcha retry now uses the live 48.x `use_48=True` flow (`code=200, data=null`).

### Fixed
- **EU `eu-ttp` MSSDK routing:** `region.py` now routes `eu-ttp` to `https://mssdk16-normal-no1a.tiktokv.eu` (fixes HTTP 403 on DE/PL enrollment).

## [0.9.0] - 2026-12-24

### Added
- **Live-verified TikTok 48.x Slide Captcha (`bdturing` ChaCha20 `edata` codec):** implemented pure-stdlib `encode_edata_48` / `decode_edata_48` (`0x01 || key(32) || nonce(12) || ChaCha20 XOR json`, H5 VM `56142` bytecode `49`/`50`), `288px` CSS coordinate scaling (`scale_slide_offset`), 48.x drag trajectories (`gen_trajectory_48`), and `use_48=True` flow in `tiktokflow/core/bdturing.py`. Verified live against TikTok (`code=200, msg_sub_code="success"`).
- **Expanded `tiktokflow-mcp` MCP Server (23 tools):** added `full_profile_with_posts`, `all_creator_posts`, `shop_search_products`, `shop_product_detail`, `shop_product_reviews`, `shop_seller_info`, and offline `live_decode_frame` (pure-Python `PushFrame` decoder, zero network/API key).

## [0.8.9] - 2026-12-24

### Added
- **TikTok Shop Read Module (`ShopAPI` / `AsyncShopAPI`):** added `tiktokflow/api/shop.py` (`product_detail`, `product_reviews`, `seller_products`, `seller_info`, `search_products`) wired as `client.shop` on Android & iOS clients (sync + async).
- **Live WebSocket Stream Client (`AsyncLiveStreamClient` / `LiveEvent`):** added pure-Python Webcast `PushFrame` / `Response` / `Message` decoder and async streaming client in `tiktokflow/api/live_ws.py` (optional `websockets`), plus offline `tiktokflow live-decode` CLI command.
- **TikTok Lite (`aid=1340`) scaffold & signing forwarding:** added optional `aid` / `license_id` forwarding in `RemoteSigner` / `AsyncRemoteSigner` and `build_android_lite_profile(...)` in `tiktokflow/profiles/android.py`.

### Fixed
- **Live-verified EU `/service/2/dsign/` routing (`tiktokflow/ios/dsign.py`):** EU/EEA regions (`DE`, `PL`, `FR`, `GB`, etc.) and EU IDCs now route to `https://log16-normal-no1a.tiktokv.eu/service/2/dsign/` (fixing `HTTP 403 tt_block: 2022` on `useast1a`), with automatic one-shot alternate-host retry on `HTTP 403`. Verified live on `DE` and `PL` (`HTTP 200`, `device_token` + `dtoken_sign` issued).

## [0.8.8] - 2026-12-24

### Added
- **iOS `48.2.0` profile & `iOS 16.7.16` build ID (`20H392`):** added `IOS_BUILDS["48.2.0"]` (`build_number="482000"`, `bdturing_sdk_version="2.4.4"`) and `IOS_OS_BUILD_IDS["16.7.16"] = "20H392"` in `tiktokflow/profiles/ios.py`.
- **iOS `/service/2/dsign/` bootstrap (`tiktokflow.ios.dsign`):** added `refresh_device_guard` / `refresh_device_guard_async` (also exposed on `IOSClient` / `AsyncIOSClient` and opt-in via `enroll(include_dsign=True)`) to mint `device_token` + `dtoken_sign` via `RemoteSigner` (`ttencrypt` + `sign`) while preserving existing `guard_priv_d` / `ts_sign` credentials.

### Fixed
- **iOS `.env` guard alias sync:** `IOSDevice.save_session_env()` now keeps `TIKTOK_IOS_GUARD_XTT_TOKEN` and `kTTAccountTokenGuard*` aliases synchronized alongside `TIKTOK_IOS_GUARD_TICKET` / `TIKTOK_IOS_GUARD_TS_SIGN` / `TIKTOK_IOS_GUARD_PRIV_D`.

## [0.8.7] - 2026-12-24

### Fixed
- **VOD upload `30413` multi-node fallback & strict PUT verification (`UploadAPI` / `AsyncUploadAPI`):** `upload_video` now uses all `UploadNodes` / `UploadHosts` / `StoreInfos` from `ApplyUploadInner` (preferring non-`tos-quic-*` hosts first while preserving server order), retries once (`0.25s`) and falls back across clusters on `30413` (`video not found`), strictly validates data-plane PUT JSON responses (`_parse_put_object_response`), and forwards `uploadRegion` from `authkey` into `ApplyUploadInner` / `CommitUploadInner`.
- **iOS `TicketGuard` / `guard_priv_d` session import & persistence (`SessionBundle`, `IOSDevice`, `RemoteSigner`):** `extract_guard_fields()` now maps `kTTAccountTokenGuardXTTToken`, `kTTAccountTokenGuardTsSign`, `kTTAccountTokenGuardTicket`, `kTTAccountTokenGuardTSSign`, `kTTAccountTokenGuardPrivD`, `bdtg_priv_d`, and `bytes` `guard_priv_d` across `SessionBundle.from_dict()`, `IOSDevice.from_dict()`, `load_session_env()`, and `save_session_env()` (including syncing `TIKTOK_IOS_GUARD_*` env aliases).

## [0.8.6] - 2026-12-24

### Added
- `ManagedReadUnavailableError` (`ServerError` subclass with `endpoint`, `retry_after`, `charged=False`) exported from `tiktokflow` and raised on HTTP `503` / `managed_read_unavailable` responses from managed-read endpoints (not billed).
- Handle resolution (`@handle`/username via managed `user_profile`), `max_items`, and cursor-cycle protection on `RemoteSigner.iter_creator_posts` / `AsyncRemoteSigner.iter_creator_posts`.
- `all_creator_posts(...)` and `full_profile_with_posts(...)` pagination helpers on `RemoteSigner` and `AsyncRemoteSigner`.
- `tiktokflow full-profile` CLI subcommand and `tiktokflow creator-posts --all` / `--max-items` flags (`fetch_full_profile`, `fetch_all_creator_posts`), preserving 100% backwards compatibility with existing `creator-posts` behavior.
- `WebUnavailableError` (`ServerError` subclass with `url`, `reason`, `retry_after`) exported from `tiktokflow` for TikTok web `Site Maintenance` HTML and empty HTTP `200` responses.
- `raise_on_block: bool = False` option and mutable property on `WebClient` and `AsyncWebClient` (plus `last_block_reason` diagnostics) to opt into raising `WebUnavailableError` on web blocks; `download_video` raises `WebUnavailableError` when blocked with no URL.
- Creation-source helpers and defaults in `tiktokflow.api.upload` (re-exported by `tiktokflow.api.async_endpoints` and `tiktokflow.android.upload`): `DEFAULT_PHOTO_SHOOT_WAY`, `DEFAULT_PHOTO_CONTENT_SOURCE`, `DEFAULT_PHOTO_RECORD_RESULT`, `build_tracking_events(...)`, and `apply_creation_source_overrides(...)`, plus audit notes in `docs/upload_camera_audit.md`.
- Optional `creation_source: Literal["gallery", "camera"] = "gallery"` keyword argument on `UploadAPI.upload_photo` and `AsyncUploadAPI.upload_photo` plus `build_camera_creation_overrides(...)` and constants (`CREATION_SOURCES`, `CAMERA_PHOTO_CONTENT_SOURCE`, `CAMERA_PHOTO_NOW_MEDIA_TYPE`, `GALLERY_PHOTO_NOW_MEDIA_TYPE`) in `tiktokflow.api.upload` (re-exported by `tiktokflow.api.async_endpoints` and `tiktokflow.android.upload`), derived from the paired Pixel 4 (TikTok `48.2.4`) capture in `docs/upload_camera_capture_diff.md`. `"gallery"` (default) preserves existing payloads verbatim; `"camera"` sets `shoot_way="direct_shoot"`, `tracking_events.content_source="shoot"`, `original=1`, `beautify_used=1`, `all_creation_used_functions="beautify_used[,select_music]"`, `now_media_type="photo"`, `countdown_list="[0]"`, and `aigc_info='{"aigc_label_type":0}'` (explicit `creation_source_overrides` take precedence; unrecorded `beautify_info` literal presets are not fabricated).
- Optional `creation_source_overrides: dict[str, Any] | None = None` keyword argument on `UploadAPI.upload_video`, `UploadAPI.upload_photo`, `AsyncUploadAPI.upload_video`, and `AsyncUploadAPI.upload_photo`, validated eagerly and forwarded to `apply_creation_source_overrides(...)` for the `POST /aweme/v1/create/aweme/` payload (`None` preserves existing defaults verbatim; ImageX `x-context` remains at `DEFAULT_PHOTO_SHOOT_WAY`).
- `EnrollmentReport.attested` (`dtoken_sign_ok and ts_sign_ok`) for sync and async enrollment flows.
- `guard_omitted` diagnostics capture and logging in `RemoteSigner` and `AsyncRemoteSigner`.
- Pure-Python JPEG EXIF/`APP1` metadata helper module `tiktokflow/core/media_meta.py` (zero required third-party dependencies) providing `is_jpeg`, `inspect_jpeg_markers`, `strip_jpeg_exif`, `align_jpeg_exif`, `device_exif_identity`, and `prepare_photo_bytes` (`align_jpeg_exif` and `strip_jpeg_exif` also re-exported from `tiktokflow.core`). Losslessly strips `APP1`/EXIF, XMP, and `COM` segments without re-encoding pixel data; when optional `Pillow` is installed, `align_jpeg_exif` splices a clean `APP1` EXIF block with `Make`/`Model` from `device` and `DateTimeOriginal` (always omitting `Software`, removing `GPSInfo` when `strip_gps=True`), falling back to pure-Python stripping otherwise.
- Optional `align_exif: bool = False` and `strip_gps: bool = True` keyword arguments on `UploadAPI.upload_photo` and `AsyncUploadAPI.upload_photo`, calling `prepare_photo_bytes(...)` before upload (`align_exif=False` preserves uploaded bytes verbatim).
- Pure-Python MP4/MOV ISO BMFF metadata helpers in `tiktokflow/core/media_meta.py` (zero required third-party dependencies, also re-exported from `tiktokflow.core`): `is_mp4`, `inspect_mp4_metadata`, and `strip_mp4_metadata`. Detects and losslessly scrubs `udta`, `meta`, GPS (`©xyz`/`loci`/ISO 6709), encoder, and XMP boxes in-place with zero-filled `free` boxes of the exact same byte length, preserving `moov`/`mdat` offsets (`stco`/`co64`) without re-encoding.
- Optional `strip_metadata: bool = False` keyword argument on `UploadAPI.upload_video` and `AsyncUploadAPI.upload_video`, calling `strip_mp4_metadata(...)` before upload (`strip_metadata=False` preserves uploaded bytes verbatim).

## [0.8.5]

- EU VOD/ImageX host routing from `upload/authkey` and one-shot retry on stale STS `100029`.
- Photo-carousel payload parity on Android and iOS.
- Android `48.2.4` email registration flow (sync/async).
