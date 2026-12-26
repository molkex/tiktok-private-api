"""User endpoints: profile, followers, following, block, account management.

/aweme/v1/user/profile/self/ — свой профиль.
/aweme/v1/user/profile/other/ — чужой профиль по user_id/sec_user_id.
/aweme/v1/user/follower/list/ — подписчики.
/aweme/v1/user/following/list/ — подписки.
/aweme/v1/user/block/list/ — заблокированные.
/aweme/v1/user/settings/ — настройки аккаунта.
/aweme/v1/unique/id/check/ — проверка доступности username.
/aweme/v1/commit/user/ — edit profile fields (nickname/signature/unique_id/avatar_uri),
    one field per call: POST field_name=value (form-urlencoded). Confirmed live
    against v46 (see set_nickname/set_signature) — the server replies with a
    real business error ("Slow down, you are editing too fast.", code=3002284)
    when the field is understood, vs. a generic invalid-params error otherwise.
/aweme/v1/user/set/settings/ — POST field=<name>&value=<int>, one setting per
    call. Confirmed exact shape via decompile of
    com.ss.android.ugc.tiktok.pns.utils.network.api.UserSetSettingsApi
    (Retrofit: @Field("field") String, @Field("value") int) and live-tested
    (comment/duet/stitch/download_setting/react all accepted, status_code=0).
/tiktok/account/status/get/v1 — account standing/appeal info. Confirmed live.
/aweme/v1/fancy/qrcode/info/ — profile QR code. Endpoint reachable (status_code=0
    envelope) but the schema_type/object_id combination that returns a real QR
    was not found by black-box probing — see get_qrcode() docstring.
/aweme/v1/twitter/bind/, /aweme/v1/twitter/unbind/ — social account linking.
    Confirmed via decompile of the Retrofit interface (twitter/unbind takes no
    params, twitter/bind takes twitter_id/twitter_name/access_token/secret_token
    — i.e. it commits an already-completed OAuth token, it does not do the OAuth
    dance itself). instagram/* and youtube/* endpoints exist (seen as literal
    strings in the apk) but their exact field names were not decompiled —
    implemented by analogy to twitter and marked UNVERIFIED."""
from __future__ import annotations

from typing import Any, Iterator

from ..core.account_standing import summarize_suspension
from ..core.constants import USDS_BASE
from ..errors import AccountSuspendedError, ServerError, TikTokError
from ..transport.base import MobileTransport


def _extract_avatar_uri(resp: Any) -> str:
    """Pull the TOS URI out of /aweme/v1/upload/image/ response.

    Known shapes (across TikTok SDK versions): `data.uri`, top-level `uri`,
    `image.uri`, or an entry under `url_list`'s parent object. We walk the
    envelope defensively — the capture only shows the request side, so this
    is a tolerant extractor rather than a one-liner. A match on the
    `tos-ali*-avt-` or `tos-maliva-avt-` prefix wins first; otherwise any
    field named `uri` under a plausible container is accepted."""
    if not isinstance(resp, dict):
        return ""
    # Fast path: known layouts.
    for key in ("data", "image", "image_info"):
        node = resp.get(key)
        if isinstance(node, dict):
            uri = node.get("uri") or node.get("Uri") or node.get("Vid")
            if isinstance(uri, str) and uri:
                return uri
    uri = resp.get("uri") or resp.get("Uri")
    if isinstance(uri, str) and uri:
        return uri

    # Fallback: scan the envelope for a value matching the TOS prefix.
    def _walk(x: Any) -> str:
        if isinstance(x, dict):
            for k, v in x.items():
                if isinstance(v, str) and ("tos-" in v and "-avt-" in v):
                    return v
                found = _walk(v)
                if found:
                    return found
        elif isinstance(x, list):
            for item in x:
                found = _walk(item)
                if found:
                    return found
        return ""

    return _walk(resp)


def _has_user_profile(result: Any) -> bool:
    if not isinstance(result, dict) or result.get("_empty"):
        return False
    user = result.get("user")
    return isinstance(user, dict) and bool(user.get("uid") or user.get("unique_id"))


def _single_proxy(transport: Any) -> str | None:
    proxies = getattr(transport, "_proxy_list", None)
    if isinstance(proxies, (list, tuple)) and len(proxies) == 1:
        p = proxies[0]
        if isinstance(p, str) and p.strip():
            return p
    return None


