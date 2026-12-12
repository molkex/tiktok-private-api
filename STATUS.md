# Project status & roadmap

This SDK is early. Reads work well, logins work, writes are a problem.
This page is the honest truth about every endpoint and about what we need help with.

**Access:** a free API key, no payment — message [@tiktok_private_api_bot](https://t.me/tiktok_private_api_bot) and send `/key` (one active key per user). Reads work with the trial key on first run; a key lifts the limits.

Last updated: 2026-12-13 (`v0.5.0`).

## Pure-HTTP zero-device — where it stops

With just an API key — no phone, no emulator, no login — these work: all public
**reads**, **search**, and the **remove / neutral** writes
(`unfollow`, `unlike`, `unrepost`, `block`, `remove_follower`), plus uploading
media to storage.

These do **not** work zero-device, no matter how the request is shaped — they
need a real logged-in device running the app:

- add-engagement: `follow`, `like`, `repost`, `comment.publish`, `comment.digg`, `video.collect`
- publishing a post (`create`) and editing your own profile fields
- fresh account registration (device-trust wall)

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
| **feed** | ✅ `for_you` | ✅ `following`, `friends` | — |
| **user** | ✅ `profile_other`, `by_id`, `resolve_username`, `info`, `followers` / `following` (`aid=1988` `web_api` fallbacks) | ✅ `block`, `unblock` | ✅ `profile_self`, `settings`, edits (`nickname`, `signature`, `avatar`, `privacy`, `dm_privacy`, `link_social`) — server throttles rapid edits |
| **video** | ✅ `detail`, `multi_detail`, `stats`, `related` | 🔴 `collect` (returns ok, does not persist) | ✅ `my_posts`, `favorites`, `liked`, `watch_history`, `collections`, `insights`, `delete`, `pin`, `unpin` |
| **search** | ✅ `suggestions` (USDS fallback), `hot_list` (USDS fallback), `users` | 🟡 `general`, `videos`, `music`, `hashtags` (often empty without login) | ✅ `search_history` |
| **music** | ✅ `detail`, `videos`, `search`, `hot` (USDS), `recommended` (`/aweme/v1/music/choices/`) | — | ✅ `collect`, `collection`, `user_collected` |
| **comment** | ✅ `list`, `replies` (`aid=1988` `web_api` fallbacks) | 🔴 `publish`, `digg` (pure HTTP drops; use `HybridOracleClient`) | ✅ `delete`, `pin`, `unpin` |
| **social** | ✅ `digg_list` | 🔴 `follow`, `like`, `repost`, `dislike`<br>✅ `unfollow`, `unlike`, `unrepost`, `block`, `remove_follower` (removals persist) | ✅ `friend_list`, `recommend_users` |
| **live** | ✅ `recommend` (`/webcast/feed/`), `check_alive`, `gift_list`, `search` | 🟡 `room_enter`, `room_info`, `comment_list`, `comment_send`, `like`, `gift_send`, `room_audience` (migrated to `/webcast/*`) | ✅ `room_create`, `room_finish` (`/webcast/room/create/`, `/webcast/room/ping/anchor/`) |
| **dm** | — | ✅ `send` · 🟡 `send_media`, `mute`, `delete_*`, `recall`, `stranger_*` (not re-verified) | ✅ `conversations`, `messages`, `unread_count`, `mark_read` |
| **upload** | — | — | ✅ `creator_info`, `upload_video`, `upload_photo` (creator account required) |
| **notice** | — | — | ✅ `multi`, `count`, `inbox`, `delete`, `shield` |
| **passport** | — | ✅ `email_login`, `sms_login`, `user_login`, `mobile_login`, `oauth_login`, `qr_*` (sessions)<br>🟡 `email_register` + `register_email_account()` flow (mailbox -> code -> register -> enroll), local slide-captcha solver; device-trust wall still rejects many fresh IPs<br>🔴 `register_mobile`, `register_username` (captcha + device-trust wall, pure HTTP success rate is very low) | ✅ `change_password`, `TOTP`, `logout`, `refresh_session`, `switch_account` |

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
(`core.mailbox.MailTm`, `core.mailbox.InboxKitten`; anything with `address()` +
`wait_code()` works).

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

## Platforms

| | Android | iOS |
|---|---|---|
| device fingerprint | ✅ full, own `register_device` and `activation` | ✅ own `register_device` (v4), `IOSDevice`, and transport |
| transport | ✅ sync + async (`bare=True` MSSDK, 100% parity) | ✅ sync + async (100% parity) |
| 13 API modules | ✅ same for both (incl. `effect`, `/webcast/*` `live`) | ✅ same for both |
| engagement writes | ✅ `HybridOracleClient` / `AsyncHybridOracleClient` (live-verified) | 🟡 reads/enrollment live; UI oracle Android-only |
| select | `TikTokAPI(platform="android")` (default) | `TikTokAPI(platform="ios")` |

## Reliability

- rate: 1000 req/s burst 5000 per key, no monthly cap
- httpx retries 429s with backoff, honors `Retry-After`
- optional per-process `rate_limit=` or `RateLimiter` (default 2 r/s, burst 5) when you want to be nice to TikTok
- the sign-service is operated by a single person right now — downtime happens, usually under a minute

## Roadmap

Roughly in order. No committed dates.

1. **Sticky writes** — hosted on-device executor that routes follow / like / comment through a real Android device. The SDK will keep the same API; `tt.social.follow(user_id)` will persist. Opt-in via a flag or a separate client.
2. ~~**Registration flow**~~ — shipped 2026-12-12: `register_email_account()` with pluggable mailboxes and a local bdturing slide solver. Remaining: residential-proxy adapter and a live success-rate measurement; still not a substitute for a real device at volume.
3. **DM parity** — re-verify every DM method against live traffic, mark unverified ones honestly.
4. **iOS parity for register / activation** — currently iOS reuses the Android device layer where it can; closing the gap.
5. **Per-key usage dashboard** — see your own calls, top endpoints, device fingerprints. Admin side already collects it, user side exposed through the bot's `/stats`.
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
