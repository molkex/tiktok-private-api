# High-volume guide: 50,000 requests/day on the Scale plan

This guide is for running sustained TikTok reads through `tiktok-private-api` at
**50,000 requests/day** (about **1.5M requests/month**) on the hosted **Scale**
plan, with a pool of API keys, rotating HTTP/SOCKS5 proxies, async concurrency,
per-key and global RPM caps, and graceful handling of `429` / `402`.
It pairs with [`examples/multi_key_high_volume.py`](../examples/multi_key_high_volume.py),
which implements the scheduler and includes a network-free synthetic benchmark.

All numbers below were checked on 2026-12-23 against the signing server's
`GET /pricing`, `GET /openapi.json`, `README.md`, `STATUS.md` and the SDK
(`tiktokflow/transport/signer.py`, `tiktokflow/core/quota.py`,
`tiktokflow/fleet_stats.py`). If a plan or price changed, `GET /pricing` is
authoritative; this page and the example's `PLANS` table mirror it.

## TL;DR for 50,000 requests/day

- **Scale** is `$149/mo`, **2,500,000 quota units/month**, **100 req/s**, burst
  **1,000**, **6,000 RPM** per key. A 30-day month at 50,000/day is **1.5M**
  requests; at **1 unit per request** that is **1.5M units = 60%** of one Scale
  key, leaving 1.0M units of headroom.
- Average load is tiny: **0.58 req/s** (34.7 RPM). Spread over 10 minutes the
  peak is **83.3 req/s** (5,000 RPM), which still fits one Scale key's 100 req/s
  / 6,000 RPM; over 5 minutes it is 166.7 req/s and needs two keys.
- **Watch the unit cost:** managed `creator_posts` and `comments` cost **2 units
  per page**, so 50,000 of those per day is **3.0M units/month > 2.5M** on one
  key. One key can do at most **41,666** two-unit calls/day; use two Scale keys
  ($298/mo, 5M units) or mix 1-unit and 2-unit calls.
- **Recommended starting config:** one Scale key for 1-unit workloads (managed
  `profile`/`video_detail`/`transcript` or `/v1/sign`), `--rpm 5600`,
  `--key-rpm 5600`, `--concurrency 8`; or two Scale keys at `--rpm 11200`,
  `--key-rpm 5600`, `--concurrency 12`. Add proxies only for **direct** mode;
  managed reads run server-side and do not use your proxies.
- **Always validate first:**
  `python examples/multi_key_high_volume.py --dry-run --duration 10 --rpm 5600 --plan scale`
  runs the full scheduler with synthetic keys/proxies and makes no network calls.

## Plans, rate limits and quota units

### Plans (from `GET /pricing`)

| Plan | Price | Monthly quota | Rate | Burst | RPM | Price / 1k | Best for |
|---|---|---|---|---|---|---|---|
| **Free** | $0 | 2,500 units | 2 req/s | 20 | 120 | $0 | Evaluation, smoke tests |
| **Starter** | $19/mo | 100,000 units | 10 req/s | 100 | 600 | $0.19 | Small scrapers |
| **Pro** | $49/mo | 500,000 units | 30 req/s | 300 | 1,800 | $0.10 | Agencies, multi-account |
| **Scale** | $149/mo | 2,500,000 units | 100 req/s | 1,000 | 6,000 | $0.06 | High-volume pipelines |
| **PAYG** | $10 / 25,000 credits | non-expiring credits | 15 req/s | 150 | 900 | $0.40 | Spiky / seasonal work |

RPM is `req/s x 60`; `GET /pricing` returns the RPM field explicitly for each
plan. Rate limits are **per API key and global across all your processes** —
running two workers on the same key does not double the allowance. Burst is the
token-bucket capacity in requests; the plan refills at its req/s rate.

### Quota units per request

