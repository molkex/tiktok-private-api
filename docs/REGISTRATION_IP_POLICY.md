# Registration IP / egress policy (zero-device signups, iOS 48.3.0 & Android 48.2.4)

Operational rules for choosing and validating the egress IP (proxy) and the
geo/timezone/carrier fields of a synthetic device before a TikTok signup.
Tooling: `tiktokflow/core/network_policy.py` (`probe_egress`,
`validate_registration_profile`, `align_device_to_egress`, `ProxyPool`).

## 1. TL;DR rules

1. **Only residential / mobile / ISP egress for registration** — never
   datacenter, cloud or VPN exits (`hosting=true`, `proxy=true`, OVH, Hetzner,
   AWS, DO, M247, ...). A direct Mac/dev-machine egress (OVH `AS16276`,
   `hosting=true`) is a datacenter IP and must not be used for signup.
2. **One fresh egress IP per account.** Never register a second account on an
   IP that already carried an account (same platform or cross-platform).
   Sticky proxies can silently change their exit IP and distinct proxy logins
   can share one exit IP — always verify the actual egress IP, not the
   `proxy_id`.
3. **Sticky only, never per-request rotation.** For the whole registration and
   the first session (enroll → send_code → code_login → verify_age → consent →
   register_verify_login → first profile_self) the egress IP must be identical.
   `rotation=0` / "new IP per connection" proxies break device↔session linkage.
4. **Geo must be coherent end to end**: proxy exit country == `device.region`
   == `store_country_code` == `sys_region` == `residence` == `current_region`
   == `op_region` == PNS GeoID; timezone matches the exit region; carrier /
   MCC belong to that country; locale/language match the region defaults;
   IDC host and `store-country-code` cookie match the region.
5. **IPv4, low latency, no leaks.** IPv4 residential/ISP; egress latency
   < ~1500 ms; no direct (non-proxy) requests from the host to TikTok; no DNS
   or IPv6 bypass around the proxy.
6. **A/B with one variable at a time** (IP class, country, or wire — never
   both), one account per arm, one fresh proxy per arm.

## 2. Evidence from live runs (redacted)

| Run | Platform / outcome | Proxy used | Current egress observation |
|---|---|---|---|
| W96-D, W101-A, W99-F | iOS 48.3.0 email-only → ban ≤ ~5 s | cached `common.proxy_for("pl")` → proxy_id `9677734` | package `rotation=-1`; was Orange Polska AS5617 (Silesia), **now STIMO.NET AS202050, Mazovia/Kotuń** — sticky IP changed between runs |
| W99-A | Android 48.2.4 email → live account, status 0 | same cached proxy_id `9677734` | same IP as every iOS run above — **shared IP across many accounts** |
| W102-B | Android 48.2.4 → instant permanent ban | same cached proxy_id `9677734` | same IP as W99-A account |
| W99-C | iOS 48.3.0 → ban | fresh proxy_id `9704344` (PL, sticky) | P4 Sp. z o.o. AS9141, Kraków (Play) |
| W101-C | iOS 48.3.0 → ban | fresh proxy_id `9704371` (PL, sticky) | Netia SA AS12887, Kraków |
| W102-A | enroll `device_id=0` (not IP-related) | fresh proxy_id `9704379` (PL, sticky) | INEA AS13110, Poznań — **exactly the same exit IP as proxy_id `9704415`** |
| W100-A | direct Mac egress (not used for signup) | none | OVH SAS AS16276, `hosting=true` → datacenter |

Consequences:

* IP was probably **not** the single cause of iOS bans (bans reproduced on
  fresh PL residential/Play/Netia egresses too), but W99-A→W102-B is a clean
  example of a contaminated variable: the second Android signup reused the IP
  that already held a live account and was banned immediately. Every IP result
  from runs sharing `9677734` is confounded by IP reuse.
* Package `83311` (`Traffic 1 Gb`, resident `ipv4-shared`, rotation `-1..60`)
  contains 20 proxies: PL×8 (7 sticky `-1`, mostly consumer ISPs), US/DE/GB×2
  and SE/IT/ES/NL/FR/TR/RU×1. All `rotation=0` entries (DE, GB, TR, FR, NL,
  ES, IT, SE) rotate the exit ISP/IP on every new connection (observed
  BT↔Sky, Telekom↔Vodafone, KPN↔KPN) and are unusable for registration
  sessions. Sticky PL IDs `9704379` and `9704415` currently share one exit IP.
