"""Remote signing client — calls the signing server instead of local crypto.

Usage:
    from tiktokflow.transport import MobileTransport, RemoteSigner
    signer = RemoteSigner("https://sign.example.com", "sk_abc123...")
    transport = MobileTransport(device, signer=signer)
"""
from __future__ import annotations

import base64
import logging
from typing import Any, AsyncIterator, Iterator

import httpx

from .. import __version__
from ..core.constants import normalize_aid, normalize_license_id
from ..core.quota import (
    DEFAULT_UPGRADE_URL,
    QuotaStatus,
    parse_retry_after,
    raise_for_signer_error,
    record_quota_from_response,
)
from ..errors import (
    InvalidRequest,
    ManagedReadUnavailableError,
    QuotaExceededError,
    ServerError,
)

log = logging.getLogger(__name__)

_USER_PROFILE_COST = 1
_COMMENTS_COST = 2
_MANAGED_READ_ENDPOINTS = frozenset({
    "creator_posts",
    "user_profile",
    "comments",
    "video_detail",
    "transcript",
})


def _body_retry_after(body: dict[str, Any]) -> float | None:
    raw = body.get("retry_after")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if raw >= 0 else None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            val = float(text)
            return val if val >= 0 else None
        except ValueError:
            return None
    return None


def _handle_error(resp: httpx.Response) -> None:
    raise_for_signer_error(resp, prefix="signing server")


def _safe_response_body(resp: Any) -> dict[str, Any]:
    try:
        data = resp.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _creator_posts_params(sec_user_id: Any, max_cursor: Any, count: Any) -> dict[str, Any]:
    """Validate and build query params for ``GET /v1/data/creator_posts``."""
    sec = sec_user_id.strip() if isinstance(sec_user_id, str) else ""
    if not sec:
        raise InvalidRequest("creator_posts: sec_user_id is required")
    if isinstance(max_cursor, bool):
        raise InvalidRequest("creator_posts: max_cursor must be an integer >= 0")
    try:
        cursor = int(max_cursor)
    except (TypeError, ValueError):
        raise InvalidRequest("creator_posts: max_cursor must be an integer >= 0") from None
    if cursor < 0:
        raise InvalidRequest("creator_posts: max_cursor must be >= 0")
    if isinstance(count, bool):
        raise InvalidRequest("creator_posts: count must be an integer between 1 and 50")
    try:
        page_size = int(count)
    except (TypeError, ValueError):
        raise InvalidRequest("creator_posts: count must be an integer between 1 and 50") from None
    if not 1 <= page_size <= 50:
        raise InvalidRequest("creator_posts: count must be an integer between 1 and 50")
    return {"sec_user_id": sec, "max_cursor": cursor, "count": page_size}


def _user_profile_params(username: Any = "", sec_user_id: Any = "") -> dict[str, Any]:
    """Validate and build query params for ``GET /v1/data/user_profile``."""
    params: dict[str, Any] = {}
    if isinstance(username, str):
        handle = username.strip()
        while handle.startswith("@"):
            handle = handle[1:].strip()
        if handle:
            params["username"] = handle
    if isinstance(sec_user_id, str):
        sec = sec_user_id.strip()
        if sec:
            params["sec_user_id"] = sec
    if not params:
        raise InvalidRequest("user_profile: username or sec_user_id is required")
    return params


def _normalize_aweme_id(aweme_id: Any, endpoint: str = "comments") -> str:
    if isinstance(aweme_id, bool):
        raise InvalidRequest(f"{endpoint}: aweme_id must be a non-empty string or integer")
    if isinstance(aweme_id, int):
        value = str(aweme_id).strip()
    elif isinstance(aweme_id, str):
        value = aweme_id.strip()
    else:
        raise InvalidRequest(f"{endpoint}: aweme_id must be a non-empty string or integer")
    if not value:
        raise InvalidRequest(f"{endpoint}: aweme_id is required")
    return value


def _comments_params(aweme_id: Any, cursor: Any, count: Any) -> dict[str, Any]:
    """Validate and build query params for ``GET /v1/data/comments``."""
    aweme = _normalize_aweme_id(aweme_id)
    if isinstance(cursor, bool):
        raise InvalidRequest("comments: cursor must be an integer >= 0")
    try:
        page_cursor = int(cursor)
    except (TypeError, ValueError):
        raise InvalidRequest("comments: cursor must be an integer >= 0") from None
    if page_cursor < 0:
        raise InvalidRequest("comments: cursor must be >= 0")
    if isinstance(count, bool):
        raise InvalidRequest("comments: count must be an integer between 1 and 50")
    try:
        page_size = int(count)
    except (TypeError, ValueError):
        raise InvalidRequest("comments: count must be an integer between 1 and 50") from None
    if not 1 <= page_size <= 50:
        raise InvalidRequest("comments: count must be an integer between 1 and 50")
    return {"aweme_id": aweme, "cursor": page_cursor, "count": page_size}


def _video_detail_params(aweme_id: Any) -> dict[str, Any]:
    """Validate and build query params for ``GET /v1/data/video_detail``."""
    return {"aweme_id": _normalize_aweme_id(aweme_id, "video_detail")}


def _transcript_params(aweme_id: Any, lang: Any = "") -> dict[str, Any]:
    """Validate and build query params for ``GET /v1/data/transcript``."""
    params: dict[str, Any] = {"aweme_id": _normalize_aweme_id(aweme_id, "transcript")}
    if lang is None:
        return params
    if not isinstance(lang, str):
        raise InvalidRequest("transcript: lang must be a string")
    language = lang.strip()
    if language:
        params["lang"] = language
    return params


def _social_account_uid(account_uid: Any, endpoint: str) -> str:
    if account_uid is None:
        return "default"
    if not isinstance(account_uid, str):
        raise InvalidRequest(f"{endpoint}: account_uid must be a string")
    return account_uid.strip() or "default"


def _social_action(action: Any, endpoint: str) -> int:
    if isinstance(action, bool):
        raise InvalidRequest(f"{endpoint}: action must be 0 or 1")
    try:
        value = int(action)
    except (TypeError, ValueError):
        raise InvalidRequest(f"{endpoint}: action must be 0 or 1") from None
    if value not in (0, 1):
        raise InvalidRequest(f"{endpoint}: action must be 0 or 1")
    return value


