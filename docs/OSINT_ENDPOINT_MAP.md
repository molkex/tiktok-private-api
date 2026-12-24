# OSINT Endpoint Map — What the Public SDK Can Actually Reach

This map answers one question for OSINT, research, and analysis workflows: **for a given TikTok data need, which real endpoint should I call, and what will actually work?** It covers the public Python SDK (`tiktokflow`), its public web fallback (`WebClient` / `scraper.py`), the hosted managed REST endpoints, the CLI, and the MCP server. It also lists what is not available and what is a dead end.

Verified against the public-sdk sources (`v0.8.5`) and the signing server public OpenAPI/pricing contract on **2026-12-23**. Source files are cited inline. Live caveats are governed by [`../STATUS.md`](../STATUS.md); when this map and STATUS disagree, treat STATUS as the live-verification authority. For REST usage (n8n, curl, JS) see [`REST_QUICKSTART.md`](REST_QUICKSTART.md); for throughput see [`HIGH_VOLUME_GUIDE.md`](HIGH_VOLUME_GUIDE.md).

## 1. Availability legend and how to read the tables

| Code | Meaning |
|---|---|
| ✅ **ZD** | **Zero-device, pure-HTTP read**: works with an API key via the mobile SDK (Android or iOS); the SDK mints a device and calls the hosted signer. No TikTok login, cookies, phone, or emulator required. Each signed mobile request calls `/v1/sign` and costs **1 quota unit** on your key. |
| 🟡 **LI** | **Logged-in / caveated**: needs a TikTok session on the SDK device (email/SMS/username/QR/OAuth login via `tt.passport.*`), or is marked 🟡 / often empty / blocked without login in `STATUS.md`. Treat results as conditional. |
| 🌐 **WEB** | **Public web fallback**: reads `tiktok.com` pages or its public `aid=1988` web API via `WebClient` / `AsyncWebClient` / `tiktokflow/web/scraper.py`. No TikTok login; some calls may need a configured web signer or proxy. Usually no managed-read charge. |
| ☁️ **MANAGED** | **Managed REST** (`GET /v1/data/*` on `https://sign.54-38-243-162.nip.io`): the server uses its own Android session pool and returns normalized data. No TikTok login, cookies, or Python on your side. Costs the listed quota units; available on **Free and paid** plans. |
| 🔴 **DEAD** | Dead end, deprecated, or known not to persist. Do not build OSINT workflows on it. |
| ❌ **NOT EXPOSED** | No public SDK method, managed REST route, CLI command, or MCP tool for this need. |

Notes on costs:

- **Mobile SDK reads** (✅ ZD / 🟡 LI) are signed through the hosted signer: budget **1 unit per signed request** (a request that retries or fans out can cost more).
- **Web fallback** (🌐 WEB) reads public pages/APIs directly; it is not a managed read and normally does not spend `/v1/data/*` units. If you configure a web signer (`TIKTOKFLOW_WEB_SIGNING=1` or an API key), signed web calls use hosted signing and its quota.
- **Managed reads** (☁️ MANAGED) have explicit per-call costs (`1` or `2` units) and are charged only on a successful `200` read; validation errors, `402`, `429`, and `503` are not charged.
- All three paths are subject to the same plan rate limits and monthly quota on the API key used for signing or managed calls. Free = `2,500` units/month, `2 req/s`, burst `20`.

## 2. Capability matrix (execution modes)

From `tiktokflow/core/capabilities.py` (`CapabilityMatrix`). Capability ids: `feed`, `profile`, `search`, `unfollow`, `upload_storage`, `publish_video`, `publish_photo`, `follow`, `like`, `comment`, `collect`, `profile_edit`, `register_device`.

| Capability id | Android | iOS | Web desktop | Web mobile | OSINT read relevance |
|---|---|---|---|---|---|
| `feed` | `pure_http` | `pure_http` | `pure_http` | `pure_http` | ✅ public feed reads |
| `profile` | `pure_http` | `pure_http` | `pure_http` | `pure_http` | ✅ public profile reads |
| `search` | `pure_http` | `pure_http` | `pure_http` | `pure_http` | ✅/🟡 public search reads (see caveats) |
| `unfollow` (capability id; `block`/`remove_follower` are removal writes, not separate ids) | `pure_http` | `pure_http` | `browser_runtime` | `browser_runtime` | removal writes, not OSINT reads; mobile pure-HTTP removal works |
| `upload_storage` | `pure_http` | `pure_http` | `browser_runtime` | `unsupported` | upload staging only; login/creator required |
| `publish_video`, `publish_photo` | `device_bridge` | `pure_http` | `browser_runtime` | `unsupported` | ❌ not a reliable pure-HTTP path in live STATUS testing (iOS matrix says `pure_http`; see note) |
| `follow`, `like`, `comment`, `collect` | `device_bridge` | `device_bridge` | `browser_runtime` | `browser_runtime` | 🔴 engagement writes do not persist from pure HTTP |
| `profile_edit` | `device_bridge` | `device_bridge` | `browser_runtime` | `unsupported` | 🔴/🟡 own-account edit; not OSINT |
| `register_device` | `pure_http` | `pure_http` | `unsupported` | `unsupported` | device setup for the SDK, not OSINT data |

**Important nuance:** the capability matrix describes the intended execution mode per platform; it is not a promise that every write is persisted or every read is populated. `STATUS.md` records live results (notably: pure-HTTP engagement writes are silently dropped; some search/read paths are empty without login; while the matrix lists iOS `publish_video`/`publish_photo` as `pure_http`, live STATUS testing still does not show reliable zero-device publishing). For OSINT, the reliable surface is **public reads + managed REST + validated web fallbacks**.

## 3. Managed REST endpoints (☁️ MANAGED, no TikTok login)

Base URL `https://sign.54-38-243-162.nip.io`; send `Authorization: Bearer <key>` (or legacy `X-API-Key`). All five routes are available on **Free and paid** plans. Detailed request/response examples and error bodies are in [`REST_QUICKSTART.md`](REST_QUICKSTART.md).

| Endpoint | Cost | Parameters (exact) | Returns / OSINT notes |
|---|---|---|---|
| `GET /v1/data/user_profile` | **1 unit** | `username` (≤ 64; `@` stripped) and/or `sec_user_id` (≤ 256); at least one; `sec_user_id` wins if both | `{user: {uid, unique_id, nickname, signature, sec_uid, follower_count, following_count, aweme_count, total_favorited, verified}, cost}`. Server tries Android session pool, then public web profile page. A miss/no valid profile is `503`, uncharged. |
| `GET /v1/data/creator_posts` | **2 units/page** | `sec_user_id` **required** (1–256; resolve handles to `sec_user_id` first — `RemoteSigner.iter_creator_posts` / `all_creator_posts` / `full_profile_with_posts` auto-resolve `@handle` via `user_profile`); `max_cursor` ≥ 0 (default 0); `count` 1–50 (default 20) | `{aweme_list, has_more (0/1), max_cursor, cost}`. Server session pool; may fall back to the public creator embed (partial recent selection, not full timeline). Charge on any `200` page including empty/fallback. `503` raises `ManagedReadUnavailableError` (`charged=False`, no internal retry). |
| `GET /v1/data/comments` | **2 units/page** | `aweme_id` **required** (1–64 digits); `cursor` ≥ 0 (default 0); `count` 1–50 (default 20) | `{comments: [{cid, text, aweme_id, create_time, digg_count, reply_comment_total, user: {uid, unique_id, nickname}}], cursor, has_more (0/1), cost}`. Web fallback. Valid empty page is `200` and charged 2; no valid page → `503` uncharged. Top-level comments only; no managed replies route. |
| `GET /v1/data/video_detail` | **1 unit** | `aweme_id` **required** (1–64 digits) | `{aweme_id, desc, create_time, author{uid, unique_id, nickname, sec_uid, verified}, video{width, height, ratio, duration(ms), codec, format}, statistics{play_count, digg_count, comment_count, share_count, collect_count}, music{id, title, author, duration(s)}, text_extra[], source(android\|web), cost}`. Android pool → public web fallback; `503` uncharged. Does **not** return media download URLs. |
| `GET /v1/data/transcript` | **1 unit** | `aweme_id` **required** (1–64 digits); optional `lang` (letters/digits/`_`/`-`, 1–32, e.g. `eng-US`) | `{aweme_id, language, format, cues[{start,end,text}], text, tracks[{lang, language_id, format, url, url_list}], webvtt, source(android\|web), cost}`. Exact-then-prefix language match, else first usable track. No captions → valid empty transcript (`format=""`, empty lists/text/webvtt), still charged 1. Caption download/parse failure → `503` uncharged. |