* IPv6 and shared-hosting products exist for GB/US/DE/FR/NL (`proxyType=ipv6`,
  `productType=server`) and cheap `ipv4-shared/server` hostings — avoid both.

## 3. Egress type / ASN / country selection

| Class | Use for signup | Notes |
|---|---|---|
| Residential (consumer ISP: Orange, P4/Play, Netia, INEA, Vectra, BT, AT&T, Telekom) | ✅ preferred | `hosting=false`, `proxy=false`, `mobile=false` in ip-api; static sticky session |
| Mobile carrier (Orange PL mobile, T-Mobile, Play) | ✅ good | `mobile=true`; best reputation but scarce/expensive |
| ISP proxy (proxy.market `productType=isp`, e.g. PL id 2144, FR 2125, ES 2142, IT 2138, TR 2130, UA 2129, RO 2126) | ⚠️ test as second arm | static ISP-hosted IP; may be classified as hosting by some reputation DBs — verify `probe_egress()` before use |
| Datacenter / cloud / VPN / `ipv4-shared` hosting products | ❌ never | `hosting=true` or `proxy=true`, or ASN in `DATACENTER_ASNS` |
| IPv6-only | ❌ | mobile carriers are IPv4; IPv6-only egress is an anomaly |

Country: stick to one target market per experiment. PL has the deepest pool
(8 sticky residential in package 83311 + ISP product). GB/US have single
sticky residential logins in 83311 plus rotating GB/US; a **fresh** GB/US
sticky proxy costs one `create-proxy` (`rotation=-1`) in the package, verify
the actual exit IP/country before use. DE/NL have no consumer-residential
inventory in the catalog sample — only server/IPv6/shared. Remember the ASN
seen at probe time can differ from the package's nominal ISP label; trust
`probe_egress()`.

## 4. Geo consistency checklist (device ↔ egress)

Validated by `validate_registration_profile(device, proxy=..., egress=...)`:

| Field | Rule | Issue code on mismatch |
|---|---|---|
| `device.region` | equals egress country | `egress_country_mismatch` / `missing_region` |
| `store_country_code` | equals `region` (new account) | `store_region_mismatch` |
| `sys_region`, `residence`, `current_region`, `op_region` | equal `region` | `<field>_mismatch` |
| `pns_region` | equals `resolve_region(region).pns_region` | `pns_region_mismatch` |
| `mcc_mnc` | MCC (first 3 digits) belongs to `region` (PL → 260) | `mcc_region_mismatch` |
| `timezone_name` | matches exit timezone (warning) and region default | `timezone_vs_egress_mismatch` |
| `carrier_region` | equals `region` | `carrier_region_mismatch` (warning) |
| `language` / `locale` | region default preferred (info only) | `language_differs_from_region_default` |
| egress reputation | not hosting / not VPN / IPv4 / latency | `egress_datacenter`, `egress_vpn_flag`, `egress_ipv6` warning, `egress_latency_high` |
| `store_idc` / base_url | EU account → EU hosts (`no1a` / `.tiktokv.eu`) | see `audit_device()` `idc_host_mismatch` |

Carrier fallback: `align_device_to_egress(device, egress, sync_carrier=True)`
picks the carrier/MCC from the exit ISP via `match_carrier_from_isp` (e.g.
Orange PL → `Orange`/`26003`). `Android Device(region=...)` now falls back to
the region profile instead of a random foreign carrier when the region is not
in `CARRIER_PROFILES` (PL/UA/RO/...).

Note on `IOSDevice`: `IOSDevice(region="PL")` sets language/locale/timezone/
carrier, but `residence`/`current_region`/`sys_region`/`pns_region` stay empty
until `set_network_region("PL")` or `align_device_to_egress()` is called.
Always call it before enroll on a fresh device.

## 5. Sticky sessions, rotation and IP hygiene

* Use a **single** proxy URL for a whole account lifecycle (registration +
  first profile reads). In the SDK pass `proxy="http://..."`, never
  `proxies=[...]` + `proxy_rotate=...` for signup flows.
* Before using a proxy: probe it **twice** via `probe_egress(proxy, use_cache=False)`
  and confirm the masked IP is identical, country matches, class is
  residential/mobile, and latency is sane. Store only `ip_hash` / `masked_ip`.
* Keep a ledger per egress IP hash: **1 account per IP hash, forever** (at
  minimum across a test campaign). If a proxy login's exit IP changes later,
  it is a new IP — but the old IP hash remains burned. `ProxyPool` enforces
  this, including two logins sharing one exit IP.
