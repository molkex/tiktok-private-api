# Account suspended after signup (`status_code=9`)

## Symptoms

A fresh email-only registration (`register_verify_login`, `new_user=1`, session
cookies + `x-tt-token` present) immediately fails authenticated API calls:

| Call | Envelope |
|---|---|
| `GET /aweme/v1/user/profile/self/` | HTTP 200, `status_code=9`, `status_msg="Twoje konto zostało tymczasowo zawieszone."` |
| `GET /aweme/v1/user/settings/` | same `status_code=9` |
| `GET /tiktok/account/status/get/v1` | HTTP 200, **`status_code=0`** with `account_status_info` + `account_appeal_info` |
| `GET /tiktok/account/ban/detail/get/v1/` | HTTP 200, `status_code=0`, `ban_infos=[{"ban_type": 1..6, 8}]` |
| Passport endpoints (`account/info/v2`, `auth/available_ways`) | `error_code 1/13` "session expired" (treated as logged out) |
| `GET /passport/password/check/` | `error_code 1051` password-format error, not an account-state answer |

`status_code=9` at the transport layer now raises
`tiktokflow.errors.AccountSuspendedError` (subclass of both `AuthError` and
`InvalidRequest`, `code="9"`, carries `status_msg` and `log_id`). `status_code=8`
remains a plain `AuthError` ("not authenticated / login expired").

## What the status actually is

TikTok risk control freezing the account. The generic `profile_self` message
says "temporarily suspended", but `/tiktok/account/status/get/v1` is
authoritative and may report a **permanent** block (title/description from
`account_status_info`, localized) plus `account_appeal_info.appeal_status` and
`appeal_url`. `ban_infos` lists every restricted feature (`ban_type`).

Observed on a fresh PL/EU iOS 48.3.0 email-only account (HeroSMS gmail, no
phone, `has_password=0`, `user_verified=false`, `phone_collected=false`):
`account_status_info.title` = permanent block, `description` = multiple rule
violations, `appeal_status=1`, `appeal_url=""`, `ban_types=[1,2,3,4,5,6,8]`.
This is server-side risk scoring of the signup (email-only, fresh device,
shared proxy/region, no phone/age history); it is not a transport, signing,
consent, or `x-tt-token` issue — with a missing `x-tt-token` the same call
returns `status_code=8` instead.

## SDK helpers

```python
from tiktokflow.core.account_standing import (
    is_suspended_response, suspended_info, raise_if_suspended,
    parse_account_status, parse_ban_detail, summarize_suspension,
)

raise_if_suspended(resp)            # raises AccountSuspendedError on status_code=9
report = client.user.suspension_status()   # read-only: profile_self + status + ban detail
print(report["suspended"], report["ban_types"], report["appeal_status"], report["appeal_url"])
```

* `UserAPI.account_status()` now sends a **signed** request (previously
  unsigned `bare=True` → `code=2 "User ID Invalid"`).
* `UserAPI.ban_detail()` — `/tiktok/account/ban/detail/get/v1/`.
* `UserAPI.suspension_status()` / `AsyncUserAPI.suspension_status()` — merged
  report (never raises on suspension).
* `RegistrationResult.suspended` / `.suspension`: both registration flows run
  a read-only standing probe after success (`check_suspension=True`, skipped
  for clients without `user.suspension_status`). `ok` stays `True` because the
  account and session were created; treat the account as usable only when
  `ok and not suspended`. A `status_code=9` response at any registration step
  is classified as `error_class="account_suspended"`.
* `PassportAPI.raise_if_suspended(resp)` alias.

## What can legitimately be done

1. **Appeal** through TikTok's own flow: `account_appeal_info.appeal_url` when
   non-empty, otherwise the in-app appeal prompt / TikTok support
   (`support.tiktok.com` account-and-user-safety) or the community-guidelines
   links returned in `warning_v2`. `appeal_status=1` means an appeal is
   available/pending in TikTok's system; the mobile API exposes no confirmed
   in-client appeal submission endpoint (only unverified APK strings such as
   `/tiktok/v1/appeal/reason/`, `/aweme/v2/appeal/status`, passport
   `appeal_ticket`).
2. **Nothing client-side removes the block**: phone/email binding, password
   set, age gate or TOTP all require an authenticated, non-suspended session
   and are rejected while `status_code=9`; they cannot be used to unban.
3. **Prevention for future signups**: phone-verifiable signup, residential
   proxy matching the account region, fresh device fingerprint, avoiding
   repeated signups from one IP/device, and not retrying the banned account
   (no spam).

## W99-C live reproducibility note (2nd signup, fresh egress)

A second iOS 48.3.0 email-only signup (fresh iPhone model/iOS, fresh device
ids, brand-new PL residential/mobile egress IP from the same Proxy.Market
package, 10 s pre-enroll settle, `reg_store_region=pl&user_selected_region=0`
on send_code/register, 12 s settle + `feed/for_you` before the first profile
call) reproduced the same outcome: `register_verify_login` 200 `new_user=1`
→ `feed/for_you` and `profile_self` `status_code=9`, `account_status` =
permanent block, `ban_infos` types `[1,2,3,4,5,6,8]`, `appeal_status=1`,
`appeal_url=""`. Email-only signup (`phone_collected=false`,
`user_verified=false`, `has_password=0`) is therefore the invariant across
both attempts; IP reputation, device freshness and request timing/region
query params were not the trigger. Registration-flow SDK fixes from this
investigation: the normal signup branch `email_code_login` `1011` +
`email_code_key` is no longer treated as a failure, and the 48.x flow now
forwards the genuine `reg_store_region`/`user_selected_region` query params
(`send_email_code`, `register_verify_login`).