| Call | Endpoint | Units | Notes |
|---|---|---|---|
| Signing | `POST /v1/sign` | **1** | 1 unit per signed request; any mobile API read/write through the SDK consumes signing calls |
| Managed profile | `GET /v1/data/user_profile` | **1** | Free + paid plans; charged only on a successful 200 read |
| Managed video detail | `GET /v1/data/video_detail?aweme_id=...` | **1** | Free + paid; charged only on 200; 503 uncharged |
| Managed transcript | `GET /v1/data/transcript?aweme_id=...[&lang=]` | **1** | Free + paid; an empty transcript is a valid 200 and costs 1 unit; 503 uncharged |
| Managed creator posts | `GET /v1/data/creator_posts?...` | **2 / page** | Free + paid; charged only on a successful 200 page |
| Managed comments | `GET /v1/data/comments?...` | **2 / page** | Free + paid; charged only on a successful 200 page |
| Auth/check | `GET /v1/auth/check` | 0 | Free; no quota consumed |
| Pricing / OpenAPI | `GET /pricing`, `GET /openapi.json` | 0 | Public, unauthenticated docs |

Managed reads are executed by the signing server through its own session pool.
They are available on **every plan including Free** (2,500 units/month) and are
charged only **after** a successful data read — validation errors, failed reads
and `503 managed read unavailable` are not charged. See
[REST_QUICKSTART.md](REST_QUICKSTART.md) for request/response examples and
[OSINT_ENDPOINT_MAP.md](OSINT_ENDPOINT_MAP.md) for the full endpoint map.

**Direct mode vs managed mode cost:** direct mobile reads via the SDK spend
signing units per signed TikTok request (a `user.profile_other` call that
resolves the username first can make more than one signed request, and SDK web
fallbacks can also issue requests). Managed reads cost a fixed 1 or 2 units per
call/page regardless of how many upstream requests the server makes. When
budgeting exactly, managed reads are predictable; in either mode, reconcile
with `/usage` or `tiktokflow quota`.

## Sizing for 50,000 requests/day

### Units per month

```
requests/day            = 50,000
days/month              = 30
requests/month          = 50,000 x 30 = 1,500,000  (1.5M)

1 unit/request  -> 1,500,000 units/month  = 60.0% of Scale's 2,500,000  (fits)
2 units/request -> 3,000,000 units/month  = 120.0% of Scale's 2,500,000 (does NOT fit one key)
```

Max two-unit managed reads per day on one Scale key:
`2,500,000 / 2 / 30 = 41,666.67` → **41,666/day** (about 83% of the 50k target).
For 50,000 two-unit calls/day you need `ceil(3,000,000 / 2,500,000) = 2` keys.

### Average and peak rates

| Window for all 50,000 requests | Average req/s | Average RPM |
|---|---|---|
| 24 hours (uniform) | **0.58** | **34.7** |
| 8 hours | 1.74 | 104.2 |
| 1 hour | 13.89 | 833.3 |
| 10 minutes | **83.3** | **5,000** |
| 5 minutes | 166.7 | 10,000 |
| 1 minute | 833.3 | 50,000 |

A single Scale key gives 100 req/s = 6,000 RPM and burst 1,000, so 50,000
requests spread over 10 minutes (83.3 req/s, 5,000 RPM) fits easily; over
5 minutes (166.7 req/s) rate requires 2 keys. Average 0.58 req/s over 24 hours
is not the constraint — daily quota and burst shape are.

### Keys required per plan

`keys_required = max(ceil(peak_rps / rps_per_key), ceil(peak_rpm / rpm_per_key),
ceil(monthly_units / units_per_key), 1)`

Below: 50,000 requests/day, **1 unit/request**, peak window 10 minutes
(83.3 req/s, 5,000 RPM), 30-day month. `keys_by_burst` is
`ceil(peak_rps / burst)` and is shown for completeness; for these numbers it is
smaller than the rate/quota drivers. All plans' burst is 10 seconds of rate.

| Plan | Keys by quota | Keys by rate (83.3 rps) | Keys by RPM (5,000) | Keys required | Est. monthly cost |
|---|---|---|---|---|---|
| Free | 600 | 42 | 42 | **600** | $0 (impractical: 600 keys) |
| Starter | 15 | 9 | 9 | **15** | $285 |
| Pro | 3 | 3 | 3 | **3** | $147 |
| Scale | 1 | 1 | 1 | **1** | **$149** |
| PAYG | 60 packs | 6 | 6 | 6 keys + **60 packs** | $600 |

