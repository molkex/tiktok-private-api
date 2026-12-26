"""Comment endpoints: list, publish, delete, like, replies.

/aweme/v2/comment/list/ — комментарии к видео.
/aweme/v1/comment/list/reply/ — ответы на комментарий.
/aweme/v1/comment/publish/ — написать комментарий.
/aweme/v1/comment/delete/ — удалить комментарий.
/aweme/v1/comment/digg/ — лайк/дизлайк комментария."""
from __future__ import annotations

from typing import Any, Iterator

from ..errors import InvalidRequest, ServerError, TikTokError
from ..transport.base import MobileTransport


def _uses_ios_483_write(transport: Any) -> bool:
    dev = getattr(transport, "device", None)
    return getattr(dev, "uses_live_483_wire", False) is True


class CommentAPI:
    def __init__(
        self,
        transport: MobileTransport,
        *,
        oracle: Any | None = None,
        oracle_account: str = "",
    ):
        self._t = transport
        self._oracle = oracle
        self._oracle_account = oracle_account

    def _should_use_oracle(self, via_oracle: bool | None) -> bool:
        if via_oracle is True:
            if self._oracle is None:
                raise InvalidRequest(
                    "via_oracle=True requested, but no HybridOracleClient is configured on this client"
                )
            return True
        if via_oracle is False:
            return False
        return self._oracle is not None

    def _run_oracle(
        self,
        action: str,
        target: str,
        *,
        account_uid: str = "",
        wait: bool = True,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        acct = str(account_uid or self._oracle_account or "default")
        res = self._oracle.execute(acct, action, str(target), wait=wait, timeout=timeout)
        return {
            "ok": bool(res.ok),
            "status_code": 0 if res.ok else -1,
            "via": "hybrid_oracle",
            "job_id": res.job_id,
            "status": res.status,
            "result": dict(res.result),
        }

    def list(
        self,
        aweme_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """/aweme/v2/comment/list/ with web API fallback for v46.7.3+ gates."""
        try:
            result = self._t.get("/aweme/v2/comment/list/", params={
                "aweme_id": aweme_id,
                "cursor": cursor,
                "count": count,
            }, bare=True)
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if web_fallback and not result.get("comments"):
            from ..web.scraper import comments_web
            web = comments_web(aweme_id, cursor=cursor, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    def replies(
        self,
        aweme_id: str,
        comment_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        web_fallback: bool = True,
    ) -> dict[str, Any]:
        """/aweme/v1/comment/list/reply/ — replies to a comment, with web fallback."""
        try:
            result = self._t.get("/aweme/v1/comment/list/reply/", params={
                "item_id": aweme_id,
                "comment_id": comment_id,
                "cursor": cursor,
                "count": count,
            })
        except (TikTokError, ServerError):
            result = {"_empty": True}
        if web_fallback and not result.get("comments"):
            from ..web.scraper import comment_replies_web
            web = comment_replies_web(aweme_id, comment_id, cursor=cursor, count=count)
            if web:
                web["_source"] = "web_api"
                return web
        return result

    def publish(
        self,
        aweme_id: str,
        text: str,
        *,
        reply_id: str = "",
        via_oracle: bool | None = None,
        account_uid: str = "",
        oracle_wait: bool = True,
        oracle_timeout: float = 60.0,
    ) -> dict[str, Any]:
        """/aweme/v1/comment/publish/ — post a comment (or reply).
        Uses curl_cffi write bypass for Envoy SC, or HybridOracleClient when configured."""
        if self._should_use_oracle(via_oracle):
            return self._run_oracle(
                "comment",
                f"{aweme_id}|{text}",
                account_uid=account_uid,
                wait=oracle_wait,
                timeout=oracle_timeout,
            )
        params: dict[str, Any] = {"aweme_id": aweme_id}
        if reply_id:
            params["reply_id"] = reply_id
        from urllib.parse import urlencode as _ue
        if _uses_ios_483_write(self._t):
            # iOS 48.3.0 write wire (W69/W72): all form fields in body, empty
            # query with common params in x-common-params-v2, gzip body.
            fields = {"aweme_id": str(aweme_id), "text": text}
            if reply_id:
                fields["reply_id"] = str(reply_id)
            return self._t.post(
                "/aweme/v1/comment/publish/",
                data=_ue(fields).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
                gzip_body=True,
            )
        body = _ue({"text": text, "aweme_id": aweme_id}).encode()
        return self._t.post(
            "/aweme/v1/comment/publish/",
            params=params,
            content=body,
            write=True,
            full_sign=True,
        )

    def delete(self, aweme_id: str, comment_id: str) -> dict[str, Any]:
        """/aweme/v1/comment/delete/ — delete own comment.

        The POST body field must be named ``cid``, NOT ``comment_id`` (query
        params still use ``comment_id``). Sending ``comment_id`` in the body
        makes the server return status_code=4 "Server is currently
        unavailable" for every request, even against a comment the account
        owns; verified live against emulator (@1232140499y) that switching
        the body key to ``cid`` returns status_code=0."""
        from urllib.parse import urlencode as _ue
        if _uses_ios_483_write(self._t):
            body = _ue({
                "aweme_id": str(aweme_id),
                "cid": str(comment_id),
            }).encode("utf-8")
            return self._t.post(
                "/aweme/v1/comment/delete/",
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
                gzip_body=True,
            )
        body = _ue({"aweme_id": aweme_id, "cid": comment_id}).encode()
        return self._t.post("/aweme/v1/comment/delete/", params={
            "aweme_id": aweme_id,
            "comment_id": comment_id,
        }, content=body, write=True, full_sign=True)

    def digg(self, aweme_id: str, comment_id: str, *, digg_type: int = 1) -> dict[str, Any]:
        """/aweme/v1/comment/digg/ — like (1) or unlike (0) a comment."""
        from urllib.parse import urlencode as _ue
        body = _ue({"aweme_id": aweme_id, "comment_id": comment_id, "digg_type": str(digg_type)}).encode()
        if _uses_ios_483_write(self._t):
            return self._t.post(
                "/aweme/v1/comment/digg/",
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
                gzip_body=True,
            )
        return self._t.post("/aweme/v1/comment/digg/", params={
            "aweme_id": aweme_id,
            "comment_id": comment_id,
            "digg_type": digg_type,
        }, content=body, write=True, full_sign=True)

    def pin(self, aweme_id: str, comment_id: str, *, op: int = 1) -> dict[str, Any]:
        """/tiktok/comment/pin/v1 — creator pins (op=1) or unpins (op=2) a
        top comment on their own video.

        VERIFIED live against the emulator (@1232140499y, v46): path exists
        and reaches real business logic (not the gateway false-positive
        trap — that returns status_code=0/"url doesn't match" with no other
        keys, over GET; this endpoint only accepts POST and returns
        status_code=4). Field names were determined by live probing:
        {aweme_id, comment_id, action} → status_code=4 "Invalid parameters
        code=5" (wrong field names, rejected before reaching business
        logic); {item_id, comment_id, op=1 or op=2} → status_code=4
        "Server is currently unavailable code=4" reproducibly, INCLUDING
        against a garbage item_id, i.e. this is TikTok's generic masked
        "comment not found" response, not a real server outage — the
        request format itself is accepted. {item_id, comment_id, op=0} was
        rejected as "Invalid parameters", confirming op is a 1/2 enum
        (pin/unpin), not a 1/0 toggle like this file's digg().

        Could not be verified end-to-end with a real success response: the
        two videos on this test account both return "This video does not
        exist code=2209" from comment.publish(), so no real comment_id to
        pin was obtainable in this session."""
        from urllib.parse import urlencode as _ue
        body = _ue({"item_id": aweme_id, "comment_id": comment_id, "op": str(op)}).encode()
        if _uses_ios_483_write(self._t):
            return self._t.post(
                "/tiktok/comment/pin/v1",
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                write=True,
                full_sign=True,
                gzip_body=True,
            )
        return self._t.post("/tiktok/comment/pin/v1", params={
            "item_id": aweme_id,
            "comment_id": comment_id,
            "op": op,
        }, content=body, write=True, full_sign=True)

    def unpin(self, aweme_id: str, comment_id: str) -> dict[str, Any]:
        return self.pin(aweme_id, comment_id, op=2)

    def iter_list(
        self,
        aweme_id: str,
        *,
        count: int = 20,
        limit: int | None = None,
        max_pages: int = 10,
    ) -> Iterator[dict[str, Any]]:
        """Iterate across pages of comments for `aweme_id`."""
        cursor = 0
        yielded = 0
        for _ in range(max_pages):
            page = self.list(aweme_id, cursor=cursor, count=count)
            items = list((page or {}).get("comments") or [])
            if not items:
                break
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            has_more_raw = page.get("has_more") if "has_more" in page else page.get("hasMore")
            has_more = bool(has_more_raw) and has_more_raw not in (0, "0", "false", False)
            next_cursor_raw = page.get("cursor")
            next_cursor = int(next_cursor_raw) if next_cursor_raw is not None else None
            if not has_more or next_cursor is None or next_cursor == cursor:
                break
            cursor = next_cursor