def _web_profile_fallback(
    transport: Any,
    *,
    username: str = "",
    sec_user_id: str = "",
    user_id: str = "",
) -> dict[str, Any] | None:
    from ..web.scraper import (
        user_detail_by_sec_uid_web,
        user_detail_by_uid_web,
        user_detail_web,
    )

    proxy = _single_proxy(transport)
    kw = {"proxy": proxy} if proxy else {}
    web: dict[str, Any] | None = None
    if username:
        web = user_detail_web(username, **kw)
    elif sec_user_id:
        web = user_detail_by_sec_uid_web(sec_user_id, **kw)
    elif user_id:
        web = user_detail_by_uid_web(user_id, **kw)
    if isinstance(web, dict) and _has_user_profile(web):
        web["_source"] = "web_scraping"
        return web
    return None


class UserAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    def profile_self(self) -> dict[str, Any]:
        """/aweme/v1/user/profile/self/"""
        return self._t.get("/aweme/v1/user/profile/self/")

    def profile_by_id(self, user_id: str | int) -> dict[str, Any]:
        """/aweme/v1/user/ — lookup by numeric user_id. Works in v46+."""
        return self._t.get("/aweme/v1/user/", params={"user_id": str(user_id)})

    def info(
        self,
        *,
        username: str = "",
        sec_user_id: str = "",
        user_id: str = "",
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """Lookup user profile by username, sec_user_id, or numeric user_id."""
        return self.profile_other(
            user_id=user_id,
            sec_user_id=sec_user_id,
            username=username,
            web_fallback=web_fallback,
        )

    def profile_other(
        self,
        *,
        user_id: str = "",
        sec_user_id: str = "",
        username: str = "",
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """Get another user's profile. Tries /aweme/v1/user/ (v46+) first,
        then /aweme/v1/user/profile/other/, web scraping as last resort."""
        if user_id:
            try:
                result = self._t.get("/aweme/v1/user/", params={"user_id": user_id})
                if _has_user_profile(result):
                    return result
            except (TikTokError, ServerError):
                pass
        params: dict[str, Any] = {}
        if user_id:
            params["user_id"] = user_id
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        if params:
            try:
                result = self._t.get("/aweme/v1/user/profile/other/", params=params)
                if _has_user_profile(result):
                    return result
            except (TikTokError, ServerError):
                pass
        if username:
            resolved = self.resolve_username(username, web_fallback=web_fallback)
            if _has_user_profile(resolved):
                return resolved
        if web_fallback:
            web = _web_profile_fallback(
                self._t,
                username=username,
                sec_user_id=sec_user_id,
                user_id=user_id,
            )
            if web:
                return web
        return {}

    def resolve_username(self, username: str, *, web_fallback: bool = True) -> dict[str, Any] | None:
        """Resolve @username to full profile via USDS search + profile_by_id, with web fallback."""
        try:
            search_result = self._t.get(f"{USDS_BASE}/aweme/v1/general/search/single/", params={
                "keyword": username,
                "count": "5",
                "search_source": "normal_search",
                "query_correct_type": "1",
            })
            for item in search_result.get("data", []):
                if item.get("type") != 4:
                    continue
                for u in item.get("user_list", []):
                    info = u.get("user_info", {})
                    if info.get("unique_id", "").lower() == username.lower():
                        uid = info.get("uid")
                        if uid:
                            result = self.profile_by_id(uid)
                            if not result.get("_empty"):
                                return result
        except (TikTokError, ServerError):
            pass
        if web_fallback and username:
            from ..web.scraper import user_detail_web
            web = user_detail_web(username)
            if web:
                web["_source"] = "web_scraping"
                return web
        return None

    def follower_list(
        self,
        user_id: str,
        *,
        max_time: int = 0,
        count: int = 20,
        offset: int = 0,
        sec_user_id: str = "",
        source_type: int = 1,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """/aweme/v1/user/follower/list/ — paginated followers."""
        params: dict[str, Any] = {
            "user_id": user_id,
            "max_time": max_time,
            "count": count,
            "offset": offset,
            "source_type": source_type,
        }
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        try:
            result = self._t.get("/aweme/v1/user/follower/list/", params=params, bare=True)
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if web_fallback and sec_user_id and not (
            result.get("followers") or result.get("followings") or result.get("userList")
        ):
            from ..web.scraper import user_followers_web
            web = user_followers_web(sec_user_id, max_cursor=max_time, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    def following_list(
        self,
        user_id: str,
        *,
        max_time: int = 0,
        count: int = 20,
        offset: int = 0,
        sec_user_id: str = "",
        source_type: int = 1,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """/aweme/v1/user/following/list/ — paginated following."""
        params: dict[str, Any] = {
            "user_id": user_id,
            "max_time": max_time,
            "count": count,
            "offset": offset,
            "source_type": source_type,
        }
        if sec_user_id:
            params["sec_user_id"] = sec_user_id
        try:
            result = self._t.get("/aweme/v1/user/following/list/", params=params, bare=True)
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if web_fallback and sec_user_id and not (
            result.get("followers") or result.get("followings") or result.get("userList")
        ):
            from ..web.scraper import user_following_web
            web = user_following_web(sec_user_id, max_cursor=max_time, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    @staticmethod
    def _normalize_follow_page(page: dict[str, Any], *list_keys: str) -> tuple[list[dict[str, Any]], int | None, bool]:
        items: list[dict[str, Any]] = []
        for key in (*list_keys, "userList"):
            raw = page.get(key)
            if isinstance(raw, list) and raw:
                items = list(raw)
                break
        next_cursor_raw = page.get("min_time")
        if next_cursor_raw is None:
            next_cursor_raw = page.get("minCursor")
        if next_cursor_raw is None:
            next_cursor_raw = page.get("max_time")
        next_cursor = int(next_cursor_raw) if next_cursor_raw is not None else None
        has_more_raw = page.get("has_more") if "has_more" in page else page.get("hasMore")
        has_more = bool(has_more_raw) and has_more_raw not in (0, "0", "false", False)
        return items, next_cursor, has_more

    def _iter_follow_pages(
        self,
        fetcher: Any,
        list_key: str,
        user_id: str,
        *,
        sec_user_id: str = "",
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 10,
    ) -> Iterator[dict[str, Any]]:
        cursor = 0
        yielded = 0
        for _ in range(max_pages):
            page = fetcher(user_id, max_time=cursor, count=count, sec_user_id=sec_user_id)
            items, next_cursor, has_more = self._normalize_follow_page(page or {}, list_key)
            if not items:
                break
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if not has_more or next_cursor is None or next_cursor == cursor:
                break
            cursor = next_cursor

    def iter_followers(
        self,
        user_id: str = "",
        *,
        sec_user_id: str = "",
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 10,
    ) -> Iterator[dict[str, Any]]:
        """Iterate across pages of followers (normalizes mobile `followers` and web `userList`)."""
        return self._iter_follow_pages(
            self.follower_list,
            "followers",
            user_id,
            sec_user_id=sec_user_id,
            count=count,
            limit=limit,
            max_pages=max_pages,
        )

    def iter_following(
        self,
        user_id: str = "",
        *,
        sec_user_id: str = "",
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 10,
    ) -> Iterator[dict[str, Any]]:
        """Iterate across pages of following (normalizes mobile `followings` and web `userList`)."""
        return self._iter_follow_pages(
            self.following_list,
            "followings",
            user_id,
            sec_user_id=sec_user_id,
            count=count,
            limit=limit,
            max_pages=max_pages,
        )

    def block_list(self, *, count: int = 20, offset: int = 0) -> dict[str, Any]:
        """/aweme/v1/user/block/list/"""
        return self._t.get("/aweme/v1/user/block/list/", params={
            "count": count,
            "offset": offset,
        }, bare=True)

    def settings(self) -> dict[str, Any]:
        """/aweme/v1/user/settings/"""
        return self._t.get("/aweme/v1/user/settings/")

    def check_unique_id(self, unique_id: str, *, web_fallback: bool = True) -> dict[str, Any]:
        """/aweme/v1/unique/id/check/ — check if username is available."""
        result = self._t.get("/aweme/v1/unique/id/check/", params={
            "unique_id": unique_id,
        }, bare=True)
        if result.get("_empty") and web_fallback:
            from ..web.scraper import user_detail_web
            web = user_detail_web(unique_id)
            is_taken = web is not None and bool(web.get("user", {}).get("uid"))
            return {
                "unique_id": unique_id,
                "is_valid": not is_taken,
                "existing_user": web.get("user") if is_taken else None,
                "status_code": 0,
                "_source": "web_scraping",
            }
        return result

    def data_info(self) -> dict[str, Any]:
        """/aweme/v1/data/user/info/ — DEPRECATED by TikTok (returns 'Url does not match')."""
        return self._t.get("/aweme/v1/data/user/info/")

    def set_settings(self, **settings: Any) -> dict[str, Any]:
        """/aweme/v1/user/set/settings/ — update account settings."""
        return self._t.post("/aweme/v1/user/set/settings/", data=settings)

    # ------------------------------------------------------------------
    # Profile editing — /aweme/v1/commit/user/
    # ------------------------------------------------------------------
    #
    # Confirmed shape via decompile of two sibling Retrofit interfaces that
    # share this endpoint (ProfileLinksOrderUpdateAPI, CommitSchoolInfoAPI):
    # POST, @FormUrlEncoded, exactly one @Field(<field_name>) per call. The
    # app commits nickname/signature/unique_id/avatar_uri the same way (one
    # field per POST) — confirmed live for nickname/signature: the emulator
    # account returned status_code=3002284 "Slow down, you are editing too
    # fast." (a real per-field rate limit, not a routing/param-name error)
    # when re-submitting the *current* nickname and a fresh signature value.

    def _commit_user(self, **field: Any) -> dict[str, Any]:
        """/aweme/v1/commit/user/ — commit a single profile field.
        Pass exactly one keyword, e.g. _commit_user(nickname="foo")."""
        return self._t.post("/aweme/v1/commit/user/", data=field, write=True)

    def set_nickname(self, nickname: str) -> dict[str, Any]:
        """/aweme/v1/commit/user/ field=nickname. CONFIRMED live (v46,
        emulator @1232140499y): re-committing the current nickname returned
        status_code=3002284 "Slow down, you are editing too fast." — the
        server understood and rate-limited the edit rather than rejecting
        the field name. TikTok also rate-limits nickname changes to a few
        per month on the real account, so avoid calling this repeatedly."""
        return self._commit_user(nickname=nickname)

    def set_signature(self, signature: str) -> dict[str, Any]:
        """/aweme/v1/commit/user/ field=signature (bio). CONFIRMED live:
        committing a new value returned status_code=3002284 (same per-field
        edit-rate-limit as set_nickname, confirming the field name)."""
        return self._commit_user(signature=signature)

    def set_unique_id(self, unique_id: str) -> dict[str, Any]:
        """/aweme/v1/commit/user/ field=unique_id (username). UNVERIFIED:
        the field name is the endpoint's own literal string constant (found
        in the same dex as the commit/user/ URL) and matches the public
        convention for this endpoint, but the live no-op test (re-committing
        the current unique_id) returned an empty 200 body rather than a
        parseable business error, so it wasn't possible to positively
        confirm request acceptance the way set_nickname/set_signature were.
        Call check_unique_id() first — TikTok also throttles unique_id
        changes to roughly once every 30 days."""
        return self._commit_user(unique_id=unique_id)

    def upload_avatar(self, path_or_bytes: "str | bytes | bytearray") -> dict[str, Any]:
        """Upload a local image and set it as the profile avatar.

        Real-app flow (confirmed via decrypted capture 20261005_145455 on
        v46.7.3 Pixel 4 — see docs/EXPERIMENTS/angle1_capture_v2_.../AVATAR_FLOW.md):

        1. POST /aweme/v1/upload/image/ — multipart/form-data with fresh UUID
           boundary. Every URL query param is also sent as its own form-data
           text field; the final part is `file` (application/octet-stream)
           carrying the PNG/JPEG bytes. Response JSON carries the TOS URI.
        2. POST /aweme/v1/commit/user/ — form body
           `page_from=7&avatar_source=1&avatar_uri=<URI>` (observed ~92 B),
           signed with the normal x-argus/x-gorgon/x-ladon/tt-ticket-guard
           stack like every other /commit/user/ write.

        The ImageX/SigV4 ApplyImageUpload chain previously used here does
        NOT exist for avatars (returned error 600003); it's a VOD-only path.

        Accepts either a filesystem path or raw image bytes.
        Returns the fresh profile_self() dict so callers can read the new
        avatar_larger.uri and verify the change persisted."""
        import os
        import uuid as _uuid
        from urllib.parse import urlencode

        if isinstance(path_or_bytes, (bytes, bytearray)):
            data = bytes(path_or_bytes)
        else:
            if not os.path.isfile(path_or_bytes):
                raise FileNotFoundError(path_or_bytes)
            with open(path_or_bytes, "rb") as _f:
                data = _f.read()
        if not data:
            raise TikTokError("upload_avatar: empty image data")

        # Resolve uid / sec_uid for the query — the real app includes both.
        me = self.profile_self().get("user") or {}
        uid = str(me.get("uid") or getattr(self._t.device, "user_id", "") or "")
        sec_uid = me.get("sec_uid", "") or ""

        # Build the exact query dict the real app sends. We mirror the
        # transport's common_params and add the avatar-specific knobs.
        # The multipart body echoes every one of these as a text field.
        qp = dict(self._t.device.common_params())
        qp["source"] = "0"
        qp["retry_type"] = "no_retry"
        if uid:
            qp["uid"] = uid
        if sec_uid:
            qp["sec_uid"] = sec_uid

        # Build multipart body in the exact shape of the capture:
        #   --<boundary>\r\n
        #   Content-Disposition: form-data; name="<name>"\r\n
        #   Content-Type: text/plain; charset=UTF-8\r\n
        #   Content-Length: <N>\r\n
        #   Content-Transfer-Encoding: binary\r\n\r\n
        #   <value>\r\n
        # ... and the final `file` part uses application/octet-stream.
        boundary = str(_uuid.uuid4())
        buf: list[bytes] = []
        for k, v in qp.items():
            val = str(v).encode("utf-8")
            buf.append(
                f"--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"{k}\"\r\n"
                f"Content-Type: text/plain; charset=UTF-8\r\n"
                f"Content-Length: {len(val)}\r\n"
                f"Content-Transfer-Encoding: binary\r\n\r\n".encode("utf-8")
            )
            buf.append(val)
            buf.append(b"\r\n")
        buf.append(
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"file\"; filename=\"image\"\r\n"
            f"Content-Type: application/octet-stream\r\n"
            f"Content-Length: {len(data)}\r\n"
            f"Content-Transfer-Encoding: binary\r\n\r\n".encode("utf-8")
        )
        buf.append(data)
        buf.append(b"\r\n")
        buf.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(buf)

        # The transport's write path merges fresh common_params in and then
        # overlays our params. By passing the full qp dict as params we
        # guarantee the query is a byte-for-byte superset of what the
        # multipart body contains (fresh common_params only supply defaults).
        resp = self._t.post(
            "/aweme/v1/upload/image/",
            params=qp,
            content=body,
            headers={"content-type": f"multipart/form-data; boundary={boundary}"},
            write=True,
            full_sign=True,
        )

        # Response shape: standard aweme envelope with the TOS URI nested
        # under one of a few candidate keys. We check all we have seen in
        # the SDK (data.uri / image.uri / top-level uri / url_list parent).
        avatar_uri = _extract_avatar_uri(resp)
        if not avatar_uri:
            status = resp.get("_http_status") if isinstance(resp, dict) else None
            sc = resp.get("status_code") if isinstance(resp, dict) else None
            raise TikTokError(
                "upload/image/ did not return a usable URI",
                http_status=status,
                code=str(sc) if sc is not None else None,
            )

        # Step 2: commit the new avatar on the user. This rides the normal
        # /commit/user/ write stack (x-argus/x-gorgon/x-ladon/tt-ticket-guard).
        # Observed body shape (~92 B): page_from=7&avatar_source=1&avatar_uri=<uri>.
        commit = self._t.post(
            "/aweme/v1/commit/user/",
            data={
                "page_from": "7",
                "avatar_source": "1",
                "avatar_uri": avatar_uri,
            },
            write=True,
            full_sign=True,
        )
        # Fetch fresh profile so the caller can read the new URI.
        fresh = self.profile_self()
        fresh.setdefault("_upload_image_response", resp)
        fresh.setdefault("_commit_user_response", commit)
        fresh["_avatar_uri"] = avatar_uri
        return fresh

    # ------------------------------------------------------------------
    # Privacy settings — named helpers over /aweme/v1/user/set/settings/
    # ------------------------------------------------------------------
    #
    # Field names confirmed by decompiling UserSetSettingsApi's callers and
    # cross-checked against the live GET /aweme/v1/user/settings/ response
    # (which uses the identical key names). Live-tested with no-op values
    # (re-submitting the account's current setting) on the emulator account:
    # comment/duet/stitch/download_setting/react all returned status_code=0.
    #
    # Enum meaning (0=everyone, 1=friends, 2=off/nobody) is the standard
    # TikTok convention and matches a FOLLOWER(0)/FRIEND(1)/NOBODY(2) enum
    # found in the apk (class C0XPW, classes15.dex) — UNVERIFIED that this
    # specific enum backs these specific fields (couldn't find the enum's
    # call site), but it is consistent with the app's UI and every other
    # public TikTok reverse-engineering reference for these fields.

    def _set_setting_field(self, field: str, value: int) -> dict[str, Any]:
        """/aweme/v1/user/set/settings/ — single field=value POST, matching
        the app's own Retrofit call shape (one field per request)."""
        return self._t.post("/aweme/v1/user/set/settings/", data={"field": field, "value": value}, write=True)

    def set_who_can_comment(self, value: int) -> dict[str, Any]:
        """field=comment. CONFIRMED live (status_code=0). value: 0=everyone,
        1=friends, 2=off (UNVERIFIED enum mapping, see class docstring)."""
        return self._set_setting_field("comment", value)

    def set_who_can_duet(self, value: int) -> dict[str, Any]:
        """field=duet. CONFIRMED live (status_code=0). Same value enum as
        set_who_can_comment (UNVERIFIED exact mapping)."""
        return self._set_setting_field("duet", value)

    def set_who_can_stitch(self, value: int) -> dict[str, Any]:
        """field=stitch. CONFIRMED live (status_code=0). Same value enum as
        set_who_can_comment (UNVERIFIED exact mapping)."""
        return self._set_setting_field("stitch", value)

    def set_who_can_download(self, value: int) -> dict[str, Any]:
        """field=download_setting. CONFIRMED live (status_code=0).
        Commonly 0=on/everyone, 1=off (UNVERIFIED exact mapping)."""
        return self._set_setting_field("download_setting", value)

    def set_who_can_react(self, value: int) -> dict[str, Any]:
        """field=react ("Videos You Like" / react feature visibility).
        CONFIRMED live (status_code=0). UNVERIFIED exact value enum."""
        return self._set_setting_field("react", value)

    def set_private_account(self, private: bool) -> dict[str, Any]:
        """field=private_account, value=1/0. Endpoint reachable but this
        specific field is currently BLOCKED on the test account/app build:
        live call returned status_code=4, "Couldn't change. Update TikTok
        to the latest version and try again" (code=3002394) even for a
        same-value no-op — this looks like a server-side app-version gate
        on account-type-changing settings (the same error appeared for the
        DM/chat setting below, ruling out a field-name typo). UNVERIFIED
        whether the field name itself is exactly right; only that this
        client cannot currently exercise it end-to-end."""
        return self._set_setting_field("private_account", 1 if private else 0)

    def set_dm_privacy(self, value: int) -> dict[str, Any]:
        """field=chat_set — who can send you direct messages. BLOCKED same
        as set_private_account: live call returned status_code=4, code=3002394
        "Update TikTok to the latest version". UNVERIFIED field name/enum
        beyond what's in the current GET /aweme/v1/user/settings/ response
        (chat_set/chat_user_type/chat_settings_panel are the candidate keys;
        chat_set was the one tried)."""
        return self._set_setting_field("chat_set", value)

    def privacy_settings(self) -> dict[str, Any]:
        """Current privacy-relevant values, extracted from
        GET /aweme/v1/user/settings/ (CONFIRMED live) plus the `secret`
        (private account) flag which only appears on profile_self()'s user
        object, not on the settings envelope."""
        settings = self.settings()
        profile = self.profile_self().get("user", {})
        keys = (
            "comment", "duet", "stitch", "react", "download_setting",
            "download_prompt", "chat_set", "chat_user_type",
            "chat_settings_panel", "chat_setting_open_everyone",
            "sug_to_who_share_link",
        )
        result: dict[str, Any] = {k: settings[k] for k in keys if k in settings}
        result["private_account"] = profile.get("secret")
        return result

    # ------------------------------------------------------------------
    # Account status
    # ------------------------------------------------------------------

    def account_status(self) -> dict[str, Any]:
        """/tiktok/account/status/get/v1 — account standing (in good
        standing / warnings / strikes) and appeal status. CONFIRMED live:
        returns account_status_info + account_appeal_info + avatarUrl.

        Requires a signed request (the old unsigned ``bare=True`` call
        returned ``code=2 "User ID Invalid"``). On a suspended account this
        endpoint still answers ``status_code=0`` and reveals the real
        standing (e.g. a permanent block) plus ``account_appeal_info``, while
        ``profile_self`` only says ``status_code=9 "temporarily suspended"``.
        Use :func:`tiktokflow.core.account_standing.parse_account_status` to
        normalize it, or :meth:`suspension_status` for the full picture."""
        return self._t.get("/tiktok/account/status/get/v1", full_sign=True)

    def ban_detail(self) -> dict[str, Any]:
        """/tiktok/account/ban/detail/get/v1/ — ban restrictions for the
        current account. CONFIRMED live on a status_code=9 account: returns
        ``status_code=0`` with ``ban_infos: [{"ban_type": 1}, ..., {"ban_type": 8}]``
        (all feature bans active) even though ``profile_self`` says the
        account is only "temporarily suspended"."""
        return self._t.get("/tiktok/account/ban/detail/get/v1/", full_sign=True)

    def suspension_status(self) -> dict[str, Any]:
        """Read-only suspension/standing report (never raises on suspension).

        Calls ``profile_self`` (status_code=9 -> :class:`AccountSuspendedError`),
        ``account_status`` and ``ban_detail`` and merges them through
        :func:`tiktokflow.core.account_standing.summarize_suspension`.
        Returns ``suspended``, ``status_msg``, ``ban_types``, ``title``,
        ``description``, ``appeal_status``, ``appeal_url``, ``links``, ``log_id``.
        Legitimate next step is the TikTok appeal flow (``appeal_url`` when
        present, otherwise in-app/support); no client-side unban exists.
        """
        profile_resp: Any = None
        profile_error = ""
        try:
            profile_resp = self.profile_self()
        except AccountSuspendedError as exc:
            profile_resp = {
                "status_code": exc.status_code,
                "status_msg": exc.status_msg,
                "_headers": {"x-tt-logid": exc.log_id} if exc.log_id else {},
            }
        except TikTokError as exc:
            profile_error = type(exc).__name__
        account_resp: Any = None
        try:
            account_resp = self.account_status()
        except TikTokError as exc:
            account_resp = {"status_code": None, "_error": type(exc).__name__}
        ban_resp: Any = None
        try:
            ban_resp = self.ban_detail()
        except TikTokError as exc:
            ban_resp = {"status_code": None, "_error": type(exc).__name__}
        summary = summarize_suspension(
            profile_resp=profile_resp,
            account_status_resp=account_resp,
            ban_detail_resp=ban_resp,
        )
        if profile_error:
            summary["profile_error"] = profile_error
        return summary

    # ------------------------------------------------------------------
    # QR code
    # ------------------------------------------------------------------

    def get_qrcode(self, object_id: str = "", schema_type: int = 1, meta_params: str = "{}") -> dict[str, Any]:
        """/aweme/v1/fancy/qrcode/info/ — GET a profile QR code.
        UNVERIFIED: the endpoint is real and reachable (confirmed via
        decompile — GET, query params schema_type: int, object_id: str,
        meta_params: str) and returns a well-formed status_code=0 envelope,
        but every (schema_type, object_id) combination tried live
        (schema_type 0/1/2/3/4/5, object_id as raw uid and as the profile's
        https://www.tiktok.com/@<unique_id> share URL) came back with
        status_msg="url doesn't match" instead of QR image data — the
        correct object_id format/schema_type for a *profile* QR (as opposed
        to a video or other shareable object) was not found by black-box
        probing. Defaults left as schema_type=1 / object_id=<own uid> as a
        starting point for further investigation."""
        params: dict[str, Any] = {"schema_type": schema_type, "meta_params": meta_params}
        if object_id:
            params["object_id"] = object_id
        return self._t.get("/aweme/v1/fancy/qrcode/info/", params=params, bare=True)

    # ------------------------------------------------------------------
    # Social account linking
    # ------------------------------------------------------------------

    def unlink_twitter(self) -> dict[str, Any]:
        """/aweme/v1/twitter/unbind/ — GET, no params. CONFIRMED via
        decompile of the Retrofit interface (X.InterfaceC123510dSq)."""
        return self._t.get("/aweme/v1/twitter/unbind/", bare=True)

    def link_twitter(self, twitter_id: str, twitter_name: str, access_token: str, secret_token: str) -> dict[str, Any]:
        """/aweme/v1/twitter/bind/ — GET with twitter_id/twitter_name/
        access_token/secret_token. CONFIRMED param names via decompile of
        the Retrofit interface. This call only COMMITS an already-completed
        Twitter OAuth token to the account — it does not perform the OAuth
        flow itself; twitter_id/access_token/secret_token must come from a
        prior Twitter (X) OAuth1 authorization the caller has already done."""
        return self._t.get("/aweme/v1/twitter/bind/", params={
            "twitter_id": twitter_id,
            "twitter_name": twitter_name,
            "access_token": access_token,
            "secret_token": secret_token,
        }, bare=True)

    def unlink_instagram(self) -> dict[str, Any]:
        """/aweme/v1/instagram/unbind/ — UNVERIFIED: endpoint path confirmed
        only as a literal string in the apk (not decompiled to a Retrofit
        interface); implemented by analogy to unlink_twitter (GET, no
        params)."""
        return self._t.get("/aweme/v1/instagram/unbind/", bare=True)

    def link_instagram(self, instagram_id: str, instagram_name: str, access_token: str) -> dict[str, Any]:
        """/aweme/v1/instagram/bind/ — UNVERIFIED: endpoint path confirmed
        only as a literal string in the apk; field names implemented by
        analogy to link_twitter (Instagram OAuth2 has no secret_token, so
        that field is omitted here — unconfirmed whether the real field is
        called instagram_id/instagram_name or something else)."""
        return self._t.get("/aweme/v1/instagram/bind/", params={
            "instagram_id": instagram_id,
            "instagram_name": instagram_name,
            "access_token": access_token,
        }, bare=True)

    def unlink_youtube(self) -> dict[str, Any]:
        """/aweme/v1/youtube/unbind/ — UNVERIFIED: endpoint path confirmed
        only as a literal string in the apk; implemented by analogy to
        unlink_twitter (GET, no params)."""
        return self._t.get("/aweme/v1/youtube/unbind/", bare=True)

    def link_youtube(self, youtube_id: str, youtube_name: str, access_token: str) -> dict[str, Any]:
        """/aweme/v1/youtube/bind/ — UNVERIFIED: endpoint path confirmed
        only as a literal string in the apk; field names implemented by
        analogy to link_twitter/link_instagram, unconfirmed."""
        return self._t.get("/aweme/v1/youtube/bind/", params={
            "youtube_id": youtube_id,
            "youtube_name": youtube_name,
            "access_token": access_token,
        }, bare=True)

    # ------------------------------------------------------------------
    # Profile category (business/creator) and region
    # ------------------------------------------------------------------
    #
    # NOT FOUND: no endpoint for switching account type (personal/creator/
    # business) or for reading/writing the account's registered region was
    # located. Searched: decompiled Retrofit interfaces and raw dex strings
    # across all 50 classesN.dex for account_type/creator_account/
    # enterprise_user_type/account_region/category-of-account patterns —
    # found only unrelated hits (live-streaming permission levels, content
    # category filters for the kids/nearby feeds, school info). TikTok's
    # business/creator account switch and region are very likely handled
    # through /tiktok/... or /passport/app/region* endpoints requiring a
    # full onboarding-flow trace (out of scope here — passport.py is owned
    # by another agent per this task's constraints). Not implemented.
