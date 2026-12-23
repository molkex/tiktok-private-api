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
```

## 2. API Key & Quotas

Get a free API key (2,500 requests/month, 2 req/s) from Telegram [`@tiktok_private_api_bot`](https://t.me/tiktok_private_api_bot) via `/key`.

- Check usage in Telegram: `/usage`
- Upgrade in Telegram (0%-fee direct USDT on TRC20/BEP20/TON/Solana): `/upgrade` (Starter `$19/mo` 100k, Pro `$49/mo` 500k, Scale `$149/mo` 2.5M, PAYG `$10/25k`)
- Set in environment: `export TIKTOKFLOW_API_KEY="sk_live_..."`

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
tiktokflow managed-video-detail 7665075736742530317
tiktokflow managed-transcript 7665075736742530317 --lang eng-US
```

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

Exposed MCP tools: `get_user`, `get_video`, `search_videos`, `get_feed`,
`get_user_posts`, `get_comments`, `get_transcript`, `get_trending`, `get_music`,
`get_hashtag`, `get_quota`, `creator_posts`, `managed_profile`, `managed_comments`,
`managed_video_detail`, `managed_transcript`.
Managed tools (`creator_posts` 2 units/page, `managed_profile` 1 unit,
`managed_comments` 2 units/page, `managed_video_detail` 1 unit,
`managed_transcript` 1 unit) work on all plans (Free and paid).

## 5. Python Quickstart

```python
import os
from tiktokflow import QuotaExceededError, TikTokAPI

with TikTokAPI(api_key=os.environ["TIKTOKFLOW_API_KEY"]) as tt:
    try:
        profile = tt.user.info(username="tiktok")
        feed = tt.feed.for_you(count=10)
    except QuotaExceededError as exc:
        print(f"Quota exhausted on {exc.plan}: upgrade at {exc.upgrade_url}")
```

## 6. Molkex Social Suite

- `molkex/tiktok-private-api` — TikTok Android / iOS / Web SDK, CLI & MCP
- `molkex/instagram-private-api` — Instagram Private API Python/TS SDK & MCP
- `molkex/threads-private-api` — Threads Private API SDK
- `molkex/mcp-flow-google` — Google Flow / Veo / Imagen MCP for upstream AI video & image creation
