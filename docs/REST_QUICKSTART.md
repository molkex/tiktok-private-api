# REST Quickstart — Signing & Managed Reads (n8n, curl, JS)

Use the hosted **TikTok Signing Server** from **n8n, curl, Node.js, or any HTTP client** — no Python required. The service at `https://sign.54-38-243-162.nip.io` provides:

1. **Managed read-only data** (`GET /v1/data/*`): creator posts, profiles, comments, video detail, and transcripts served from the server's own session pool. You need only an API key — **no TikTok login, cookies, phone, or emulator** on your side. This is the easiest path for n8n and OSINT workflows.
2. **Request signing** (`POST /v1/sign`): returns the signing headers (`X-Argus`, `X-Gorgon`, `X-Ladon`, `X-Khronos`, and build/session-dependent extras) for a TikTok request **you send yourself**. `/v1/sign` does not fetch TikTok data; it only signs.

Costs are in **quota units**: `/v1/sign` costs **1 unit/call**; managed reads cost **1 or 2 units** per successful call; `/v1/auth/check`, `/pricing`, and `/openapi.json` are free. Every plan — including Free — can call every managed read (Free: 2,500 units/month).

**No Python here.** The Python SDK is an optional wrapper for the same service; see [`../README.md`](../README.md) and [`../STATUS.md`](../STATUS.md). For high-volume patterns see [`HIGH_VOLUME_GUIDE.md`](HIGH_VOLUME_GUIDE.md); for the OSINT capability map see [`OSINT_ENDPOINT_MAP.md`](OSINT_ENDPOINT_MAP.md).

## 1. Quickstart (2 minutes)

