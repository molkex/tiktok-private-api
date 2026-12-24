# Android Write Endpoints Audit (`public-sdk`)

Offline audit of Android write operations (`digg`/like, `follow`, `comment`, `collect`/favorite, `dm`) across `tiktokflow/api/{writes,social,comment,video,dm,async_endpoints}.py`, `tiktokflow/android/{client,async_client}.py`, and `tiktokflow/transport/{base,async_base,signer}.py`.

## Summary Matrix

| Operation | Sync | Async | Signing (`X-Argus` / `tt-ticket-guard`) | `x-ss-stub` | Region / Host | Notes |
|---|---|---|---|---|---|---|
| `like` / `unlike` (`digg`) | `SocialAPI.like` (`write=True, full_sign=True`, `content=b"body=null"`) | `AsyncSocialAPI.like` (`write=True, full_sign=True`, `content=b"body=null"`) | Forwarded via `RemoteSigner.sign()` (`guard_priv_d`, `ts_sign`, `dtoken_sign`) | Sent (body=`b"body=null"`) | `resolve_idc_base_url` + `rpc-persist-pns-region-*` / `x-tt-store-region` | **Fixed**: async lacked `enter_from`, `channel_id`, `friends_upvote`, `content=b"body=null"`, and `write=True`. |
| `follow` / `unfollow` | `SocialAPI.follow` (`write=True, full_sign=True, raw=raw`) | `AsyncSocialAPI.follow` (`write=True, full_sign=True, raw=raw`) | Same | Sent (form-urlencoded body) | Same | **Fixed**: async lacked `raw`, `write=True`, and `AsyncMobileTransport` previously duplicated `content-type` + `Content-Type` due to `dict.update()`. |
| `comment.publish` / `delete` / `digg` / `pin` | `CommentAPI.*` (`write=True, full_sign=True`) | `AsyncCommentAPI.*` (`write=True, full_sign=True`) | Same | Sent (form-urlencoded body) | Same | **Fixed**: async lacked `write=True`. `delete` uses body key `cid` and query key `comment_id` in both. |
| `collect` / `uncollect` | `VideoAPI.collect` (`full_sign=True`, no body) | `AsyncVideoAPI.collect` (`full_sign=True`, no body) | Same | Omitted when `body is None` | Same | Path is CDN-blocked server-side per docstring; `write=True` not toggled to preserve existing behavior. |
| `dm.send` | `DMAPI.send` (protobuf envelope, `write=True, full_sign=True, proto_mode="generic"`) | `AsyncDMAPI.send` (protobuf envelope, `write=True, full_sign=True, proto_mode="generic"`) | Same | Sent (protobuf bytes) | Same | **Fixed**: async previously sent legacy form-urlencoded body without `_decode_send_response()`; `to_user_id` kept as ignored compat kwarg. |
| `dm.create_group_conversation` | `DMAPI.create_group_conversation` (`json.dumps` list, `conversation_type: 2`) | `AsyncDMAPI.create_group_conversation` (matched) | Same | Sent (form body) | Same | Both remain marked unverified wire format pending protobuf envelope `cmd`/field numbers. |
| `block`, `remove_follower`, `repost`, `unrepost` | `SocialAPI.*` (`write=True, full_sign=True`) | `AsyncSocialAPI.*` (`write=True, full_sign=True`) | Same | Omitted when `body is None` | Same | **Fixed**: async lacked `write=True`. |

## Fixes Applied

1. **`tiktokflow/transport/async_base.py`**:
   - Reused `_merge_headers` (case-insensitive) from `transport/base.py` to prevent duplicate HTTP/2 headers (e.g. `content-type` + `Content-Type`).
   - Added `resolve_idc_base_url` + `YCRU_BASE` resolution in `__init__` matching `MobileTransport.__init__`.
   - Accepted `write: bool = False` on `request()` and `post()`.
   - Stripped stale `x-ss-stub` when `body_bytes is None and json is None`.
2. **`tiktokflow/transport/base.py`**:
   - Stripped stale `x-ss-stub` on the non-write `request()` path when `body_bytes is None and json is None` (matching `_write_request_cffi`).
3. **`tiktokflow/api/async_endpoints.py`**:
   - Aligned `AsyncSocialAPI.like()`, `follow()`, `unfollow()`, `block()`, `remove_follower()`, `repost()`, `unrepost()`.
   - Added `write=True` to `AsyncCommentAPI.publish()`, `delete()`, `digg()`, `pin()`.
   - Upgraded `AsyncDMAPI.send()` to the confirmed protobuf `Request/RequestBody/SendMessageRequestBody` envelope with ticket/short-id auto-fetch and `_decode_send_response()`, keeping `to_user_id` for backward compatibility.
   - Aligned `AsyncDMAPI.create_group_conversation()` payload with `DMAPI`.
4. **`tiktokflow/android/client.py`**:
   - Stored `self.oracle_account = oracle_account` to match `AsyncAndroidClient`.

## Remaining Notes (Not Changed)

- `AsyncMobileTransport` accepts `write=True` for API parity, but still executes over `httpx.AsyncClient` rather than a `curl_cffi` async write session, and does not yet run `_harvest_cookies()` on responses.
- `AsyncAndroidClient.enroll()` calls `register_device_async(signer=self._signer)` without forwarding `device`/`proxy`/`proxies` or matching `AndroidClient.enroll()`'s `_registered`/`device_token`/`is_authenticated` check.
- Most non-`send` DM POST endpoints (`/v2/conversation/create/`, `/v1/conversation/*`, `/v1/message/delete/`, `/v1/message/recall/`) still use form-urlencoded `data=` pending ByteDance IM protobuf `cmd`/field IDs (documented in `tiktokflow/api/dm.py`).
- `VideoAPI.collect()` / `AsyncVideoAPI.collect()` remain documented as CDN path-level blocked without `write=True`.