def _social_int_arg(value: Any, field: str, endpoint: str) -> int:
    if isinstance(value, bool):
        raise InvalidRequest(f"{endpoint}: {field} must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise InvalidRequest(f"{endpoint}: {field} must be an integer") from None


def _social_optional_id(value: Any, field: str, endpoint: str) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        raise InvalidRequest(f"{endpoint}: {field} must be a string or integer")
    if isinstance(value, int):
        return str(value).strip()
    if isinstance(value, str):
        return value.strip()
    raise InvalidRequest(f"{endpoint}: {field} must be a string or integer")


def _social_follow_payload(
    user_id: Any,
    sec_user_id: Any,
    action: Any,
    channel_id: Any,
    from_from: Any,
    account_uid: Any,
) -> dict[str, Any]:
    endpoint = "social_follow"
    uid = _social_optional_id(user_id, "user_id", endpoint)
    sec = _social_optional_id(sec_user_id, "sec_user_id", endpoint)
    if not uid and not sec:
        raise InvalidRequest("social_follow: user_id or sec_user_id is required")
    return {
        "user_id": uid,
        "sec_user_id": sec,
        "action": _social_action(action, endpoint),
        "channel_id": _social_int_arg(channel_id, "channel_id", endpoint),
        "from_from": _social_int_arg(from_from, "from_from", endpoint),
        "account_uid": _social_account_uid(account_uid, endpoint),
    }


def _social_aweme_payload(
    endpoint: str,
    aweme_id: Any,
    *,
    action: Any = 1,
    account_uid: Any = "default",
) -> dict[str, Any]:
    return {
        "aweme_id": _normalize_aweme_id(aweme_id, endpoint),
        "action": _social_action(action, endpoint),
        "account_uid": _social_account_uid(account_uid, endpoint),
    }


def _social_comment_payload(
    aweme_id: Any, text: Any, account_uid: Any
) -> dict[str, Any]:
    endpoint = "social_comment"
    if not isinstance(text, str) or not text.strip():
        raise InvalidRequest("social_comment: text must be a non-empty string")
    return {
        "aweme_id": _normalize_aweme_id(aweme_id, endpoint),
        "text": text,
        "account_uid": _social_account_uid(account_uid, endpoint),
    }


def _social_job_id(job_id: Any) -> int:
    if isinstance(job_id, bool):
        raise InvalidRequest("social_status: job_id must be an integer >= 1")
    try:
        value = int(job_id)
    except (TypeError, ValueError):
        raise InvalidRequest("social_status: job_id must be an integer >= 1") from None
    if value < 1:
        raise InvalidRequest("social_status: job_id must be >= 1")
    return value


def _iter_comments_args(
    aweme_id: Any,
    max_pages: Any,
    count: Any,
    limit: Any,
    cursor: Any,
) -> tuple[str, int, int, int, int | None]:
    """Eagerly validate ``iter_comments`` arguments and return normalized values."""
    params = _comments_params(aweme_id, cursor, count)
    if isinstance(max_pages, bool):
        raise InvalidRequest("iter_comments: max_pages must be an integer >= 1")
    try:
        pages = int(max_pages)
    except (TypeError, ValueError):
        raise InvalidRequest("iter_comments: max_pages must be an integer >= 1") from None
    if pages < 1:
        raise InvalidRequest("iter_comments: max_pages must be >= 1")
    if limit is None:
        max_items: int | None = None
    else:
        if isinstance(limit, bool):
            raise InvalidRequest("iter_comments: limit must be an integer >= 1")
        try:
            max_items = int(limit)
        except (TypeError, ValueError):
            raise InvalidRequest("iter_comments: limit must be an integer >= 1") from None
        if max_items < 1:
            raise InvalidRequest("iter_comments: limit must be >= 1")
    return (
        str(params["aweme_id"]),
        int(params["cursor"]),
        int(params["count"]),
        pages,
        max_items,
    )


def _has_more_value(value: Any) -> bool:
    return value not in (None, False, 0, "0", "", "false", "False")


def _comments_page_items(
    page: Any, current_cursor: int
) -> tuple[list[dict[str, Any]], int | None, bool]:
    """Extract ``(items, next_cursor, has_more)`` from a normalized comments page."""
    if not isinstance(page, dict):
        return [], None, False
    raw_items = page.get("comments")
    items = [it for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
    has_more = _has_more_value(page.get("has_more"))
    raw_cursor = page.get("cursor")
    try:
        next_cursor = (
            int(raw_cursor)
            if raw_cursor is not None and not isinstance(raw_cursor, bool)
            else None
        )
    except (TypeError, ValueError):
        next_cursor = None
    if next_cursor is None or next_cursor == current_cursor:
        has_more = False
    return items, next_cursor, has_more


_USER_PROFILE_STR_FIELDS = ("uid", "unique_id", "nickname", "signature", "sec_uid")
_USER_PROFILE_INT_FIELDS = (
    "follower_count",
    "following_count",
    "aweme_count",
    "total_favorited",
)


def _str_field(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return ""


def _int_field(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text:
            try:
                return int(text)
            except ValueError:
                return default
    return default


def _bool_field(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes")
    return False


def _normalize_user_fields(user: Any) -> dict[str, Any]:
    src = user if isinstance(user, dict) else {}
    out = dict(src)
    for field in _USER_PROFILE_STR_FIELDS:
        out[field] = _str_field(src.get(field))
    for field in _USER_PROFILE_INT_FIELDS:
        out[field] = _int_field(src.get(field))
    out["verified"] = _bool_field(src.get("verified"))
    return out


def _normalize_comment_user(user: Any) -> dict[str, Any]:
    src = user if isinstance(user, dict) else {}
    out = dict(src)
    for field in ("uid", "unique_id", "nickname"):
        out[field] = _str_field(src.get(field))
    return out


def _normalize_comment(comment: Any) -> dict[str, Any]:
    src = comment if isinstance(comment, dict) else {}
    out = dict(src)
    out["cid"] = _str_field(src.get("cid"))
    out["text"] = _str_field(src.get("text"))
    out["aweme_id"] = _str_field(src.get("aweme_id"))
    out["create_time"] = _int_field(src.get("create_time"))
    out["digg_count"] = _int_field(src.get("digg_count"))
    out["reply_comment_total"] = _int_field(src.get("reply_comment_total"))
    raw_user = src.get("user")
    out["user"] = (
        _normalize_comment_user(raw_user)
        if isinstance(raw_user, dict)
        else {"uid": "", "unique_id": "", "nickname": ""}
    )
    return out


def _normalize_user_profile_data(
    resp: Any, data: dict[str, Any], *, raw: bool
) -> dict[str, Any]:
    if not isinstance(data.get("user"), dict):
        raise _unexpected_managed_read_response(resp, "user_profile", data)
    if raw:
        return data
    out = dict(data)
    out["user"] = _normalize_user_fields(data.get("user"))
    out["cost"] = _int_field(data.get("cost"), _USER_PROFILE_COST)
    return out


def _normalize_comments_data(
    resp: Any, data: dict[str, Any], *, raw: bool
) -> dict[str, Any]:
    raw_comments = data.get("comments")
    if not isinstance(raw_comments, list) or any(
        not isinstance(comment, dict) for comment in raw_comments
    ):
        raise _unexpected_managed_read_response(resp, "comments", data)
    if raw:
        return data
    out = dict(data)
    out["comments"] = [_normalize_comment(comment) for comment in raw_comments]
    out["cursor"] = _int_field(data.get("cursor"), 0)
    out["has_more"] = 1 if _has_more_value(data.get("has_more")) else 0
    out["cost"] = _int_field(data.get("cost"), _COMMENTS_COST)
    return out


def _raise_for_managed_read_error(resp: httpx.Response, endpoint: str = "creator_posts") -> None:
    """Map managed-read errors: 402 plan_required/quota, 503 unavailable, 400/422 detail."""
    status = getattr(resp, "status_code", 200)
    body = _safe_response_body(resp)
    err_code = str(body.get("error") or body.get("code") or "").strip()
    detail = str(body.get("detail") or body.get("message") or "").strip()

    if status == 402 and err_code == "plan_required":
        plan = str(body.get("plan") or "").strip() or "free"
        raw_required = body.get("required_plans")
        required_plans = (
            [str(p) for p in raw_required] if isinstance(raw_required, (list, tuple)) else []
        )
        upgrade_url = str(body.get("upgrade_url") or "").strip() or DEFAULT_UPGRADE_URL
        plans = ", ".join(required_plans) if required_plans else "a paid plan"
        exc = QuotaExceededError(
            f"signing server: {endpoint} requires a paid plan (current plan: {plan!r}; "
            f"required plans: {plans}). Upgrade at {upgrade_url}",
            plan=plan,
            limit=None,
            remaining=0,
            reset_at="",
            upgrade_url=upgrade_url,
            code="plan_required",
            http_status=402,
        )
        try:
            exc.required_plans = required_plans  # type: ignore[attr-defined]
        except Exception:
            pass
        raise exc

    if status == 503:
        raw_text = getattr(resp, "text", "")
        text = raw_text.strip() if isinstance(raw_text, str) else ""
        parts = [f"signing server: {endpoint} unavailable (HTTP 503)"]
        if err_code:
            parts.append(err_code)
        if detail and detail != err_code:
            parts.append(detail)
        elif not detail and text and text != err_code:
            parts.append(text[:200])
        retry_after = parse_retry_after(getattr(resp, "headers", None))
        if retry_after is None:
            retry_after = _body_retry_after(body)
        code = err_code or "service_unavailable"
        if code == "managed_read_unavailable" or endpoint in _MANAGED_READ_ENDPOINTS:
            raise ManagedReadUnavailableError(
                ": ".join(parts),
                endpoint=endpoint,
                code=code,
                retry_after=retry_after,
                charged=False,
                http_status=503,
            )
        raise ServerError(
            ": ".join(parts),
            code=code,
            retry_after=retry_after,
            http_status=503,
        )

    if status in (400, 422):
        msg = detail or err_code or f"request rejected (HTTP {status})"
        raise InvalidRequest(
            f"signing server: {endpoint}: {msg}",
            code=err_code or None,
            http_status=status,
        )

    _handle_error(resp)


def _raise_for_creator_posts_error(resp: httpx.Response) -> None:
    """Backward-compatible alias for the ``creator_posts`` error mapping."""
    _raise_for_managed_read_error(resp, "creator_posts")


def _managed_read_body(resp: Any, endpoint: str) -> dict[str, Any]:
    """Return the parsed JSON object or raise :class:`ServerError` on malformed 200s."""
    data = _safe_response_body(resp)
    if not data:
        raw_text = getattr(resp, "text", "")
        raw = raw_text.strip()[:200] if isinstance(raw_text, str) else ""
        raise ServerError(
            f"signing server: {endpoint} returned an unexpected response: {raw or 'empty body'}",
            http_status=getattr(resp, "status_code", None),
        )
    return data


def _unexpected_managed_read_response(
    resp: Any, endpoint: str, data: Any
) -> ServerError:
    if isinstance(data, dict):
        detail = str(data)[:200]
    else:
        raw_text = getattr(resp, "text", "")
        detail = raw_text.strip()[:200] if isinstance(raw_text, str) else ""
    return ServerError(
        f"signing server: {endpoint} returned an unexpected response: {detail or 'empty body'}",
        http_status=getattr(resp, "status_code", None),
    )


_SEC_USER_ID_PREFIX = "MS4wLjAB"


def _is_sec_user_id(value: str) -> bool:
    return value.startswith(_SEC_USER_ID_PREFIX)


def _normalize_creator_identifier(identifier: Any, endpoint: str) -> tuple[str, bool]:
    """Normalize a ``sec_user_id`` or ``username``/``@handle``.

    Returns ``(value, is_sec_user_id)``. When ``is_sec_user_id`` is False,
    leading ``@`` characters and surrounding whitespace are stripped so the
    value can be passed straight to ``user_profile(username=...)``.
    """
    if not isinstance(identifier, str):
        raise InvalidRequest(f"{endpoint}: sec_user_id or username is required")
    raw = identifier.strip()
    if not raw:
        raise InvalidRequest(f"{endpoint}: sec_user_id or username is required")
    if _is_sec_user_id(raw):
        return raw, True
    handle = raw
    while handle.startswith("@"):
        handle = handle[1:].strip()
    if not handle:
        raise InvalidRequest(f"{endpoint}: sec_user_id or username is required")
    return handle, False


def _extract_sec_uid_from_profile(profile: Any) -> str:
    if not isinstance(profile, dict):
        return ""
    user = profile.get("user")
    if not isinstance(user, dict):
        return ""
    raw = user.get("sec_uid")
    return raw.strip() if isinstance(raw, str) else ""


def _creator_posts_page_items(
    page: Any, current_cursor: int
) -> tuple[list[dict[str, Any]], int | None, bool]:
    """Extract ``(items, next_cursor, has_more)`` from a normalized creator page."""
    if not isinstance(page, dict):
        return [], None, False
    raw_items = page.get("aweme_list")
    items = [it for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
    raw_more = page.get("has_more")
    has_more = raw_more not in (None, False, 0, "0", "", "false", "False")
    raw_cursor = page.get("max_cursor")
    if raw_cursor is None:
        raw_cursor = page.get("cursor")
    try:
        next_cursor = (
            int(raw_cursor)
            if raw_cursor is not None and not isinstance(raw_cursor, bool)
            else None
        )
    except (TypeError, ValueError):
        next_cursor = None
    if next_cursor is None or next_cursor == current_cursor:
        has_more = False
    return items, next_cursor, has_more


def _validate_creator_posts_pagination(
    identifier: Any,
    max_pages: Any,
    count: Any,
    max_items: Any,
    max_cursor: Any,
    *,
    endpoint: str,
    limit_name: str = "max_items",
) -> tuple[str, bool, int, int, int | None, int | None]:
    """Validate pagination arguments for creator-posts helpers."""
    value, is_sec = _normalize_creator_identifier(identifier, endpoint)
    if isinstance(max_cursor, bool):
        raise InvalidRequest(f"{endpoint}: max_cursor must be an integer >= 0")
    try:
        cursor = int(max_cursor)
    except (TypeError, ValueError):
        raise InvalidRequest(f"{endpoint}: max_cursor must be an integer >= 0") from None
    if cursor < 0:
        raise InvalidRequest(f"{endpoint}: max_cursor must be >= 0")
    if isinstance(count, bool):
        raise InvalidRequest(f"{endpoint}: count must be an integer between 1 and 50")
    try:
        page_size = int(count)
    except (TypeError, ValueError):
        raise InvalidRequest(f"{endpoint}: count must be an integer between 1 and 50") from None
    if not 1 <= page_size <= 50:
        raise InvalidRequest(f"{endpoint}: count must be an integer between 1 and 50")
    if max_pages is None:
        pages: int | None = None
    else:
        if isinstance(max_pages, bool):
            raise InvalidRequest(f"{endpoint}: max_pages must be an integer >= 0")
        try:
            pages = int(max_pages)
        except (TypeError, ValueError):
            raise InvalidRequest(f"{endpoint}: max_pages must be an integer >= 0") from None
        if pages < 0:
            raise InvalidRequest(f"{endpoint}: max_pages must be >= 0")
    if max_items is None:
        limit_items: int | None = None
    else:
        if isinstance(max_items, bool):
            raise InvalidRequest(f"{endpoint}: {limit_name} must be an integer >= 0")
        try:
            limit_items = int(max_items)
        except (TypeError, ValueError):
            raise InvalidRequest(f"{endpoint}: {limit_name} must be an integer >= 0") from None
        if limit_items < 0:
            raise InvalidRequest(f"{endpoint}: {limit_name} must be >= 0")
    return value, is_sec, cursor, page_size, pages, limit_items


def _iter_creator_posts_args(
    sec_user_id: Any,
    max_pages: Any,
    count: Any,
    limit: Any,
    max_cursor: Any,
    max_items: Any = None,
) -> tuple[str, bool, int, int, int | None, int | None]:
    """Validate ``iter_creator_posts`` arguments and return normalized values."""
    if limit is not None and max_items is not None:
        raise InvalidRequest("iter_creator_posts: pass either limit or max_items, not both")
    effective_limit = limit if limit is not None else max_items
    limit_name = "limit" if limit is not None else "max_items"
    return _validate_creator_posts_pagination(
        sec_user_id,
        max_pages,
        count,
        effective_limit,
        max_cursor,
        endpoint="iter_creator_posts",
        limit_name=limit_name,
    )


def _creator_posts_step(
    page: Any,
    *,
    cursor: int,
    seen_cursors: set[int],
    posts: list[dict[str, Any]],
    max_items: int | None,
) -> tuple[bool, int, bool]:
    """Consume one page into ``posts``.

    Returns ``(should_continue, next_cursor, has_more)``.
    """
    items, next_cursor, has_more = _creator_posts_page_items(page, cursor)
    if not items:
        return False, cursor, False
    if max_items is not None:
        remaining = max_items - len(posts)
        if remaining <= 0:
            return False, cursor, True
        if len(items) > remaining:
            posts.extend(items[:remaining])
            return False, cursor, True
        posts.extend(items)
        if len(posts) >= max_items:
            can_continue = (
                has_more and next_cursor is not None and next_cursor not in seen_cursors
            )
            final_cursor = next_cursor if (next_cursor is not None and not has_more) else (
                next_cursor if can_continue else cursor
            )
            return False, final_cursor, can_continue
    else:
        posts.extend(items)
    if not has_more or next_cursor is None or next_cursor in seen_cursors:
        final_cursor = next_cursor if (next_cursor is not None and not has_more) else cursor
        return False, final_cursor, False
    return True, next_cursor, True


def _apply_optional_signing_ids(
    payload: dict[str, Any],
    *,
    aid: str | int | None,
    license_id: int | str | None,
) -> None:
    """Validate and attach optional ``aid`` / ``license_id`` to ``/v1/sign`` payload.

    Keys are added only when explicitly provided (not ``None`` / ``""``),
    preserving backwards compatibility with default ``aid="1233"`` payloads.
    """
    if aid is not None and aid != "":
        payload["aid"] = normalize_aid(aid)
    if license_id is not None and license_id != "":
        payload["license_id"] = normalize_license_id(license_id)


class RemoteSigner:
    def __init__(
        self,
        server_url: str,
        api_key: str | None = None,
        *,
        timeout: float = 5.0,
    ):
        self._url = server_url.rstrip("/")
        self._api_key = api_key
        self.last_quota: QuotaStatus | None = None
        self.last_guard_omitted: list[str] = []
        self._quota_warned: set[str] = set()
        headers = {
            "Content-Type": "application/json",
            "X-SDK-Version": __version__,
        }
        if api_key:
            headers["X-API-Key"] = api_key
        self._client = httpx.Client(timeout=timeout, headers=headers)

    def _record_quota(self, resp: httpx.Response) -> None:
        record_quota_from_response(self, resp)

    def check_auth(self) -> dict[str, Any]:
        """Check API key validity and current quota via ``GET /v1/auth/check``."""
        resp = self._client.get(f"{self._url}/v1/auth/check")
        self._record_quota(resp)
        _handle_error(resp)
        data = resp.json()
        return data if isinstance(data, dict) else {}

    def sign(
        self,
        *,
        query_string: str = "",
        body: bytes | None = None,
        cookie_string: str = "",
        path: str = "/",
        method: str = "GET",
        full_sign: bool = True,
        skip_app_id: bool = False,
        device_id: str = "",
        install_id: str = "",
        device_type: str = "",
        device_brand: str = "",
        device_platform: str = "",
        os_version: str = "",
        channel: str = "",
        app_version: str = "",
        version_code: str = "",
        manifest_version_code: str = "",
        device_token: str = "",
        dtoken_sign: str = "",
        token: str = "",
        ts_sign: str = "",
        guard_priv_d: str = "",
        mssdk: dict | None = None,
        record: dict | None = None,
        hw_model: str = "",
        sign_count: int = 0,
        mode: str = "default",
        argus_proto: dict | None = None,
        dyn_version: int | None = None,
        k: int | None = None,
        aid: str | int | None = None,
        license_id: int | str | None = None,
    ) -> tuple[dict[str, str], int]:
        """Request signed headers from the signing server.

        Returns (headers_dict, timestamp_used). Optional ``aid`` and
        ``license_id`` are validated and forwarded only when explicitly
        provided; callers targeting TikTok Lite (``aid="1340"``) should pass
        an explicit verified ``license_id``.
        """
        payload = {
            "query_string": query_string,
            "body_b64": base64.b64encode(body).decode() if body else None,
            "cookie_string": cookie_string,
            "path": path,
            "method": method,
            "full_sign": full_sign,
            "skip_app_id": skip_app_id,
            "device_id": device_id,
            "install_id": install_id,
            "device_type": device_type,
            "device_brand": device_brand,
            "channel": channel,
            "app_version": app_version,
            "version_code": version_code,
            "manifest_version_code": manifest_version_code,
            "device_token": device_token,
            "dtoken_sign": dtoken_sign,
            "token": token,
            "ts_sign": ts_sign,
        }
        norm_guard_priv_d = (
            bytes(guard_priv_d).hex()
            if isinstance(guard_priv_d, (bytes, bytearray))
            else str(guard_priv_d or "").strip()
        )
        if device_platform:
            payload["device_platform"] = device_platform
        if os_version:
            payload["os_version"] = os_version
        if norm_guard_priv_d:
            payload["guard_priv_d"] = norm_guard_priv_d
        if mssdk:
            payload["mssdk"] = mssdk
        if record:
            payload["record"] = record
        if mode and mode != "default":
            payload["mode"] = mode
        eff_argus_proto = dict(argus_proto) if argus_proto else {}
        if dyn_version is not None or k is not None:
            effective_k = dyn_version if dyn_version is not None else k
            if (
                isinstance(effective_k, bool)
                or not isinstance(effective_k, int)
                or not (1 <= effective_k <= 8)
            ):
                raise ValueError(
                    f"dyn_version/k must be an int in [1, 8], got {effective_k!r}"
                )
            eff_argus_proto["dyn_version"] = effective_k
        if eff_argus_proto:
            payload["argus_proto"] = eff_argus_proto
        if hw_model:
            payload["hw_model"] = hw_model
        if sign_count > 0:
            payload["sign_count"] = sign_count
        _apply_optional_signing_ids(payload, aid=aid, license_id=license_id)
        resp = self._client.post(f"{self._url}/v1/sign", json=payload)
        self._record_quota(resp)
        _handle_error(resp)
        data = resp.json()
        guard_omitted = data.get("guard_omitted") if isinstance(data, dict) else None
        if isinstance(guard_omitted, list):
            self.last_guard_omitted = [str(x) for x in guard_omitted]
        else:
            self.last_guard_omitted = []
        if self.last_guard_omitted:
            log.warning("signing server omitted guards: %s", self.last_guard_omitted)
        else:
            log.debug("signing server guard_omitted: %s", self.last_guard_omitted)
        return data["headers"], data["ts"]

    def register(
        self,
        *,
        payload_json: str,
        query_string: str,
        cookie_string: str = "",
    ) -> tuple[bytes, dict[str, str], int]:
        """TTEncrypt + sign for device_register in one call.

        Returns (encrypted_body, sign_headers, timestamp).
        """
        resp = self._client.post(f"{self._url}/v1/register", json={
            "payload_json": payload_json,
            "query_string": query_string,
            "cookie_string": cookie_string,
        })
        self._record_quota(resp)
        _handle_error(resp)
        data = resp.json()
        return (
            base64.b64decode(data["encrypted_body_b64"]),
            data["sign_headers"],
            data["ts"],
        )

    def ttencrypt(self, data: bytes) -> bytes:
        """Encrypt a raw payload via the signing server's /v1/ttencrypt endpoint."""
        resp = self._client.post(f"{self._url}/v1/ttencrypt", json={
            "data_b64": base64.b64encode(data).decode(),
        })
        self._record_quota(resp)
        _handle_error(resp)
        return base64.b64decode(resp.json()["encrypted_b64"])

    def build_mssdk(
        self,
        *,
        endpoint: str,
        device: dict | None = None,
        ts_ms: int | None = None,
    ) -> dict:
        """Build an encrypted Android MSSDK request body via /v1/mssdk/build."""
        body: dict = {"endpoint": endpoint, "device": device or {}}
        if ts_ms is not None:
            body["ts_ms"] = ts_ms
        resp = self._client.post(f"{self._url}/v1/mssdk/build", json=body)
        self._record_quota(resp)
        _handle_error(resp)
        return resp.json()

    def parse_mssdk(self, *, data: bytes, endpoint: str = "auto") -> dict:
        """Decrypt and parse a binary MSSDK server response via /v1/mssdk/parse."""
        resp = self._client.post(f"{self._url}/v1/mssdk/parse", json={
            "body_b64": base64.b64encode(data).decode(),
            "endpoint": endpoint,
        })
        self._record_quota(resp)
        _handle_error(resp)
        return resp.json().get("parsed", {})

    def creator_posts(
        self,
        sec_user_id: str,
        max_cursor: int = 0,
        count: int = 20,
    ) -> dict[str, Any]:
        """Fetch one page of a creator's posts via ``GET /v1/data/creator_posts``.

        Managed read-only endpoint (all plans incl. Free; 2 quota units charged on success).
        Returns the normalized page ``{aweme_list, has_more, max_cursor, cost}``.
        ``402 plan_required`` raises :class:`QuotaExceededError`; ``503`` raises
        :class:`ServerError` with the server's detail; ``last_quota`` is updated
        from ``X-Quota-*`` headers on every response.
        """
        params = _creator_posts_params(sec_user_id, max_cursor, count)
        resp = self._client.get(f"{self._url}/v1/data/creator_posts", params=params)
        self._record_quota(resp)
        _raise_for_creator_posts_error(resp)
        return _managed_read_body(resp, "creator_posts")

    def user_profile(
        self,
        username: str = "",
        sec_user_id: str = "",
        *,
        raw: bool = False,
    ) -> dict[str, Any]:
        """Fetch a TikTok user profile via ``GET /v1/data/user_profile``.

        Managed read-only endpoint (all plans incl. Free; 1 quota unit charged on success).
        Provide ``username`` (whitespace and leading ``@`` are stripped) and/or
        ``sec_user_id``; only non-empty parameters are sent. Returns the
        normalized ``{user, cost}`` response, or the raw parsed JSON object when
        ``raw=True``. ``402 plan_required``/``quota_exceeded`` raise
        :class:`QuotaExceededError`, ``503`` raises :class:`ServerError` and
        malformed 200 payloads raise :class:`ServerError`. ``last_quota`` is
        updated from ``X-Quota-*`` headers on every response.
        """
        params = _user_profile_params(username, sec_user_id)
        resp = self._client.get(f"{self._url}/v1/data/user_profile", params=params)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, "user_profile")
        data = _managed_read_body(resp, "user_profile")
        return _normalize_user_profile_data(resp, data, raw=bool(raw))

    def comments(
        self,
        aweme_id: str,
        cursor: int = 0,
        count: int = 20,
        *,
        raw: bool = False,
    ) -> dict[str, Any]:
        """Fetch one page of comments via ``GET /v1/data/comments``.

        Managed read-only endpoint (all plans incl. Free; 2 quota units charged on success,
        including an empty valid ``comments`` list). Returns the normalized
        ``{comments, cursor, has_more, cost}`` response, or the raw parsed JSON
        object when ``raw=True``. Error mapping and ``X-Quota-*`` tracking match
        :meth:`user_profile`/:meth:`creator_posts`.
        """
        params = _comments_params(aweme_id, cursor, count)
        resp = self._client.get(f"{self._url}/v1/data/comments", params=params)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, "comments")
        data = _managed_read_body(resp, "comments")
        return _normalize_comments_data(resp, data, raw=bool(raw))

    def video_detail(self, aweme_id: str | int) -> dict[str, Any]:
        """Fetch full video detail via ``GET /v1/data/video_detail``.

        Managed read-only endpoint (all plans incl. Free and paid; 1 quota unit
        charged on success; failed reads are not charged). Returns the server
        JSON object as-is (``aweme_id``, ``desc``, ``create_time``, ``author``,
        ``video``, ``statistics``, ``music``, ``text_extra``, ``source``, ``cost``).
        Error mapping and ``X-Quota-*`` tracking match :meth:`user_profile`/`comments`.
        """
        params = _video_detail_params(aweme_id)
        resp = self._client.get(f"{self._url}/v1/data/video_detail", params=params)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, "video_detail")
        return _managed_read_body(resp, "video_detail")

    def transcript(self, aweme_id: str | int, lang: str = "") -> dict[str, Any]:
        """Fetch parsed subtitles/transcript via ``GET /v1/data/transcript``.

        Managed read-only endpoint (all plans incl. Free and paid; 1 quota unit
        charged on success; failed reads are not charged). Optional ``lang``
        (e.g. ``eng-US``) is sent only when non-empty; the server auto-selects
        otherwise. Returns the server JSON object as-is (``aweme_id``,
        ``language``, ``format``, ``cues``, ``text``, ``tracks``, ``webvtt``,
        ``source``, ``cost``). A video without captions returns a valid empty
        transcript (charged 1 unit). Error mapping and ``X-Quota-*`` tracking match
        :meth:`user_profile`/`comments`.
        """
        params = _transcript_params(aweme_id, lang)
        resp = self._client.get(f"{self._url}/v1/data/transcript", params=params)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, "transcript")
        return _managed_read_body(resp, "transcript")

    def _social_post(
        self, path: str, endpoint: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        resp = self._client.post(f"{self._url}/v1/{path}", json=payload)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, endpoint)
        return _managed_read_body(resp, endpoint)

    def social_follow(
        self,
        user_id: str | int = "",
        sec_user_id: str | int = "",
        action: int = 1,
        channel_id: int = 3,
        from_from: int = -1,
        account_uid: str = "default",
    ) -> dict[str, Any]:
        """Enqueue a follow/unfollow on the hosted sticky-write worker.

        Calls ``POST /v1/social/follow``. ``action=1`` follows, ``action=0``
        unfollows; at least one of ``user_id``/``sec_user_id`` is required.
        Paid plans only: ``402 plan_required`` raises :class:`QuotaExceededError`;
        an unattached/unhealthy worker returns ``503`` and raises
        :class:`ServerError` with the server's detail. ``last_quota`` is updated
        from ``X-Quota-*`` headers on every response.
        """
        payload = _social_follow_payload(
            user_id, sec_user_id, action, channel_id, from_from, account_uid,
        )
        return self._social_post("social/follow", "social_follow", payload)

    def social_like(
        self,
        aweme_id: str | int,
        action: int = 1,
        account_uid: str = "default",
    ) -> dict[str, Any]:
        """Enqueue a like/unlike on the hosted sticky-write worker."""
        payload = _social_aweme_payload(
            "social_like", aweme_id, action=action, account_uid=account_uid,
        )
        return self._social_post("social/like", "social_like", payload)

    def social_comment(
        self,
        aweme_id: str | int,
        text: str,
        account_uid: str = "default",
    ) -> dict[str, Any]:
        """Enqueue a comment on the hosted sticky-write worker."""
        payload = _social_comment_payload(aweme_id, text, account_uid)
        return self._social_post("social/comment", "social_comment", payload)

    def social_collect(
        self,
        aweme_id: str | int,
        action: int = 1,
        account_uid: str = "default",
    ) -> dict[str, Any]:
        """Enqueue a collect/uncollect (favorites) on the hosted sticky-write worker."""
        payload = _social_aweme_payload(
            "social_collect", aweme_id, action=action, account_uid=account_uid,
        )
        return self._social_post("social/collect", "social_collect", payload)

    def social_status(self, job_id: int | str) -> dict[str, Any]:
        """Poll a hosted sticky-write job via ``GET /v1/social/status/{job_id}``."""
        job = _social_job_id(job_id)
        endpoint = "social_status"
        resp = self._client.get(f"{self._url}/v1/social/status/{job}")
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, endpoint)
        return _managed_read_body(resp, endpoint)

    def iter_comments(
        self,
        aweme_id: str,
        max_pages: int = 10,
        *,
        count: int = 20,
        limit: int | None = None,
        cursor: int = 0,
    ) -> Iterator[dict[str, Any]]:
        """Yield individual comments across pages of :meth:`comments`.

        Arguments are validated eagerly: ``aweme_id`` non-empty, ``max_pages``
        >= 1, ``count`` 1..50, ``limit`` None or >= 1, ``cursor`` >= 0. Follows
        the page cursor while ``has_more`` is truthy, stopping at ``max_pages``,
        ``limit`` items, an empty page, a falsy ``has_more``, or when the cursor
        is missing or stops advancing. Each fetched page costs 2 quota units.
        """
        aweme, start_cursor, page_size, pages, max_items = _iter_comments_args(
            aweme_id, max_pages, count, limit, cursor,
        )
        return self._iter_comments(
            aweme,
            cursor=start_cursor,
            count=page_size,
            max_pages=pages,
            limit=max_items,
        )

    def _iter_comments(
        self,
        aweme_id: str,
        *,
        cursor: int,
        count: int,
        max_pages: int,
        limit: int | None,
    ) -> Iterator[dict[str, Any]]:
        current = cursor
        yielded = 0
        page_idx = 0
        while page_idx < max_pages:
            page = self.comments(aweme_id, cursor=current, count=count)
            items, next_cursor, has_more = _comments_page_items(page, current)
            page_idx += 1
            if not items:
                return
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if not has_more or next_cursor is None or next_cursor == current:
                return
            current = next_cursor

    def _resolve_creator_sec_user_id(
        self, value: str, is_sec: bool, *, endpoint: str
    ) -> str:
        if is_sec:
            return value
        profile = self.user_profile(username=value)
        sec = _extract_sec_uid_from_profile(profile)
        if not sec:
            raise InvalidRequest(
                f"{endpoint}: could not resolve username {value!r} to a sec_user_id"
            )
        return sec

    def iter_creator_posts(
        self,
        sec_user_id: str,
        max_pages: int | None = 10,
        *,
        count: int = 20,
        limit: int | None = None,
        max_items: int | None = None,
        max_cursor: int = 0,
    ) -> Iterator[dict[str, Any]]:
        """Yield individual posts across pages of :meth:`creator_posts`.

        Accepts either a ``sec_user_id`` (``MS4wLjAB...``) or a TikTok
        ``username``/``@handle`` (resolved via :meth:`user_profile` before the
        first page request). Follows ``max_cursor`` while ``has_more`` is
        truthy, stopping at ``max_pages`` (``None`` = no page cap), ``limit`` /
        ``max_items``, an empty page, or when the cursor repeats/cycles.
        Each fetched page costs 2 quota units (plus 1 unit if resolving a
        handle).
        """
        value, is_sec, start_cursor, page_size, pages, eff_limit = _iter_creator_posts_args(
            sec_user_id, max_pages, count, limit, max_cursor, max_items=max_items,
        )
        return self._iter_creator_posts(
            value,
            is_sec=is_sec,
            max_cursor=start_cursor,
            count=page_size,
            max_pages=pages,
            limit=eff_limit,
        )

    def _iter_creator_posts(
        self,
        identifier: str,
        *,
        is_sec: bool,
        max_cursor: int,
        count: int,
        max_pages: int | None,
        limit: int | None,
    ) -> Iterator[dict[str, Any]]:
        if (limit is not None and limit <= 0) or (max_pages is not None and max_pages <= 0):
            return
        sec_uid = self._resolve_creator_sec_user_id(
            identifier, is_sec, endpoint="iter_creator_posts",
        )
        cursor = max_cursor
        seen_cursors: set[int] = {cursor}
        yielded = 0
        page_idx = 0
        while max_pages is None or page_idx < max_pages:
            page = self.creator_posts(sec_uid, max_cursor=cursor, count=count)
            items, next_cursor, has_more = _creator_posts_page_items(page, cursor)
            page_idx += 1
            if not items:
                return
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if not has_more or next_cursor is None or next_cursor in seen_cursors:
                return
            seen_cursors.add(next_cursor)
            cursor = next_cursor

    def all_creator_posts(
        self,
        sec_user_id: str,
        *,
        max_pages: int | None = 50,
        count: int = 20,
        max_items: int | None = None,
        max_cursor: int = 0,
    ) -> list[dict[str, Any]]:
        """Fetch all posts for a creator as a list.

        Accepts a ``sec_user_id`` (``MS4wLjAB...``) or ``username``/``@handle``
        and automatically paginates until exhaustion, an empty page, a
        repeated/cyclic cursor, ``max_pages`` (default ``50``), or
        ``max_items``.
        """
        value, is_sec, start_cursor, page_size, pages, eff_limit = (
            _validate_creator_posts_pagination(
                sec_user_id,
                max_pages,
                count,
                max_items,
                max_cursor,
                endpoint="all_creator_posts",
            )
        )
        return list(
            self._iter_creator_posts(
                value,
                is_sec=is_sec,
                max_cursor=start_cursor,
                count=page_size,
                max_pages=pages,
                limit=eff_limit,
            )
        )

    def full_profile_with_posts(
        self,
        identifier: str,
        *,
        max_pages: int | None = 50,
        count: int = 20,
        max_items: int | None = None,
        max_cursor: int = 0,
        raw_profile: bool = False,
    ) -> dict[str, Any]:
        """Fetch a creator's profile and all paginated posts in one call.

        Accepts a ``sec_user_id`` (``MS4wLjAB...``) or ``username``/``@handle``.
        Calls :meth:`user_profile` once (no double charge for handle
        resolution), then paginates :meth:`creator_posts` until exhaustion, an
        empty page, a repeated/cyclic cursor, ``max_pages`` (default ``50``),
        or ``max_items``. Returns ``{user, sec_user_id, posts, post_count,
        pages_fetched, has_more, next_cursor, cost}``.
        """
        value, is_sec, start_cursor, page_size, pages, eff_limit = (
            _validate_creator_posts_pagination(
                identifier,
                max_pages,
                count,
                max_items,
                max_cursor,
                endpoint="full_profile_with_posts",
            )
        )
        if is_sec:
            profile = self.user_profile(sec_user_id=value, raw=raw_profile)
        else:
            profile = self.user_profile(username=value, raw=raw_profile)
        extracted_sec = _extract_sec_uid_from_profile(profile)
        sec_uid = extracted_sec or (value if is_sec else "")
        if not sec_uid:
            raise InvalidRequest(
                f"full_profile_with_posts: could not resolve username {value!r} to a sec_user_id"
            )
        user = profile.get("user") if isinstance(profile, dict) else {}
        if not isinstance(user, dict):
            user = {}
        total_cost = _int_field(profile.get("cost"), _USER_PROFILE_COST) if isinstance(profile, dict) else _USER_PROFILE_COST
        posts: list[dict[str, Any]] = []
        pages_fetched = 0
        cursor = start_cursor
        final_cursor = start_cursor
        final_has_more = False
        seen_cursors: set[int] = {cursor}
        if (eff_limit is None or eff_limit > 0) and (pages is None or pages > 0):
            while pages is None or pages_fetched < pages:
                page = self.creator_posts(sec_uid, max_cursor=cursor, count=page_size)
                pages_fetched += 1
                if isinstance(page, dict):
                    total_cost += _int_field(page.get("cost"), 2)
                keep_going, final_cursor, final_has_more = _creator_posts_step(
                    page,
                    cursor=cursor,
                    seen_cursors=seen_cursors,
                    posts=posts,
                    max_items=eff_limit,
                )
                if not keep_going:
                    break
                seen_cursors.add(final_cursor)
                cursor = final_cursor
        return {
            "user": user,
            "sec_user_id": sec_uid,
            "posts": posts,
            "post_count": len(posts),
            "pages_fetched": pages_fetched,
            "has_more": final_has_more,
            "next_cursor": final_cursor,
            "cost": total_cost,
        }

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class AsyncRemoteSigner:
    """Async counterpart of :class:`RemoteSigner` backed by ``httpx.AsyncClient``."""

    def __init__(
        self,
        server_url: str,
        api_key: str | None = None,
        *,
        timeout: float = 5.0,
    ):
        self._url = server_url.rstrip("/")
        self._api_key = api_key
        self.last_quota: QuotaStatus | None = None
        self.last_guard_omitted: list[str] = []
        self._quota_warned: set[str] = set()
        headers = {
            "Content-Type": "application/json",
            "X-SDK-Version": __version__,
        }
        if api_key:
            headers["X-API-Key"] = api_key
        self._client = httpx.AsyncClient(timeout=timeout, headers=headers)

    def _record_quota(self, resp: httpx.Response) -> None:
        record_quota_from_response(self, resp)

    async def check_auth(self) -> dict[str, Any]:
        """Check API key validity and current quota via ``GET /v1/auth/check``."""
        resp = await self._client.get(f"{self._url}/v1/auth/check")
        self._record_quota(resp)
        _handle_error(resp)
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def sign(
        self,
        *,
        query_string: str = "",
        body: bytes | None = None,
        cookie_string: str = "",
        path: str = "/",
        method: str = "GET",
        full_sign: bool = True,
        skip_app_id: bool = False,
        device_id: str = "",
        install_id: str = "",
        device_type: str = "",
        device_brand: str = "",
        device_platform: str = "",
        os_version: str = "",
        channel: str = "",
        app_version: str = "",
        version_code: str = "",
        manifest_version_code: str = "",
        device_token: str = "",
        dtoken_sign: str = "",
        token: str = "",
        ts_sign: str = "",
        guard_priv_d: str = "",
        mssdk: dict | None = None,
        record: dict | None = None,
        hw_model: str = "",
        sign_count: int = 0,
        mode: str = "default",
        argus_proto: dict | None = None,
        dyn_version: int | None = None,
        k: int | None = None,
        aid: str | int | None = None,
        license_id: int | str | None = None,
    ) -> tuple[dict[str, str], int]:
        payload = {
            "query_string": query_string,
            "body_b64": base64.b64encode(body).decode() if body else None,
            "cookie_string": cookie_string,
            "path": path,
            "method": method,
            "full_sign": full_sign,
            "skip_app_id": skip_app_id,
            "device_id": device_id,
            "install_id": install_id,
            "device_type": device_type,
            "device_brand": device_brand,
            "channel": channel,
            "app_version": app_version,
            "version_code": version_code,
            "manifest_version_code": manifest_version_code,
            "device_token": device_token,
            "dtoken_sign": dtoken_sign,
            "token": token,
            "ts_sign": ts_sign,
        }
        norm_guard_priv_d = (
            bytes(guard_priv_d).hex()
            if isinstance(guard_priv_d, (bytes, bytearray))
            else str(guard_priv_d or "").strip()
        )
        if device_platform:
            payload["device_platform"] = device_platform
        if os_version:
            payload["os_version"] = os_version
        if norm_guard_priv_d:
            payload["guard_priv_d"] = norm_guard_priv_d
        if mssdk:
            payload["mssdk"] = mssdk
        if record:
            payload["record"] = record
        if mode and mode != "default":
            payload["mode"] = mode
        eff_argus_proto = dict(argus_proto) if argus_proto else {}
        if dyn_version is not None or k is not None:
            effective_k = dyn_version if dyn_version is not None else k
            if (
                isinstance(effective_k, bool)
                or not isinstance(effective_k, int)
                or not (1 <= effective_k <= 8)
            ):
                raise ValueError(
                    f"dyn_version/k must be an int in [1, 8], got {effective_k!r}"
                )
            eff_argus_proto["dyn_version"] = effective_k
        if eff_argus_proto:
            payload["argus_proto"] = eff_argus_proto
        if hw_model:
            payload["hw_model"] = hw_model
        if sign_count > 0:
            payload["sign_count"] = sign_count
        _apply_optional_signing_ids(payload, aid=aid, license_id=license_id)
        resp = await self._client.post(f"{self._url}/v1/sign", json=payload)
        self._record_quota(resp)
        _handle_error(resp)
        data = resp.json()
        guard_omitted = data.get("guard_omitted") if isinstance(data, dict) else None
        if isinstance(guard_omitted, list):
            self.last_guard_omitted = [str(x) for x in guard_omitted]
        else:
            self.last_guard_omitted = []
        if self.last_guard_omitted:
            log.warning("signing server omitted guards: %s", self.last_guard_omitted)
        else:
            log.debug("signing server guard_omitted: %s", self.last_guard_omitted)
        return data["headers"], data["ts"]

    async def ttencrypt(self, data: bytes) -> bytes:
        """Encrypt a raw payload via the signing server's /v1/ttencrypt endpoint."""
        resp = await self._client.post(f"{self._url}/v1/ttencrypt", json={
            "data_b64": base64.b64encode(data).decode(),
        })
        self._record_quota(resp)
        _handle_error(resp)
        return base64.b64decode(resp.json()["encrypted_b64"])

    async def build_mssdk(
        self,
        *,
        endpoint: str,
        device: dict | None = None,
        ts_ms: int | None = None,
    ) -> dict:
        """Build an encrypted Android MSSDK request body via /v1/mssdk/build."""
        body: dict = {"endpoint": endpoint, "device": device or {}}
        if ts_ms is not None:
            body["ts_ms"] = ts_ms
        resp = await self._client.post(f"{self._url}/v1/mssdk/build", json=body)
        self._record_quota(resp)
        _handle_error(resp)
        return resp.json()

    async def parse_mssdk(self, *, data: bytes, endpoint: str = "auto") -> dict:
        """Decrypt and parse a binary MSSDK server response via /v1/mssdk/parse."""
        resp = await self._client.post(f"{self._url}/v1/mssdk/parse", json={
            "body_b64": base64.b64encode(data).decode(),
            "endpoint": endpoint,
        })
        self._record_quota(resp)
        _handle_error(resp)
        return resp.json().get("parsed", {})

    async def creator_posts(
        self,
        sec_user_id: str,
        max_cursor: int = 0,
        count: int = 20,
    ) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.creator_posts`."""
        params = _creator_posts_params(sec_user_id, max_cursor, count)
        resp = await self._client.get(f"{self._url}/v1/data/creator_posts", params=params)
        self._record_quota(resp)
        _raise_for_creator_posts_error(resp)
        return _managed_read_body(resp, "creator_posts")

    async def user_profile(
        self,
        username: str = "",
        sec_user_id: str = "",
        *,
        raw: bool = False,
    ) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.user_profile`."""
        params = _user_profile_params(username, sec_user_id)
        resp = await self._client.get(f"{self._url}/v1/data/user_profile", params=params)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, "user_profile")
        data = _managed_read_body(resp, "user_profile")
        return _normalize_user_profile_data(resp, data, raw=bool(raw))

    async def comments(
        self,
        aweme_id: str,
        cursor: int = 0,
        count: int = 20,
        *,
        raw: bool = False,
    ) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.comments`."""
        params = _comments_params(aweme_id, cursor, count)
        resp = await self._client.get(f"{self._url}/v1/data/comments", params=params)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, "comments")
        data = _managed_read_body(resp, "comments")
        return _normalize_comments_data(resp, data, raw=bool(raw))

    async def video_detail(self, aweme_id: str | int) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.video_detail`."""
        params = _video_detail_params(aweme_id)
        resp = await self._client.get(f"{self._url}/v1/data/video_detail", params=params)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, "video_detail")
        return _managed_read_body(resp, "video_detail")

    async def transcript(self, aweme_id: str | int, lang: str = "") -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.transcript`."""
        params = _transcript_params(aweme_id, lang)
        resp = await self._client.get(f"{self._url}/v1/data/transcript", params=params)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, "transcript")
        return _managed_read_body(resp, "transcript")

    async def _social_post(
        self, path: str, endpoint: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        resp = await self._client.post(f"{self._url}/v1/{path}", json=payload)
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, endpoint)
        return _managed_read_body(resp, endpoint)

    async def social_follow(
        self,
        user_id: str | int = "",
        sec_user_id: str | int = "",
        action: int = 1,
        channel_id: int = 3,
        from_from: int = -1,
        account_uid: str = "default",
    ) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.social_follow`."""
        payload = _social_follow_payload(
            user_id, sec_user_id, action, channel_id, from_from, account_uid,
        )
        return await self._social_post("social/follow", "social_follow", payload)

    async def social_like(
        self,
        aweme_id: str | int,
        action: int = 1,
        account_uid: str = "default",
    ) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.social_like`."""
        payload = _social_aweme_payload(
            "social_like", aweme_id, action=action, account_uid=account_uid,
        )
        return await self._social_post("social/like", "social_like", payload)

    async def social_comment(
        self,
        aweme_id: str | int,
        text: str,
        account_uid: str = "default",
    ) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.social_comment`."""
        payload = _social_comment_payload(aweme_id, text, account_uid)
        return await self._social_post("social/comment", "social_comment", payload)

    async def social_collect(
        self,
        aweme_id: str | int,
        action: int = 1,
        account_uid: str = "default",
    ) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.social_collect`."""
        payload = _social_aweme_payload(
            "social_collect", aweme_id, action=action, account_uid=account_uid,
        )
        return await self._social_post("social/collect", "social_collect", payload)

    async def social_status(self, job_id: int | str) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.social_status`."""
        job = _social_job_id(job_id)
        endpoint = "social_status"
        resp = await self._client.get(f"{self._url}/v1/social/status/{job}")
        self._record_quota(resp)
        _raise_for_managed_read_error(resp, endpoint)
        return _managed_read_body(resp, endpoint)

    def iter_comments(
        self,
        aweme_id: str,
        max_pages: int = 10,
        *,
        count: int = 20,
        limit: int | None = None,
        cursor: int = 0,
    ) -> AsyncIterator[dict[str, Any]]:
        """Async counterpart of :meth:`RemoteSigner.iter_comments`."""
        aweme, start_cursor, page_size, pages, max_items = _iter_comments_args(
            aweme_id, max_pages, count, limit, cursor,
        )
        return self._iter_comments(
            aweme,
            cursor=start_cursor,
            count=page_size,
            max_pages=pages,
            limit=max_items,
        )

    async def _iter_comments(
        self,
        aweme_id: str,
        *,
        cursor: int,
        count: int,
        max_pages: int,
        limit: int | None,
    ) -> AsyncIterator[dict[str, Any]]:
        current = cursor
        yielded = 0
        page_idx = 0
        while page_idx < max_pages:
            page = await self.comments(aweme_id, cursor=current, count=count)
            items, next_cursor, has_more = _comments_page_items(page, current)
            page_idx += 1
            if not items:
                return
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if not has_more or next_cursor is None or next_cursor == current:
                return
            current = next_cursor

    async def _resolve_creator_sec_user_id(
        self, value: str, is_sec: bool, *, endpoint: str
    ) -> str:
        if is_sec:
            return value
        profile = await self.user_profile(username=value)
        sec = _extract_sec_uid_from_profile(profile)
        if not sec:
            raise InvalidRequest(
                f"{endpoint}: could not resolve username {value!r} to a sec_user_id"
            )
        return sec

    def iter_creator_posts(
        self,
        sec_user_id: str,
        max_pages: int | None = 10,
        *,
        count: int = 20,
        limit: int | None = None,
        max_items: int | None = None,
        max_cursor: int = 0,
    ) -> AsyncIterator[dict[str, Any]]:
        """Async counterpart of :meth:`RemoteSigner.iter_creator_posts`."""
        value, is_sec, start_cursor, page_size, pages, eff_limit = _iter_creator_posts_args(
            sec_user_id, max_pages, count, limit, max_cursor, max_items=max_items,
        )
        return self._iter_creator_posts(
            value,
            is_sec=is_sec,
            max_cursor=start_cursor,
            count=page_size,
            max_pages=pages,
            limit=eff_limit,
        )

    async def _iter_creator_posts(
        self,
        identifier: str,
        *,
        is_sec: bool,
        max_cursor: int,
        count: int,
        max_pages: int | None,
        limit: int | None,
    ) -> AsyncIterator[dict[str, Any]]:
        if (limit is not None and limit <= 0) or (max_pages is not None and max_pages <= 0):
            return
        sec_uid = await self._resolve_creator_sec_user_id(
            identifier, is_sec, endpoint="iter_creator_posts",
        )
        cursor = max_cursor
        seen_cursors: set[int] = {cursor}
        yielded = 0
        page_idx = 0
        while max_pages is None or page_idx < max_pages:
            page = await self.creator_posts(sec_uid, max_cursor=cursor, count=count)
            items, next_cursor, has_more = _creator_posts_page_items(page, cursor)
            page_idx += 1
            if not items:
                return
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if not has_more or next_cursor is None or next_cursor in seen_cursors:
                return
            seen_cursors.add(next_cursor)
            cursor = next_cursor

    async def all_creator_posts(
        self,
        sec_user_id: str,
        *,
        max_pages: int | None = 50,
        count: int = 20,
        max_items: int | None = None,
        max_cursor: int = 0,
    ) -> list[dict[str, Any]]:
        """Async counterpart of :meth:`RemoteSigner.all_creator_posts`."""
        value, is_sec, start_cursor, page_size, pages, eff_limit = (
            _validate_creator_posts_pagination(
                sec_user_id,
                max_pages,
                count,
                max_items,
                max_cursor,
                endpoint="all_creator_posts",
            )
        )
        return [
            item
            async for item in self._iter_creator_posts(
                value,
                is_sec=is_sec,
                max_cursor=start_cursor,
                count=page_size,
                max_pages=pages,
                limit=eff_limit,
            )
        ]

    async def full_profile_with_posts(
        self,
        identifier: str,
        *,
        max_pages: int | None = 50,
        count: int = 20,
        max_items: int | None = None,
        max_cursor: int = 0,
        raw_profile: bool = False,
    ) -> dict[str, Any]:
        """Async counterpart of :meth:`RemoteSigner.full_profile_with_posts`."""
        value, is_sec, start_cursor, page_size, pages, eff_limit = (
            _validate_creator_posts_pagination(
                identifier,
                max_pages,
                count,
                max_items,
                max_cursor,
                endpoint="full_profile_with_posts",
            )
        )
        if is_sec:
            profile = await self.user_profile(sec_user_id=value, raw=raw_profile)
        else:
            profile = await self.user_profile(username=value, raw=raw_profile)
        extracted_sec = _extract_sec_uid_from_profile(profile)
        sec_uid = extracted_sec or (value if is_sec else "")
        if not sec_uid:
            raise InvalidRequest(
                f"full_profile_with_posts: could not resolve username {value!r} to a sec_user_id"
            )
        user = profile.get("user") if isinstance(profile, dict) else {}
        if not isinstance(user, dict):
            user = {}
        total_cost = _int_field(profile.get("cost"), _USER_PROFILE_COST) if isinstance(profile, dict) else _USER_PROFILE_COST
        posts: list[dict[str, Any]] = []
        pages_fetched = 0
        cursor = start_cursor
        final_cursor = start_cursor
        final_has_more = False
        seen_cursors: set[int] = {cursor}
        if (eff_limit is None or eff_limit > 0) and (pages is None or pages > 0):
            while pages is None or pages_fetched < pages:
                page = await self.creator_posts(sec_uid, max_cursor=cursor, count=page_size)
                pages_fetched += 1
                if isinstance(page, dict):
                    total_cost += _int_field(page.get("cost"), 2)
                keep_going, final_cursor, final_has_more = _creator_posts_step(
                    page,
                    cursor=cursor,
                    seen_cursors=seen_cursors,
                    posts=posts,
                    max_items=eff_limit,
                )
                if not keep_going:
                    break
                seen_cursors.add(final_cursor)
                cursor = final_cursor
        return {
            "user": user,
            "sec_user_id": sec_uid,
            "posts": posts,
            "post_count": len(posts),
            "pages_fetched": pages_fetched,
            "has_more": final_has_more,
            "next_cursor": final_cursor,
            "cost": total_cost,
        }

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()