1. **Get a free key.** Open [@tiktok_private_api_bot](https://t.me/tiktok_private_api_bot) in Telegram and send `/key`. Save the key it replies with (it is shown once). Use `/usage` to see monthly usage and `/upgrade` to raise limits.
2. **Put the key and base URL in environment variables** (never in a URL or a shared workflow export):

```bash
export TIKTOK_KEY="<your key from the bot>"   # keys look like sk_live_... — placeholder only
export BASE="https://sign.54-38-243-162.nip.io"
```

3. **Make the free first calls:**

```bash
# Costs 0 units. Validates the key and returns plan + quota; also sends X-Quota-* headers.
curl -sS -i "$BASE/v1/auth/check" -H "Authorization: Bearer $TIKTOK_KEY"

# Public, no key, costs 0 units.
curl -sS "$BASE/pricing"
curl -sS "$BASE/openapi.json"
```

4. **Make one managed read** (costs 1 unit; no TikTok login needed):

```bash
curl -sS -i --get "$BASE/v1/data/user_profile" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "username=nasa"
```

5. **Read the quota headers** on the response: `X-Plan`, `X-Quota-Limit`, `X-Quota-Remaining`, `X-Quota-Reset`. Stop or upgrade before `X-Quota-Remaining` hits `0`; a depleted key receives `402 quota_exceeded` (see [§7](#7-errors-rate-limits-retries-and-pagination)).

## 2. Base URL, auth, and key handling

| Item | Value |
|---|---|
| Production base URL | `https://sign.54-38-243-162.nip.io` (the SDK constant `DEFAULT_SIGNING_SERVER`) |
| Preferred auth header | `Authorization: Bearer <key>` |
| Legacy auth header | `X-API-Key: <key>` (also accepted; used when no Bearer value is present) |
| Public routes | `GET /pricing`, `GET /openapi.json`, and the `GET /health` liveness probe (not in OpenAPI) |
| Free auth check | `GET /v1/auth/check` — requires a key, consumes **0 units** |
| Free key | [@tiktok_private_api_bot](https://t.me/tiktok_private_api_bot) → `/key` |
| Usage / upgrade | `/usage` and `/upgrade` in the bot; upgrade URL is `https://t.me/tiktok_private_api_bot?start=upgrade` |

A key issued by the bot has the shape `sk_live_...` (placeholder; the real value is longer). **Never** commit a key, paste it into a shared n8n workflow JSON, log it, or put it in a query string. If a key leaks, rotate/revoke it via the bot (`/rotate`, `/revoke`).

How auth failures surface:

| Route | Missing key | Invalid/revoked key |
|---|---|---|
| `GET /v1/auth/check` | `401 {"detail":"API key required"}` | `401 {"detail":"invalid or revoked API key"}` |
| `POST /v1/sign` and `GET /v1/data/*` | `403 {"detail":"API key required (set Authorization: Bearer sk_live_…)"}` | `403 {"detail":"invalid or revoked API key"}` |

`GET /pricing` is the only unauthenticated **data** endpoint in the OpenAPI contract. `GET /openapi.json` is also served without a key; `/health` is an unauthenticated liveness probe outside OpenAPI. In production the server is fail-closed: there is no anonymous data access.

## 3. Endpoint reference

All routes are served from the base URL; paths are case-sensitive. Managed endpoints use `GET` with query parameters. There is no trailing-slash variant.

| Method & path | Auth | Cost (quota units) | Plans | Parameters / body |
|---|---|---|---|---|
| `POST /v1/sign` | key | **1** per call | all plans (subject to quota) | JSON body; see [§3.1](#31-post-v1sign). Minimal: `query_string`, `path`, `method`; optional `body_b64`, device/session fields |
| `GET /v1/auth/check` | key | **0** | all | none; returns plan and quota |
| `GET /pricing` | none | **0** | — | none; returns costs, plan caps, rates, upgrade URL |
| `GET /openapi.json` | none | **0** | — | none; OpenAPI spec for public routes |
| `GET /health` | none | **0** | — | none; liveness/DB health probe, outside OpenAPI |
| `GET /v1/data/creator_posts` | key | **2 / page** | Free + paid | `sec_user_id` **required** (1–256 chars); `max_cursor` integer ≥ 0 (default `0`); `count` 1–50 (default `20`) |
| `GET /v1/data/user_profile` | key | **1** | Free + paid | `username` (≤ 64 chars; leading `@` stripped) **and/or** `sec_user_id` (≤ 256 chars); at least one required; `sec_user_id` wins if both sent |
| `GET /v1/data/comments` | key | **2 / page** | Free + paid | `aweme_id` **required**, digits only (1–64); `cursor` integer ≥ 0 (default `0`); `count` 1–50 (default `20`) |
| `GET /v1/data/video_detail` | key | **1** | Free + paid | `aweme_id` **required**, digits only (1–64) |
| `GET /v1/data/transcript` | key | **1** | Free + paid | `aweme_id` **required**, digits only (1–64); `lang` optional (letters/digits/`_`/`-`, 1–32 chars; e.g. `eng-US`) |

**Managed-read charging rule:** quota is charged **only after a successful `200` read**. Validation errors (`400`/`422`), auth failures (`401`/`403`), quota/rate rejections (`402`/`429`), and upstream/session unavailability (`503`) are **not charged**. A valid empty page/transcript returned as `200` **is** charged (creator_posts empty page 2; comments empty page 2; transcript with no captions 1). A missing profile/video is returned as `503` and is not charged.

### 3.1 `POST /v1/sign`

Signs one TikTok request and returns headers to attach to that request. Cost: **1 unit** per authenticated call (charged when the request is accepted, before the signing work).

Request body JSON (all fields optional in the schema; defaults in parentheses):

- `query_string` (`""`): raw query string to sign, **without** a leading `?`, e.g. `aid=1233&count=10`.
- `path` (`"/"`): exact TikTok path to sign, e.g. `/aweme/v1/feed/`.
- `method` (`"GET"`): HTTP method of the TikTok request.
- `body_b64` (`null`): standard Base64 of the exact request-body bytes, when the signed request has a body. Leave absent/null for GET.
- `cookie_string` (`""`): cookie header value included in signing, if your TikTok request sends cookies.
- `full_sign` (`true`), `skip_app_id` (`false`): keep defaults unless you know why you are changing them.
- `device_id`, `install_id`, `device_type`, `device_brand`, `device_platform`, `os_version`, `channel`, `app_version`, `version_code`, `manifest_version_code`: device/app metadata used by the signer. The schema has defaults, but supply the values your TikTok request uses so headers match your device/session.
- `device_token`, `dtoken_sign`, `token`, `ts_sign`, `guard_priv_d`, `mssdk`, `record`, `hw_model`, `sign_count`, `mode`, `argus_proto`: optional device/session guard inputs; only needed when your session has them.
- `platform` (`"tiktok"`), `endpoint`, `body`, `device_preset`, `session_token`: Instagram/Threads signing path; leave `platform` as `tiktok` for TikTok.

Minimal TikTok example (illustrative; no real secrets):

```bash
curl -sS -X POST "$BASE/v1/sign" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query_string":"aid=1233&count=10","path":"/aweme/v1/feed/","method":"GET"}'
```

200 response:

```json
{
  "headers": {
    "X-Argus": "example-argus-header",
    "X-Gorgon": "example-gorgon-header",
    "X-Khronos": "1790000000",
    "X-Ladon": "example-ladon-header"
  },
  "ts": 1790000000,
  "signed_body": null
}
```

- **Attach the returned `headers` object to your TikTok request.** The names vary by platform, app build, and session: expect `X-Argus`, `X-Gorgon`, `X-Ladon`, `X-Khronos`, and possibly `X-Bogus`, `X-Gnarly`, and `tt-device-guard-*` / `tt-ticket-guard-*` headers. Always forward **all** keys returned by `/v1/sign`; do not assume a fixed list.
- The TikTok request you send must match what you signed: same method, path, query string, and body bytes. Re-sign if you change any of them, and send promptly (do not cache signed headers).
- Add your own normal request headers (User-Agent, Accept, etc.) and any cookies/session values you included in `cookie_string`.
- For `platform: "instagram"` or `"threads"`, the response instead contains static Instagram headers and a non-null `signed_body` string; that is outside the TikTok routine in this quickstart.
- Exact error bodies: see [§7](#7-errors-rate-limits-retries-and-pagination).

### 3.2 `GET /v1/auth/check`

Free (`0` units), requires a key. Does not consume quota or record usage. Returns:

```json
{
  "ok": true,
  "plan": "free",
  "limit": 2500,
  "remaining": 2499,
  "reset_at": 1798761600
}
```

`limit` is `null` for PAYG; `remaining` is the PAYG credit balance. `reset_at` is a Unix timestamp in seconds. The same values are mirrored in the `X-Plan`, `X-Quota-Limit`, `X-Quota-Remaining`, and `X-Quota-Reset` response headers. Use this call as a cheap preflight before a batch.

### 3.3 `GET /pricing` (public)

No key, `0` units. Returns machine-readable costs, plan caps, rate limits, and the upgrade URL. Current shape (see [§8](#8-plans-quota-and-cost-math) for the full JSON example): `currency`, `upgrade_url`, `social_write_cost`, `creator_posts_cost`, `user_profile_cost`, `comments_cost`, `video_detail_cost`, `transcript_cost`, and `plans[]`.

### 3.4 `GET /openapi.json` (public)

No key, `0` units. Returns the OpenAPI document for the public API (`/v1/sign`, `/v1/auth/check`, `/pricing`, and the five `/v1/data/*` routes). Use it with an OpenAPI client generator or to check the live parameter/response contract. Admin routes are not included.

### 3.5 `GET /v1/data/creator_posts`

One normalized page of a creator's posts. The server tries its logged-in Android session pool with round-robin/failover and may fall back to the public creator embed (a partial recent selection) before returning. **2 units per page**.

- `sec_user_id` (required, 1–256 chars): TikTok `sec_user_id` (`MS4wLjABAAAA...`). A missing parameter is `422`; a whitespace-only value is `400`. A plain `@handle` is not accepted here — resolve it to `sec_user_id` first (the CLI `creator-posts @handle` does this via the public profile).
- `max_cursor` (optional, integer ≥ 0, default `0`): pass the previous response `max_cursor` for the next page. Negative/non-integer is `422`.
- `count` (optional, integer 1–50, default `20`).

200 response:

```json
{
  "aweme_list": [
    {"aweme_id": "7300000000000000000", "desc": "Example post"}
  ],
  "has_more": 1,
  "max_cursor": 1700000000000,
  "cost": 2
}
```

`aweme_list` items are upstream TikTok aweme objects passed through by the server (fields beyond `aweme_id`/`desc` depend on TikTok). `has_more` is `1`/`0`. Charge: **2 units** for a `200` page, including an empty valid page or a web-fallback page; `4xx`/`503` are uncharged. `503 {"error":"managed_read_unavailable",...}` means the session pool/upstream could not produce a page (no charge; retry with backoff per [§7](#7-errors-rate-limits-retries-and-pagination)).

### 3.6 `GET /v1/data/user_profile`

Normalized public profile. **1 unit** per successful call.

- `username` (optional, ≤ 64 chars): handle without `@` (leading `@` and surrounding whitespace are stripped; must match `[A-Za-z0-9._]{1,64}` after trimming).
- `sec_user_id` (optional, ≤ 256 chars): TikTok `sec_user_id`; whitespace inside is rejected with `400 invalid sec_user_id`. If both `username` and `sec_user_id` are sent, **`sec_user_id` takes precedence**. At least one is required; neither → `400 username or sec_user_id is required`.

200 response:

```json
{
  "user": {
    "uid": "123456789",
    "unique_id": "example",
    "nickname": "Example Creator",
    "signature": "Example bio",
    "sec_uid": "MS4wLjABAAAAexample",
    "follower_count": 1000000,
    "following_count": 10,
    "aweme_count": 250,
    "total_favorited": 5000000,
    "verified": true
  },
  "cost": 1
}
```

Missing numeric fields are `0`; missing string fields are `""`; `verified` is a boolean. The server falls back to the public profile page if the Android read fails or is empty. If neither source yields a valid profile (including a nonexistent handle), the response is `503 managed_read_unavailable` and **no units are charged** (there is no `404` for a miss).

### 3.7 `GET /v1/data/comments`

One normalized page of top-level comments. **2 units per page**.

- `aweme_id` (required, 1–64 ASCII digits): missing/over-long → `422`; blank or non-numeric → `400` before any upstream call or charge.
- `cursor` (optional, integer ≥ 0, default `0`): pass the previous response `cursor` for the next page. This endpoint uses `cursor`, **not** `max_cursor`.
- `count` (optional, integer 1–50, default `20`).

200 response:

```json
{
  "comments": [
    {
      "cid": "7300000000000000001",
      "text": "Great video!",
      "aweme_id": "7300000000000000000",
      "create_time": 1700000000,
      "digg_count": 12,
      "reply_comment_total": 3,
      "user": {"uid": "123456789", "unique_id": "example", "nickname": "Example User"}
    }
  ],
  "cursor": 1700000000001,
  "has_more": 1,
  "cost": 2
}
```

Comments may fall back to the public web comment API. A valid empty `comments` list is a successful `200` read and **is charged 2 units**. If neither source yields a valid page, the endpoint returns `503 managed_read_unavailable` without charging. Replies to individual comments are not part of this managed route (the Python SDK has `comment.replies`; see [`OSINT_ENDPOINT_MAP.md`](OSINT_ENDPOINT_MAP.md)).

### 3.8 `GET /v1/data/video_detail`

Normalized video metadata and engagement counts. **1 unit** per successful call. `aweme_id` is required, 1–64 digits; missing/over-long → `422`, blank/non-numeric → `400` (no upstream call, no charge). The server uses its Android session pool first and falls back to the public video page; mismatched detail is rejected, never returned. If neither source yields valid detail → `503` without charging.

200 response:

```json
{
  "aweme_id": "7300000000000000000",
  "desc": "Example caption",
  "create_time": 1700000000,
  "author": {
    "uid": "123456789",
    "unique_id": "example",
    "nickname": "Example Creator",
    "sec_uid": "MS4wLjABAAAAexample",
    "verified": false
  },
  "video": {
    "width": 720,
    "height": 1280,
    "ratio": "720p",
    "duration": 15000,
    "codec": "h264",
    "format": "mp4"
  },
  "statistics": {
    "play_count": 1000,
    "digg_count": 50,
    "comment_count": 10,
    "share_count": 5,
    "collect_count": 20
  },
  "music": {
    "id": "7300000000000000001",
    "title": "Example sound",
    "author": "Example Creator",
    "duration": 15
  },
  "text_extra": [],
  "source": "web",
  "cost": 1
}
```

`video.duration` is in **milliseconds** (the public web page reports seconds and the server normalizes it); `music.duration` is in **seconds**. `source` is `"android"` or `"web"`. `text_extra` is TikTok annotation data (hashtags/mentions) or `[]`. `statistics` counts are integers (`play_count`, `digg_count`, `comment_count`, `share_count`, `collect_count`).

### 3.9 `GET /v1/data/transcript`

Extracted caption transcript. **1 unit** per successful call. `aweme_id` required, 1–64 digits (missing/over-long → `422`; blank/non-numeric → `400`). Optional `lang` matches a track by exact language first (e.g. `eng-US`), then by prefix (e.g. `eng`), otherwise the first usable track is returned; allowed characters are letters, digits, `_`, `-` (1–32), otherwise `400 invalid lang`.

200 response:

```json
{
  "aweme_id": "7300000000000000000",
  "language": "eng-US",
  "format": "webvtt",
  "cues": [
    {"start": "00:00:00.000", "end": "00:00:02.560", "text": "Example caption line"}
  ],
  "text": "Example caption line",
  "tracks": [
    {
      "lang": "eng-US",
      "language_id": "2",
      "format": "webvtt",
      "url": "https://cdn.example.invalid/captions.vtt",
      "url_list": ["https://cdn.example.invalid/captions.vtt"]
    }
  ],
  "webvtt": "WEBVTT\n\n00:00:00.000 --> 00:00:02.560\nExample caption line\n",
  "source": "web",
  "cost": 1
}
```

`webvtt` is the raw downloaded WebVTT/SRT text; `cues` are parsed `{start, end, text}` entries with markup stripped; `text` joins all cue text with spaces. `tracks` lists discovered caption tracks as `{lang, language_id, format, url, url_list}`. A video with **no caption tracks** is a valid empty transcript (HTTP `200`, `format: ""`, `cues: []`, `text: ""`, `tracks: []`, `webvtt: ""`), still charged **1 unit**. If tracks exist but downloading/parsing the selected captions fails, the endpoint returns `503` without charging (never a fake empty transcript).

### 3.10 Live-verified examples (2026-12-23)

These three calls were verified against production with a Free key (each `200`, 1 unit):

```bash
# Full video detail: NASA video, duration 25000 ms, author NASA, play_count 3600000, cost 1
curl -sS --get "$BASE/v1/data/video_detail" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "aweme_id=7665075736742530317"

# Transcript with captions: eng-US, format webvtt, 22 cues, text 920 chars, webvtt 1611 chars, cost 1
curl -sS --get "$BASE/v1/data/transcript" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "aweme_id=7722257662485875999"

# Valid empty transcript (no caption tracks): 200, format "", cues [], text "", cost 1
curl -sS --get "$BASE/v1/data/transcript" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "aweme_id=7665075736742530317"
```

Field values like play counts and caption text change over time; the shapes and costs above are the stable part. Use these IDs as smoke tests for your n8n/curl/JS setup: two 1-unit calls that return data plus one 1-unit call that proves empty-transcript handling is still a valid charged `200`.

## 4. curl examples

Assumes `TIKTOK_KEY` and `BASE` from [§1](#1-quickstart-2-minutes). Use `-i` or `-D -` while learning to see `X-Quota-*` response headers. All examples use placeholders only.

```bash
# Validate key / print quota (0 units)
curl -sS -i "$BASE/v1/auth/check" -H "Authorization: Bearer $TIKTOK_KEY"

# Profile by username (1 unit); @ is accepted and stripped
curl -sS --get "$BASE/v1/data/user_profile" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "username=@nasa"

# Profile by sec_user_id (1 unit)
curl -sS --get "$BASE/v1/data/user_profile" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "sec_user_id=MS4wLjABAAAAexample"

# Creator posts, first page (2 units)
curl -sS --get "$BASE/v1/data/creator_posts" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "sec_user_id=MS4wLjABAAAAexample" \
  --data-urlencode "max_cursor=0" \
  --data-urlencode "count=20"

# Next page: copy max_cursor from the previous JSON into --data-urlencode max_cursor=...

# Comments, first page (2 units)
curl -sS --get "$BASE/v1/data/comments" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "aweme_id=7300000000000000000" \
  --data-urlencode "cursor=0" \
  --data-urlencode "count=20"

# Video detail (1 unit) and transcript (1 unit; lang optional)
curl -sS --get "$BASE/v1/data/video_detail" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "aweme_id=7300000000000000000"

curl -sS --get "$BASE/v1/data/transcript" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  --data-urlencode "aweme_id=7300000000000000000" \
  --data-urlencode "lang=eng-US"
```

Legacy auth header works too: replace `-H "Authorization: Bearer $TIKTOK_KEY"` with `-H "X-API-Key: $TIKTOK_KEY"`.

```bash
# Sign a GET (1 unit). Use single quotes for the JSON body; no real secrets are involved.
curl -sS -X POST "$BASE/v1/sign" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query_string":"aid=1233&count=10","path":"/aweme/v1/feed/","method":"GET"}'

# Sign a POST with a raw body: Base64 the exact body bytes.
# body_b64 = base64("count=20") = "Y291bnQ9MjA=" (example only).
curl -sS -X POST "$BASE/v1/sign" \
  -H "Authorization: Bearer $TIKTOK_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query_string":"aid=1233","path":"/aweme/v1/multi/aweme/detail/","method":"POST","body_b64":"Y291bnQ9MjA="}'
```

## 5. JavaScript (Node.js 18+ `fetch`)

`fetch` is built into Node.js 18+; no packages are required. The same code runs in other JS runtimes with a WHATWG `fetch` (Deno, Bun, Cloudflare Workers), but **do not run it in a browser** with a real key — keep the key server-side. The examples use double quotes only; the key comes from `process.env.TIKTOK_KEY`.

```javascript
const BASE = process.env.TIKTOK_BASE_URL || "https://sign.54-38-243-162.nip.io";
const KEY = process.env.TIKTOK_KEY;
if (!KEY) throw new Error("Set TIKTOK_KEY in the environment (never hardcode it)");

async function call(path, { method = "GET", query, body } = {}) {
  const url = new URL(path, BASE);
  if (query) for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  }
  const res = await fetch(url, {
    method,
    headers: {
      Authorization: `Bearer ${KEY}`,
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  const quota = {
    plan: res.headers.get("x-plan"),
    limit: res.headers.get("x-quota-limit"),
    remaining: res.headers.get("x-quota-remaining"),
    reset: res.headers.get("x-quota-reset"),
  };
  if (!res.ok) {
    // 402/429/503 are handled by callers; expose the status, Retry-After, and parsed body.
    const err = new Error(data && data.detail ? String(data.detail) : `HTTP ${res.status}`);
    err.status = res.status;
    err.body = data;
    err.retryAfter = res.headers.get("retry-after");
    err.quota = quota;
    throw err;
  }
  return { data, quota };
}

// 1) Free validation and public docs
const check = await call("/v1/auth/check");
console.log("plan", check.data.plan, "remaining", check.data.remaining);

// 2) Managed read: 1 unit
const { data: profile, quota } = await call("/v1/data/user_profile", { query: { username: "nasa" } });
console.log(profile.user.unique_id, profile.user.follower_count, quota.remaining);

// 3) Sign a TikTok request: 1 unit. Attach ALL returned headers to the matching TikTok call.
const { data: signed } = await call("/v1/sign", {
  method: "POST",
  body: { query_string: "aid=1233&count=10", path: "/aweme/v1/feed/", method: "GET" },
});
// fetch("https://api16-normal-c-useast2a.tiktokv.com/aweme/v2/feed/?aid=1233&count=10", {
//   headers: { ...signed.headers, "User-Agent": "...", "Accept": "..." },
// });
// Keep method, path, query and body byte-identical to what was signed; send immediately.

// 4) Bounded retry for 429/503 with Retry-After or exponential backoff (never hot-loop).
async function callWithRetry(path, options = {}, maxAttempts = 4) {
  for (let attempt = 0; ; attempt++) {
    try {
      return await call(path, options);
    } catch (err) {
      const retryable = err.status === 429 || err.status === 503 || (err.status >= 500 && err.status < 600);
      if (!retryable || attempt >= maxAttempts - 1) throw err;
      const retryAfter = Number(err.retryAfter);
      const backoffMs = Number.isFinite(retryAfter) && retryAfter > 0
        ? retryAfter * 1000
        : Math.min(30000, 1000 * 2 ** attempt) + Math.floor(Math.random() * 250);
      await new Promise((resolve) => setTimeout(resolve, backoffMs));
    }
  }
}

// 5) Paginate a managed list. Each fetched page costs units; stop on has_more=0,
//    an empty page, a non-advancing cursor, or your own page budget.
const pages = [];
let cursor = 0;
for (let page = 0; page < 5; page++) {
  const { data } = await call("/v1/data/creator_posts", {
    query: { sec_user_id: "MS4wLjABAAAAexample", max_cursor: cursor, count: 20 },
  });
  pages.push(data);
  const next = data.max_cursor;
  if (!data.has_more || !data.aweme_list.length || next === cursor) break;
  cursor = next;
}
console.log("fetched pages", pages.length, "posts", pages.flatMap((p) => p.aweme_list).length);
```

Notes:

- `error.body.error === "quota_exceeded"` on `402`: stop, show `upgrade_url`, do not retry. `error.status === 429` or `503`: retry with backoff per [§7](#7-errors-rate-limits-retries-and-pagination).
- For comments pagination, use `cursor` (not `max_cursor`) and the same `has_more` logic.
- `/v1/sign` responses can include extra header keys depending on platform/build; spread the whole `headers` object into the TikTok request rather than hardcoding only four names.

## 6. n8n HTTP Request node setup

### 6.1 Store the key once

Use an n8n **Header Auth** credential (Credentials → Create Credential → Header Auth): name `Authorization`, value `Bearer <your key>`. Select that credential in every HTTP Request node (Authentication → Generic Credential Type → Header Auth). The value is kept out of the workflow JSON; do not paste a key into a Header parameter manually. If your n8n instance allows environment access in expressions, an alternative is `TIKTOK_KEY` in the n8n process environment with `{{ $env.TIKTOK_KEY }}`; otherwise use the credential. Legacy `X-API-Key` works as a credential header name too.

### 6.2 Managed reads (GET)

Create an **HTTP Request** node:

| Setting | Value |
|---|---|
| Method | `GET` |
| URL | `https://sign.54-38-243-162.nip.io/v1/data/user_profile` (or the other `/v1/data/*` URL) |
| Authentication | Generic Credential Type → Header Auth → your `Authorization: Bearer …` credential |
| Send Query Parameters | On: add `username` (= `nasa`), or `sec_user_id`; for `creator_posts`: `sec_user_id`, `max_cursor`, `count`; for `comments`: `aweme_id`, `cursor`, `count`; for `video_detail`: `aweme_id`; for `transcript`: `aweme_id`, optional `lang` |
| Response / Options | Enable **Include Response Headers and Status** if your n8n version offers it, so `X-Quota-*` and error statuses are visible. Enable **Never Error** (or node Settings → On Error → Continue using error output) for the error-handling branch. |

With "Include Response Headers and Status" the node output is typically a wrapper (`statusCode`, `headers`, `body`); use `body` for the API JSON. Exact wrapper names vary by n8n/HTTP Request node version — check one successful and one failed execution before wiring the branches. If you use the error output instead, the status is on the error object (commonly `$json.error.statusCode` or `$json.error.httpCode`).

After the HTTP Request add an **IF** node on the status expression, for example `{{ $json.statusCode || ($json.error && $json.error.statusCode) || ($json.error && $json.error.httpCode) }}`:

| Status | Branch |
|---|---|
| `200` | Success: use `body` (or `$json` if no wrapper). For `creator_posts`/`comments`, check `has_more` before scheduling another page. |
| `400` / `422` | Stop: fix the query parameters (bad ID, missing `aweme_id`/`sec_user_id`, `count` outside 1–50). Do not retry unchanged. |
| `401` / `403` | Stop: key/credential problem; check Header Auth and key validity via `GET /v1/auth/check`. Do not retry. |
| `402` | Stop: quota exhausted (or paid plan required). Read `upgrade_url`; do not loop. |
| `429` | Rate limited: wait, then retry the **same** call (not charged). Add a retry counter and a **Wait** node; max 3–5 attempts. |
| `503` | Managed read temporarily unavailable: no units charged. Retry with backoff a few times; if it persists, branch to an alert/fallback and stop. |
| `5xx` (other) | Bounded retry with backoff; alert if it persists. |

**Retry-After / backoff in n8n:** if the response headers include `Retry-After` (seconds), use that in the Wait node. The current sign server does not guarantee a `Retry-After` header on its own `429` (OpenAPI defines no header on that response; a proxy may add one). Therefore fall back to a bounded exponential backoff with jitter — e.g. 1 s, 2 s, 4 s, 8 s capped at 60 s — and a retry counter in a Set node carried around the loop. Never wire a 429/503 branch straight back into the HTTP Request node without a Wait and an attempt limit: that is a hot loop and will keep your key throttled.

**Pagination in n8n:** After a `200` on `creator_posts`, an IF node checks `has_more == 1` **and** your page counter is below `maxPages` **and** the new `max_cursor` differs from the cursor you sent. Copy the returned `max_cursor` into the next request; stop when `has_more` is `0`, the page is empty, the cursor stops advancing, or the budget is reached. For `comments`, do the same with `cursor` instead of `max_cursor`. Each fetched page costs 2 units, so count pages in your budget, not just items.

### 6.3 `POST /v1/sign` in n8n

1. Add an **HTTP Request** node: Method **POST**, URL `https://sign.54-38-243-162.nip.io/v1/sign`, same Header Auth credential, header `Content-Type: application/json`.
2. Enable **Send Body** → JSON. Minimal body for a GET:

```json
{
  "query_string": "aid=1233&count=10",
  "path": "/aweme/v1/feed/",
  "method": "GET"
}
```

   For a request with a body, add `"body_b64"` = Base64 of the exact body bytes (in a Code node: `Buffer.from(rawBody, "utf8").toString("base64")`). Include `device_id`/`install_id`/`device_platform`/`os_version`/`app_version` and other optional fields when your TikTok request uses them.
3. The `200` response has `{headers, ts, signed_body}`. `signed_body` is `null` for TikTok. Attach the returned headers to the matching TikTok HTTP Request node. Because header names vary by build/session, either (a) add fixed Header Parameters for the common names with expressions, e.g. `X-Argus` = `={{ $json.headers["X-Argus"] }}`, `X-Gorgon`, `X-Ladon`, `X-Khronos`, `X-Bogus`, `X-Gnarly`, or (b) use a **Code** node to copy all `headers` dynamically into the TikTok request and send it with `this.helpers.httpRequest`. Check for missing/empty values rather than sending an empty header.
4. Send the TikTok request immediately with the **same** method, path, query string, and body bytes you signed; add your normal TikTok headers/cookies. Do not reuse signed headers for another URL or after editing the query/body.
5. `/v1/sign` costs **1 unit** even if you never send the TikTok request; it does not fetch TikTok data for you. Managed reads are the recommended n8n path when you only need public data.

## 7. Errors, rate limits, retries, and pagination

### 7.1 Status codes and bodies

All error responses are JSON. Validation (`400`, `422`) and auth (`401`, `403`) errors use `{"detail": ...}`; managed-read `503` uses `{"error":"managed_read_unavailable","detail":...}` unless the key store itself is down (`{"detail":"key store disabled: ..."}`).

| Status | Meaning | Retry? | Charged? | Example body |
|---|---|---|---|---|
| `200` | Success (managed read) or signing headers | — | Yes for managed reads and `/v1/sign` | see endpoint examples |
| `400` | Invalid value after parsing (e.g. non-numeric `aweme_id`, invalid `lang`, neither `username` nor `sec_user_id`) | No | No | `{"detail":"aweme_id must be a numeric string"}` |
| `401` | Missing/invalid key on `/v1/auth/check` | No | No | `{"detail":"API key required"}` |
| `402` | Quota exhausted / plan required | No | No | see below |
| `403` | Missing/invalid/revoked key on `/v1/sign` or `/v1/data/*` | No | No | `{"detail":"invalid or revoked API key"}` |
| `422` | FastAPI validation: missing required query param or value out of range (e.g. missing `aweme_id`, `count=0`/`51`, over-long param) | No | No | `{"detail":[{"type":"missing","loc":["query","sec_user_id"],"msg":"Field required","input":null}]}` |
| `429` | Rate limited — per-key token bucket is empty (limit is global across processes/workers) | Yes, after wait | No | `{"detail":"rate limit exceeded"}` |
| `503` | Managed read session/upstream unavailable, or key store unavailable | Yes, bounded backoff | No | see below |
| `5xx` | Unexpected server error | Bounded backoff | Possibly not; verify quota | plain/JSON error |

**402 quota exhausted (the usual case; Free and paid monthly quota or PAYG credits):**

```json
{
  "error": "quota_exceeded",
  "plan": "free",
  "limit": 2500,
  "remaining": 0,
  "reset_at": 1798761600,
  "upgrade_url": "https://t.me/tiktok_private_api_bot?start=upgrade"
}
```

The response carries `X-Plan`, `X-Quota-Limit`, `X-Quota-Remaining`, and `X-Quota-Reset`. For PAYG, `limit` can be `null` while `remaining` is the credit balance. Stop on 402 and show `upgrade_url` (or top up via `/upgrade` in the bot); retrying cannot succeed until quota/credits change. A paid-only route (outside this quickstart) may instead return `402` with `{"error":"plan_required","plan":"free","required_plans":["starter","pro","scale","payg","paid"],"upgrade_url":"..."}`.

**429 rate limited:**

```json
{"detail":"rate limit exceeded"}
```

The token bucket is per API key, shared across server processes and your own workers; a burst above the plan burst tokens is rejected. The current server response does not define a `Retry-After` header; if your proxy/gateway adds one, honor it. Otherwise back off using the plan rate: wait at least `1 / rate_per_second` per call (and respect `rpm`), retrying with 1 s, 2 s, 4 s… with jitter, capped at 60 s and 3–5 attempts.

**503 managed read unavailable (not charged):**

```json
{"error":"managed_read_unavailable","detail":"managed read upstream is unavailable"}
```

Other possible details are `"managed read session is not configured or not logged in"` and, for a key-store outage, `{"detail":"key store disabled: KEYS_DATABASE_URL unset"}`. All uncharged. Retry with backoff; if it persists, stop and alert rather than hot-looping.

**400/422 examples:**

```json
{"detail":"sec_user_id is required"}
```

```json
{"detail":[{"type":"missing","loc":["query","aweme_id"],"msg":"Field required","input":null}]}
```

### 7.2 Retry rules that keep you out of trouble

- **Never retry** `400`, `401`, `402`, `403`, `422` — fix the request/key/quota instead.
- **Retry** `429` and `503`/`5xx` with backoff and a hard attempt limit (3–5). Use `Retry-After` when present, otherwise exponential backoff with jitter.
- **Pace locally.** A single key is shared across all workers/processes. Stay under plan `rate_per_second` and spread bursts; do not launch many parallel n8n executions with the same key.
- **No idempotency key exists.** If a request times out after the server may have completed a successful read, a blind retry can be charged again. On ambiguous timeouts, check `GET /v1/auth/check` (`remaining`) before retrying, or accept the small risk.
- **Do not hot-loop** failed calls. Failed reads and 429s are not charged, but repeated failed calls still burn rate limits and delay other work.

### 7.3 Pagination summary

| Endpoint | First request | Next cursor | Stop when |
|---|---|---|---|
| `creator_posts` | `max_cursor=0` | response `max_cursor` → next `max_cursor` | `has_more` is `0`, page empty, cursor missing/non-advancing, or budget reached |
| `comments` | `cursor=0` | response `cursor` → next `cursor` | `has_more` is `0`, page empty, cursor missing/non-advancing, or budget reached |
| `user_profile`, `video_detail`, `transcript` | no cursor | — | single call |

Every fetched page costs 2 units for `creator_posts` and `comments`, including a valid empty page. `user_profile`, `video_detail`, and `transcript` cost 1 unit each.

## 8. Plans, quota, and cost math

Plan values from `GET /pricing` (all prices in USD; limits are quota **units**, not raw requests):

| Plan | Price | Quota / credits | Rate limit | Burst | RPM | Overage / 1k units |
|---|---|---|---|---|---|---|
| **Free** | `$0` | `2,500` units/month | `2 req/s` | `20` | `120` | — |
| **Starter** | `$19/mo` | `100,000` units/month | `10 req/s` | `100` | `600` | `$0.19` |
| **Pro** | `$49/mo` | `500,000` units/month | `30 req/s` | `300` | `1,800` | `$0.10` |
| **Scale** | `$149/mo` | `2,500,000` units/month | `100 req/s` | `1,000` | `6,000` | `$0.06` |
| **PAYG** | `$10` / `25,000` credits | non-expiring credits; no monthly cap | `15 req/s` | `150` | `900` | `$0.40` |

Get a free key and upgrade via [@tiktok_private_api_bot](https://t.me/tiktok_private_api_bot): `/key`, `/usage`, `/upgrade`.

**Cost per operation:**

| Operation | Units |
|---|---|
| `POST /v1/sign` | `1` per call |
| `GET /v1/data/creator_posts` | `2` per successful page |
| `GET /v1/data/user_profile` | `1` per successful profile |
| `GET /v1/data/comments` | `2` per successful page |
| `GET /v1/data/video_detail` | `1` per successful detail |
| `GET /v1/data/transcript` | `1` per successful transcript (including a valid empty transcript) |
| `GET /v1/auth/check`, `GET /pricing`, `GET /openapi.json` | `0` |

**Cost math hints:** Free `2,500` units = `1,250` creator-posts pages (at `count=50`, up to ~62,500 post entries if every page is full; actual counts vary), or `1,250` comment pages, or `2,500` profiles / video details / transcripts. A typical creator audit — 1 profile (`1`) + 1–3 post pages (`2`–`6`) + 1 comment page (`2`) + 1 video detail (`1`) + 1 transcript (`1`) — costs `7`–`11` units. Remember each `/v1/sign` call also costs 1 unit; failed managed reads and validation errors cost 0.

`GET /pricing` example (full shape; values current at time of writing):

```json
{
  "currency": "USD",
  "upgrade_url": "https://t.me/tiktok_private_api_bot?start=upgrade",
  "social_write_cost": 5,
  "creator_posts_cost": 2,
  "user_profile_cost": 1,
  "comments_cost": 2,
  "video_detail_cost": 1,
  "transcript_cost": 1,
  "plans": [
    {"plan": "free", "price_usd": 0, "billing": "monthly", "monthly_cap": 2500, "rate_per_second": 2.0, "burst": 20, "rpm": 120},
    {"plan": "starter", "price_usd": 19, "billing": "monthly", "monthly_cap": 100000, "price_per_1k_usd": 0.19, "rate_per_second": 10.0, "burst": 100, "rpm": 600},
    {"plan": "pro", "price_usd": 49, "billing": "monthly", "monthly_cap": 500000, "price_per_1k_usd": 0.10, "rate_per_second": 30.0, "burst": 300, "rpm": 1800},
    {"plan": "scale", "price_usd": 149, "billing": "monthly", "monthly_cap": 2500000, "price_per_1k_usd": 0.06, "rate_per_second": 100.0, "burst": 1000, "rpm": 6000},
    {"plan": "payg", "price_usd": 10, "billing": "credits", "credits_per_pack": 25000, "price_per_1k_usd": 0.40, "monthly_cap": null, "rate_per_second": 15.0, "burst": 150, "rpm": 900}
  ]
}
```

**Quota headers (on `/v1/auth/check`, successful managed reads, and quota errors):** `X-Plan` (e.g. `free`), `X-Quota-Limit` (`2500`, or `unlimited` when the plan has no cap), `X-Quota-Remaining` (units left after the call; `unlimited` when no cap), `X-Quota-Reset` (Unix seconds). `X-Quota-Limit`/`X-Quota-Remaining` are strings on the wire. On PAYG, `remaining` is the credit balance. Monitor `X-Quota-Remaining` and stop before it reaches 0; `GET /v1/auth/check` is a free preflight.

## 9. Related docs and security notes

- [High-volume guide](HIGH_VOLUME_GUIDE.md) — higher-throughput patterns, multiple keys/workers, budgeting.
- [OSINT endpoint map](OSINT_ENDPOINT_MAP.md) — which TikTok data is reachable via managed REST vs the Python SDK CLI/MCP and web fallbacks, plus dead ends.
- [Project README](../README.md) — full feature overview, Python SDK (optional), examples.
- [STATUS.md](../STATUS.md) — honest capability matrix, known pure-HTTP write dead ends, roadmap.

**Security checklist:** keep keys in environment variables or n8n credentials; never commit keys or paste them into shared workflows/tickets; never expose a key to browser-side code; use HTTPS (the base URL is HTTPS); rotate/revoke via the bot if a key leaks; do not put the key in a URL query string or log full request headers; only query data and sign requests you are authorized to access, in line with TikTok terms and applicable law.
