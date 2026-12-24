---
name: tiktok-private-api
description: Python SDK, CLI, and MCP server for the TikTok private mobile & web API (pure HTTP via hosted signing). Use when fetching TikTok feeds, profiles, video stats, comments, search results, or checking signing API quota.
---

# tiktok-private-api (`tiktokflow`)

Pure-HTTP Python SDK, CLI, and MCP server for TikTok (Android, iOS, and Web). Requests to TikTok leave the caller's machine/IP directly; cryptographic header signing runs on a hosted service (`https://sign.54-38-243-162.nip.io`) authenticated with an API key.

## 1. Install

```bash
pip install tiktok-private-api
# Optional stdio MCP server:
pip install "tiktok-private-api[mcp]"
# Optional local slide-captcha solver:
pip install "tiktok-private-api[captcha]"
# Optional live WebSocket streaming (offline PushFrame decode needs no extra deps):
pip install websockets
```

## 2. API Key & Quotas

Get a free API key (2,500 requests/month, 2 req/s) from Telegram [`@tiktok_private_api_bot`](https://t.me/tiktok_private_api_bot) via `/key`.

- Check usage in Telegram: `/usage`
- Upgrade in Telegram (0%-fee direct USDT on TRC20/BEP20/TON/Solana): `/upgrade` (Starter `$19/mo` 100k, Pro `$49/mo` 500k, Scale `$149/mo` 2.5M, PAYG `$10/25k`)
- Set in environment: `export TIKTOKFLOW_API_KEY="sk_live_..."`
- Updates & releases: [Telegram channel](https://t.me/+A6fmFUKtiDlhMzZi)

The SDK reads `X-Plan`, `X-Quota-Limit`, `X-Quota-Remaining`, and `X-Quota-Reset` from signing responses onto `signer.last_quota`, emits a single `UserWarning` at <=20% remaining, and raises `QuotaExceededError` (subclass of `RateLimitError`) on HTTP `402`.

## 3. CLI (`tiktokflow`)

All CLI commands emit structured JSON to stdout:

```bash
tiktokflow quota
tiktokflow user tiktok
tiktokflow video 7295000000000000000
tiktokflow search "ai agents" --count 10
tiktokflow feed --count 10 --platform ios
tiktokflow managed-profile @nasa
tiktokflow managed-comments 7665075736742530317
# Free-tier smoke test (creator-posts + managed-profile + managed-comments: 2+1+2 = 5 units of 2,500/mo):
tiktokflow creator-posts @nasa && tiktokflow managed-profile @nasa && tiktokflow managed-comments 7665075736742530317
tiktokflow creator-posts @nasa --all --max-items 40
tiktokflow full-profile @nasa --count 20 --max-pages 3
tiktokflow managed-video-detail 7665075736742530317
tiktokflow managed-transcript 7665075736742530317 --lang eng-US
tiktokflow live-decode --hex <PUSH_FRAME_HEX>   # offline pure-Python PushFrame decoder (no API key)
tiktokflow direct-post-creator-info            # OAuth Direct Post (TIKTOK_ACCESS_TOKEN)
tiktokflow direct-post-status <PUBLISH_ID>     # fetch status for existing publish_id
tiktokflow direct-post-publish clip.mp4 --title "My clip" --privacy SELF_ONLY --duration-sec 14.2 --consent
```

`creator-posts --all` switches to `RemoteSigner.all_creator_posts` (default
`--max-pages 50`, `0` allowed, optional `--max-items`), auto-resolving `@handle`
via managed `user_profile` (1 unit + 2 units/page) and printing
`{identifier, aweme_list, post_count}`.
`full-profile` calls `RemoteSigner.full_profile_with_posts` (default
`--max-pages 50`, `0` = profile only, optional `--max-items`, `--count` 1-50,
`--cursor`/`--max-cursor`, `--raw-profile`), making a single `user_profile` call
(1 unit + 2 units/page) and printing `{user, sec_user_id, posts, post_count,
pages_fetched, has_more, next_cursor, cost}`.
`managed-profile` accepts a `@handle`/username or `sec_user_id` (`MS4w...`)
positionally and/or via `--sec-user-id` (1 unit; all plans incl. Free).
`managed-comments` accepts `--cursor 0`, `--count 20` (1-50), `--limit 20` and
`--max-pages 1` (2 units/page; all plans incl. Free); `--max-pages > 1` aggregates
pages via `iter_comments` and prints `{aweme_id, comments, cursor, has_more, cost, pages}`.
`managed-video-detail AWEME_ID` prints full video detail as-is and
`managed-transcript AWEME_ID [--lang LANG]` prints parsed WebVTT/cues/text
transcript as-is (1 unit each; Free and paid; `--lang` omitted when empty).

## 4. MCP Server (`tiktokflow-mcp`)

Add to Claude Code / Cursor / MCP client config:

```json
{
  "mcpServers": {
    "tiktokflow": {
      "command": "tiktokflow-mcp",
      "env": {
        "TIKTOKFLOW_API_KEY": "sk_live_..."
      }
    }
  }
}
```

Exposed MCP tools (26 tools): `get_user`, `get_video`, `search_videos`, `get_feed`,
`get_user_posts`, `get_comments`, `get_transcript`, `get_trending`, `get_music`,
`get_hashtag`, `get_quota`, `creator_posts`, `managed_profile`, `managed_comments`,
`managed_video_detail`, `managed_transcript`, `full_profile_with_posts`,
`all_creator_posts`, `shop_search_products`, `shop_product_detail`,
`shop_product_reviews`, `shop_seller_info`, `live_decode_frame`,
`direct_post_creator_info`, `direct_post_status`, `direct_post_publish`.
Managed tools (`creator_posts` 2 units/page, `managed_profile` 1 unit,
`managed_comments` 2 units/page, `managed_video_detail` 1 unit,
`managed_transcript` 1 unit, `full_profile_with_posts` 1 unit + 2/page,
`all_creator_posts` 2 units/page + 1 if handle resolved) work on all plans
(Free and paid). `shop_*` tools are region-dependent and use offline-verified
contract framing (provisional until live-captured). `live_decode_frame` runs
offline (pure Python, zero network/API key). `direct_post_*` tools use the
official OAuth Direct Post API (`TIKTOK_ACCESS_TOKEN` / `access_token_file`,
zero signing key or mobile session).

## 5. Python Quickstart, Pagination & Errors

```python
import os
from tiktokflow import (
    DEFAULT_SIGNING_SERVER,
    ManagedReadUnavailableError,
    QuotaExceededError,
    TikTokAPI,
    WebUnavailableError,
)
from tiktokflow.transport.signer import RemoteSigner

with TikTokAPI(api_key=os.environ["TIKTOKFLOW_API_KEY"]) as tt:
    try:
        profile = tt.user.info(username="tiktok")
        feed = tt.feed.for_you(count=10)
    except QuotaExceededError as exc:
        print(f"Quota exhausted on {exc.plan}: upgrade at {exc.upgrade_url}")

# Managed creator pagination (sync RemoteSigner & async AsyncRemoteSigner):
with RemoteSigner(DEFAULT_SIGNING_SERVER, os.environ["TIKTOKFLOW_API_KEY"]) as signer:
    try:
        posts = signer.all_creator_posts("@nasa", max_pages=10, count=20, max_items=100)
        bundle = signer.full_profile_with_posts("@nasa", max_pages=5, count=20, max_items=100)
        # Streaming iterator (default max_pages=10, None = uncapped):
        for post in signer.iter_creator_posts("@nasa", max_pages=5, count=20, max_items=60):
            print(post["aweme_id"])
    except ManagedReadUnavailableError as exc:
        # HTTP 503 / managed_read_unavailable: not billed (exc.charged is False), no internal retry
        print(exc.endpoint, exc.retry_after, exc.charged)
```

- **Managed pagination (`RemoteSigner` / `AsyncRemoteSigner`):**
  `iter_creator_posts`, `all_creator_posts`, and `full_profile_with_posts`
  accept either `sec_user_id` (`MS4wLjAB...`) or `@handle`/username (auto-resolved
  via managed `user_profile` for 1 unit; `full_profile_with_posts` fetches the
  profile once without double charge), guard against cursor cycles, and support
  `max_pages` (default `10` on `iter_creator_posts`, `50` on
  `all_creator_posts`/`full_profile_with_posts`; `None` = no cap), `count`
  (1-50), and `max_items` (`full_profile_with_posts` also supports `raw_profile=True`).
- **Error semantics:**
  - `ManagedReadUnavailableError` (`ServerError` subclass with `.endpoint`,
    `.retry_after`, `.charged=False`): raised on HTTP `503` /
    `managed_read_unavailable` from managed-read endpoints without billing or
    redundant internal retries.
  - `WebUnavailableError` (`ServerError` subclass with `.url`, `.reason`,
    `.retry_after`): raised on TikTok web `Site Maintenance` HTML or empty HTTP
    `200` responses when `raise_on_block=True` (constructor arg or mutable
    property on `WebClient` / `AsyncWebClient`, also forwarded by
    `TikTokAPI(..., platform="web", raise_on_block=True)`). With the default
    `raise_on_block=False`, read helpers return empty/blocked results and set
    `client.last_block_reason` (`download_video` still raises
    `WebUnavailableError` when blocked with no URL).

## 6. Media Metadata (`tiktokflow.core.media_meta`)

Pure-Python, zero required third-party dependencies (`align_jpeg_exif`,
`strip_jpeg_exif`, `is_mp4`, `inspect_mp4_metadata`, and `strip_mp4_metadata`
are also re-exported from `tiktokflow.core`):

- **JPEG EXIF/`APP1`:** `align_jpeg_exif`, `strip_jpeg_exif` (plus `is_jpeg`,
  `inspect_jpeg_markers`, `device_exif_identity`, `prepare_photo_bytes`).
  Losslessly removes `APP1`/EXIF, XMP, and `COM` segments without re-encoding;
  when optional `Pillow` is installed, `align_jpeg_exif` writes a clean `APP1`
  EXIF block with `Make`/`Model` from `device` and `DateTimeOriginal` (always
  omitting `Software` and removing `GPSInfo` when `strip_gps=True`), otherwise
  falls back to pure-Python stripping.
- **MP4/MOV ISO BMFF:** `is_mp4`, `inspect_mp4_metadata`, `strip_mp4_metadata`.
  Inspects and losslessly scrubs `udta`, `meta`, GPS (`©xyz`/`loci`/ISO 6709),
  encoder, and XMP boxes in-place with zero-filled `free` boxes of the exact
  same byte length, preserving `moov`/`mdat` offsets (`stco`/`co64`).
- **Upload hooks (sync & async):** `upload_photo(..., creation_source="gallery", creation_source_overrides=None, align_exif=False, strip_gps=True)`
  supports `creation_source="camera"` (verified Pixel 4 / TikTok `48.2.4`
  fields from `docs/upload_camera_capture_diff.md` via
  `build_camera_creation_overrides(...)`; explicit `creation_source_overrides`
  take precedence) and calls `prepare_photo_bytes(...)` before upload when
  `align_exif=True`; `upload_video(..., creation_source_overrides=None, strip_metadata=False)`
  calls `strip_mp4_metadata(...)` before upload when `strip_metadata=True`.
  Defaults preserve existing payloads and uploaded bytes verbatim.

## 7. Platform Updates (`v0.9.1`)

- **OAuth Direct Post CLI, MCP & Example (`DirectPostAPI`):**
  `direct-post-creator-info`, `direct-post-status`, and `direct-post-publish`
  CLI subcommands and `direct_post_*` MCP tools (26 tools total) wrap the
  zero-device OAuth publishing flow (`TIKTOK_ACCESS_TOKEN` /
  `access_token_file`). Runnable example: `examples/direct_post_publish.py`
  (`--creator-info`, `--video-file`, `--publish-id`, `--poll-status`,
  `--dry-run`; accepts `TIKTOK_OAUTH_ACCESS_TOKEN` or `TIKTOK_ACCESS_TOKEN`).

- **TikTok 48.x Slide Captcha (`tiktokflow/core/bdturing.py`):**
  pure-stdlib `encode_edata_48` / `decode_edata_48` ChaCha20 `edata` codec,
  `288px` coordinate scaling (`scale_slide_offset`), `gen_trajectory_48`, and
  `use_48=True` flow. Live-verified against TikTok (`code=200, msg_sub_code="success"`).
- **iOS `48.2.0` (`iOS 16.7.16` / `20H392`) & EU `/service/2/dsign/`:**
  `IOS_BUILDS["48.2.0"]` (`build_number="482000"`) and
  `IOS_OS_BUILD_IDS["16.7.16"] = "20H392"` are available in
  `tiktokflow/profiles/ios.py`. On `IOSClient` / `AsyncIOSClient`, call
  `client.refresh_device_guard()` or pass `enroll(include_dsign=True)` to
  bootstrap/refresh `device_token` + `dtoken_sign` via `/service/2/dsign/`
  while preserving existing `guard_priv_d` / `ts_sign` credentials
  (`save_session_env()` syncs `TIKTOK_IOS_GUARD_XTT_TOKEN` and
  `kTTAccountTokenGuard*` aliases). EU/EEA regions (`DE`, `PL`, `FR`, `GB`,
  etc.) and EU IDCs route to `https://log16-normal-no1a.tiktokv.eu/service/2/dsign/`
  with automatic one-shot alternate-host retry on `HTTP 403` (live-verified on
  `DE` and `PL`: `HTTP 200`, `device_token` + `dtoken_sign` issued).
- **TikTok Shop read module (`ShopAPI` / `AsyncShopAPI`):**
  `tiktokflow/api/shop.py` (wired as `client.shop` on Android & iOS sync/async
  clients) exposes `product_detail`, `product_reviews`, `seller_products`,
  `seller_info`, and `search_products` for Shop-enabled regions (`US`, `GB`/`UK`,
  `ID`, `MY`, `PH`, `SG`, `TH`, `VN`). Offline-verified contract framing
  (provisional until live-captured).
- **VOD multi-node `30413` fallback (`UploadAPI` / `AsyncUploadAPI`):**
  `upload_video` tries all `UploadNodes` / `UploadHosts` / `StoreInfos` from
  `ApplyUploadInner` (non-`tos-quic-*` hosts first), retries once (`0.25s`) and
  falls back across clusters on `30413` (`video not found`), strictly validates
  PUT JSON responses, and forwards `uploadRegion` from `authkey`.
- **Optional `aid` / `license_id` & TikTok Lite (`aid=1340`) scaffold:**
  `RemoteSigner.sign` / `AsyncRemoteSigner.sign` and
  `MobileTransport` / `AsyncMobileTransport` forward optional `aid` and
  `license_id` only when explicitly provided. Use
  `build_android_lite_profile(app_version=..., version_code=..., manifest_version_code=..., license_id=...)`
  for an opt-in TikTok Lite (`aid="1340"`, `com.zhiliaoapp.musically.go`)
  profile — no unverified Lite build codes or `license_id` are bundled.
- **Live WebSocket streams (`tiktokflow.api.live_ws`):**
  `AsyncLiveStreamClient` and `LiveEvent` (also re-exported from
  `tiktokflow.api.live`) provide a pure-Python `PushFrame` / `WebcastResponse`
  decoder (raw and gzip) with automatic ACK, heartbeats, and reconnect.
  `pip install websockets` is imported lazily only when streaming without a
  custom `ws_connect`; offline decoding (`decode_frame_events`,
  `tiktokflow live-decode`) requires only stdlib.

## 8. Molkex Social Suite

- `molkex/tiktok-private-api` — TikTok Android / iOS / Web SDK, CLI & MCP
- `molkex/instagram-private-api` — Instagram Private API Python/TS SDK & MCP
- `molkex/threads-private-api` — Threads Private API SDK
- `molkex/mcp-flow-google` — Google Flow / Veo / Imagen MCP for upstream AI video & image creation