Notes:
- Free requires 600 keys to cover 1.5M units and 42 keys even for the 10-minute
  rate, and each key is capped at 2 req/s. It is not a 50k/day plan.
- Starter's 100k units/key forces 15 keys; Pro needs 3; Scale covers both quota
  and 10-minute peak with **one** key.
- PAYG credits are 25,000 per $10 pack; 1.5M units needs 60 packs ($600), and
  its 15 req/s rate needs 6 keys for an 83.3 req/s peak.
- **All 24 hours uniform:** peak 0.58 req/s / 34.7 RPM; keys by rate/RPM are 1
  for Scale. The quota column is unchanged (1.5M/month).
- **1-hour peak** (13.89 req/s, 833.3 RPM): Starter needs 2 keys by rate/RPM but
  still 15 by quota; Pro needs 3; Scale needs 1.
- **2 units/request** (creator_posts/comments) doubles the quota column: Scale
  needs **2 keys** ($298/mo) and can reach 5M units; Starter 30 keys; Pro 6.

### Burst math

Burst 1,000 on Scale means the bucket can absorb up to 1,000 requests before
the 100 req/s refill limits you. To fire 50,000 requests in one second you
would need `ceil(50,000 / 1,000) = 50` keys by burst alone — don't do that.
Spreading 50,000 over 10 minutes keeps the instantaneous rate at 83.3 req/s,
inside 100 req/s and burst 1,000; two keys give 200 req/s aggregate, burst
2,000, and a failover key. The example's local limiter uses a 1-second token
bucket (`burst_seconds=1.0`) by default: it is deliberately smoother than the
plan's burst ceiling, which is a limit, not a target.

The example prints this math as `plan_sizing` in its JSON summary; override the
assumptions with `--requests-per-day`, `--active-hours`, `--peak-factor`,
`--plan` and `--workload`.

## Rotation strategy

### Key pool

- Pass keys with `--keys-file keys.txt` (one key per line, `#` comments) or
  `TIKTOKFLOW_API_KEYS` (comma/newline-separated) / `TIKTOKFLOW_API_KEY`. Each
  key is a separate quota/rate bucket; the example creates one
  `AsyncRemoteSigner` per key (managed) or one signer + async mobile client per
  key (direct).
- Keys are selected round-robin per attempt (`KeyPool.pick`), skipping keys that
  are exhausted, invalid, cooling down after a 429/5xx, or whose last known
  quota is below the task's unit cost. Labels in logs/summary are `key#1`,
  `key#2`, ...; key values never appear.
- Two limiters apply together: `--key-rpm` (per key, default `--plan` RPM, e.g.
  6,000 on Scale) and `--rpm` (global across the pool; default = per-key RPM x
  keys). Never set the effective per-key rate above your plan's ceiling; the
  service enforces the real limit and returns 429 when exceeded. The key limit
  is shared across all processes using that key, so run one driver per pool or
  lower the per-process budget accordingly.