Supporting routes: `POST /v1/sign` costs 1 unit (signing headers for a TikTok request you send); `GET /v1/auth/check` is free; `GET /pricing` and `GET /openapi.json` are public and free. The public OpenAPI currently advertises exactly these five `/v1/data/*` routes; there are no managed routes for followers, search, hashtags, music, live, downloads, replies, DMs, or notifications.

## 4. Profile and identity

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Profile by handle, `sec_user_id`, or numeric `user_id` | `tt.user.profile_other(user_id=, sec_user_id=, username=, web_fallback=True)`; alias `tt.user.info(...)` | ✅ ZD mobile + 🌐 WEB fallback | 1 sign unit/request; no login | Tries `/aweme/v1/user/` (if `user_id`), `/aweme/v1/user/profile/other/`, resolves `username` through USDS search, then scrapes the public profile page (`user_detail_web` / `user_detail_by_sec_uid_web` / `user_detail_by_uid_web`). Returns raw upstream mobile dict or web-normalized dict. Source: `tiktokflow/api/user.py`. |
| Profile by numeric id only | `tt.user.profile_by_id(user_id)` | ✅ ZD | 1 sign unit/request | `/aweme/v1/user/` lookup; no internal web fallback (use `profile_other` for fallback). Source: `api/user.py`. |
| Resolve `@handle` → full profile | `tt.user.resolve_username(username, web_fallback=True)` | ✅ ZD + 🌐 WEB | 1+ sign units (search + lookup); no login | USDS `/aweme/v1/general/search/single/` (`type=4` user results) then `profile_by_id`; falls back to `user_detail_web`. Returns `None` if not found. Source: `api/user.py`. |
| Profile via public web only | `WebClient.user_profile(unique_id)` / `AsyncWebClient.user_profile` | 🌐 WEB | no managed cost; handle required | Fetches `https://www.tiktok.com/@<handle>`, parses `__UNIVERSAL_DATA_FOR_REHYDRATION__` → `webapp.user-detail`; returns `{user: {uid, unique_id, nickname, sec_uid, avatar_thumb, signature, verified, follower_count, following_count, aweme_count, total_favorited}}`. Source: `web/client.py`, `web/scraper.py`. |
| Own profile / settings | `tt.user.profile_self()`, `settings()`, `privacy_settings()`, `set_nickname`/`set_signature`/edits | 🟡 LI / OWN | login required | Not public OSINT; profile editing via pure HTTP is a known dead end (`STATUS.md`). |
| Normalized profile without SDK role | `GET /v1/data/user_profile` | ☁️ MANAGED | 1 unit; Free + paid | Stable schema; use this when you need `{user, cost}` without handling raw shapes. |

