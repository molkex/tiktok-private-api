# Project status & roadmap

This SDK is early. Reads work well, logins work, writes are a problem.
This page is the honest truth about every endpoint and about what we need help with.

**Access:** grab a free key (**2,500 req/month**, `2 req/s`) via [@tiktok_private_api_bot](https://t.me/tiktok_private_api_bot) (`/key`), check usage with `/usage` (or `tiktokflow quota`), and self-serve upgrade anytime with `/upgrade` (0%-fee direct USDT on TRC20/BEP20/TON/Solana).

Last updated: 2026-12-27 (`v0.9.14` released).

## Pure-HTTP zero-device — where it stops

With just an API key — no phone, no emulator, no login — these work: all public
**reads**, **search**, and the **remove / neutral** writes
(`unfollow`, `unlike`, `unrepost`, `block`, `remove_follower`), plus uploading
media to storage.

These do **not** work zero-device, no matter how the request is shaped — they
need a real logged-in device running the app (or, for video publishing without
a mobile session, TikTok's official OAuth `DirectPostAPI`):

- add-engagement: `follow`, `like`, `repost`, `comment.publish`, `comment.digg`, `video.collect` (use `HybridOracleClient` for guaranteed engagement persistence)
- editing your own profile fields without a logged-in session
- publishing a post without a logged-in session (use imported iOS `48.3.0` sessions or official OAuth `DirectPostAPI` for zero-device video publishing)
- fresh account registration (device-trust / Play Integrity wall)

The call returns `status_code: 0` and looks successful, but TikTok silently
drops it unless it came from an on-device execution context. That is the wall.
Everything request-side — signing, headers, attestation, device fingerprint,
proxy/IP, transport fingerprint — has been tried and does **not** move it, so
there is no point grinding on those. If you have found a way through from pure
HTTP, open an issue — that is exactly the help we want.

## Legend

| | |
|---|---|
| ✅ | works, used in production |
| 🟡 | works but has a known caveat |
| 🔴 | known dead end — call succeeds but the action does not persist, or TikTok refuses from pure HTTP |
| — | not implemented or not applicable |

Access levels:

- **ZD** zero-device — just an API key, SDK mints a device for you
- **LI** logged-in — you authenticated through the SDK (email / sms / oauth / qr)
- **OWN** account-owned — logged in, acting on your own account or your own content

## Capability matrix

| Module | ZD (read) | LI (read + write) | OWN (your account / content) |
|---|---|---|---|
| **feed** | ✅ `for_you`, `iter_for_you` (sync & async auto-pagination) | ✅ `following`, `friends` | — |
| **user** | ✅ `profile_other` (`username`, `sec_user_id`, and `user_id` with automatic web/share fallback), `by_id`, `resolve_username`, `info`, `followers` / `following`, `iter_followers` / `iter_following` (`aid=1988` `web_api` fallbacks) | ✅ `block`, `unblock` | ✅ `profile_self`, `settings`, edits (`nickname`, `signature`, `avatar`, `privacy`, `dm_privacy`, `link_social`) — server throttles rapid edits |
| **video** | ✅ `detail`, `multi_detail`, `stats`, `related`, `public_posts`, `iter_public_posts` (`creator_embed` / authenticated `my_posts`), `transcript` (WebVTT parser + `subtitleInfos` fallback), `download` | 🔴 `collect` (returns ok, does not persist) | ✅ `my_posts`, `iter_my_posts`, `favorites`, `liked`, `watch_history`, `collections`, `insights`, `delete` (`write=True`, `delete_type=1`, iOS `48.3.0` parity), `pin`, `unpin` |
| **search** | ✅ `suggestions` (USDS fallback), `hot_list` (USDS fallback), `users`, `videos` / `hashtags` (`web_fallback=True`) | 🟡 `general`, `general_stream` (`POST /aweme/v2/search/general/stream/` with legacy fallback), `videos`, `music`, `hashtags` (often empty without login; `videos`/`hashtags` fall back to Web) | ✅ `search_history` |
| **music** | ✅ `detail`, `videos`, `search`, `hot` (USDS), `recommended` (`/aweme/v1/music/choices/`) | — | ✅ `collect`, `collection`, `user_collected` |
| **comment** | ✅ `list`, `iter_list`, `replies` (`aid=1988` `web_api` fallbacks) | 🔴 `publish`, `digg` (pure HTTP drops; use `HybridOracleClient`) | ✅ `delete`, `pin`, `unpin` |
| **social** | ✅ `digg_list` | 🔴 `follow`, `like`, `repost`, `dislike`<br>✅ `unfollow`, `unlike`, `unrepost`, `block`, `remove_follower` (removals persist) | ✅ `friend_list`, `recommend_users` |
| **live** | ✅ `discover_web_rooms` / `async_discover_web_rooms` (pure-HTTP room discovery via `https://webcast.tiktok.com/webcast/feed/`, **live-verified** on GB/PL proxy), `AsyncLiveStreamClient` (**live-verified** against `webcast-ws.tiktok.com` via GB proxy) · 🟡 `recommend`, `check_alive`, `gift_list`, `search` | 🟡 `room_enter`, `room_info`, `comment_list`, `comment_send`, `like`, `gift_send`, `room_audience` (migrated to `/webcast/*`) | ✅ `room_create`, `room_finish` (`/webcast/room/create/`, `/webcast/room/ping/anchor/`) |
| **dm** | — | ✅ `send` · 🟡 `send_media`, `mute`, `delete_*`, `recall` (not re-verified) | ✅ **5 read-only inbox methods live-verified (`status_code=0 OK`, `POST` IM protobuf, sync & async):** `conversations`, `unread_count`, `stranger_conversations`, `conversation_detail`, `messages` · ✅ `mark_read` |
| **upload** | — | — | ✅ `creator_info`, `upload_video` (VOD + opt-in `validate_video_file`, `video_parity=True`, `gzip_body=True`), `upload_photo` (ImageX, `LivePhotoSlide`, opt-in `photo_payload_mode="v084"` + `gzip_body=True`) — sync & `AsyncUploadAPI` 100% parity; iOS `48.3.0` publish **live-verified** on imported sessions through prod sign-service; plus multi-account OAuth `DirectPostAPI` / `AsyncDirectPostAPI` / `DirectPostQueue` |
| **notice** | — | — | ✅ `multi`, `count`, `inbox`, `delete`, `shield` |
| **passport** | — | ✅ `email_login`, `sms_login`, `user_login`, `mobile_login`, `oauth_login`, `qr_*` (sessions; iOS `48.3.0` keeps `aid`/`app_name` in query + `X-Argus` to avoid false `1011`; unreleased: EU passport host `api16-normal-no1a.tiktokv.eu`, AccountSDK query/headers parity, `x-tt-token` from response headers, real consent payload, `mix_mode=1` email/code)<br>🟡 `IdentityVerificationRequired` (`2135`): `idv_challenges()` **live-verified**; full `idv_authenticate()` + `replay_login()` **offline tests only**<br>🟡 Technical registration flows & hygiene helpers ready (`register_email_account`, `register_email_account_48`, `register_phone_account_48`, iOS `48.3.0` `check_mobile_code48` / `sms_login_continue`, `RegistrationProfileFactory`, `probe_egress` / `ProxyPool`, `register_device` `48.2.4` normalization, `get_seed` `dyn_version` `tag/2` parsing, `HeroSmsMailbox`, local slide-captcha solver, `AccountSuspendedError` / `user.suspension_status()`), **but pure-HTTP signup remains gated by risk control / phone gate** (iOS `48.3.0` email-only hits `status_code=9` suspension)<br>🔴 `register_mobile`, `register_username` (risk-control / phone-gate / device-trust wall on pure HTTP) | ✅ `change_password`, `TOTP`, `logout`, `refresh_session`, `switch_account` |
| **shop** | 🟡 `product_detail`, `product_reviews`, `seller_products`, `seller_info`, `search_products` (`ShopAPI` / `AsyncShopAPI`; `oec*` / risk-gated — requires a Shop-enabled `GB`/`US` proxy and Shop account for live verification; currently provisional) | — | — |

## Known dead ends on pure HTTP

### Writes that do not persist

`social.follow`, `social.like`, `social.repost`, `comment.publish`, `comment.digg`, `video.collect` return `status_code: 0` and look successful, but TikTok silently drops them when they do not come from an on-device execution context.

What **does** persist: `unfollow`, `unlike`, `unrepost`, `block`, `remove_follower`, `delete`, every edit of your own content, every read.

Before concluding they never stick, run the enrollment + verification path:

```python
report = tt.enroll(include_dc=True)          # MSSDK cold start on a minted device
if report.ready:
    res = tt.write_sticky(
        lambda: tt.social.follow(user_id=..., sec_uid=...),
        lambda: any(f["user_id"] == ... for f in tt.user.following_list()),
    )
    print(res.to_dict())                     # ok / attempts / reason
```

If that still reports `not_persisted`, the other options are:

- run your own on-device executor (Android emulator / headless device) alongside the SDK and route writes through it
- wait for the sticky-writes service — it is on the roadmap, see below

### Registration (email flow ships as of 2026-12-12)

The *flow* now lives in the SDK: `tiktokflow.api.registration.register_email_account`
does mailbox -> `send_email_code(scene="register")` -> wait for the 6-digit code ->
`email_register` -> optional enrollment pass. Mailboxes are pluggable
(`core.mailbox.MailTm`, `core.mailbox.InboxKitten`, `core.mailbox.HeroSmsMailbox`;
anything with `address()` + `wait_code()` works). `HeroSmsMailbox` (HeroSMS Email
API, `HERO_SMS_API_KEY`) charges balance per purchased email: pass `activation_id`
to reuse an existing activation or `purchase=False` to guarantee no purchase.

The slide captcha is solved **locally** now: `core/bdturing.py` (ported from the
private core) runs `captcha/get` -> edge-match offset -> human-like drag
trajectory -> `captcha/verify` -> ticket, then replays the original request with
that ticket. Auto-solve is on by default; `TIKTOKFLOW_AUTO_CAPTCHA=0` turns it
off so a `captcha=` ticket can be supplied. Needs numpy + Pillow
(`pip install tiktok-private-api[captcha]`); uses cv2 when installed.

Live status (2026-12-12, PL residential, region US): enrollment is verified —
`device_register` + `get_seed` / `dyn_task` / `dyn_report` / `get_token` /
`ri_report` / `get_dctoken` all answer, `report.ready == True`. `dc_at` still
errors (needs a confirmed body).

`send_email_code(scene="register")` returns an empty `status_code: -1` body
before any challenge descriptor is issued, so there is nothing to solve. The
same empty answer came back for android/US, android/DE, android/46.7.3 and
ios, so the block is device-trust/anti-fraud on the request itself, not
signing, transport or captcha. `register_mobile` / `register_username` stay
unverified for the same reason.

Live status (unreleased, 2026-12-27): technical flows and hygiene tooling are
now in place — `RegistrationProfileFactory` (unique device/geo per proxy
country, hash-only `0600` ledger), `probe_egress()` /
`validate_registration_profile()` / `ProxyPool`, `register_device()` `48.2.4`
wire normalization with profile retention on retries, `get_seed` field-2
`tag/2` parsing for `dyn_version`, Android `48.2.4` phone wire +
`register_phone_account_48()`, and iOS `48.3.0` mobile-only signup endpoints
(`check_mobile_code48`, `sms_login_continue`). However, **pure-HTTP signup
remains gated by risk control / phone gate**: iOS `48.3.0` email-only signup
completes (`new_user=1`) but TikTok risk control suspends the account in
~4–5 s (`status_code=9` on `profile_self`/`settings`, permanent block,
`ban_types=[1,2,3,4,5,6,8]`, `appeal_status=1`), and iOS does not return the
`2100` phone gate. Android `48.2.4` requires a clean, unused residential/mobile
IP and matching per-device `get_seed` `dyn_version` (`k`). `AccountSuspendedError`,
`user.ban_detail()`, `user.suspension_status()`, and
`RegistrationResult.suspended` expose standing; see
[`docs/ACCOUNT_SUSPENSION.md`](docs/ACCOUNT_SUSPENSION.md),
[`docs/REGISTRATION_DEVICE_POLICY.md`](docs/REGISTRATION_DEVICE_POLICY.md),
[`docs/REGISTRATION_IP_POLICY.md`](docs/REGISTRATION_IP_POLICY.md), and
[`examples/registration_ip_policy.py`](examples/registration_ip_policy.py).

### Captcha on login

`send_email_code` / `send_sms_code` on fresh accounts and new IPs can ask for a
slide captcha; the local solver handles it. `twice_verify` (SMS/email re-auth)
is a different flow and is **not** implemented: the solver raises there and the
blocked response is returned unchanged.

### Sticky writes (tooling + Hybrid Oracle client ship as of 2026-12-12)

`api.enrollment.Enrollment` / `AsyncEnrollment` run the MSSDK cold start
(`get_seed -> dyn_task -> dyn_report -> get_token -> ri_report -> dc/get_dctoken -> dc_at`).
`api.writes.sticky_write` / `sticky_write_async` perform a write, then prove it
with a read and retry with a fresh enrollment. Both are wired as
`AndroidClient.enroll()` / `write_sticky()` and `AsyncAndroidClient.enroll()` / `write_sticky()`.
For guaranteed engagement persist (`follow`/`unfollow`/`like`/`unlike`/`comment`),
pass `oracle="http://127.0.0.1:8920"` (`HybridOracleClient` / `AsyncHybridOracleClient`,
live-verified on a real Android Pixel 4 device).

## OAuth Direct Post (`v0.7.0`–`v0.9.5`)

`DirectPostAPI` and `AsyncDirectPostAPI` (`tiktokflow.api.direct_post`) wrap TikTok's official [Direct Post API](https://developers.tiktok.com/docs/en/content-posting-api-reference-direct-post) using a creator's OAuth `video.publish` token independently of mobile sessions, cookies, or signing keys. As of `v0.9.5`, `tiktokflow.api.direct_post_oauth` adds multi-account refresh-token storage (`chmod 600` JSON + secret masking), automatic refresh with rotation, `DirectPostQueue` / `AsyncDirectPostQueue` (retries + status polling), CLI `direct-post-accounts` + `--account` / `--accounts-file`, and MCP `account` / `accounts_file` arguments. Local HTTP transport tests verify creator limits, chunk boundaries, transfer failures, token refresh, queueing, and `get_status()`; live publication remains unverified.

## Platforms & DX

| | Android | iOS |
|---|---|---|
| device fingerprint | ✅ full, own `register_device` and `activation` | ✅ own `register_device` (v4), `IOSDevice`, and transport |
| transport | ✅ sync + async (`bare=True` MSSDK, `AsyncUploadAPI` VOD/ImageX parity, 100% parity) | ✅ sync + async (100% parity) |
| 13 API modules | ✅ same for both (incl. `effect`, `/webcast/*` `live`, `transcript`/`download`/`iter_*`, `validate_video_file`) | ✅ same for both |
| engagement writes | ✅ `HybridOracleClient` / `AsyncHybridOracleClient` (live-verified) | 🟡 reads/enrollment live; UI oracle Android-only |
| CLI & MCP | ✅ `tiktokflow` (`user`, `video`, `search`, `feed`, `user-posts`, `creator-posts`, `full-profile`, `managed-profile`, `managed-comments`, `managed-video-detail`, `managed-transcript`, `comments`, `transcript`, `trending`, `music`, `hashtag`, `quota`, `doctor`, `session`, `live-decode`, `direct-post-accounts`, `direct-post-creator-info`, `direct-post-status`, `direct-post-publish`) & `tiktokflow-mcp` (26 tools, `[mcp]`) | ✅ same (`--platform ios`) |
| Web & Fleet | ✅ `WebClient` / `AsyncWebClient` (full read, media, and iterator parity); OS-agnostic `AccountStore` (`Memory` / `Json` / `Redis` / `Postgres`), `AsyncAccountFleet`, and unified `from_session()` across all 4 mobile clients | ✅ same |
| select | `TikTokAPI(platform="android")` (default) | `TikTokAPI(platform="ios")` |

## Plans, Quotas & Reliability

- **Plans:** `Free` (`$0`, `2,500 req/mo`, `2 req/s` burst `20`), `Starter` (`$19/mo`, `100,000 req/mo`, `10 req/s` burst `100`), `Pro` (`$49/mo`, `500,000 req/mo`, `30 req/s` burst `300`), `Scale` (`$149/mo`, `2,500,000 req/mo`, `100 req/s` burst `1,000`), `PAYG` (`$10 / 25k` non-expiring credits, `15 req/s` burst `150`).
- **Quota DX:** Signing responses carry `X-Plan`, `X-Quota-Limit`, `X-Quota-Remaining`, `X-Quota-Reset` (`signer.last_quota`), warn once at `<= 20%` remaining, and raise `QuotaExceededError` (subclass of `RateLimitError`) on HTTP `402`. Run `tiktokflow doctor` to verify key, quota, and live reads.
- **Rate limits & retries:** `httpx` retries transient `429`/`5xx` on reads with backoff (never replaying writes); optional per-process `rate_limit=` or `RateLimiter`.
- **Pure-HTTP vs Hybrid/Device boundary:** Public reads, search, `user.profile_other`, `video.public_posts`, `upload_storage`, and remove-writes work Pure-HTTP. Engagement writes (`follow`/`like`/`comment`/`collect`) and Android `48.0.4` registration (`Play Integrity` JWE / device-trust) require `HybridOracleClient` / on-device execution.

## Platform updates (`v0.9.14`)

- **`AsyncUserAPI` write parity & live verification (`api/async_endpoints.py`):** `_commit_user()` (`set_nickname`/`set_signature`/`set_unique_id`) and `upload_avatar()` now forward `write=True` matching sync `UserAPI`. **Live-verified** on iOS `48.3.0` (`AsyncIOSClient.user.set_signature()` and `client.live.like()` both `HTTP 200 / status_code=0`).
- **`WebClient` comment diagnostics & session reads (`web/client.py`, `web/async_client.py`):** `publish_comment()` surfaces `persisted`, `comment_id`, and safe write-gate/captcha diagnostics (`ticket_guard_result`, `orcas_res`, `log_id`) after live probing confirmed `/api/comment/publish/` returns empty HTTP 200 with `tt-ticket-guard-result` on pure HTTP; `comments()` and `comment_replies()` accept `use_session=True`.

## Platform updates (`v0.9.13`)

- **iOS `48.3.0` camera publishing preset, MP4 metadata probing & session preservation (live-verified):** `upload_video` and `upload_photo` (sync + async, incl. `LivePhotoSlide`) add `creation_source="camera"` (`original=1`, `beautify_used=1`, `all_creation_used_functions="beautify_used"`, `now_media_type`, `include_imagex_context`, `is_pgc`), pure-Python `probe_video_metadata()` for real `width`/`height` (rotation-aware) and `file_fps`, and in-place `tracking_events` patching without injecting `record_result`. `IOSClient.from_session()` / `import_cookies()` preserve original `device_id`/`install_id`/`app_version`/`build_number`/`os_version` and case-insensitive `store_idc` (`US-EastRed` → `us-eastred`). **Live-verified** against prod (`profile_self`, camera `create/photo`, and 24 fps camera `create/aweme` all `status_code=0`).
- **Lossless 6-format session exchange & CLI (offline tests):** `SessionBundle` captures full signing state (`mssdk` `f16`/`f18`/`f24`/`f32`/version/`dyn_version`, `record`, `domain_selection`, hardware/system/network profiles, `extra_info`, `device_state`) so `SessionBundle.from_device()` -> `to_device()` is lossless for iOS `48.3.0` and Android `48.2.4` (including preserving explicit `store_idc` such as `no1a`). `tiktokflow.core.session_exchange` adds `export_session`/`import_session`/`save_session`/`load_session`, `export_accounts`/`import_accounts`, `save_accounts`/`load_accounts`, and redacted `session_summary` across `json`, `bundle` (`tiktokflow.session/1`), `env` (`TIKTOK_IOS_*`/`TIKTOK_ANDROID_*` with synced aliases), `account-export` (`lc-account-export/1`), `store` (`JsonAccountStore`-compatible), and partial raw `cookies`; CLI `tiktokflow session export|import|convert|info` (`0600` atomic writes). See [`docs/SESSION_FORMATS.md`](docs/SESSION_FORMATS.md) and [`examples/session_formats.py`](examples/session_formats.py).
- **Registration device & IP hygiene (offline tests):** `RegistrationProfileFactory` (incl. `for_proxy(...)`), `create_registration_profile()`, `validate_device_profile()`, `identity_hashes()`, `find_shared_identities()`, and hash-only `0600` ledger ensure unique per-device iOS `48.3.0` and Android `48.2.4` profiles. `tiktokflow.core.network_policy` adds `probe_egress()`, `validate_registration_profile()`, `align_device_to_egress()`, and `ProxyPool` (single account per egress IP hash, cooldown, masked output). Android `Device(region=...)` now falls back to region carrier defaults and preserves `timezone_offset=0`. See [`docs/REGISTRATION_DEVICE_POLICY.md`](docs/REGISTRATION_DEVICE_POLICY.md), [`docs/REGISTRATION_IP_POLICY.md`](docs/REGISTRATION_IP_POLICY.md), and [`examples/registration_ip_policy.py`](examples/registration_ip_policy.py).
- **Android `48.2.4` `register_device` reliability & `get_seed` `dyn_version`:** `prepare_for_register()` / `restore_after_register()` / `register_wire_issues()` normalize `rom_version` and cookie `store-idc` for `/service/2/device_register` and restore them afterward; `register_device()` keeps the exact same profile across retries instead of downgrading to a default `Device`. `api/mssdk.py` parses `dyn_version` (`k` in `1..8`) from `get_seed` field-2 `tag/2`, fixing fresh Android `48.2.4` `send_email_code` error `6`.
- **Android `48.2.4` profile, dsign & passport/phone wire:** `ANDROID_BUILDS["48.2.4"]` (MSSDK `v05.03.05-alpha.2-ov-android`, `passport_sdk_version="1"`, `version_code="480204"`), `cryptography>=42` runtime dep, `android/dsign.py` (`refresh_device_guard()`, `enroll(include_dsign=True)`), EU `no1a` defaults, Android `hw_model` = `Build.MODEL` (`f23.1`), Android `48.2.4` passport wire parity (`skip_app_id=False`, `x-tt-bypass-dp`, `reg_store_region`, `user_selected_region`), and `register_phone_account_48()`.
- **iOS `48.3.0` mobile-only signup, phone-bind & standing checks:** `send_sms_code()` `48.3.0` parity plus sync/async `check_mobile_code48()` and `sms_login_continue()`; phone-bind helpers (`send_phone_bind_code`, `conditional_bind_login`, `bind_mobile`, `bind_phone_conditional`); `AccountSuspendedError`, `core/account_standing.py`, `user.ban_detail()`, `user.suspension_status()`, registration suspension probe ([`docs/ACCOUNT_SUSPENSION.md`](docs/ACCOUNT_SUSPENSION.md)). **Honest status:** technical flows are ready, but pure-HTTP signup remains gated by risk control / phone gate (iOS `48.3.0` email-only hits `status_code=9`).
- **Passport parity, jailbreak audit & HeroSMS:** EU passport host `api16-normal-no1a.tiktokv.eu`, empty-body `_http_status`/`_headers`, `x-tt-token` header capture, real consent payload (gzip + `x-ss-stub`), XOR-mixed `email_code_login`, iOS `48.3` AccountSDK parity + `POST verify_age`, `1011` + `email_code_key` signup branch, iOS jailbreak/emulator audit ([`docs/IOS_JAILBREAK_AUDIT.md`](docs/IOS_JAILBREAK_AUDIT.md)), and `core.mailbox.HeroSmsMailbox` (span-aware 6-digit extraction, log masking, `activation_id` reuse, `purchase=False`).

## Platform updates (`v0.9.5`–`v0.9.12`)

- **Full live DM inbox & pure-HTTP Live room discovery (`v0.9.12`, live-verified):**
  - `DMAPI` / `AsyncDMAPI` `conversations()`, `unread_count()`, `stranger_conversations()`, `conversation_detail()`, and `messages()` now send `POST` ByteDance IM `Request` protobuf envelopes (`cmd=203` `/v1/message/get_by_user_init/`, `cmd=1001` `/v1/stranger/get_conversation_list/`, `cmd=608` `/v1/conversation/get_info_v2/`, `cmd=301` `/v1/message/get_by_conversation/`), fixing `200001` gateway errors and returning **`status_code=0 OK`** (**live-verified** on iOS `48.3.0` via prod signer + PL proxy, sync & async).
  - Pure-HTTP Live room discovery (`WebLiveRoom`, `discover_web_rooms`, `async_discover_web_rooms`, `parse_web_room`, `parse_web_feed`) fetches live rooms from `https://webcast.tiktok.com/webcast/feed/` with zero browser, cookies, or signing required (**live-verified** via GB/PL proxy).

- **Live WebSocket, DM protobuf & iOS session fixes (`v0.9.11`, live-verified):**
  - `AsyncLiveStreamClient` adds `proxy`, `cookies`, `headers` forwarding, `encode_enter_room_frame(...)`, and opt-in `send_enter_room=True` / `enter_room_frame=` on connect/reconnect (**live-verified** against `webcast-ws.tiktok.com` via GB proxy: 20 live `chat`/`like`/`member`/`viewer_count` events without custom wrappers).
  - `DMAPI` / `AsyncDMAPI` and protobuf envelope parsing now surface real IM server status codes (e.g. `200001` from field 3/4/7) instead of masking them as `status_code=0`, and preserve `_http_status`, scrubbed `_headers`, and `log_id` (**live-verified** against prod + PL proxy).
  - `IDC_BASE_URLS` / `resolve_idc_base_url` / `resolve_domain_selection` normalize hyphenated `store_idc` values (`us-eastred` → `useastred`); `unwrap_ts_sign()` auto-unwraps JSON-wrapped `ts_sign` exports and accepts `PNSRegionHeader` (**live-verified** on an imported DE/useastred iOS session).

- **iOS `48.3.0` pure-HTTP publishing & session parity (live-verified on imported iOS sessions through prod sign-service):**
  - `upload_photo(..., photo_payload_mode="v084", gzip_body=True)` (sync + async) sends `x-bd-content-encoding: gzip` with plain-body signing and `X-SS-STUB=MD5(plain)` to `/aweme/v1/create/photo/` (default remains plain). Verified live against prod (`status_code=0`, `bd-tt-error-code=0`).
  - `upload_video(..., video_parity=True, gzip_body=True)` enables iOS `48.3.0` write wire parity (`x-common-params-v2`, gzip body, form serialization, removing spurious `rpc-persist-pyxis-policy-1`).
  - `LivePhotoSlide` mixed carousels (`.pvt` bundles or `(still, motion)` pairs) keep static slides untouched with zero VOD calls.
  - `IOSDevice.set_network_region()` and `IOSClient.from_session(..., network_region=...)` align `residence` / `current_region` / `sys_region` / PNS with proxy egress without changing store region. `IOSDevice.from_dict` and `SessionBundle` preserve `raw_cookie_header`, split geo/content/PNS fields, `store_country_sign`, and `useastred` IDC routing.
  - `VideoAPI.delete()` / `AsyncVideoAPI.delete()` route through `write=True` with `delete_type=1` matching live iOS `48.3.0` deletes.
- **iOS `48.3.0` Passport login + IDV `2135` (`v0.9.7`–`v0.9.10`):**
  - Keeps `aid`/`app_name` in query and `aid` in `X-Argus` on live `48.3.0` login requests (fixes false `1011 Account doesn't exist`).
  - Parses `x-tt-verify-idv-decision-conf`, attaches `resp["idv"]`, excludes `2135` from captcha detection, and adds `IdentityVerificationRequired` + `raise_if_idv()`, `idv_factors()` / `idv_factor()`, `idv_challenges()` (**live-verified**), `idv_authenticate()` (`POST /passport/aaas/authenticate/`), and `replay_login()` (**offline tests only** for full completion + replay).
- **Multi-account OAuth `DirectPostAPI` (`v0.9.5`, offline tests):** `DirectPostQueue` / `AsyncDirectPostQueue`, owner-only (`chmod 600`) JSON token store with refresh rotation and secret masking, `tiktokflow direct-post-accounts`, `--account` / `--accounts-file` CLI flags, and MCP `account` / `accounts_file` parameters.
- **`SearchAPI.general_stream()` (`v0.9.5`):** `POST /aweme/v2/search/general/stream/` with `search_stream` common params (28 keys) and legacy fallback (`SearchAPI.general(endpoint="auto"|"legacy"|"stream")`).

## Platform updates (`v0.8.7`–`v0.9.1`)

- **DirectPostAPI OAuth in CLI, MCP & Example:** `direct-post-creator-info`, `direct-post-status`, `direct-post-publish` CLI commands and `direct_post_creator_info`, `direct_post_status`, `direct_post_publish` MCP tools (**26 tools total**) expose the pure-HTTP OAuth publishing flow, alongside runnable [`examples/direct_post_publish.py`](examples/direct_post_publish.py) (`--creator-info`, `--video-file`, `--publish-id`, `--poll-status`, `--dry-run`; `TIKTOK_OAUTH_ACCESS_TOKEN` / `TIKTOK_ACCESS_TOKEN`).
- **PL residential check (Shop & Live):** pure-HTTP `ShopAPI.search_products` and `live.recommend` via a PL residential proxy returned HTTP 200 with an empty body / USDS `{"code":100000}`. `discover_web_rooms` + `AsyncLiveStreamClient` are now **live-verified** (see `v0.9.11`–`v0.9.12` above); `ShopAPI` (`oec*` / risk-gated) remains **provisional** pending a Shop-enabled `GB`/`US` proxy and Shop account.

- **Live-verified TikTok 48.x Slide Captcha (`bdturing` ChaCha20 `edata` codec):** `tiktokflow/core/bdturing.py` implements pure-stdlib `encode_edata_48` / `decode_edata_48`, `288px` CSS coordinate scaling (`scale_slide_offset`), `gen_trajectory_48`, and `use_48=True`. **Verified live** against TikTok (`code=200, msg_sub_code="success"`).
- **Expanded `tiktokflow-mcp` (26 tools):** includes `full_profile_with_posts`, `all_creator_posts`, `shop_search_products`, `shop_product_detail`, `shop_product_reviews`, `shop_seller_info`, offline stdlib-only `live_decode_frame` (no API key or network), and `direct_post_creator_info`, `direct_post_status`, `direct_post_publish` (OAuth `video.publish`, no signing key).
- **Live-verified EU `refresh_device_guard` / `/service/2/dsign/` routing:** `IOSClient` / `AsyncIOSClient` expose `client.refresh_device_guard()` and `enroll(include_dsign=True)` to bootstrap or refresh `device_token` + `dtoken_sign` via `/service/2/dsign/` while preserving existing `guard_priv_d` / `ts_sign` credentials (`save_session_env()` syncs `TIKTOK_IOS_GUARD_XTT_TOKEN` and `kTTAccountTokenGuard*` aliases). EU/EEA regions (`DE`, `PL`, `FR`, `GB`, etc.) and EU IDCs now route to `https://log16-normal-no1a.tiktokv.eu/service/2/dsign/` with automatic one-shot alternate-host retry on `HTTP 403`. **Verified live** on `DE` and `PL` (`HTTP 200`, `device_token` + `dtoken_sign` issued).
- **iOS `48.2.0` profile:** added `IOS_BUILDS["48.2.0"]` (`build_number="482000"`, `bdturing_sdk_version="2.4.4"`) and `IOS_OS_BUILD_IDS["16.7.16"] = "20H392"` in `tiktokflow/profiles/ios.py`.
- **TikTok Shop read module (`ShopAPI` / `AsyncShopAPI`):** added `tiktokflow/api/shop.py` (`product_detail`, `product_reviews`, `seller_products`, `seller_info`, `search_products`) wired as `client.shop` on Android & iOS clients (sync + async). Targets Shop-enabled regions (`US`, `GB`/`UK`, `ID`, `MY`, `PH`, `SG`, `TH`, `VN`); **offline-verified contract framing** (provisional until live-captured).
- **Live WebSocket client & offline decoder:** `tiktokflow/api/live_ws.py` (`AsyncLiveStreamClient`, `LiveEvent`, pure-Python `PushFrame` / `WebcastResponse` decoder for raw and gzip) re-exported from `tiktokflow.api.live`, plus stdlib-only `tiktokflow live-decode --hex <PUSH_FRAME_HEX>` CLI (optional `pip install websockets` only for live connections).
- **TikTok Lite (`aid=1340`) scaffold & signing forwarding:** `RemoteSigner.sign` / `AsyncRemoteSigner.sign` and transports forward optional `aid` / `license_id` only when set; `build_android_lite_profile(...)` scaffolds opt-in TikTok Lite (`aid="1340"`, `com.zhiliaoapp.musically.go`) profiles without bundling unverified build codes or `license_id`.
- **VOD multi-node `30413` fallback:** `UploadAPI` / `AsyncUploadAPI` evaluate all `UploadNodes` / `UploadHosts` / `StoreInfos` (preferring non-`tos-quic-*` hosts first), retry once (`0.25s`) and fall back across clusters on `30413`, strictly verify PUT JSON responses, and forward `uploadRegion` from `authkey`.

## Managed reads, CLI/MCP & doctor (`v0.8.4`)

`RemoteSigner` / `AsyncRemoteSigner` expose hosted managed reads on top of `creator_posts`:

| Method | Endpoint | Cost |
|---|---|---|
| `creator_posts` / `iter_creator_posts` | `/v1/data/creator_posts` | 2 units/page |
| `user_profile` | `/v1/data/user_profile` | 1 unit |
| `comments` / `iter_comments` | `/v1/data/comments` | 2 units/page |
| `video_detail` | `/v1/data/video_detail` | 1 unit |
| `transcript` (optional `lang`) | `/v1/data/transcript` | 1 unit |

All five endpoints are available on every plan (Free and paid; **2,500 units/mo** on Free). Units are charged from the monthly quota on a successful read (failed reads and validation errors are not charged). `user_profile(username=..., sec_user_id=...)` returns `{user, cost}`; `comments(aweme_id, cursor=0, count=20)` returns `{comments, cursor, has_more, cost}`; `raw=True` returns the unnormalized payload. `video_detail(aweme_id)` returns the server payload as-is (`aweme_id`, `desc`, `create_time`, `author`, `video`, `statistics`, `music`, `text_extra`, `source`, `cost`); `transcript(aweme_id, lang="")` returns the server payload as-is (`aweme_id`, `language`, `format`, `cues`, `text`, `tracks`, `webvtt`, `source`, `cost`) and sends `lang` only when non-empty (captionless videos return a valid empty transcript, still 1 unit). `iter_comments` stops at `max_pages`, `limit`, `has_more=false`, an empty page, or a non-advancing cursor, and pays 2 units for each page it fetches.

**CLI:** `tiktokflow managed-profile` accepts a positional `@handle`/username or `sec_user_id` (`MS4w...`) and/or `--sec-user-id`; it calls the managed `user_profile` read and prints `{user, cost}` (1 unit). `tiktokflow managed-comments AWEME_ID` accepts `--cursor 0`, `--count 20` (1-50), `--limit 20` (max total comments), and `--max-pages 1`. With `--max-pages 1` it fetches one page via `comments()`; with `--max-pages > 1` it aggregates via `iter_comments` until `--limit` comments or `--max-pages` pages are reached (raise `--limit` above `--count` to read more than one page). Output is `{aweme_id, comments, cursor, has_more, cost, pages}` where `pages` is the number of pages fetched and `cost` is 2 units/page. `tiktokflow managed-video-detail AWEME_ID` prints full video detail (1 unit) and `tiktokflow managed-transcript AWEME_ID [--lang LANG]` prints parsed WebVTT/cues/text transcript (1 unit); both return the server payload as-is. All commands print JSON to stdout; validation/API errors print a JSON error to stderr and exit nonzero (2 for auth/quota, 1 for other SDK errors).

**MCP:** `managed_profile(username=..., sec_user_id=...)`, `managed_comments(aweme_id, cursor=0, count=20, limit=20, max_pages=1)`, `managed_video_detail(aweme_id)`, `managed_transcript(aweme_id, lang="")`, `full_profile_with_posts(...)`, and `all_creator_posts(...)` expose the same arguments and return shapes; `tiktokflow-mcp` now registers 26 tools (including 4 `shop_*` tools, offline `live_decode_frame`, and 3 `direct_post_*` OAuth tools). **Free-tier smoke test** (creator-posts + managed-profile + managed-comments, 2+1+2 = **5 units** of the free 2,500/mo): `tiktokflow creator-posts @nasa && tiktokflow managed-profile @nasa && tiktokflow managed-comments 7665075736742530317` (NASA profile, posts, and comments live-verified). `managed-video-detail` / `managed-transcript` add 1 unit each for full video detail and parsed transcript.

`tiktokflow doctor` now returns top-level `plan`, `limit`, `remaining`, `reset_at`, and `auth_latency_ms`, plus one `data_routes` entry per `/v1/data/*` route: `status` (`advertised` / `missing` / `unknown`), `cost`, `openapi` and `pricing` flags, and `probed: false`. Route status comes only from the free `GET /openapi.json` and `GET /pricing` documents (plus `GET /v1/auth/check` for the key); doctor never calls `/v1/data/*`, so the route check spends no managed-read units. Unreachable docs yield `unknown` rather than a false `missing`. `--skip-live` stops after the key/quota/docs checks.

## Client examples, high-volume & REST docs (`v0.8.4`)

- [`examples/bulk_profile_edit.py`](examples/bulk_profile_edit.py) — safe, rate-limited bulk edits of nickname, signature and avatar over `JsonAccountStore` + `AsyncAccountFleet` (per-account and global RPM caps, jitter/backoff on throttle errors, retries, dry-run by default; `--apply` required to write). Honest limits: edit-profile writes need real logged-in sessions, and avatar upload adds extra HTTP calls per edit, so start slow and trial on 2-3 accounts first.
- [`examples/live_room_likes.py`](examples/live_room_likes.py) — multi-session Live room likes through the existing `live.like` (`POST /webcast/room/like/`), sequential per session with pacing/jitter, retries/backoff, dry-run by default; optional `--anchor-id` is forwarded only when set (unverified field; omitted by default). Availability depends on a live room and a session/account for which TikTok accepts likes.
- [`docs/HIGH_VOLUME_GUIDE.md`](docs/HIGH_VOLUME_GUIDE.md) + [`examples/multi_key_high_volume.py`](examples/multi_key_high_volume.py) — API-key pool, proxy rotation, RPM/unit sizing and failure handling; works through the 50k requests/day example on Scale (`2,500,000 units/mo`, `100 req/s` burst `1,000`) with concrete key/proxy/concurrency math.
- [`examples/upload_video_proxy.py`](examples/upload_video_proxy.py) — now accepts `--platform android|ios` and `--concurrency N` for parallel uploads; per-account parallel limits are not guaranteed and should be probed conservatively.
- [`docs/OSINT_ENDPOINT_MAP.md`](docs/OSINT_ENDPOINT_MAP.md) — what OSINT/analysis/viewers/downloader/creator needs map to, which transport works, and which are dead ends or not exposed; [`docs/REST_QUICKSTART.md`](docs/REST_QUICKSTART.md) — n8n / curl / JavaScript usage without Python (free key via the bot, auth, `/v1/auth/check`, `/v1/sign`, all managed `/v1/data/*` reads, errors and quota handling).

All five managed reads are public REST (`GET /v1/data/creator_posts`, `/v1/data/user_profile`, `/v1/data/comments`, `/v1/data/video_detail`, `/v1/data/transcript`), share the `X-API-Key`/Bearer auth and cost 2/1/2/1/1 units per successful response respectively (failed reads and validation errors are not charged). `video_detail`/`transcript` use the pool first and fall back to public web data, so they also work without a logged-in Android session.

## Examples & fleet helpers (`v0.8.1`)

`tiktokflow/fleet_stats.py` is part of the installed package and imports cleanly with `from tiktokflow import fleet_stats`. Runnable examples live in [`examples/`](examples/):

- [`session_formats.py`](examples/session_formats.py) — offline save/load across all 6 session formats (`json`, `bundle`, `env`, `account-export`, `store`, `cookies`) for iOS `48.3.0` & Android `48.2.4` ([`docs/SESSION_FORMATS.md`](docs/SESSION_FORMATS.md)).
- [`registration_ip_policy.py`](examples/registration_ip_policy.py) — pre-flight egress probe, `ProxyPool` lease (hash-only ledger), and device-to-egress validation ([`docs/REGISTRATION_IP_POLICY.md`](docs/REGISTRATION_IP_POLICY.md), [`docs/REGISTRATION_DEVICE_POLICY.md`](docs/REGISTRATION_DEVICE_POLICY.md)).
- [`ios_publish_and_idv.py`](examples/ios_publish_and_idv.py) — import an iOS `48.3.0` session with `network_region`, publish photo (`photo_payload_mode="v084"`, `gzip_body=True`), `LivePhotoSlide` carousel, or video (`video_parity=True`, `gzip_body=True`), and handle Passport `2135` (`IdentityVerificationRequired`, `idv_challenges()`, `idv_authenticate()`, `replay_login()`).

- [`creator_monitor.py`](examples/creator_monitor.py) — poll creators for new posts, persist seen `aweme_id`s in JSON state, and deliver each new post as a webhook POST or JSONL (`--once`, `--dry-run`, `--backend signer|web`). Uses `RemoteSigner.creator_posts` (or `WebClient` fallback); CLI: `tiktokflow creator-posts @handle --count 20` (all plans incl. Free; 2 quota units per page).

- [`fleet_stats_collector.py`](examples/fleet_stats_collector.py) — bulk creator-profile / video-stats / transcript collector over `JsonAccountStore` and `AsyncAccountFleet`.

  ```bash
  python examples/fleet_stats_collector.py --accounts accounts.json --creator @tiktok --video 7234567890123456789 --dry-run
  ```

- [`upload_video_proxy.py`](examples/upload_video_proxy.py) — upload local video through a single proxy or rotating HTTP/SOCKS5 pool (sync/async), with quota handling.

  ```bash
  python examples/upload_video_proxy.py clip.mp4 --title "My clip" --proxy "socks5://proxy.example:1080" --dry-run
  ```

- [`direct_post_publish.py`](examples/direct_post_publish.py) — zero-device OAuth Direct Post CLI (`--creator-info`, `--video-file`, `--publish-id`, `--poll-status`, `--dry-run`; uses `TIKTOK_OAUTH_ACCESS_TOKEN` or `TIKTOK_ACCESS_TOKEN`).

  ```bash
  python examples/direct_post_publish.py --creator-info --dry-run
  ```

- [`direct_post_oauth.py`](examples/direct_post_oauth.py) — official OAuth Direct Post API with `PostStatus` polling; uses `TIKTOK_ACCESS_TOKEN`, not a signing key.

  ```bash
  python examples/direct_post_oauth.py clip.mp4 --title "My clip" --privacy SELF_ONLY --duration-sec 14.2 --consent --dry-run
  ```

Full CLI flags, proxy rotation, quota behavior and exit codes are documented in each script's module docstring and the [README examples section](README.md#example-scripts).

## Roadmap

Roughly in order. No committed dates.

1. **Sticky writes** — hosted on-device executor that routes follow / like / comment through a real Android device. The SDK will keep the same API; `tt.social.follow(user_id)` will persist. Opt-in via a flag or a separate client.
2. ~~**Registration flow**~~ — shipped 2026-12-12: `register_email_account()` with pluggable mailboxes and a local bdturing slide solver. Remaining: residential-proxy adapter and a live success-rate measurement; still not a substitute for a real device at volume.
3. **DM parity** — re-verify every DM method against live traffic, mark unverified ones honestly.
4. **iOS parity** — `register_device` v4, `IOSDevice`, `AsyncIOSClient`, and full 13-module parity shipped; remaining gap is `HybridOracleClient` UI bridge (currently Android-only).
5. ~~**Per-key usage & quota visibility**~~ — shipped in `v0.6.0`–`v0.8.0`: `/usage` and `/upgrade` in `@tiktok_private_api_bot`, `GET /v1/auth/check`, `X-Quota-*` headers, `QuotaExceededError`, `tiktokflow quota`, `tiktokflow doctor`, `v0.7.0` `AsyncUploadAPI` VOD/ImageX rewrite, `DirectPostAPI`, `validate_video_file`, `transcript()`, `download()`, `iter_*` pagination, expanded CLI/MCP tools, plus `v0.8.0` `AsyncWebClient`, full `WebClient` read parity, `iter_public_posts`, anonymous `search` web fallback, `AccountStore` / `AsyncAccountFleet`, and unified `from_session()`; `v0.8.1` documents runnable examples for fleet stats, proxy upload and OAuth direct post; `v0.8.2` adds managed `user_profile`/`comments` reads, free-tier managed-read access, and doc-based `doctor` route status; `v0.8.3` adds `creator-posts`/`managed-profile`/`managed-comments` CLI and MCP coverage, a one-command free-tier smoke test, and fixes upload privacy-mode/create-payload parity for iOS and Android.
6. **Rust signing module (server-side)** — faster, harder to extract. Opt-in on the service, no client change.
7. **Public release-guard tooling** — the fail-closed guard that keeps private code out of the public SDK is open-sourceable as a standalone tool.

## How to help

Pull requests welcome. Issues even more so.

**Highest leverage right now:**

- **Sticky-writes executor** — if you have an Android device farm or a redroid setup and want to help bridge writes, say hi.
- **Captcha solver integrations** — beyond 2captcha / RuCaptcha, support for other solver services or local models.
- **Endpoint re-verification** — pick a 🟡 cell, confirm against live traffic, open an issue or a PR with the status change.
- **iOS gaps** — anything that works on Android and should work on iOS but does not.
- **Documentation** — real-world examples (`examples/`), common gotchas, migration notes.
- **Tests** — the SDK ships with a test suite; adding scenarios for your use case helps everyone.

**Lower-touch:**

- open an issue when something you expected to work doesn't
- send PRs with typo and docs fixes
- share your use case on [Discussions](https://github.com/molkex/tiktok-private-api/discussions) — it helps prioritize

## Non-goals

- an all-in-one TikTok automation suite — the SDK gives you the endpoints; the orchestration layer is yours
- cracking TikTok's captcha for free — captcha-solving will stay opt-in and relies on external paid services
- hiding what we do on the signing side — the signing service is a hosted convenience, you can run your own against the same API

## Contact

- bot (keys, support): [@tiktok_private_api_bot](https://t.me/tiktok_private_api_bot)
- maintainer: [@mxmtkchk](https://t.me/mxmtkchk)
- issues: https://github.com/molkex/tiktok-private-api/issues
- security: see [`SECURITY.md`](https://github.com/molkex/tiktok-private-api/blob/main/SECURITY.md)