* Cooldown: do not re-signup on the same IP hash within 24–72 h even after
  account death; a banned account burns the IP+ASN pair for further tests.
* On IP change for an existing (logged-in) session: update only network fields
  (`residence`/`current_region`/`sys_region`/PNS, headers
  `rpc-persist-pns-region-*`) via `set_network_region` / `align_device_to_egress`
  — do **not** rewrite `store_country_code`/`store-idc` cookies of the account.
* DNS/TLS: the SDK transport sends everything through the proxy client
  (`httpx`/`curl_cffi` with `proxies=`); make sure no helper call (geo probe,
  signer, CDN, email API) accidentally goes direct with the device's headers.
  Geo probes are IP-only and do not carry device headers. Do not enable
  `proxies` fallback to direct.

## 6. SDK integration

```python
from tiktokflow.core.network_policy import (
    ProxyPool, align_device_to_egress, probe_egress,
    validate_registration_profile,
)

# 1. Inspect the egress before building the device
egress = probe_egress(proxy_url, use_cache=False)          # EgressInfo | None
print(egress.safe_dict())   # masked IP + country/ASN/class, no credentials

# 2. Validate an existing/new device profile against the egress
report = validate_registration_profile(device, proxy=proxy_url, egress=egress,
                                       max_latency_ms=1500)
if not report.ok:
    raise SystemExit(report.safe_dict())

# 3. Align network geo fields to the exit (keeps store country unless asked)
align_device_to_egress(device, egress, sync_carrier=True)
# then: IOSClient(device, signer=..., proxy=proxy_url) / AndroidClient(..., proxy=proxy_url)

# 4. Fresh proxy per account from a credential-free ledger
pool = ProxyPool(proxies, ledger_path="~/.tiktokflow/proxy_ledger.json",
                 max_accounts_per_proxy=1, cooldown_s=86400)
lease = pool.lease("acc-2026-12-27-01", country="PL", require_mobile=False)
client = AndroidClient(device, signer=signer, proxy=lease.proxy)
```

Proxy.Market inventory endpoints used for planning (token from env/secret
store, never logged): `/dev-api/v2/packages/{token}`,
`/dev-api/v2/products/{token}?type=resident&country=pl`,
`/dev-api/v2/package/countries/{token}`, `/dev-api/v2/package/create-proxy/{token}`
(`country`, `rotation=-1` for sticky). Reuse `tools/ios_spoof/proxy_market.py`
on the ops side (private repo); keep only `ProxyPool`/ledger in the SDK.

## 7. Minimal A/B plans for the next live check

Prerequisites: fresh device state, PL region, EU base URL, prod signer;
single variable changed per arm; 1 gmail HeroSMS + 1 SMS per arm at most;
stop an arm after the first `status_code=9`/ban.

| Arm | Egress | Device | Why |
|---|---|---|---|
| A (control, clean) | fresh PL residential, sticky, verified twice, `ip_hash` unused anywhere | PL, Android 48.2.4 (wire known-good from W99-A) | isolate IP from wire/device: does a clean IP + known-good Android wire still produce a live account? |
| B | fresh PL mobile (if budget) or second fresh PL residential on a **different ASN** | same as A | ASN/type effect |
| C | fresh PL ISP product (id 2144, 1 IP) | same as A | ISP vs consumer-residential reputation |
| D (iOS only) | fresh PL residential on unused IP | iOS 48.3.0 + phone-gate flow | test whether iOS ban is IP-independent with the fixed wire |

Metrics per arm (record redacted): `ip_hash`, `proxy_id`, egress class/ASN/
country, `device_register` (`device_id` nonzero), `send_email_code`
(`email_ticket` len, error_code), `email_code_login` (`1011` + `key`),
`verify_age`/`record_consent` status, `register_verify_login` (`new_user`,
session len), `profile_self` at +5 s and +30 s (`status_code` 0 vs 9),
`account_status` (temporary/permanent, `appeal_status`), `ban_detail`
(`ban_infos`), and time-to-ban.

## 8. Never do

* No `proxies=[...]` / `proxy_rotate="random"` on signup.
* No second account on an IP that ever held an account (even banned).
* No datacenter/VPN/direct host egress, no IPv6-only, no `ipv4-shared` hosting.
* No mixing store region and egress region (e.g. `store_country_code=PL`,
  `region=DE`, `reg_store_region=gb`).
* No logging of proxy URLs, logins, passwords, raw IPs in reports/commits;
  share `mask_proxy_url()`, `mask_ip()`, `proxy_fingerprint()`, `ip_hash`.
