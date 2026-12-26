# tiktok-private-api

[![status](https://img.shields.io/badge/status-early--but--usable-orange)](https://github.com/molkex/tiktok-private-api/blob/main/STATUS.md)
[![python](https://img.shields.io/badge/python-%E2%89%A53.11-blue)](https://pypi.org/project/tiktok-private-api/)
[![pypi](https://img.shields.io/pypi/v/tiktok-private-api)](https://pypi.org/project/tiktok-private-api/)
[![license](https://img.shields.io/badge/license-MIT-green)](https://github.com/molkex/tiktok-private-api/blob/main/LICENSE)
[![telegram](https://img.shields.io/badge/key%20bot-%40tiktok__private__api__bot-26A5E4?logo=telegram)](https://t.me/tiktok_private_api_bot)
[![updates](https://img.shields.io/badge/updates-Telegram%20channel-26A5E4?logo=telegram)](https://t.me/+A6fmFUKtiDlhMzZi)

A Python SDK for the private TikTok mobile API — the same endpoints the
Android and iOS apps use. Pure HTTP from your machine; request signing
(X-Argus / X-Ladon / X-Gorgon / X-Khronos / device fingerprint) runs on a
hosted service you call with an API key. Requests to TikTok leave your IP,
not ours.

> **Free tier + self-serve upgrades:** grab a free key (**2,500 req/month**) via
> [@tiktok_private_api_bot](https://t.me/tiktok_private_api_bot) (`/key`), check usage with `/usage`,
> or upgrade anytime with `/upgrade` (from **$19/mo**). Runs on **Linux / macOS / Windows**
> (Python >=3.11, zero emulators). Reads and logins work well; writes like follow/like/comment are a
> known dead end on pure HTTP. See [**STATUS.md**](https://github.com/molkex/tiktok-private-api/blob/main/STATUS.md)
> for the honest capability matrix, dead ends, roadmap, and how to help.
>
> **Ecosystem:** [tiktok-private-api](https://github.com/molkex/tiktok-private-api) ·
> [instagram-private-api](https://github.com/molkex/instagram-private-api) ·
> [threads-private-api](https://github.com/molkex/threads-private-api) ·
> [mcp-flow-google](https://github.com/molkex/mcp-flow-google)

```bash
pip install tiktok-private-api
```

```python
from tiktokflow import TikTokAPI

tt = TikTokAPI(api_key="sk_live_...")
feed = tt.feed.for_you(count=10)
for v in feed["aweme_list"]:
    print(v["author"]["unique_id"], v["statistics"]["digg_count"], v["desc"][:60])
```

That's it — no phone, no emulator, no login. The client mints a fresh
device on first use.

## Get a key & Pricing

Open [`@tiktok_private_api_bot`](https://t.me/tiktok_private_api_bot) on
Telegram, send `/key`, and save the key it replies with (shown once). Use `/usage`
to inspect your monthly usage or `/upgrade` to unlock higher volume (0%-fee direct
USDT on TRC20/BEP20/TON/Solana) — or check from the terminal with `tiktokflow quota`.

| Plan | Price | Monthly Quota | Rate Limit | Best For |
|---|---|---|---|---|
| **Free** | `$0` | `2,500 req/mo` | `2 req/s` (burst `20`) | Evaluation, hobby scripts, CI smoke tests |
| **Starter** | `$19 / mo` | `100,000 req/mo` (`$0.19 / 1k`) | `10 req/s` (burst `100`) | Indie scrapers, AI shorts builders |
| **Pro** | `$49 / mo` | `500,000 req/mo` (`$0.10 / 1k`) | `30 req/s` (burst `300`) | Agencies, affiliate SaaS, multi-account pipelines |
| **Scale** | `$149 / mo` | `2,500,000 req/mo` (`$0.06 / 1k`) | `100 req/s` (burst `1,000`) | High-volume data pipelines & farms |
| **PAYG** | `$10 / 25k` | Non-expiring credits | `15 req/s` (burst `150`) | Spiky or seasonal workloads |

Bot commands: `/key`, `/usage`, `/upgrade`, `/rotate`, `/revoke`, `/stats`.
Updates & releases — [Telegram channel](https://t.me/+A6fmFUKtiDlhMzZi).
Custom volume or invoices — ping [`@mxmtkchk`](https://t.me/mxmtkchk).

## AI Agents (CLI, MCP, SKILL.md, llms.txt)

Use the built-in JSON CLI (included with `pip install tiktok-private-api`), the
optional stdio MCP server, or the agent docs ([SKILL.md](SKILL.md) and [llms.txt](llms.txt)):

```bash
export TIKTOKFLOW_API_KEY="sk_live_..."
tiktokflow quota
tiktokflow user tiktok
tiktokflow video 7295000000000000000
tiktokflow search "ai video" --count 10
tiktokflow feed --count 10
tiktokflow live-decode --hex <PUSH_FRAME_HEX>   # offline pure-Python PushFrame decoder
tiktokflow session export --in device.json --out session.env --format env  # 6 formats (0600)
tiktokflow session import --in gg_export.json --out bundle.json --format bundle
tiktokflow session convert --in bundle.json --out accounts.json --format store --account-id main
tiktokflow session info --in bundle.json        # redacted summary (no secrets)
tiktokflow direct-post-accounts                 # list stored OAuth accounts (masked tokens)
tiktokflow direct-post-creator-info            # OAuth Direct Post (uses TIKTOK_ACCESS_TOKEN)
tiktokflow direct-post-status <PUBLISH_ID>     # check existing OAuth Direct Post job
tiktokflow direct-post-publish clip.mp4 --title "My clip" --privacy SELF_ONLY --duration-sec 14.2 --consent
```

Run as a stdio MCP server for Claude Code / Cursor / Codex:

```bash
pip install "tiktok-private-api[mcp]"
TIKTOKFLOW_API_KEY="sk_live_..." tiktokflow-mcp
```

Tools exposed by `tiktokflow-mcp` (26 tools): `get_user`, `get_video`, `search_videos`, `get_feed`,
`get_user_posts`, `get_comments`, `get_transcript`, `get_trending`, `get_music`,
`get_hashtag`, `get_quota`, `creator_posts`, `managed_profile`, `managed_comments`,
`managed_video_detail`, `managed_transcript`, `full_profile_with_posts`,
`all_creator_posts`, `shop_search_products`, `shop_product_detail`,
`shop_product_reviews`, `shop_seller_info`, `live_decode_frame`,
`direct_post_creator_info`, `direct_post_status`, `direct_post_publish`.
The managed tools (`creator_posts`, `managed_profile`, `managed_comments`,
`managed_video_detail`, `managed_transcript`, `full_profile_with_posts`,
`all_creator_posts`) run on all plans incl. Free — see the managed reads section
below for costs and return shapes. `shop_*` tools are region-dependent and use
offline-verified contract framing (provisional until live-captured).
`live_decode_frame` runs completely offline (pure Python, no API key or network).
`direct_post_*` tools call TikTok's official OAuth Direct Post API
(`TIKTOK_ACCESS_TOKEN` / `access_token_file`, zero signing key or mobile session).

### Managed reads (creator posts, profiles, comments, video detail, transcript)

Hosted read-only endpoints that use the server's session pool — no account
pool or login on your side. They are available on every plan including Free
and paid (`2,500 units/mo` on Free); each successful call is charged from the
monthly quota: `creator_posts` **2 units/page**, `user_profile` **1 unit**,
`comments` **2 units/page** (and `iter_comments` **2 units per page fetched**),
`video_detail` **1 unit**, `transcript` **1 unit**.

```python
from tiktokflow import DEFAULT_SIGNING_SERVER
from tiktokflow.transport.signer import RemoteSigner

signer = RemoteSigner(DEFAULT_SIGNING_SERVER, "sk_live_...")

page = signer.creator_posts("MS4wLjABAAAA...", count=20)  # {aweme_list, has_more, max_cursor, cost}
profile = signer.user_profile(username="@tiktok")         # {user, cost}
page = signer.comments("7300000000000000001", count=20)   # {comments, cursor, has_more, cost}
video = signer.video_detail("7300000000000000001")        # {aweme_id, desc, author, video, statistics, music, ..., cost}
subs = signer.transcript("7300000000000000001", lang="eng-US")  # {aweme_id, language, cues, text, webvtt, ..., cost}

for comment in signer.iter_comments("7300000000000000001", max_pages=3, limit=50):
    print(comment["cid"], comment["text"])

# Managed creator pagination: accepts a sec_user_id (MS4wLjAB...) or @handle/username
for post in signer.iter_creator_posts("@nasa", max_pages=5, count=20, max_items=60):
    print(post["aweme_id"], post.get("desc", ""))

posts = signer.all_creator_posts("@nasa", max_pages=10, count=20, max_items=100)
bundle = signer.full_profile_with_posts("@nasa", max_pages=5, count=20, max_items=100)
# bundle -> {user, sec_user_id, posts, post_count, pages_fetched, has_more, next_cursor, cost}
```

`iter_creator_posts`, `all_creator_posts`, and `full_profile_with_posts` accept
either a `sec_user_id` (`MS4wLjAB...`) or a `@handle`/username (resolved via
managed `user_profile` for 1 quota unit before the first page call), guard
against cursor cycles, and support `max_pages` (default `10` on
`iter_creator_posts`, `50` on `all_creator_posts`/`full_profile_with_posts`;
`None` = no page cap), `count` (1–50), and `max_items` (`full_profile_with_posts`
also takes `raw_profile=True` and makes a single `user_profile` call).

`user_profile` accepts `username` and/or `sec_user_id` (whitespace and a leading
`@` are stripped). `comments` takes `aweme_id`, `cursor=0`, `count=20` (1–50).
Pass `raw=True` for the unnormalized server payload. `iter_comments` validates
eagerly and stops at `max_pages` (default 10), `limit`, an empty page,
`has_more=false`, or a non-advancing cursor. Async equivalents live on
`AsyncRemoteSigner`. `video_detail(aweme_id)` returns the server payload as-is
(video metadata, author, stats, music, `text_extra`, `source`, `cost`);
`transcript(aweme_id, lang="")` returns the server payload as-is (`language`,
`format`, `cues`, `text`, `tracks`, `webvtt`, `source`, `cost`), sending
`lang` only when non-empty; captionless videos return a valid empty transcript
(still 1 unit).

CLI and MCP expose all five managed endpoints (all plans incl. Free; JSON output):

```bash
# Free-tier smoke test (creator-posts + managed-profile + managed-comments: 2+1+2 = 5 units of 2,500/mo)
tiktokflow creator-posts @nasa && tiktokflow managed-profile @nasa && tiktokflow managed-comments 7665075736742530317

tiktokflow creator-posts @handle --count 20          # 2 units/page; --max-pages N aggregates
tiktokflow creator-posts @nasa --all --max-items 40  # iter via all_creator_posts (1 + 2/page)
tiktokflow full-profile @nasa --count 20 --max-pages 3  # profile + paginated posts (1 + 2/page)
tiktokflow managed-profile @nasa                    # 1 unit -> {user, cost}
tiktokflow managed-profile --sec-user-id MS4w...    # positional sec_user_id also accepted
tiktokflow managed-comments 7665075736742530317     # 2 units -> {aweme_id, comments, cursor, has_more, cost, pages}
tiktokflow managed-comments 7665075736742530317 --count 20 --limit 50 --max-pages 3
tiktokflow managed-video-detail 7665075736742530317 # 1 unit -> server video payload as-is
tiktokflow managed-transcript 7665075736742530317 --lang eng-US  # 1 unit -> WebVTT/cues/text
```

`managed-profile` accepts a `@handle`/username or a `sec_user_id` (`MS4w...`)
positionally and/or via `--sec-user-id` (a username and a `sec_user_id` may be
combined). `creator-posts --all` switches to `RemoteSigner.all_creator_posts`
(default `--max-pages 50`, optional `--max-items`, resolving `@handle` via
managed `user_profile` and returning `{identifier, aweme_list, post_count}`).
`full-profile` calls `RemoteSigner.full_profile_with_posts` (default
`--max-pages 50`, `--max-pages 0` for profile only, optional `--max-items` and
`--raw-profile`) and prints `{user, sec_user_id, posts, post_count,
pages_fetched, has_more, next_cursor, cost}`. `managed-comments` defaults to one page (`--cursor 0 --count 20 --limit 20
--max-pages 1`); with `--max-pages > 1` it aggregates pages via `iter_comments`
until `--limit` comments or `--max-pages` pages are reached (raise `--limit` above
`--count` to read more than one page; `--count` is 1-50). Each fetched page costs
2 units; `pages` in the output is the number of pages fetched and `cost` is the
total units charged. `managed_profile` and `managed_comments` are also MCP tools
with the same arguments and return shapes:
`managed_profile(username=..., sec_user_id=...)` and
`managed_comments(aweme_id, cursor=0, count=20, limit=20, max_pages=1)`.
`managed-video-detail` and `managed-transcript` print the server video/transcript
payloads as-is (1 unit each); `--lang` is optional and omitted when empty.
`managed_video_detail` and `managed_transcript` are also MCP tools with the same
arguments: `managed_video_detail(aweme_id)` and
`managed_transcript(aweme_id, lang="")`.
If a managed-read endpoint returns HTTP `503` (e.g. `managed_read_unavailable`),
the SDK raises `ManagedReadUnavailableError` (a `ServerError` subclass with
`.endpoint`, `.retry_after`, and `.charged=False` — `503` responses are not
billed).

Monitor creators for new posts and deliver JSON webhooks/JSONL with
[`examples/creator_monitor.py`](examples/creator_monitor.py) (`--once`, `--dry-run`).

## Molkex Social Suite

| Project | Role | Repo |
|---|---|---|
| **tiktok-private-api** | TikTok Android / iOS / Web SDK, CLI & MCP | [molkex/tiktok-private-api](https://github.com/molkex/tiktok-private-api) |
| **instagram-private-api** | Instagram Private API SDK & MCP | [molkex/instagram-private-api](https://github.com/molkex/instagram-private-api) |
| **threads-private-api** | Threads Private API SDK | [molkex/threads-private-api](https://github.com/molkex/threads-private-api) |
| **mcp-flow-google** | Google Flow / Veo / Imagen MCP for AI video & image generation | [molkex/mcp-flow-google](https://github.com/molkex/mcp-flow-google) |

## What works without login

Public reads work on a freshly minted device, no TikTok account needed:

| Module          | Methods                                                                                     |
|-----------------|---------------------------------------------------------------------------------------------|
| `tt.feed`       | `for_you`                                                                                   |
| `tt.user`       | `profile_other`, `info`, `resolve_username`, `follower_list`, `following_list`              |
| `tt.video`      | `detail`, `multi_detail`, `stats`                                                           |
| `tt.comment`    | `list`, `replies` (auto `web_api` fallback)                                                 |
| `tt.search`     | `general`, `general_stream` (`/aweme/v2/search/general/stream/` with legacy fallback), `users`, `videos`, `suggestions`, `hot_list`, `hashtag_search`, `hashtag_detail`, `hashtag_videos`, `music` |
| `tt.music`      | `detail`, `videos`, `search`, `recommended`, `hot`                                          |
| `tt.live`       | `recommend`, `check_alive`, `gift_list`, `room_info`, `search` (`/webcast/*`)               |
| `tt.effect`     | `detail`, `videos`                                                                          |
| `tt.social`     | `digg_list`, `recommend_users`                                                              |

```python
tt = TikTokAPI(api_key="sk_live_...")

# Pull a user profile + their recent posts via resolve_username
me = tt.user.info(username="tiktok")
print(me["user"]["follower_count"])

# Grab video details
detail = tt.video.detail("7295...8832")

# Trending hashtags
hot = tt.search.hot_list()

# Live rooms
rooms = tt.live.recommend(count=10)
```

## What needs a logged-in account

Owned content, writes, DMs, uploads, notifications:

| Module       | Needs login                                                                              |
|--------------|------------------------------------------------------------------------------------------|
| `tt.user`    | `profile_self`, `settings`, `set_nickname`, `set_signature`, `set_unique_id`, `upload_avatar`, `privacy_settings`, `set_*` |
| `tt.feed`    | `following`, `friends`, `nearby`                                                         |
| `tt.video`   | `my_posts`, `favorites`, `collect`, `uncollect`, `list_collections`, `delete`, `pin`, `unpin`, `liked`, `watch_history`, `private_list` |
| `tt.comment` | `publish`, `delete`, `digg`                                                              |
| `tt.social`  | `follow`, `unfollow`, `like`, `unlike`, `block`, `unblock`, `friend_list`, `repost`, `unrepost`, `remove_follower` |
| `tt.dm`      | **5 read-only inbox methods live-verified (`status_code=0 OK`, `POST` IM protobuf):** `conversations`, `unread_count`, `stranger_conversations`, `conversation_detail`, `messages` · writes: `send`, `send_image`, `send_video`, `mark_read` |
| `tt.upload`  | `creator_info`, `upload_video`, `upload_photo`                                           |
| `tt.notice`  | `multi`, `count`, `inbox`, `delete`, `shield`                                            |
| `tt.live`    | `room_create`, `room_enter`, `room_leave`, `comment_send`, `gift_send`, `like`, `room_audience` |
| `tt.music`   | `collect`, `collection`, `user_collected`                                                |

Login options via `tt.passport`:

```python
tt = TikTokAPI(api_key="sk_live_...")

# Email + password
tt.passport.email_login("user@example.com", "password")

# SMS: request code, then login
tt.passport.send_sms_code("+15551234567", scene="login")
tt.passport.sms_login("+15551234567", "123456")

# Username + password
tt.passport.username_login("tiktokuser", "password")

# After login, cookies live on tt.device — save for reuse
tt.device.save_session_env("~/.secrets.env")

# Later:
from tiktokflow.android.device import Device
d = Device()
d.load_session_env("~/.secrets.env")
tt = TikTokAPI(api_key="sk_live_...", device=d)
```

TikTok sometimes shows a slide captcha during login, SMS send, or registration.
The SDK includes a **local slide-captcha solver** (`core/bdturing.py`, enabled by
default), including the live-verified TikTok 48.x ChaCha20 `edata` codec
(`encode_edata_48` / `decode_edata_48`, `288px` coordinate scaling, `use_48=True`,
verified live `code=200, msg_sub_code="success"`) — install the optional extras to use it:

```bash
pip install "tiktok-private-api[captcha]"        # numpy + Pillow
pip install "tiktok-private-api[captcha-fast]"   # + opencv-python-headless
```

Set `TIKTOKFLOW_AUTO_CAPTCHA=0` to disable auto-solving and pass a `captcha=`
ticket manually, or set `RUCAPTCHA_API_KEY` for external 2captcha/rucaptcha solving.
For email account registration + MSSDK cold-start enrollment, see
`tiktokflow.api.registration.register_email_account` and `tt.enroll()`.

#### Passport IDV (`error_code=2135`) handling (`v0.9.8`–`v0.9.10`)

On iOS `48.3.0`, Passport login keeps `aid`/`app_name` in the query and `aid`
in `X-Argus` (preventing false `1011 Account doesn't exist` errors). When TikTok
accepts credentials from a new device/IP but requests Identity Verification
(`error_code=2135`, header `x-tt-verify-idv-decision-conf`), the SDK **does
not** treat it as a captcha: it attaches normalized `resp["idv"]` and lets you
opt into `IdentityVerificationRequired` via `PassportAPI.raise_if_idv(resp)`:

```python
from tiktokflow.api.passport import PassportAPI, idv_factor, idv_factors
from tiktokflow.errors import IdentityVerificationRequired

try:
    resp = tt_ios.passport.user_login(email="user@example.com", password="password")
    PassportAPI.raise_if_idv(resp)
except IdentityVerificationRequired as exc:
    # Read-only challenge probe (live-verified on iOS 48.3.0):
    challenges = tt_ios.passport.idv_challenges(exc.passport_ticket)
    email = idv_factor(challenges, factor="email") or idv_factor(exc.decision_conf, factor="email")
    # Completion + replay helpers (covered by offline mocked tests only):
    if email:
        tt_ios.passport.idv_authenticate(exc.passport_ticket, email["pseudo_id"], email["type"], action=3)
        # ... after receiving the OTP code:
        tt_ios.passport.idv_authenticate(
            exc.passport_ticket, email["pseudo_id"], email["type"], action=4, code="123456"
        )
        if exc.need_replay:
            resp = tt_ios.passport.replay_login(
                email="user@example.com",
                password="password",
                passport_ticket=exc.passport_ticket,
                verify_ticket=exc.verify_ticket,
            )
```

Verification status: `idv_challenges()` is **live-verified**; full
`idv_authenticate()` + `replay_login()` completion is **covered by offline tests
only** (live end-to-end IDV completion has not yet been re-run against a real
account challenge). See [`examples/ios_publish_and_idv.py`](examples/ios_publish_and_idv.py).

## Publish a video over HTTP with Direct Post

`DirectPostAPI` and `AsyncDirectPostAPI` use the [TikTok Content Posting
API](https://developers.tiktok.com/docs/en/content-posting-api-get-started).
They run without a mobile client, remote signer, browser or device. Your app
needs Direct Post enabled and a user OAuth access token for `video.publish`.
The SDK signing key and mobile cookies cannot grant this permission.

Fetch `creator_info()` when showing the creator a preview. Display the account,
ask them to choose an available privacy level, and collect their consent for
this particular video. Follow TikTok's [content sharing guidelines](https://developers.tiktok.com/docs/en/content-sharing-guidelines)
for interaction options, disclosures and music permissions. Unaudited clients
are restricted to private accounts and `SELF_ONLY`.

```python
import os
from tiktokflow.api import DirectPostAPI, VideoPost, VideoTransferError


def publish_selected_video(path, measured_seconds, show_preview_and_get_choices):
    with DirectPostAPI(os.environ["TIKTOK_ACCESS_TOKEN"]) as api:
        creator = api.creator_info()
        # Your app provides this UI callback. Return None if the user cancels.
        choices = show_preview_and_get_choices(path, creator)
        if choices is None:
            return None
        # choices contains title, privacy_level, consent and any optional flags.
        post = VideoPost(creator_username=creator["creator_username"],
                         duration_sec=measured_seconds, **choices)
        try:
            return api.publish_video(path, post=post)
        except VideoTransferError as exc:
            # Keep the existing job for inspection. Do not resubmit.
            return exc.publish_id
```

Save the returned `publish_id` and check its [status](https://developers.tiktok.com/docs/en/content-posting-api-reference-get-video-status)
separately. The SDK performs one status request per call.

```python
with DirectPostAPI(os.environ["TIKTOK_ACCESS_TOKEN"]) as api:
    result = api.get_status(publish_id)
    if result.published:
        print("Published", result.public_post_ids)
    elif result.status == "FAILED":
        print("Failed", result.fail_reason)
    else:
        print(result.status)
```

Use `async with AsyncDirectPostAPI(...)` and await the same three methods
in async applications. The caller supplies the measured duration and a local
MP4, MOV or WebM file. The SDK checks the current creator settings again
before submitting. The last upload chunk confirms transfer only.
`published` requires `PUBLISH_COMPLETE`. A private post can have no public ID.

#### Multi-account OAuth Direct Post & queue (`v0.9.5`)

`tiktokflow.api.direct_post_oauth` adds refresh-token persistence (owner-only
`chmod 600` JSON store with masked token output), automatic token refresh with
rotation, account selection, retry handling, status polling, and
`DirectPostQueue` / `AsyncDirectPostQueue` for batched video publishing. Both
the CLI (`tiktokflow direct-post-accounts`, plus `--account` / `--accounts-file`
on `direct-post-*` commands) and MCP (`account` / `accounts_file` arguments on
`direct_post_*` tools) support multi-account OAuth stores.

```bash
tiktokflow direct-post-accounts --accounts-file ~/.config/tiktokflow/oauth_accounts.json
tiktokflow direct-post-creator-info --account creator_a --accounts-file ~/.config/tiktokflow/oauth_accounts.json
```

Verification status: OAuth Direct Post, token refresh, and queue orchestration
are **covered by offline tests** (live publication requires your own approved
TikTok app and `video.publish` OAuth token).

## The write caveat (read this before shipping anything)

Follow, like, comment publish, favorite — pure-HTTP writes return **200 OK**
but **TikTok often does not persist them**. The server records the attempt,
checks it against on-device behavioural signals it expects to see from a
real app session (sensor events, app-lifecycle traces, re-entrancy), and
when they are missing it silently drops the write. The response looks
successful.

What this means in practice:

- **Reads are reliable** — zero-device feeds, profiles, searches, video
  metadata, comment lists.
- **Removals are reliable** — `unfollow`, `unlike`, `delete`, `uncollect`,
  `remove_follower` work from pure HTTP.
- **Writes are flaky on pure HTTP** — `follow`, `like`, `comment.publish`, `collect`
  may or may not stick without an on-device execution context.

For MSSDK cold-start enrollment and verified writes, use `tt.enroll()` /
`tt.write_sticky()`. For guaranteed engagement persist (`follow`/`unfollow`/
`like`/`unlike`/`comment`), route writes through an attached on-device worker via
`HybridOracleClient` / `AsyncHybridOracleClient` (`oracle="http://127.0.0.1:8920"`).
For zero-device video publishing without mobile cookies or a signing key, use
TikTok's official OAuth `DirectPostAPI` / `DirectPostQueue` (above).
Ping [`@mxmtkchk`](https://t.me/mxmtkchk) for the on-device worker integration.

## Android vs iOS vs Web

Same SDK entry point across platforms, with dedicated device identity and transport:

```python
# Android (default) & iOS (pure-HTTP register_device v4 + IOSClient)
tt_ios = TikTokAPI(api_key="sk_live_...", platform="ios")
feed = tt_ios.feed.for_you(count=10)

# Web (desktop / mobile_ios / mobile_android) with hosted X-Bogus / X-Gnarly signing
# export TIKTOKFLOW_WEB_SIGNING=1
tt_web = TikTokAPI(api_key="sk_live_...", platform="web")
```

Android and iOS share 100% sync/async parity across all 13 API modules, plus
`client.shop` (`ShopAPI` / `AsyncShopAPI`).
iOS includes the **`48.3.0`** (`build_number="483034"`, `IOSDevice(app_version="48.3.0")`)
and `48.2.0` (`build_number="482000"`) app profiles and
`iOS 16.7.16` (`20H392`) OS build ID alongside `48.0.0`, `47.9.0`,
and `47.1.0` (`IOS_APP_VERSION` remains `"48.0.0"` for backwards compatibility).
Call `client.refresh_device_guard()` (or pass `enroll(include_dsign=True)`) on
`IOSClient` / `AsyncIOSClient` to bootstrap or refresh `device_token` /
`dtoken_sign` via `/service/2/dsign/` while preserving existing `guard_priv_d` /
`ts_sign` credentials (`save_session_env()` also syncs
`TIKTOK_IOS_GUARD_XTT_TOKEN` and `kTTAccountTokenGuard*` aliases). EU/EEA
regions (`DE`, `PL`, `FR`, `GB`, etc.) and EU IDCs route to
`https://log16-normal-no1a.tiktokv.eu/service/2/dsign/` with automatic one-shot
alternate-host retry on `HTTP 403` (verified live on `DE` and `PL`: `HTTP 200`,
`device_token` + `dtoken_sign` issued).

#### iOS `48.3.0` pure-HTTP publishing & session parity (`v0.9.3`–`v0.9.9`)

- **Photo & Live Photo carousels (live-verified on imported iOS sessions through prod sign-service):**
  `upload_photo(..., photo_payload_mode="v084", gzip_body=True)` (sync + async)
  sends `x-bd-content-encoding: gzip` with plain-body signing and
  `X-SS-STUB=MD5(plain)` to `/aweme/v1/create/photo/` (default remains plain).
  Supports mixed static + `LivePhotoSlide` carousels (`.pvt` bundles or
  `(still, motion)` pairs). Verified live against prod (`status_code=0`,
  `bd-tt-error-code=0`).
- **Video publishing (live-verified on imported iOS sessions through prod sign-service):**
  `upload_video(..., video_parity=True, gzip_body=True)` enables iOS `48.3.0`
  write wire parity (`x-common-params-v2`, gzip body, form serialization, and
  omitting the spurious `rpc-persist-pyxis-policy-1` header).
- **Network/store region alignment & session hydration:**
  `IOSDevice.set_network_region("DE")` and
  `IOSClient.from_session(..., build="48.3.0", network_region="DE")` align
  `residence` / `current_region` / `sys_region` / PNS with the proxy egress
  country without altering the account's store region. `IOSDevice.from_dict` and
  `SessionBundle` preserve `raw_cookie_header`, split geo/content/PNS fields,
  `store_country_sign`, and `useastred` IDC routing.
- **Delete parity:** `VideoAPI.delete()` / `AsyncVideoAPI.delete()` now route
  through `write=True` and send `delete_type=1` matching live iOS `48.3.0` deletes.
- **Search stream:** `SearchAPI.general_stream()` (and
  `SearchAPI.general(endpoint="auto"|"legacy"|"stream")`) posts to
  `/aweme/v2/search/general/stream/` with legacy fallback.

On Android, `RemoteSigner.sign` / `AsyncRemoteSigner.sign` (and
`MobileTransport` / `AsyncMobileTransport`) forward optional `aid` and
`license_id` only when explicitly provided. Use `build_android_lite_profile(...)`
from `tiktokflow.profiles` to scaffold an opt-in **TikTok Lite**
(`aid="1340"`, `com.zhiliaoapp.musically.go`) profile — no unverified Lite build
numbers or `license_id` are bundled, so callers must pass verified values (and
an explicit verified `license_id` for `/v1/sign`).

For real-time TikTok Live streams, `tiktokflow.api.live_ws` (also re-exported
from `tiktokflow.api.live`) provides `AsyncLiveStreamClient` and `LiveEvent` with
a pure-Python `PushFrame` / `WebcastResponse` protobuf decoder (raw and gzip),
plus pure-HTTP room discovery via `discover_web_rooms` /
`async_discover_web_rooms` (`https://webcast.tiktok.com/webcast/feed/`, zero
browser, cookies, or signing required — **live-verified**).
`AsyncLiveStreamClient` forwards `proxy`, `cookies`, and `headers`, supports
opt-in `send_enter_room=True`, and is **live-verified** against
`webcast-ws.tiktok.com`. Install `pip install websockets` only when connecting
live without a custom `ws_connect` callable; offline decoding
(`decode_frame_events`, `tiktokflow live-decode`) uses only the Python standard
library.

For TikTok Shop read endpoints, `ShopAPI` / `AsyncShopAPI`
(`tiktokflow.api.shop`, wired as `client.shop` on Android and iOS sync/async
clients) expose `product_detail`, `product_reviews`, `seller_products`,
`seller_info`, and `search_products`. Endpoint paths target Shop-enabled regions
(`US`, `GB`/`UK`, `ID`, `MY`, `PH`, `SG`, `TH`, `VN`) and `oec*` / Shop risk
gates; live verification requires a Shop-enabled `GB`/`US` proxy and Shop
account (currently provisional, offline-verified contract framing).

On `WebClient` / `AsyncWebClient`, pass `raise_on_block=True` (or set the
`raise_on_block` property) to raise `WebUnavailableError` (a `ServerError`
subclass with `.url`, `.reason`, and `.retry_after`) when TikTok's web front
returns a `Site Maintenance` page or an empty HTTP `200` response. With the
default `raise_on_block=False`, read helpers return empty/blocked results and
record the reason in `client.last_block_reason` (`download_video` still raises
`WebUnavailableError` when no media URL is available because of a block).

## Rate limits & quota visibility

- **Per-plan rate & monthly caps:** Limits follow your active plan (`2 req/s` · `2,500/mo` on Free up to `100 req/s` · `2.5M/mo` on Scale).
- **Live quota headers:** Signing responses include `X-Plan`, `X-Quota-Limit`, `X-Quota-Remaining`, and `X-Quota-Reset` (stored on `signer.last_quota`). The SDK emits a `UserWarning` once when remaining quota reaches `<= 20%`.
- **Actionable exceptions:** Exhausting your monthly cap or PAYG balance returns HTTP `402` and raises `QuotaExceededError` (a `RateLimitError` subclass with `.plan`, `.limit`, `.remaining`, `.reset_at`, `.upgrade_url`). Per-second bursts return HTTP `429` (`RateLimitError`).
- **The limit is global per key**, not per process — running two workers shares the same bucket.
- **Doctor:** `tiktokflow doctor` reports top-level `plan`, `limit`, `remaining`, `reset_at`, and `auth_latency_ms`, plus a `data_routes` entry per `/v1/data/*` route with `status` (`advertised` / `missing` / `unknown`), `cost`, `openapi` and `pricing` flags, and `probed: false`. Route status comes only from the free `GET /openapi.json` and `GET /pricing` documents (plus `GET /v1/auth/check`), so the route check never calls `/v1/data/*` or spends managed-read units; unreachable docs yield `unknown` rather than a false `missing`. Use `--skip-live` to skip the feed/profile live reads.

Need higher throughput or dedicated capacity? Ping [`@mxmtkchk`](https://t.me/mxmtkchk) or run `/upgrade` in [`@tiktok_private_api_bot`](https://t.me/tiktok_private_api_bot).

## Example scripts

Runnable end-to-end examples live in [`examples/`](examples/):

- [`session_formats.py`](examples/session_formats.py) — save/load iOS `48.3.0` & Android `48.2.4` sessions across flat device JSON, `SessionBundle` JSON, `.env`, `lc-account-export/1` and multi-account stores (offline, synthetic).
- [`registration_ip_policy.py`](examples/registration_ip_policy.py) — pre-flight egress IP probe, `ProxyPool` lease (hash-only ledger, masked output), and device-to-egress geo validation before zero-device signup.
- [`ios_publish_and_idv.py`](examples/ios_publish_and_idv.py) — import an iOS `48.3.0` session with `network_region`, publish a photo (`photo_payload_mode="v084"`, `gzip_body=True`), `LivePhotoSlide` carousel, or video (`video_parity=True`, `gzip_body=True`), and handle Passport `2135` (`IdentityVerificationRequired`, `idv_challenges()`, `idv_authenticate()`, `replay_login()`).
- [`ios_live_photo_carousel.py`](examples/ios_live_photo_carousel.py) — pure-HTTP iOS mixed static + Live Photo carousel publisher with post-publish `verify_live_photo_slide` verification.
- [`fleet_stats_collector.py`](examples/fleet_stats_collector.py) — bulk creator-profile, video-stats and transcript collector built on `JsonAccountStore`, `AsyncAccountFleet` and the reusable `tiktokflow.fleet_stats` helpers (`from tiktokflow import fleet_stats`).
- [`upload_video_proxy.py`](examples/upload_video_proxy.py) — upload a local video through one proxy or a rotating HTTP/SOCKS5 pool, sync or async, with quota reporting and dry-run validation.
- [`direct_post_publish.py`](examples/direct_post_publish.py) — zero-device OAuth Direct Post CLI (`--creator-info`, `--video-file`, `--publish-id`, `--poll-status`, `--dry-run`; uses `TIKTOK_OAUTH_ACCESS_TOKEN` or `TIKTOK_ACCESS_TOKEN`, safe read-only default).
- [`direct_post_oauth.py`](examples/direct_post_oauth.py) — publish through TikTok's official OAuth Direct Post API (no signing key or mobile session needed) and poll `PostStatus` until complete.

`upload_video` and `upload_photo` accept `privacy` modes `0` public, `1` private/self-only, `2` friends and `4` only subscribers (string aliases such as `"public"`, `"private"`, `"friends"` are accepted too). The SDK sends matching `is_private` and `initial_privacy_status` values on both iOS and Android, always sends `cover_tsp` in float seconds, carries `video_width`/`video_height`, `music_id` and rich hashtag markup through the shared create builders, and derives photo dimensions from the selected cover image. Photo carousels publish through `/aweme/v1/create/aweme/` with `aweme_type=150`, `image_post_info` and `photo_mode=1` on both platforms. Both `UploadAPI.upload_photo` and `AsyncUploadAPI.upload_photo` also accept `creation_source: Literal["gallery", "camera"] = "gallery"`, derived from the paired Pixel 4 (TikTok `48.2.4`) capture in [`docs/upload_camera_capture_diff.md`](docs/upload_camera_capture_diff.md). The default (`"gallery"`) preserves existing payloads verbatim (`shoot_way="direct_shoot"`, `tracking_events.content_source="upload"`, `original=0`, `beautify_used=0`, `now_media_type="post"`). Passing `creation_source="camera"` applies `build_camera_creation_overrides(music_id=...)` (`shoot_way="direct_shoot"`, `tracking_events.content_source="shoot"`, `original=1`, `beautify_used=1`, `all_creation_used_functions="beautify_used[,select_music]"`, `now_media_type="photo"`, `countdown_list="[0]"`, `aigc_info='{"aigc_label_type":0}'`, without fabricating unrecorded `beautify_info` presets or absent `is_record`/`camera_type` fields). Both `upload_video` and `upload_photo` (sync and async) also accept an optional `creation_source_overrides` dict (`shoot_way`, `content_source`, `record_result`, `extra_fields`), forwarded to `apply_creation_source_overrides(...)` on the `create/aweme` payload; explicit `creation_source_overrides` always take precedence over the `creation_source` preset, and `None` leaves preset/default values untouched. Both `UploadAPI.upload_photo` and `AsyncUploadAPI.upload_photo` also accept `align_exif: bool = False` and `strip_gps: bool = True`: the default (`align_exif=False`) uploads file bytes unchanged, while `align_exif=True` runs each image through `tiktokflow.core.media_meta.prepare_photo_bytes(...)` / `align_jpeg_exif(...)` to losslessly strip legacy `APP1`/EXIF, XMP and `COM` segments (removing `GPSInfo` when `strip_gps=True` and always omitting `Software`) and, when optional `Pillow` is installed, splice a clean `APP1` EXIF block with `Make`/`Model` from `device` and `DateTimeOriginal` (falling back to pure-Python stripping when `Pillow` is absent). Both `UploadAPI.upload_video` and `AsyncUploadAPI.upload_video` accept `strip_metadata: bool = False`: the default (`strip_metadata=False`) uploads file bytes unchanged, while `strip_metadata=True` runs video bytes through `tiktokflow.core.media_meta.strip_mp4_metadata(...)` to losslessly replace `udta`, `meta`, GPS (`©xyz`/`loci`/ISO 6709), encoder, and XMP boxes in-place with zero-filled `free` boxes of the exact same length (keeping `stco`/`co64` offsets and `mdat` untouched; non-MP4 or malformed streams pass through unchanged). The standalone pure-Python helpers (`is_jpeg`, `inspect_jpeg_markers`, `strip_jpeg_exif`, `align_jpeg_exif`, `device_exif_identity`, `prepare_photo_bytes`, `is_mp4`, `inspect_mp4_metadata`, `strip_mp4_metadata`) live in `tiktokflow.core.media_meta` with zero required third-party dependencies (`align_jpeg_exif`, `strip_jpeg_exif`, `is_mp4`, `inspect_mp4_metadata`, and `strip_mp4_metadata` are also re-exported from `tiktokflow.core`). On video uploads, both `UploadAPI` and `AsyncUploadAPI` harden against VOD `30413` (`video not found`) commit failures by evaluating all `UploadNodes` / `UploadHosts` / `StoreInfos` from `ApplyUploadInner` (preferring non-`tos-quic-*` hosts first), retrying once (`0.25s`) and falling back across clusters on `30413`, strictly verifying data-plane PUT JSON responses (`_parse_put_object_response`), and forwarding `uploadRegion` from `authkey`. Earlier releases collapsed every non-zero privacy mode to private and could make friends-only posts hidden. Note: `visibility_type` is not sent — it was not present in the decompiled Android create payload available when auditing.

```bash
# Fleet stats: validate targets/accounts locally, then collect over a proxy pool
python examples/fleet_stats_collector.py --accounts accounts.json \
    --creator @tiktok --video 7234567890123456789 --dry-run

export TIKTOKFLOW_API_KEY=...
python examples/fleet_stats_collector.py --accounts accounts.json \
    --creators-file creators.txt --videos-file videos.txt \
    --jsonl out/stats.jsonl --csv out/stats.csv --concurrency 2

# Upload through a rotating proxy pool
python examples/upload_video_proxy.py clip.mp4 --title "My clip" \
    --proxy "socks5://proxy.example:1080" --dry-run

export TIKTOKFLOW_SESSION=path/to/session.json
python examples/upload_video_proxy.py clip.mp4 --title "My clip" \
    --hashtags "fyp,demo" --privacy 0 \
    --proxy "http://proxy.example:8080" --proxy "socks5://proxy.example:1080" \
    --proxy-rotate round_robin --rate-limit 2

# Official OAuth Direct Post (zero-device; uses TIKTOK_OAUTH_ACCESS_TOKEN or TIKTOK_ACCESS_TOKEN)
python examples/direct_post_publish.py --creator-info --dry-run
python examples/direct_post_publish.py --video-file clip.mp4 --title "My clip" \
    --privacy SELF_ONLY --duration-sec 14.2 --consent --poll-status --dry-run

export TIKTOK_OAUTH_ACCESS_TOKEN=...
python examples/direct_post_publish.py --creator-info

python examples/direct_post_oauth.py clip.mp4 --title "My clip" \
    --privacy SELF_ONLY --duration-sec 14.2 --consent --dry-run

export TIKTOK_ACCESS_TOKEN=...
python examples/direct_post_oauth.py clip.mp4 --title "My clip" \
    --privacy SELF_ONLY --duration-sec 14.2 --consent --allow-comment
```

See each script's module docstring for all flags, proxy modes, quota handling and exit codes.

## Advanced

### Custom signing server

Default is `https://sign.54-38-243-162.nip.io`. Override:

```python
tt = TikTokAPI(api_key="sk_live_...", signing_server="https://sign.your-domain.tld")
```

Or via env var:

```bash
export TIKTOKFLOW_SIGNING_SERVER=https://sign.your-domain.tld
```

### Proxies

```python
# Single SOCKS5/HTTP proxy
tt = TikTokAPI(api_key="sk_live_...", proxy="socks5://user:pass@host:1080")

# Pool with round-robin rotation
tt = TikTokAPI(
    api_key="sk_live_...",
    proxies=["http://p1:8080", "http://p2:8080"],
    proxy_rotate="round_robin",   # or "random"
)
```

### Device persistence & multi-account

A registered device is a reusable identity. Save it, load it, treat it as
one TikTok account's phone.

```python
from tiktokflow import DEFAULT_SIGNING_SERVER
from tiktokflow.android.device import Device
from tiktokflow.android.register import register_device
from tiktokflow.transport.signer import RemoteSigner

signer = RemoteSigner(DEFAULT_SIGNING_SERVER, "sk_live_...")
device = register_device(Device(region="US", language="en"), signer=signer)
device.save("device.json")

# Later
device = Device.load("device.json")
tt = TikTokAPI(api_key="sk_live_...", device=device)
```

Session cookies (after login) ride on the Device too and go into
`~/.secrets.env` via `device.save_session_env()` / `device.load_session_env()`.
Both now persist the **full zero-device state** (guard tokens, `guard_priv_d`,
MSSDK `f16/f18/f24/f32`/`version`/`dyn_version`, record counters, domain
selection, hardware/system/network telemetry, geo/build descriptors) under
`TIKTOK_IOS_*` / `TIKTOK_ANDROID_*` keys. The same session can be converted
losslessly across 6 formats — `json` (flat device), `bundle`
(`tiktokflow.session/1`), `env`, `account-export` (`lc-account-export/1`),
`store` (multi-account, `JsonAccountStore`-compatible), and partial raw
`cookies` — with `export_session` / `import_session` / `save_session` /
`load_session`, `save_accounts` / `load_accounts`, or the CLI:

```bash
tiktokflow session export --in device.json --out session.env --format env
tiktokflow session import --in gg_export.json --out bundle.json --format bundle
tiktokflow session convert --in bundle.json --out accounts.json --format store --account-id main
tiktokflow session info --in bundle.json   # redacted summary
```

Round-trips restore identical signing inputs (X-Argus payload, `common_params_v2`,
headers). See [`docs/SESSION_FORMATS.md`](docs/SESSION_FORMATS.md) and
[`examples/session_formats.py`](examples/session_formats.py).

#### Registration hygiene: unique device profiles & egress IP policy

Before zero-device registration, generate a fresh, geo-coherent profile per
account with `RegistrationProfileFactory` (never clone exported state or
MSSDK fields) and validate a sticky residential/mobile proxy with
`probe_egress()` / `validate_registration_profile()` / `ProxyPool` (hash-only
`0600` ledger, one account per egress IP hash):

```python
from tiktokflow import (
    RegistrationProfileFactory,
    validate_device_profile,
)
from tiktokflow.core.network_policy import (
    ProxyPool,
    align_device_to_egress,
    probe_egress,
    validate_registration_profile,
)

egress = probe_egress(proxy_url, use_cache=False)
fac = RegistrationProfileFactory.for_proxy("ios", proxy_url, ledger_path="~/.tiktokflow/device_ledger.json")
dev = fac.create()
align_device_to_egress(dev, egress, sync_carrier=True)
assert validate_device_profile(dev, expect_region=egress.country) == []
report = validate_registration_profile(dev, egress=egress)
```

See [`docs/REGISTRATION_DEVICE_POLICY.md`](docs/REGISTRATION_DEVICE_POLICY.md),
[`docs/REGISTRATION_IP_POLICY.md`](docs/REGISTRATION_IP_POLICY.md), and
[`examples/registration_ip_policy.py`](examples/registration_ip_policy.py).

For email registration with pluggable mailboxes (`MailTm`, `InboxKitten`,
`HeroSmsMailbox`), see `tiktokflow.api.registration.register_email_account`
(and `register_email_account_48` / `register_phone_account_48`).
`HeroSmsMailbox` uses the HeroSMS Email API (`HERO_SMS_API_KEY`); creating one
without `activation_id` buys an email activation and charges balance, so pass
`activation_id=...` to reuse an existing email or `purchase=False` to forbid
any purchase. Codes split across styled `<span>` elements are reassembled.

**Android `48.2.4` / dsign / phone-bind (unreleased):** `ANDROID_BUILDS["48.2.4"]`
is available (`MSSDK v05.03.05-alpha.2-ov-android`, `passport_sdk_version=1`).
Android clients can bootstrap the device guard over pure HTTP with
`client.refresh_device_guard()` or `client.enroll(include_dsign=True)`
(`POST /service/2/dsign/`, EU `no1a` hosts by default for EU/EEA devices;
requires `cryptography>=42`). `register_device()` normalizes register-only
wire fields (`rom_version`, `store-idc` cookie) and retains the exact profile
across retries, then restores them for enroll/passport. `MSSDK` parses
`dyn_version` (`k` in `1..8`) from the `get_seed` field-2 `tag/2` byte. The
passport layer also adds Android `48.2.4` phone wire + `register_phone_account_48()`,
iOS `48.3.0` phone-only signup endpoints (`check_mobile_code48()`,
`sms_login_continue()`, `send_sms_code()` `48.3` parity), phone-bind helpers
(`send_phone_bind_code`, `conditional_bind_login`, `bind_mobile`,
`bind_phone_conditional`), and account-standing checks (`AccountSuspendedError`,
`user.suspension_status()`, see [`docs/ACCOUNT_SUSPENSION.md`](docs/ACCOUNT_SUSPENSION.md)).
Honest live status: technical flows and hygiene helpers are in place, but
pure-HTTP signup remains gated by TikTok risk control / phone gate (iOS
`48.3.0` email-only signup is still suspended with `status_code=9`).

### Async

```python
import asyncio
from tiktokflow import DEFAULT_SIGNING_SERVER
from tiktokflow.android.async_client import AsyncAndroidClient
from tiktokflow.android.device import Device
from tiktokflow.transport.signer import AsyncRemoteSigner

async def main():
    signer = AsyncRemoteSigner(DEFAULT_SIGNING_SERVER, "sk_live_...")
    async with AsyncAndroidClient(Device(region="US", language="en"), signer=signer) as tt:
        await tt.enroll(include_dc=False)
        feed = await tt.feed.for_you(count=10)
        print(len(feed["aweme_list"]))

asyncio.run(main())
```

### Rate limit cap

Throttle locally in addition to the service ceiling:

```python
tt = TikTokAPI(api_key="sk_live_...", rate_limit=20.0)   # 20 req/s client-side
```

## Supported endpoints

Thirteen domain modules on both Android and iOS (sync and async), exposed as
`tt.<module>.<method>`:

- `feed` — For You, Following, Friends, Nearby
- `user` — profiles, followers, following, settings, edit profile, privacy, block list
- `video` — detail, multi-detail, stats, related, my posts, favorites, collections, pin, delete, watch history, liked, insights
- `comment` — list, replies, publish, delete, digg
- `search` — universal / video / user search, suggestions, hot list, hashtag search + detail + videos, music
- `social` — follow, unfollow, like, unlike, block, dislike, repost, friend list, digg list, recommend users, remove follower
- `music` — detail, videos by track, search, hot, recommended, collect, collections
- `live` — recommend, check_alive, gift_list, search, room info, enter/leave, comments, gifts, like, create/finish (`/webcast/*`)
- `effect` — effect/sticker detail, videos by effect
- `dm` — conversations, messages, send text/image/video, mark read, unread count, mute, stranger inbox, recall
- `upload` — video upload, photo-carousel upload, creator info
- `notice` — notifications multi, inbox, count, delete, shield
- `passport` — email / SMS / username+password / QR / OAuth login, registration, password reset, SMS code, TOTP, token refresh
- `shop` — TikTok Shop read helpers (`product_detail`, `product_reviews`, `seller_products`, `seller_info`, `search_products`; `oec*` / risk-gated, requires a Shop-enabled `GB`/`US` proxy and Shop account for live verification)

## <a id="donate"></a>Donations

If this SDK saves you time, a tip is appreciated.

| Network                | Address                                        |
|------------------------|------------------------------------------------|
| Bitcoin (BTC)          | `bc1q73j9y68g02skp7tgfx8dy22w32rjrnea0647lg`   |
| Ethereum (ETH, ERC-20) | `0xF44233bee0f73152De3ba9Ebe8d5270C25825c7D`   |
| Tron (TRX, TRC-20)     | `TLmPmbg5n4BzJLCAiRREjJH1mErDQGg9BS`           |
| Solana (SOL)           | `q24r8XxZ7EVHmCEzKVSPUiAsuy1FFkfrpYmyw8AWx27`  |

Please verify the address matches the network before sending.

## Legal

This is an **unofficial, reverse-engineered** client. It is not affiliated
with, endorsed by, or sponsored by TikTok or ByteDance. "TikTok" and
related marks belong to ByteDance Ltd. Use the SDK only on accounts and
data you are authorised to access, and in compliance with applicable law
and TikTok's terms of service.

Licensed under the MIT License — see [`LICENSE`](https://github.com/molkex/tiktok-private-api/blob/main/LICENSE).

## Links

- Issues — <https://github.com/molkex/tiktok-private-api/issues>
- Security policy — [`SECURITY.md`](https://github.com/molkex/tiktok-private-api/blob/main/SECURITY.md)
- Key dispatcher — [`@tiktok_private_api_bot`](https://t.me/tiktok_private_api_bot)
- Updates & releases — [Telegram channel](https://t.me/+A6fmFUKtiDlhMzZi)
- Maintainer — [`@mxmtkchk`](https://t.me/mxmtkchk)