- Use distinct keys for different workloads (e.g. one key for interactive
  `tiktokflow`/bot calls and a key pool for bulk reads) so a bulk run cannot
  starve interactive quota. `/rotate` and `/revoke` in
  [@tiktok_private_api_bot](https://t.me/tiktok_private_api_bot) manage keys.

### Quota header tracking and graceful exhaustion

Every signing-server response carries `X-Plan`, `X-Quota-Limit`,
`X-Quota-Remaining` and `X-Quota-Reset`. `RemoteSigner.last_quota` /
`AsyncRemoteSigner.last_quota` stores the latest `QuotaStatus`, and the SDK
warns once when remaining drops to <= 20% of the limit. The example additionally:

1. Reads `signer.last_quota` after every attempt (success or error).
2. Logs one `Quota low on key#N: remaining=.../...` warning per key at <= 20%.
3. **Proactively retires** a key once `remaining < task cost` (e.g. 1 unit left
   before a 2-unit comments call), so it stops scheduling on that key before
   paying for a guaranteed 402.
4. On a `402 quota_exceeded` it retires the key, records plan/limit/remaining/
   reset, and re-schedules the same task on another usable key (no failure, no
   same-key retry).
5. When **all keys are exhausted** (quota or auth), it stops scheduling, lets
   in-flight requests finish, reports `stop_reason: quota_exhausted` (or
   `auth_exhausted`), counts unprocessed targets and exits **4** (or **3**).
   This is a graceful stop, not a crash — no retry storm against 402.

If `--duration` is reached while targets remain, that is a normal stop
(`stop_reason: duration`, exit 0); remaining targets are reported as
`unprocessed`.

### Proxy pool (direct mode only)

**Managed reads do not use your proxies.** The signing server fetches TikTok
through its own session, and your machine only talks to the signing server. In
`--mode managed`, a `--proxies-file` is accepted but reported as unused and
logs a warning.

In `--mode direct`, the SDK's mobile transports rotate proxies themselves:

- Pass `proxies=[...]` and `proxy_rotate="round_robin"` (default) or
  `"random"` to `AsyncAndroidClient` / `AsyncIOSClient`; the transport picks
  the next proxy per HTTP request and caches one `httpx.AsyncClient` per proxy.
  Supported URL schemes: `http://`, `https://`, `socks5://`, `socks5h://`.
- Async `socks5://` needs the `socksio` package:
  `pip install "httpx[socks]"`. The sync path uses `curl_cffi` and supports
  SOCKS5 without that extra. In this example direct mode is async, so install
  the extra when using SOCKS5.
- The example gives each key's client a rotated proxy list
  (`proxies[k:] + proxies[:k]` for key `k`), so different key lanes do not all
  start from slot 1. Within a client, rotation is per request.
- Proxy URLs may embed username/password. They are **never** logged or put in
  the JSON summary; only `proxy#1(socks5)`-style labels, counts and schemes
  appear. `normalize_proxies` rejects invalid schemes without echoing the URL.
- Managed mode aside, proxies do not raise your key's quota or rate ceiling —
  they only change the source IP that TikTok sees for direct reads. Size the
  pool against concurrency and per-proxy throughput: start with at least one
  proxy per concurrent worker (or 1 proxy per 2-5 req/s per worker), keep a
  mix of HTTP and SOCKS5 if providers differ, and watch 429s/timeouts per
  proxy before adding more concurrency. Sticky sessions are not implemented in
  the transport; every request may land on a different proxy.

### Concurrency

The example runs `--concurrency N` async workers (1..64, default 4). Each
worker pulls the next task, waits for a per-key + global token, executes one
request, and handles its outcome. Useful starting points:

- Managed reads: `--concurrency 8` to `16`; the server does the upstream work
  and your local latency is mostly TCP/TLS to the signing server.
- Direct reads: `--concurrency 4` to `8` with a proxy pool; use Little's law as
  a sanity check — `workers ~= target_rps x average_latency_s`. 100 req/s at
  250 ms is ~25 in flight; 20 req/s at 400 ms is ~8. More workers than needed
  only increases burst pressure and 429s; ramp up and watch `events` in the
  summary.
- The RPM limiter is the ceiling; concurrency should be high enough to reach
  it, not higher than the plan can serve.

## Failure semantics and exit codes

The scheduler in `examples/multi_key_high_volume.py` handles:

| Outcome | Scheduler action | Summary counter |
|---|---|---|
| Success (200 / data returned) | Count task done, charge estimated units, update quota | `succeeded`, `units_spent` |
| `429 RateLimitError` | Put that key on cooldown for `Retry-After` (if given) else exponential `min(max_backoff, backoff_base x 2^(n-1))`; task retries on another usable key, or waits for cooldown if only one key. After `--max-retries` retries the task fails | `rate_limit_hits`, `retries` |
| `402 QuotaExceededError` | Retire that key immediately (`quota`), no same-key retry, schedule the task on another key; all keys retired → graceful stop, exit 4 | `quota_hits`, `keys[].exhausted_reason` |
| `401`/`403 AuthError` | Retire that key (`auth`); fail over to other keys; all retired → exit 3 | `auth_errors` |
| 5xx / network / timeout (`ServerError`, `OSError`) | Per-key cooldown with exponential backoff and retry on another usable key; after retry budget the task fails | `server_errors`, `retries` |
| 400 / `InvalidRequest` | Task failed immediately, no retry (bad target/params will not improve) | `invalid_errors`, `failed` |
| Known quota below next task cost | Retire key proactively before sending; no 402 spent | `keys[].exhausted_reason = quota` |
| All keys unavailable | Stop gracefully, leave remaining targets `unprocessed` | `stop_reason` |

SDK behavior worth knowing: the mobile transport already retries **reads** on
429/5xx internally (`max_retries=3` default) with backoff and never replays
writes. Managed read methods on `AsyncRemoteSigner` do **not** retry
themselves — they raise `RateLimitError` (`429`), `QuotaExceededError` (`402`),
`AuthError` (`401/403`), `ManagedReadUnavailableError` (`503`, `ServerError`
subclass with `charged=False`), and `ServerError` (`5xx`), which is why the driver
adds the retry/backoff/failover logic above. `402` is never retried on the same
key; `403`/`503` managed-read errors are not charged units.

Retry-After is respected as-is even when it exceeds `--max-backoff`; exponential
backoff (without Retry-After) is capped at `--max-backoff`. There is no jitter
in this driver — the RPM limiter already spreads retries across the pool; if
you set a high `--rpm` and see synchronized retries, lower `--rpm` or add
jitter in your own deployment. Do not replay non-idempotent writes blindly:
this example is read-only and does not publish, upload, follow, like, or
comment.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | All targets processed, or `--duration` reached with no task failures and no quota/auth exhaustion |
| 1 | One or more tasks failed after retries (invalid target, repeated 429/5xx) |
| 2 | Usage/config error: bad flags, missing/invalid keys, bad proxies, missing targets, empty files |
| 3 | All keys unauthorised/invalid (`auth_exhausted`) |
| 4 | Quota exhausted with work left — graceful stop (`quota_exhausted`) |
| 5 | Reserved |
| 130 | Interrupted (Ctrl-C) |

Log lines go to **stderr**; the final JSON summary is the only thing written to
**stdout**, so you can pipe it to `jq` or a monitoring job.

## How to run the example

Install the SDK (from PyPI or this repo), then validate without credentials:

```bash
pip install tiktok-private-api

# Network-free synthetic benchmark: 10 seconds, 5,600 RPM global,
# 2 placeholder keys, 2 placeholder proxies, 8 workers.
python examples/multi_key_high_volume.py --dry-run --duration 10 \
    --rpm 5600 --plan scale --concurrency 8

# Show what a low synthetic quota does (graceful exhaustion, exit 4):
python examples/multi_key_high_volume.py --dry-run --duration 5 \
    --synthetic-quota 20 --synthetic-429-every 7 --rpm 6000 --plan scale
```

Provision real files (keep them outside git and `chmod 600`):

```bash
# keys.txt: one key per line, # comments allowed; alternatively export
# TIKTOKFLOW_API_KEYS=key1,key2 (or TIKTOKFLOW_API_KEY=single).
cat > keys.txt <<'EOF'
# bulk pool — keys from @tiktok_private_api_bot
sk_live_...   # key 1 from @tiktok_private_api_bot
sk_live_...   # key 2
EOF
chmod 600 keys.txt

# targets.txt: one target per line
#   profile        -> username / @handle
#   comments/video/transcript -> aweme_id
#   creator-posts  -> sec_user_id
printf '@tiktok\n@nasa\n' > handles.txt
```

Real runs:

```bash
# Managed profile reads: 1 unit/call, server-side session, no proxies needed.
python examples/multi_key_high_volume.py --mode managed --workload profile \
    --targets-file handles.txt --keys-file keys.txt --plan scale \
    --rpm 5600 --key-rpm 5600 --concurrency 12 --duration 0

# Managed comments: 2 units/page; 50k/day needs 2 Scale keys (see sizing).
python examples/multi_key_high_volume.py --mode managed --workload comments \
    --targets-file comments.txt --keys-file keys.txt --plan scale \
    --rpm 11200 --key-rpm 5600 --concurrency 12 --duration 0

# Managed video detail or transcript: 1 unit each (targets are aweme_ids).
python examples/multi_key_high_volume.py --mode managed --workload transcript \
    --targets-file aweme_ids.txt --keys-file keys.txt --plan scale \
    --rpm 5600 --key-rpm 5600 --concurrency 8 --duration 0

# Direct mobile reads with rotating HTTP/SOCKS5 proxies and per-key clients:
pip install "httpx[socks]"   # required for socks5:// in async direct mode
python examples/multi_key_high_volume.py --mode direct --workload profile \
    --platform ios --region US --targets-file handles.txt --keys-file keys.txt \
    --proxies-file proxies.txt --proxy-rotate round_robin \
    --rpm 5600 --concurrency 8 --duration 3600
```

`--duration 0` means "until all targets are processed" in real runs (no
deadline); `--duration N` is a wall-clock cap for a benchmark or soak run.
`--dry-run` requires `--duration > 0`.

### Important flags

| Flag | Meaning |
|---|---|
| `--keys-file PATH` | One API key per line (`#` comments, `-` = stdin); env fallbacks `TIKTOKFLOW_API_KEYS` / `TIKTOKFLOW_API_KEY` |
| `--proxies-file PATH` | One proxy URL per line (`http/https/socks5/socks5h`; `-` = stdin); env `TIKTOKFLOW_PROXIES` / `TIKTOKFLOW_PROXY` |
| `--targets-file PATH` / `--targets VALUE` | Work items; required for real runs; dry-run cycles them or generates synthetic targets |
| `--rpm N` | Global requests/minute cap across all keys (default `0` = per-key RPM x keys) |
| `--key-rpm N` | Per-key requests/minute cap (default `0` = plan RPM; keep <= plan) |
| `--concurrency N` | Async workers, 1..64 (default 4) |
| `--duration SECONDS` | Wall-clock run length; `0` = until targets done (real); dry-run requires > 0 (default 10) |
| `--dry-run` | Synthetic benchmark: no network, no real keys/proxies, plan-based synthetic quota, 429 every 100 attempts per key by default, 5 ms simulated latency |
| `--mode managed\|direct` | Managed reads through `AsyncRemoteSigner` (default) vs async mobile clients with transport proxy rotation |
| `--workload` | Managed: `profile`, `comments`, `creator-posts`, `video`, `transcript`; direct: `profile`, `comments`, `video`, `transcript` |
| `--platform android\|ios` | Direct-mode mobile client (default android) |
| `--plan` | Plan for sizing/synthetic quota (default `scale`) |
| `--max-retries`, `--backoff-base`, `--max-backoff` | Retry budget and backoff for 429/5xx (default 3, 1s, 30s) |
| `--synthetic-quota`, `--synthetic-429-every`, `--synthetic-latency-ms` | Tune the dry-run simulation (e.g. low quota to exercise graceful exhaustion) |
| `--requests-per-day`, `--active-hours`, `--peak-factor` | Sizing assumptions (default 50,000/day, 24h, 1.0) |

The JSON summary includes `exit_code`, `stop_reason`, `requests` (`attempts`,
`succeeded`, `failed`, `unprocessed`, `units_spent`), `events` (`rate_limit_hits`,
`quota_hits`, `auth_errors`, `server_errors`, `retries`), `rate` (achieved
req/s and RPM), per-key `keys` (label, requests, units, remaining/limit,
exhausted), `proxies` (description/schemes/rotate, plus synthetic hit counts),
`rpm`, and `plan_sizing`. Synthetic keys are never printed; real keys/proxy URLs
are never printed or written to the summary.

## Monitoring and quota hygiene

- **Per-response headers:** `X-Plan`, `X-Quota-Limit`, `X-Quota-Remaining`,
  `X-Quota-Reset`. The SDK records them on `signer.last_quota`; `doctor` and
  `quota` surface them. `GET /v1/auth/check` is free and returns
  `{ok, plan, limit, remaining, reset_at}` without consuming quota.
- **CLI:** `tiktokflow quota` shows your monthly usage;
  `tiktokflow doctor` checks key, quota, live reads and docs (its
  `data_routes` check reads only free `/openapi.json` and `/pricing`, never
  `/v1/data/*`, so it spends no managed-read units; `--skip-live` skips the
  feed/profile live reads).
- **Telegram bot:** `/usage` shows remaining units and reset time; `/upgrade`
  for higher volume; `/rotate` / `/revoke` for key hygiene.
- **Example summary:** watch `keys[].remaining`, `events.rate_limit_hits`,
  `events.quota_hits`, `requests.unprocessed`, and `stop_reason`. Alert on
  remaining <= 20% (the SDK already emits a one-time warning), on any 402, and
  on rising 429s (lower `--rpm` or `--concurrency`).
- **Reconcile:** direct-mode estimates count one unit per successful call but
  the SDK may make additional signed requests (username resolution, fallbacks).
  Treat `units_spent` as an estimate and reconcile against `/usage` /
  `tiktokflow quota`; managed reads are exact (1 or 2 units per successful
  call/page).
- **Monthly reset:** Scale quota resets monthly (`reset_at`); plan spend around
  the reset boundary so a burst does not exhaust the old bucket before the new
  one is available.

## Safety, ToS and key handling

- This is an **unofficial, reverse-engineered** client, not affiliated with or
  endorsed by TikTok/ByteDance. Use it only on accounts and public data you are
  authorised to access, and in compliance with applicable law and TikTok's
  terms of service. Automated access and scraping may violate TikTok's terms
  and can lead to account or IP restrictions; you carry that risk.
- The example performs **read-only** public operations (`user_profile`,
  `comments`, `creator_posts`, `video`, `transcript`) and signing. It does not
  publish, upload, follow, like, comment, or DM. Pure-HTTP engagement writes
  are documented dead ends in [STATUS.md](../STATUS.md); do not add them to a
  high-volume loop expecting them to stick.
- Rate limits and quotas are **ceilings, not targets**. Keep `--key-rpm` at or
  below your plan's RPM, spread bursts, and back off on 429/402. Do not use
  multiple keys or rotating proxies to evade TikTok's rate limits, bans, or
  geo restrictions, or to access private/unauthorised data. Proxies are for
  distributing legitimate request volume across egress IPs and key lanes.
- API keys are bearer secrets: never hardcode them in source, commit them, pass
  them on the command line where shell history/process lists expose them, or
  paste them into logs/issues. Use `--keys-file` with `chmod 600` or environment
  variables. The example never logs key values, proxy URLs, or credentials;
  its summary uses only `key#N` labels and `proxy#N(scheme)` slots. If a key or
  proxy credential leaks, `/rotate` or `/revoke` the key in the bot and replace
  the proxy.
- Managed reads still consume your quota and are logged server-side under your
  key; don't use them to retrieve data you have no right to process. Follow
  applicable data-protection law for any OSINT or analytics use.

## Limits and assumptions

- **Day = 30-day month, 86,400 seconds.** Real months vary; use `/usage` for
  the exact reset.
- **"Request" means one billed call.** In managed mode that is one HTTP call
  to `/v1/data/*` with unit cost 1 or 2; in direct mode it is one logical read
  whose signing cost may be 1+ units.
- **Managed costs** are from the server (`CREATOR_POSTS_COST=2`,
  `USER_PROFILE_COST=1`, `COMMENTS_COST=2`; new `video_detail`/`transcript`
  are 1 unit each per the Task 1 contract, free+paid, charged on successful
  200 only, 503 uncharged, empty transcript is a valid 200 costing 1).
- **Price/limits can change.** Check `GET /pricing` and
  `GET /openapi.json`; custom volume or invoices: [@mxmtkchk](https://t.me/mxmtkchk).
- **No writes, no orchestration beyond public reads.** For write-persistence
  limits see [STATUS.md](../STATUS.md); for endpoint-by-endpoint availability
  see [OSINT_ENDPOINT_MAP.md](OSINT_ENDPOINT_MAP.md).

## Related docs

- [README.md](../README.md) — install, quickstart, plans, example scripts
- [STATUS.md](../STATUS.md) — honest capability matrix, dead ends, roadmap
- [REST_QUICKSTART.md](REST_QUICKSTART.md) — REST/n8n/curl/JS without Python
- [OSINT_ENDPOINT_MAP.md](OSINT_ENDPOINT_MAP.md) — OSINT needs mapped to endpoints
- [examples/multi_key_high_volume.py](../examples/multi_key_high_volume.py) — the runnable driver