## 5. Posts, feeds, and timelines

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| For You feed | `tt.feed.for_you(count=6, pull_type=0)`; `tt.feed.iter_for_you(count=6, limit=None, max_pages=5)` | ✅ ZD | 1 sign unit/request; defaults count 6 | POST `/aweme/v2/feed/` (protobuf); `iter_for_you` sends `pull_type=0` then `2`; stop on `has_more` false/empty. Source: `api/feed.py`. |
| Following feed | `tt.feed.following(count=6, pull_type=0, max_cursor=0, min_cursor=0)` | 🟡 LI | login required | `/aweme/v2/follow/feed/`; for accounts you follow. |
| Friends feed | `tt.feed.friends(count=6, cursor=0)` | 🔴 DEAD | — | `/aweme/v1/friend/feed/` is deprecated and returns `Url does not match`; use `social.friend_list` (LI) for the mutual-follow list. |
| Nearby feed | `tt.feed.nearby(count=6, longitude=0, latitude=0)` | 🟡/🔴 flaky | — | `/aweme/v1/nearby/feed/`; often returns HTTP 502 per source docstring. |
| Public creator posts (handle or `sec_user_id`) | `tt.video.public_posts(username="", sec_user_id="", count=10, max_cursor=0)` | ✅ ZD + 🌐 WEB | 1 sign unit/request for mobile path; web path public | If authenticated and `sec_user_id` supplied, tries mobile `my_posts`; otherwise uses public web: **handle** → `creator_posts_web` Creator Profile Embed (`_partial: True`; a selection, never a full timeline, no pagination); **`sec_user_id`** → `user_posts_web` (`aid=1988`, paginated). Source: `api/video.py`, `web/scraper.py`. |
| Paginated public creator posts | `tt.video.iter_public_posts(username="", sec_user_id="", count=10, limit=None, max_pages=10)` | ✅ ZD + 🌐 WEB | 1 sign unit per mobile call / web calls as needed | Follows web pagination with `sec_user_id` (`cursor`/`hasMore`); for a handle only, the creator embed is a single partial page so the iterator ends after it. Source: `api/video.py`. |
| Own posts | `tt.video.my_posts(user_id="", sec_user_id="", max_cursor=0, count=20, web_fallback=True)`; `iter_my_posts(..., max_pages=10)` | 🟡 LI (with web fallback) | login for mobile route; **no sign unit only if** it falls back | `/aweme/v1/aweme/post/`; if the mobile read is empty and `sec_user_id` + `web_fallback`, calls `user_posts_web` (public). Prefer `public_posts` for zero-device work. Source: `api/video.py`. |
| Related videos | `tt.video.related(aweme_id, count=6)` | ✅ ZD | 1 sign unit/request | `/aweme/v1/feed/` with `type=5`, `aweme_id`; USDS host fallback on `ServerError`. Source: `api/video.py`. |
| Creator posts, normalized + paginated | `GET /v1/data/creator_posts` | ☁️ MANAGED | 2 units/page; Free + paid | Server pool + embed fallback; see [§3](#3-managed-rest-endpoints-managed-no-tiktok-login). CLI `creator-posts`, MCP `creator_posts`. |
| Liked/favorites/collections/private posts | `tt.video.favorites`, `liked` (alias), `list_collections`, `private_list` | 🟡 LI / OWN | login required | `favorites` can fall back to public `user_favorites_web` (`aid=1988`) when empty and `sec_user_id` given; `liked` is an alias for `favorites`; the rest are account-owned. Source: `api/video.py`, `web/scraper.py`. |
| Watch history | `tt.video.watch_history(cursor=0, count=20)` | 🔴 DEAD (source) | — | `api/video.py` marks `/aweme/v1/aweme/history/` DEPRECATED (`Url does not match`); `STATUS.md` still lists it under OWN ✅, so treat it as unreliable/dead. |

## 6. Video detail, statistics, and download

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Full video detail | `tt.video.detail(aweme_id, web_fallback=True)` | ✅ ZD + 🌐 WEB fallback | 1 sign unit/request | `/aweme/v1/aweme/detail/`; on server error or missing/invalid detail, scrapes `https://www.tiktok.com/@_/video/<aweme_id>` (`video_detail_web`) and converts `itemStruct` to an `aweme_detail` shape. Source: `api/video.py`, `web/scraper.py`. |
| Batch video detail | `tt.video.multi_detail(aweme_ids, web_fallback=True)` | ✅ ZD + 🌐 WEB | 1 sign unit/request; batching | POST `/aweme/v1/multi/aweme/detail/` with `aweme_ids` JSON; web fallback `multi_detail_web` fetches individual pages and uses at most the **first 20** IDs (`aweme_ids[:20]`). Source: `api/video.py`, `web/scraper.py`. |
| Engagement statistics by video | `tt.video.stats(aweme_id, web_fallback=True)` | ✅ ZD | 1 sign unit/request | `/aweme/v1/aweme/stats/`; if empty and `web_fallback`, derives `statistics` from `detail()`. Web-normalized counts: `play_count`, `digg_count`, `comment_count`, `share_count`, `collect_count` (`web/scraper.py`). |
| Public web detail | `WebClient.video_detail(aweme_id)` / `AsyncWebClient` | 🌐 WEB | public; no login | Parses the public video page and returns `_web_item_to_aweme(item)` = `{"aweme_detail": {...}}`; the inner detail carries `_source: "web_scraping"`. `tiktokflow.web.scraper.oembed(aweme_id)` is a lighter public oEmbed helper (basic metadata; no auth). |
| Normalized detail + stats | `GET /v1/data/video_detail` | ☁️ MANAGED | 1 unit; Free + paid | Stable schema with author/video/statistics/music/text_extra, `source`, `cost`; **no media URLs**. See [§3](#3-managed-rest-endpoints-managed-no-tiktok-login). |
| Video media download | `tt.video.download(aweme_id, dest=None)`; `WebClient.download_video(aweme_id, dest=None)` | ✅ ZD / 🌐 WEB | no separate managed cost; signing/CDN as applicable | See [§12](#12-downloader-and-media). |
| Photo carousel retrieval | ❌ | NOT EXPOSED | — | `upload.upload_photo` is for publishing; there is no photo/carousel download helper. |

Raw web-normalized fields (from `_web_item_to_aweme`, `web/scraper.py`): author (`uid`, `unique_id`, `nickname`, `sec_uid`, `avatar_thumb`, `verified`), video (`play_addr`, `download_addr`, `cover`, `duration` in ms, `width`, `height`, `ratio`, `cla_info.caption_infos`), statistics (`digg_count`, `play_count`, `comment_count`, `share_count`, `collect_count`), music (`title`, `author`, `album`). Raw mobile payloads may include additional fields; normalize defensively.

## 7. Comments

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Top-level comments | `tt.comment.list(aweme_id, cursor=0, count=20, web_fallback=True)` | ✅ ZD + 🌐 WEB fallback | 1 sign unit/request; no SDK-enforced count cap (pass count through) | `/aweme/v2/comment/list/`; if no comments, calls `comments_web` (`https://www.tiktok.com/api/comment/list/?aid=1988&aweme_id=...&cursor=...&count=...`) and marks `_source: web_api`. Source: `api/comment.py`, `web/scraper.py`. |
| Replies to a comment | `tt.comment.replies(aweme_id, comment_id, cursor=0, count=20, web_fallback=True)` | ✅ ZD + 🌐 WEB fallback | 1 sign unit/request | `/aweme/v1/comment/list/reply/` (`item_id=aweme_id`, `comment_id`); web fallback `comment_replies_web` (`/api/comment/list/reply/?aid=1988&item_id=...&comment_id=...`). Source: `api/comment.py`. |
| Paginated top-level comments (SDK) | `tt.comment.iter_list(aweme_id, count=20, limit=None, max_pages=10)` | ✅ ZD + 🌐 WEB | 1 sign unit per page request | Follows page `cursor` while `has_more`; stops on empty page, false `has_more`, non-advancing cursor, `max_pages`, or `limit`. Source: `api/comment.py`. |
| Public web comments | `WebClient.comments(aweme_id, cursor=0, count=20)`; `WebClient.comment_replies(aweme_id, comment_id, ...)` | 🌐 WEB | public; no login | Same `aid=1988` web APIs; proxy supported. Source: `web/client.py`. |
| Normalized comments page | `GET /v1/data/comments` | ☁️ MANAGED | 2 units/page; Free + paid | Android session pool then web fallback; normalized `{comments, cursor, has_more, cost}`; valid empty page charged; `503` uncharged. No managed replies route. CLI `managed-comments`, MCP `managed_comments`. |
| Publish / like a comment | `tt.comment.publish(...)`, `tt.comment.digg(...)` | 🔴 DEAD on pure HTTP | — | Return `status_code: 0` but TikTok drops them without on-device execution context (`STATUS.md`). `HybridOracleClient` on-device worker is the documented persistence path (not pure HTTP). |
| Delete / pin own comment | `tt.comment.delete(aweme_id, comment_id)`, `pin` / `unpin` | 🟡 LI / OWN | login required | `delete` works on own comments; `pin`/`unpin` implemented but not verified end-to-end (see `api/comment.py` docstrings). |

## 8. Transcripts and captions

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Transcript via SDK | `tt.video.transcript(aweme_id, lang="")` | ✅ ZD mobile (through `detail`) + detail's 🌐 WEB fallback | signing units for `detail` and caption fetch; no separate managed cost | Discovers tracks from mobile `cla_info.caption_infos` or web `subtitleInfos`; selects exact `lang`, then prefix, then first usable track; downloads the caption URL and parses WebVTT/SRT (`_parse_webvtt`) into `{aweme_id, language, format, cues, text, tracks}`. No caption track → empty `cues`/`text`, `format: ""`. Source: `api/video.py`, `web/scraper.py`. |
| Transcript via public web | `WebClient.transcript(aweme_id, lang="")` / `AsyncWebClient` | 🌐 WEB | public; no login | Same core shape (`aweme_id`, `language`, `format`, `cues`, `text`, `tracks`); public detail page + caption URL download. `tiktokflow.core.media.parse_webvtt` / `extract_caption_tracks` are reusable helpers. |
| Normalized transcript (raw VTT + source) | `GET /v1/data/transcript` | ☁️ MANAGED | 1 unit; Free + paid | Adds raw `webvtt`, `source`, `cost`; track schema `{lang, language_id, format, url, url_list}`; cues `{start, end, text}`. Empty transcript costs 1; caption fetch/parse failure is `503` uncharged. CLI `managed-transcript`, MCP `managed_transcript`. |
| SDK CLI/MCP transcript | `tiktokflow transcript AWEME_ID [--lang]`; `get_transcript` / `managed_transcript` | ✅ ZD / ☁️ MANAGED | per path | `transcript` uses the SDK/web path; `managed-transcript` uses the managed REST route (1 unit). |
| Speech-to-text for videos without captions | ❌ | NOT EXPOSED | — | Transcript is TikTok caption/subtitle extraction only; there is no ASR fallback. Empty captions are a valid empty result, not generated speech text. |

## 9. Search and discovery

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Universal search | `tt.search.general(keyword, offset=0, count=10, search_source="normal_search", query_type=0, is_filter_search=0)`; `search.discover(keyword, offset=0, count=10)` | 🟡 caveated ZD | 1 sign unit/request; defaults count 10 | `/aweme/v1/general/search/single/` on search host, falling back to USDS host; source docstring notes structure works but results can require activation/login. No web fallback. CLI `search` and MCP `search_videos` map to this `general` call. |
| User search | `tt.search.users(keyword, offset=0, count=10)` | 🟡/✅ ZD | 1 sign unit/request | Tries `general`; if no `data`, falls back to `/aweme/v1/search/user/sug/` suggestions. |
| Video search (video-only) | `tt.search.videos(keyword, offset=0, count=10, sort_type=0, publish_time=0, web_fallback=True)` | 🟡 mobile + 🌐 WEB fallback | 1 sign unit/request (mobile) | `/aweme/v1/search/item/`; on auth/invalid/server error or empty result, queries public `https://www.tiktok.com/api/search/item/full/?aid=1988&keyword=...&offset=...&count=...` and returns `item_list`/`data` with `_source: web_api`. Source: `api/search.py`. |
| Autocomplete / suggestions | `tt.search.suggestions(keyword, count=10)`; `tt.search.user_suggestions(keyword, count=10)` | ✅ ZD | 1 sign unit/request | `/aweme/v1/search/sug/` and `/aweme/v1/search/user/sug/` work without login. |
| Trending categories | `tt.search.hot_list()` | ✅ ZD | 1 sign unit/request | `/aweme/v2/category/list/` with USDS fallback. CLI `trending` and MCP `get_trending` also fetch `music.hot()`. |
| Search history | `tt.search.search_history()` | 🟡 LI | login | Account-owned; `/aweme/v1/search/history/`. |
| Video-only search via CLI/MCP | ❌ (use SDK `search.videos`) | — | — | `tiktokflow search` and MCP `search_videos` call `search.general`; they do not call `search.videos` or use its web fallback. `--platform web` search is rejected by the CLI. |
| Hashtags, music search | see [§10](#10-hashtags) and [§11](#11-music) | — | — | Separate tables below. |

## 10. Hashtags

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Search hashtags / challenges | `tt.search.hashtag_search(keyword, offset=0, count=10, web_fallback=True)`; alias `tt.search.hashtags(...)` | 🟡 mobile + 🌐 WEB fallback | 1 sign unit/request for mobile | `/aweme/v1/challenge/search/`; if empty/blocked, scrapes `https://www.tiktok.com/tag/<tag>` and parses `webapp.challenge-detail` into `challenge_list` (`_source: web_scraping`). Source: `api/search.py`. |
| Hashtag detail | `tt.search.hashtag_detail(challenge_id="", challenge_name="")` | 🟡 LI / soft-blocked | 1 sign unit/request | `/aweme/v1/challenge/detail/` (`ch_id` / `challenge_name`); no internal web fallback. Use `hashtag_search` or `WebClient.hashtag_info` instead when mobile is blocked. |
| Videos for a hashtag | `tt.search.hashtag_videos(challenge_id, cursor=0, count=10, sort_type=0)` | 🟡 LI / soft-blocked | 1 sign unit/request | `/aweme/v1/challenge/aweme/`; needs a numeric `ch_id` from detail/search; no internal web fallback. |
| Public web hashtag metadata | `WebClient.hashtag_info(hashtag)` / `AsyncWebClient` | 🌐 WEB | public; no login | Parses `tiktok.com/tag/<name>`; returns `{ch_info: {cid, cha_name, desc, user_count, view_count}, _source: "web_scraping"}`. `WebClient` has no hashtag-videos method. Source: `web/client.py`. |
| CLI / MCP hashtag workflow | `tiktokflow hashtag <name-or-id> [--cursor --count]`; MCP `get_hashtag` | 🟡 mobile only | 1+ sign units | Calls `hashtag_detail` then `hashtag_videos`; `--platform web` raises `InvalidRequest` (`fetch_hashtag` is android/ios only). No managed hashtag endpoint. |

Hashtag search results are not part of the managed REST surface; use the web fallback when you need reliable public metadata, or the SDK if your mobile search works.

## 11. Music and sounds

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Music detail | `tt.music.detail(music_id, web_fallback=True)` | ✅ ZD + 🌐 WEB fallback | 1 sign unit/request | `/aweme/v1/music/detail/` + USDS fallback; if no `music_info`, scrapes `tiktok.com/music/-<music_id>` (`music_detail_web`) or takes the `music` object from the first `music.videos` item (`_source: web_scraping` / `music_videos`). Source: `api/music.py`. |
| Videos using a sound | `tt.music.videos(music_id, cursor=0, count=20, sort_type=0)` | ✅ ZD | 1 sign unit/request | `/aweme/v1/music/aweme/` + USDS fallback; default count 20. |
| Music search | `tt.music.search(keyword, offset=0, count=20)`; `tt.search.music(keyword, offset=0, count=10)` | 🟡 soft-blocked | 1 sign unit/request | `/aweme/v1/music/search/` + USDS fallback; source notes search is soft-blocked without MetaSec/login; no web fallback. |
| Trending music | `tt.music.hot()` | ✅ ZD | 1 sign unit/request | `/aweme/v1/hot/music/` on USDS host. |
| Recommended music | `tt.music.recommended(cursor=0, count=20)` | ✅ ZD | 1 sign unit/request | `/aweme/v1/music/choices/` + USDS fallback. |
| Save/collect music | `tt.music.collect(music_id, action=1)` | 🔴 DEAD | — | Source docstring: deprecated, returns `url doesn't match`. `music.collection()` / `music.user_collected()` are 🟡 LI account lists. |
| Public web music metadata | `WebClient.music_info(music_id)` / `AsyncWebClient` | 🌐 WEB | public; no login | Returns `{music_info, _source: "web_scraping"}`; `fetch_music(platform="web")` returns `music_info` only (no videos). Source: `web/client.py`, `cli.py`. |
| CLI / MCP music workflow | `tiktokflow music MUSIC_ID [--cursor --count]`; MCP `get_music` | ✅ ZD (or 🌐 WEB detail with `--platform web`) | 1+ sign units | Calls `music.detail` + `music.videos` on mobile; web platform uses `music_detail_web` only. No managed music endpoint. |

There is no audio-only or music-file download method: the `music` module returns metadata and videos using the sound. Video download is covered in [§12](#12-downloader-and-media).

## 12. Downloader and media

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Download video via SDK | `tt.video.download(aweme_id, dest=None)` | ✅ ZD, subject to TikTok URL availability | sign units for `detail` + raw CDN GET; no login | Calls `detail(aweme_id)`, extracts `download_addr` then `play_addr` URLs (`_extract_video_urls`), GETs raw bytes and returns `bytes` or writes `dest` (parent dirs created). Raises `InvalidRequest` if no URL, `ServerError` if every fetch fails. No DRM bypass; it downloads only what TikTok serves. Source: `api/video.py`. |
| Download video via public web | `WebClient.download_video(aweme_id, dest=None)` / `AsyncWebClient` | 🌐 WEB | public; no login | Scrapes public detail, calls `extract_video_download_url(detail)` (`play_addr`, `download_addr`, `playAddr`, `downloadAddr`), downloads with a `Referer` header and optional proxy; returns bytes/path. Source: `web/client.py`, `core/media.py`. |
| Extract a URL yourself | `tiktokflow.core.media.extract_video_download_url(detail)`; internal `_extract_video_urls(detail)` in `api/video.py` | ✅ / 🌐 | local helper | Given a raw `detail` dict, returns the first usable playable/downloadable URL; pair with your own HTTP client. |
| Photo / carousel download | ❌ | NOT EXPOSED | — | No SDK or managed helper for image-post/carousel media retrieval. `upload.upload_photo` is a publishing flow (`/aweme/v1/create/aweme/`, `aweme_type=150`), not a downloader. |
| Managed media download | ❌ | NOT EXPOSED | — | `GET /v1/data/video_detail` deliberately normalizes only metadata (`width`, `height`, `ratio`, `duration`, `codec`, `format`); it does not return `play_addr`/`download_addr`. There is no managed download route. |
| Audio / music file download | ❌ | NOT EXPOSED | — | `music.*` returns metadata and videos; no audio-extraction endpoint. |
| CLI / MCP download | ❌ | NOT EXPOSED | — | Neither `tiktokflow` CLI nor `tiktokflow-mcp` exposes a download command/tool; use the Python SDK or the saved URL from a web/SDK detail. |

Download availability is whatever TikTok returns for that video/region/session: private, region-restricted, removed, or CDN-expired URLs will fail. There is no DRM circumvention claim here.

## 13. Followers and following

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Followers list | `tt.user.follower_list(user_id, max_time=0, count=20, offset=0, sec_user_id="", source_type=1, web_fallback=True)` | ✅ ZD mobile + 🌐 WEB fallback | 1 sign unit/request; default count 20 | `/aweme/v1/user/follower/list/`; when mobile result has no items and `sec_user_id` is supplied, falls back to `user_followers_web` — public web API `https://www.tiktok.com/api/user/list/?aid=1988&scene=67&secUid=...&minCursor=...&maxCursor=...&count=...` (`_source: web_api`). Source: `api/user.py`, `web/scraper.py`. |
| Following list | `tt.user.following_list(user_id, max_time=0, count=20, offset=0, sec_user_id="", source_type=1, web_fallback=True)` | ✅ ZD mobile + 🌐 WEB fallback | 1 sign unit/request; default count 20 | `/aweme/v1/user/following/list/`; web fallback `user_following_web` uses `aid=1988&scene=21` (same `minCursor`/`maxCursor`/`count` pattern). |
| Paginated followers/following (SDK) | `tt.user.iter_followers(user_id="", sec_user_id="", count=20, limit=None, max_pages=10)`; `iter_following(...)` | ✅ ZD + 🌐 WEB | 1 sign unit per mobile page | Normalizes mobile `followers`/`followings` and web `userList`; next cursor from `min_time`/`minCursor`/`max_time`; stops on empty page, false `has_more`, non-advancing/missing cursor, `max_pages`, or `limit`. Source: `api/user.py`. |
| Public web followers/following | `WebClient.followers(sec_uid, count=30, min_cursor=0)`; `WebClient.following(...)`; async equivalents | 🌐 WEB | public; default count 30 | Direct `aid=1988` web API access; the web fallback functions default to 30 per page (the SDK `follower_list`/`following_list` default to 20). |
| Friends (mutual follows) | `tt.social.friend_list(cursor=0, count=20)` | 🟡 LI | login required | `/aweme/v1/social/friend/`; this is the mutual-follow list, not a replacement for followers/following. |
| Block list | `tt.user.block_list(count=20, offset=0)` | 🟡 LI / OWN | login required | `/aweme/v1/user/block/list/`; account-owned. |
| Normalized managed follower list | ❌ | NOT EXPOSED | — | No managed followers/following route exists; the public OpenAPI has no follower/following path. |

Limits and caveats: the SDK does **not** impose an extra hard page-size cap on `follower_list`/`following_list`; it passes `count` through (defaults `20`, web fallback `30`), so TikTok controls actual page size. The web fallback requires `sec_user_id`; passing only a handle does not trigger it (resolve the profile first). Full follower/following graph coverage is not guaranteed: private accounts, empty mobile responses, login-gated paging, and web API changes can truncate results. No managed REST endpoint exists for these lists.

## 14. Live streams and viewers

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Discover live rooms | `tt.live.recommend(count=6, channel_id=21, max_time=0, req_from="feed_loadmore")` | ✅ ZD | 1 sign unit/request; default count 6 | GET `/webcast/feed/` on the regional webcast host (`webcast16-normal-c-useast2a.tiktokv.com` by default, or `device.domain_selection.webcast`). Source: `api/live.py`. |
| Check if rooms are live | `tt.live.check_alive(room_ids)` | ✅ ZD | 1 sign unit/request | GET `/webcast/room/check_alive/`; accepts a comma string or list/tuple (joined with commas). |
| Gift catalog | `tt.live.gift_list(room_id="")` | ✅ ZD | 1 sign unit/request | GET `/webcast/gift/list/`; optional `room_id`. |
| Live search | `tt.live.search(keyword, offset=0, count=10)` | ✅ ZD | 1 sign unit/request | GET `/aweme/v1/live/search/`; legacy aweme surface. Other legacy `/aweme/v1/live/*` room/chat/gift/recommend routes return HTTP 502 on current builds. |
| Room info | `tt.live.room_info(room_id)` | 🟡 caveated | 1 sign unit/request | GET `/webcast/room/info/`. `STATUS.md` marks it 🟡 (login-dependent); README lists it among zero-device reads. Treat as caveated/flaky and verify per session. |
| Enter/leave a room | `tt.live.room_enter(room_id)`; `tt.live.room_leave(room_id)` | 🟡 LI | 1 sign unit/request; login/session | POST `/webcast/room/enter/` and `/webcast/room/leave/`; presence/registration calls, not passive OSINT reads. |
| Live chat polling | `tt.live.comment_list(room_id, cursor=0, count=20)`; `tt.live.comment_send(room_id, text)` | 🟡 LI | login/session | GET `/webcast/im/fetch/`; POST `/webcast/room/chat/`. Marked 🟡 (migrated to `/webcast/*`) in STATUS. |
| Audience / viewer rank list | `tt.live.room_audience(room_id, cursor=0, count=20)` | 🟡 LI | login/session; default count 20 | GET `/webcast/user/ranklist/` with `room_id`, `cursor`, `count`. Returns the TikTok audience/rank-list payload; the SDK does not normalize it. It is **not** a documented complete real-time viewer identity list, and `STATUS.md` marks `room_audience` 🟡 (login-dependent). |
| Like / send gift in a room | `tt.live.like(room_id, count=1)`; `tt.live.gift_send(room_id, gift_id, count=1, to_user_id="")` | 🟡 LI | login/session | POST `/webcast/room/like/` and `/webcast/gift/send/`; engagement writes, not OSINT. |
| Create/end own live | `tt.live.room_create(title, live_type=0, cover_uri="")`; `tt.live.room_finish(room_id, stream_id="")` | 🟡 OWN | login/creator | POST `/webcast/room/create/` and `/webcast/room/ping/anchor/` (`status=4`). |
| Live web scraper / managed live / CLI-MCP live | ❌ | NOT EXPOSED | — | No live methods in `WebClient`/`scraper.py`; no managed live route; no `tiktokflow` CLI or MCP live command/tool. |

**What is NOT exposed for live:** a full real-time viewer identity list, a WebSocket/streaming live-chat or viewer-event API, historical viewer lists, or live-chat archives. `room_audience` is a rank/audience-list endpoint under `/webcast/user/ranklist/`, not a guaranteed full viewer roster. Legacy live room/feed/gift/chat routes on `/aweme/v1/live/*` (other than `live.search`) are reported as HTTP 502 in `api/live.py`.

## 15. Creator and utility extras

| Need | Endpoint / method | Transport / availability | Cost / limits | Notes |
|---|---|---|---|---|
| Trending overview | `tt.search.hot_list()` + `tt.music.hot()` via CLI `trending` / MCP `get_trending` | ✅ ZD | 1+ sign units | CLI rejects `--platform web`. MCP `get_trending` uses the same two calls. |
| Effect / sticker info and videos | `tt.effect.detail(*effect_ids)`; `tt.effect.videos(effect_id, count=20, cursor=0)` | ✅ ZD | 1 sign unit/request | `/aweme/v1/sticker/detail/` (`sticker_ids`) and `/aweme/v1/sticker/aweme/` (`sticker_id`, `count`, `cursor`); USDS fallback. No CLI/MCP/managed. Source: `api/effect.py`. |
| Notifications | `tt.notice.multi(max_time=0, count=20, notice_group=32)`; `tt.notice.count()`; `tt.notice.inbox(cursor=0, count=20, fallback=True)` | 🟡 LI / OWN | login required | `notice.inbox` hits deprecated `/aweme/v1/inbox/agg_list/` and falls back to `multi()` when `fallback=True`. `delete`/`shield` are account writes. No CLI/MCP/managed. |
| Direct messages | `tt.dm.conversations`, `messages`, `send`, `send_media`, `mark_read`, `unread_count`, etc. | 🟡 LI / OWN | login required | 20+ methods in `api/dm.py` (conversations, messages, send/send_media, delete/recall, stranger inbox, cloud token, etc.); no managed REST, CLI, or MCP exposure. Not public OSINT. |
| Upload / publish | `tt.upload.creator_info`, `upload_video`, `upload_photo`; `core.media.validate_video_file`; `DirectPostAPI` / `AsyncDirectPostAPI` (official OAuth Content Posting API) | 🟡 LI / OWN; OAuth Direct Post separate | login/creator; Direct Post needs OAuth token | Publishing, not OSINT. `validate_video_file` checks non-empty size, MP4/MOV `ftyp`, optional `ffprobe`. No CLI/MCP upload (examples scripts exist; see README). |
| Creator analytics (own videos) | `tt.video.insights(aweme_id, insight_types=...)`; `tt.video.insights_v2(...)` | 🟡 LI / OWN | login required; own videos only | `/aweme/v1/data/insighs/` (`insights`) returns retention/like-distribution histories for videos you own; for other creators it returns `status: 2` (not eligible). `insights_v2` is marked unverified in source. Source: `api/video.py`. |
| Quota / diagnostics | REST `GET /v1/auth/check` (free), `GET /pricing` (public), `GET /openapi.json` (public); CLI `quota`, `doctor`; MCP `get_quota` | ✅ free | 0 units | `doctor` checks auth via `/v1/auth/check` and derives `/v1/data/*` route status from free `/openapi.json` + `/pricing` documents without calling paid data routes (except its optional live feed/profile reads; `--skip-live` stops after key/quota/docs). Source: `cli.py`, `transport/signer.py`. |
| Fleet / multi-account helpers | `AccountFleet` / `AsyncAccountFleet`, `AccountStore` (`JsonAccountStore`, memory/Redis/Postgres stores), `fleet_stats.collect` | orchestration | same endpoint costs | Pool signed-in sessions, rotate proxies, pace per account, and collect profile/video/transcript records (`fleet_stats.py`); they do not add new data endpoints. Server admin routes (`/admin/*`, `/metrics`) are not part of the public OpenAPI/OSINT surface. |
| Hybrid-oracle write routes | `POST /v1/social/{follow,like,comment,collect}`, `GET /v1/social/status/{job_id}` | 🟡 paid plans + attached on-device worker | 5 units per write; 402 `plan_required` on Free | Not in the public OpenAPI and not OSINT reads; they proxy to a hybrid on-device worker and return `503 sticky_write_worker_offline` when no worker is attached. Pure-HTTP writes are dead ends instead. |

## 16. CLI and MCP map

`tiktokflow` prints JSON to stdout; errors are JSON on stderr. Exit codes: `0` success, `2` auth/quota (`AuthError`, `QuotaExceededError`), `1` other `TikTokError`; `doctor` returns its own status. `tiktokflow-mcp` is an optional stdio MCP server (`pip install "tiktok-private-api[mcp]"`), registers **16 tools** as listed below; tools catch `TikTokError` and return an error payload dict. Source: `tiktokflow/cli.py`, `tiktokflow/mcp_server.py`.

### 16.1 CLI commands

| CLI command | Calls | Managed? | Notes |
|---|---|---|---|
| `user [username] [--sec-uid] [--user-id]` | `user.info` → `profile_other` (mobile), or `WebClient.user_profile` with `--platform web` | no | Web mode requires a username (handle). |
| `video AWEME_ID` | `video.detail` (mobile), or `WebClient.video_detail` with `--platform web` | no | Web mode reads the public page. |
| `search QUERY [--count --offset]` | `search.general` (mobile only) | no | Not `search.videos`; web mode is rejected. |
| `feed [--count --pull-type]` | `feed.for_you` (mobile only) | no | Web mode is rejected. |
| `user-posts [username] [--sec-uid --count --cursor]` | `video.public_posts` (mobile), or `WebClient.user_posts` / `user_posts_web` with `--platform web` | no | Public web path; mobile path is partial unless authenticated. |
| `comments AWEME_ID [--cursor --count]` | `comment.list` (mobile), or `comments_web` with `--platform web` | no | Web fallback is built into mobile `comment.list` too. |
| `transcript AWEME_ID [--lang]` | `video.transcript` (mobile), or web transcript with `--platform web` | no | Captions only; no ASR. |
| `creator-posts <sec_user_id\|@handle> [--all] [--max-pages N] [--max-items N] [--count 20] [--cursor/--max-cursor 0]` | `GET /v1/data/creator_posts` via `RemoteSigner` | ☁️ yes — 2 units/page (or 1 + 2/page with `--all`) | Without `--all`: `@handle` is resolved via public web profile, `--max-pages 1` returns one page, `>1` aggregates pages. With `--all`: calls `RemoteSigner.all_creator_posts` (default `--max-pages 50`, `0` allowed, optional `--max-items`), auto-resolving `@handle` via managed `user_profile`, returning `{identifier, aweme_list, post_count}`. |
| `full-profile <identifier> [--max-pages 50] [--max-items N] [--count 20] [--cursor/--max-cursor 0] [--raw-profile]` | `RemoteSigner.full_profile_with_posts` | ☁️ yes — 1 + 2/page | Single managed `user_profile` call plus paginated `creator_posts`; `--max-pages 0` returns profile only. Returns `{user, sec_user_id, posts, post_count, pages_fetched, has_more, next_cursor, cost}`. |
| `managed-profile [@handle\|username\|sec_user_id] [--sec-user-id]` | `GET /v1/data/user_profile` | ☁️ yes — 1 unit | Returns `{user, cost}`; 503 when no profile. |
| `managed-comments AWEME_ID [--cursor 0 --count 20 --limit 20 --max-pages 1]` | `GET /v1/data/comments` (+ `iter_comments` when `--max-pages > 1`) | ☁️ yes — 2 units/page | Returns `{aweme_id, comments, cursor, has_more, cost, pages}`; raise `--limit` above `--count` to aggregate multiple pages. |
| `managed-video-detail AWEME_ID` | `GET /v1/data/video_detail` | ☁️ yes — 1 unit | Prints the server payload as-is. |
| `managed-transcript AWEME_ID [--lang]` | `GET /v1/data/transcript` | ☁️ yes — 1 unit | Prints server payload including `webvtt`, `cues`, `text`, and `tracks`. |
| `trending` | `search.hot_list()` + `music.hot()` (mobile only) | no | `--platform web` is rejected. |
| `music MUSIC_ID [--cursor --count]` | `music.detail` + `music.videos` (mobile); `music_detail_web` with `--platform web` | no | Web mode returns metadata only, no videos. |
| `hashtag <name-or-id> [--cursor --count]` | `search.hashtag_detail` + `search.hashtag_videos` (mobile only) | no | `--platform web` is rejected; mobile calls are soft-blocked without login. |
| `quota` | `GET /v1/auth/check` (via `RemoteSigner.check_auth`) | free | Validates key, prints plan/limit/remaining/reset. |
| `doctor [--skip-live]` | Auth check + free `/openapi.json` + `/pricing`; optional live feed/profile reads | free checks | Reports `plan`, `limit`, `remaining`, `reset_at`, `auth_latency_ms`, `data_routes[]` status (`advertised`/`missing`/`unknown`), `data_docs`, hints. Never calls paid `/v1/data/*`. |

### 16.2 MCP tools

| MCP tool | Calls | Managed? | Notes |
|---|---|---|---|
| `get_user(username, sec_user_id, user_id, platform, region, proxy)` | `fetch_user` (mobile `profile_other` or web `user_profile`) | no | Web platform requires a username. |
| `get_video(aweme_id, platform, region, proxy)` | `fetch_video` (mobile detail or web detail) | no | — |
| `search_videos(query, count=10, offset=0, ...)` | `fetch_search` → `search.general` | no | Despite the name, it calls **general search**, not `search.videos`; mobile only. |
| `get_feed(count=10, pull_type=0, ...)` | `feed.for_you` | no | Mobile only. |
| `get_user_posts(username, sec_user_id, count=10, cursor=0, ...)` | `public_posts` path | no | Partial embed for handle; web API for `sec_user_id`. |
| `get_comments(aweme_id, cursor=0, count=20, ...)` | `comment.list` (or web `comments_web`) | no | Top-level comments only. |
| `get_transcript(aweme_id, lang="", ...)` | `video.transcript` (or web) | no | Captions only. |
| `get_trending(...)` | `search.hot_list` + `music.hot` | no | Mobile only. |
| `get_music(music_id, count=20, cursor=0, ...)` | `music.detail` + `music.videos` (or web `music_info`) | no | Web returns metadata only. |
| `get_hashtag(hashtag, count=10, cursor=0, ...)` | `hashtag_detail` + `hashtag_videos` | no | Mobile only; soft-blocked without login. |
| `get_quota()` | `GET /v1/auth/check` | free | — |
| `creator_posts(sec_user_id, max_cursor=0, count=20, max_pages=1)` | `GET /v1/data/creator_posts` | ☁️ yes — 2 units/page | Requires `sec_user_id`; no handle resolution in MCP. |
| `managed_profile(username="", sec_user_id="")` | `GET /v1/data/user_profile` | ☁️ yes — 1 unit | Returns `{user, cost}` or error payload. |
| `managed_comments(aweme_id, cursor=0, count=20, limit=20, max_pages=1)` | `GET /v1/data/comments` (+ `iter_comments`) | ☁️ yes — 2 units/page | Returns aggregated `{aweme_id, comments, cursor, has_more, cost, pages}`. |
| `managed_video_detail(aweme_id)` | `GET /v1/data/video_detail` | ☁️ yes — 1 unit | Returns server payload as-is. |
| `managed_transcript(aweme_id, lang="")` | `GET /v1/data/transcript` | ☁️ yes — 1 unit | Returns server payload as-is. |

## 17. Web fallback inventory (🌐 WEB)

Source: `tiktokflow/web/client.py`, `web/async_client.py`, `web/scraper.py`; platform selection via `TikTokAPI(platform="web")` / `platform="web_desktop"|"web_ios"|"web_android"`.

| Public web entry point | Reads | Caveats |
|---|---|---|
| `WebClient.video_detail` / `AsyncWebClient` | Public video page → `_web_item_to_aweme` | Page markup can change; region/CAPTCHA can yield `None`. |
| `WebClient.user_profile`, `user_posts`, `iter_user_posts` | Public profile page, profile `itemList`, or creator embed; `iter_user_posts` uses `user_posts_web` with `sec_uid` | `user_posts` by handle may return only the creator-embed selection (`_partial`); `iter_user_posts` needs profile `sec_uid` for multi-page web API pagination. |
| `WebClient.comments`, `comment_replies` | Public `aid=1988` comment and reply APIs | No comments = `None`/empty; replies require comment id. |
| `WebClient.followers`, `following` | Public `aid=1988` user list APIs (default 30 per page) | Requires `sec_uid`; pagination via `min_cursor`; page caps controlled by TikTok. |
| `WebClient.search_videos` | Public `aid=1988` search item API | Uses web signing when configured; results can be empty/blocked. |
| `WebClient.hashtag_info` | `tiktok.com/tag/<name>` → `webapp.challenge-detail` | Metadata only; no hashtag videos helper. |
| `WebClient.music_info` | `tiktok.com/music/-<id>` → `webapp.music-detail` | Metadata only. |
| `WebClient.transcript` | Public detail page + caption URL → WebVTT parse | Captions only; empty when no captions; fetch can fail. |
| `WebClient.download_video` | Public detail page + media URL GET | Availability depends on TikTok-returned URLs; no DRM bypass. |
| `scraper.oembed(aweme_id)` | `tiktok.com/oembed?url=...` | Basic oEmbed JSON (no auth); not a full detail replacement. |
| `scraper` fallback helpers | `video_detail_web`, `multi_detail_web`, `user_detail_web`, `user_detail_by_sec_uid_web`, `user_detail_by_uid_web`, `comments_web`, `comment_replies_web`, `music_detail_web`, `creator_posts_web`, `user_posts_web`, `user_followers_web`, `user_following_web`, `user_favorites_web` | Used automatically by mobile fallbacks; direct use is possible. `creator_posts_web` is a partial selection and validates the handle/private-account fields. |

**CLI `--platform web` coverage:** allowed for `user` (username required), `video`, `user-posts`, `comments`, `transcript`, `music`; rejected for `search`, `feed`, `trending`, and `hashtag` (`InvalidRequest`). Managed commands (`creator-posts`, `full-profile`, `managed-*`, `quota`, `doctor`) do not use the mobile/web platform switch for data reads. The `TikTokAPI(platform="web")` factory can configure a hosted web signer from `TIKTOKFLOW_WEB_SIGNING=1` or an API key; public page scraping itself does not require a TikTok login. On `WebClient` / `AsyncWebClient`, `raise_on_block=True` (or `TikTokAPI(..., platform="web", raise_on_block=True)`) raises `WebUnavailableError` on `Site Maintenance` HTML or empty HTTP `200` responses; with default `raise_on_block=False`, read helpers return empty/blocked payloads and set `client.last_block_reason` (`download_video` still raises `WebUnavailableError` when blocked with no URL).

## 18. What is NOT exposed / dead ends

### 18.1 Not exposed (no public endpoint or method)

- **Managed REST gaps:** the public OpenAPI has exactly five `/v1/data/*` routes (`user_profile`, `creator_posts`, `comments`, `video_detail`, `transcript`). There is no managed endpoint for followers/following, search, hashtags, music, live, downloads/media URLs, comment replies, notifications, DMs, upload/publish, effects, or trending.
- **Live:** no complete real-time viewer identity list; no WebSocket/streaming live-chat or viewer-event API; no live viewer history; no web live scraper; no CLI/MCP live command. `live.room_audience` is a login-dependent `/webcast/user/ranklist/` audience/rank call, not a full viewer roster.
- **Followers/following:** no managed route and no guarantee of full graph coverage; web fallback requires `sec_user_id`; pages can be empty/login-gated.
- **Photos/carousels and audio:** no photo/carousel download helper; no audio-only download; `upload_photo` is publish-only. Managed `video_detail` omits media URLs, so it cannot feed a downloader by itself.
- **Comment replies via managed REST:** only `GET /v1/data/comments` (top-level); use SDK `comment.replies` or `WebClient.comment_replies` for replies.
- **DM, notifications, uploads, account login/registration:** Python SDK only (and login/creator-gated); no managed REST, CLI, or MCP exposure for DM/notes/upload; registration remains blocked by device-trust.
- **Admin/fleet status:** server `/admin/*` and `/metrics` are admin-only in `private-core` and not part of the public API/OpenAPI; `AccountFleet`/`AccountStore` are client-side orchestration over the same endpoints.

### 18.2 Dead ends and deprecated paths

**Source-vs-STATUS notes:** where a method docstring reports a live probe that a feature is gone (`feed.friends`, `social.digg_list`, `video.watch_history`) while `STATUS.md` still lists it as available, both statements are shown below; prefer the source warning and re-test before relying on it.

| Path / feature | Status | Evidence |
|---|---|---|
| Pure-HTTP engagement writes: `social.follow`, `social.like`, `social.repost` (flaky), `comment.publish`, `comment.digg`, `video.collect` | 🔴 DEAD — returns success but does not persist without on-device execution | `STATUS.md` known dead ends; `README.md` write caveat. `HybridOracleClient`/sticky writes are the on-device route, not pure HTTP. |
| Pure-HTTP publish/upload/create | 🔴/🟡 not reliable zero-device | `STATUS.md`; `capabilities.py` marks publish/follow/like/comment/collect as `device_bridge` on mobile and publish/upload as unsupported on mobile web. |
| Own profile edits (`set_nickname`, `set_signature`, avatar/privacy settings) | 🟡 LI / OWN (not OSINT) | `STATUS.md` lists edits ✅ OWN with server throttling for rapid edits; `capabilities.py` marks `profile_edit` as `device_bridge` on mobile. |
| `feed.friends` (`/aweme/v1/friend/feed/`) | 🔴 deprecated in source; STATUS still lists LI | `api/feed.py` docstring: returns `Url does not match`; `STATUS.md` lists `friends` under feed LI — re-test; use `social.friend_list` (LI) as the explicit friends list. |
| `feed.nearby` (`/aweme/v1/nearby/feed/`) | 🟡/🔴 flaky | `api/feed.py` docstring: often returns HTTP 502. |
| `social.digg_list` (`/aweme/v1/digg/list/`) | 🔴 dead in source; STATUS still lists ZD | `api/social.py` docstring documents live probing (2026-08-26): liked-by list is gone (status 4 / status 1 variants); `STATUS.md` still lists `digg_list` ✅ ZD — treat as dead; no replacement. |
| `video.watch_history` (`/aweme/v1/aweme/history/`) | 🔴 deprecated in source; STATUS still lists OWN | `api/video.py` docstring: DEPRECATED, returns `Url does not match`; `STATUS.md` still lists it under OWN ✅. |
| `music.collect` (`/aweme/v1/music/collect/`) | 🔴 deprecated | `api/music.py` docstring: returns `url doesn't match`. |
| `notice.inbox` (`/aweme/v1/inbox/agg_list/`) | 🔴 deprecated, but auto-falls back to `notice.multi` when `fallback=True` | `api/notice.py` docstring. |
| Legacy `/aweme/v1/live/*` room/chat/gift/recommend routes | 🔴 HTTP 502 on current builds | `api/live.py` module docstring; only `/aweme/v1/live/search/` remains on that surface, live data moved to `/webcast/*`. |
| `search.hashtag_detail`, `search.hashtag_videos`, `music.search`, `search.general` without login | 🟡 soft-blocked / may be empty | `api/search.py` module docstring ("Soft-blocked (need MetaSec/login)"); `STATUS.md` marks general/videos/music/hashtags as often empty without login. |
| `comment.pin` / `comment.unpin` | 🟡 implemented, unverified end-to-end | `api/comment.py` docstring; no confirmed success response in live testing. |
| `live.room_enter`, `room_info`, `comment_list`, `comment_send`, `like`, `gift_send`, `room_audience` | 🟡 login-dependent/caveated | `STATUS.md` live row (🟡); README lists `room_info` among zero-device reads, so verify per session. |
| `search_history`, DM, notifications, upload, own favorites/collections | 🟡 LI/OWN | Login required (README "What needs a logged-in account"; `api/*` calls expect account session). |
| `HybridOracleClient`-only write routes (`/v1/social/*`) | not OSINT / not in OpenAPI | Server route is paid-only (5 units/write), requires attached hybrid worker; returns 503 when unattached; excluded from the public read map. |

### 18.3 Practical guidance

- For **stable normalized output without Python**: use managed REST (`/v1/data/video_detail`, `/v1/data/transcript`, `/v1/data/user_profile`, `/v1/data/creator_posts`, `/v1/data/comments`) per [`REST_QUICKSTART.md`](REST_QUICKSTART.md).
- For **followers/following, search, hashtags, music, live, downloads**: use the Python SDK (mobile paths plus web fallback) or `WebClient` from a server-side script; there is no managed REST replacement for these today.
- For **video transcripts**: managed `GET /v1/data/transcript` is the most predictable schema (includes raw `webvtt` and `source`); SDK `video.transcript` works for mobile/web ad hoc use.
- For **bulk discovery**: do not scrape by brute force; use search/hashtag/web fallbacks with rate discipline and your own page budgets. Managed `creator_posts` is best for known creators; managed `comments`/`video_detail`/`transcript` for known videos.
- **Do not rely on pure-HTTP writes** for any OSINT action that changes TikTok state (follow/like/comment/collect/publish); they are known dead ends and may look successful while doing nothing.

## 19. Source index

| Area | Source files |
|---|---|
| Mobile API modules | `tiktokflow/api/user.py`, `video.py`, `comment.py`, `search.py`, `music.py`, `live.py`, `social.py`, `feed.py`, `effect.py`, `notice.py`, `dm.py`, `upload.py`, `passport.py`, `async_endpoints.py` |
| Web fallback | `tiktokflow/web/client.py`, `web/async_client.py`, `web/scraper.py`, `web/signer.py` |
| Managed REST client | `tiktokflow/transport/signer.py` (`RemoteSigner` / `AsyncRemoteSigner`), server contract via `GET /openapi.json` and `GET /pricing` |
| CLI / MCP / quota | `tiktokflow/cli.py`, `tiktokflow/mcp_server.py`, `tiktokflow/core/quota.py`, `tiktokflow/errors.py` |
| Capabilities / media | `tiktokflow/core/capabilities.py`, `tiktokflow/core/media.py`, `tiktokflow/core/media_meta.py` |
| Status / docs | [`../STATUS.md`](../STATUS.md), [`../README.md`](../README.md), [`REST_QUICKSTART.md`](REST_QUICKSTART.md), [`HIGH_VOLUME_GUIDE.md`](HIGH_VOLUME_GUIDE.md), `docs/GAP.md`, `docs/ARCHITECTURE.md` |
