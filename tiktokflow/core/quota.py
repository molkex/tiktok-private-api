"""Signing-server quota tracking, defensive header parsing, and error mapping."""
from __future__ import annotations

import warnings
from dataclasses import dataclass
from typing import Any, Mapping

from ..errors import (
    AuthError,
    InvalidRequest,
    ManagedReadUnavailableError,
    QuotaExceededError,
    RateLimitError,
    ServerError,
)

DEFAULT_UPGRADE_URL = "https://t.me/tiktok_private_api_bot?start=upgrade"


@dataclass(frozen=True)
class QuotaStatus:
    """Snapshot of signing-server plan and monthly/credit quota from ``X-Quota-*`` headers."""

    plan: str = ""
    limit: int | None = None
    remaining: int | None = None
    reset_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan": self.plan,
            "limit": self.limit,
            "remaining": self.remaining,
            "reset_at": self.reset_at,
        }


def _safe_str(val: Any) -> str:
    if isinstance(val, str):
        return val.strip()
    return ""


def _safe_reset(val: Any) -> str:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, int) and not isinstance(val, bool):
        return str(val)
    return ""


def _safe_int(val: Any) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            return int(s)
        except ValueError:
            return None
    return None


def _read_lower_headers(headers: Any) -> dict[str, str]:
    """Extract lowercase string headers while safely ignoring MagicMocks or invalid objects."""
    if headers is None:
        return {}
    out: dict[str, str] = {}
    if isinstance(headers, Mapping):
        items = headers.items()
    else:
        items_fn = getattr(headers, "items", None)
        if not callable(items_fn):
            return {}
        try:
            raw_items = items_fn()
            items = list(raw_items) if hasattr(raw_items, "__iter__") else []
        except Exception:
            return {}
    for pair in items:
        if not isinstance(pair, tuple) or len(pair) != 2:
            continue
        k, v = pair
        if isinstance(k, str) and isinstance(v, (str, int)) and not isinstance(v, bool):
            out[k.lower()] = str(v).strip()
    return out


def parse_quota_headers(headers: Any) -> QuotaStatus | None:
    """Parse ``X-Plan``, ``X-Quota-Limit``, ``X-Quota-Remaining``, ``X-Quota-Reset``.

    Returns ``None`` if no valid quota headers are present (safe on mocks).
    """
    hdrs = _read_lower_headers(headers)
    if not hdrs:
        return None

    plan = _safe_str(hdrs.get("x-plan", ""))
    limit = _safe_int(hdrs.get("x-quota-limit"))
    remaining = _safe_int(hdrs.get("x-quota-remaining"))
    reset_at = _safe_str(hdrs.get("x-quota-reset", ""))

    if not plan and limit is None and remaining is None and not reset_at:
        return None

    return QuotaStatus(
        plan=plan,
        limit=limit,
        remaining=remaining,
        reset_at=reset_at,
    )


def maybe_warn_quota(
    status: QuotaStatus | None,
    *,
    warned: set[str] | None = None,
    threshold: float = 0.2,
) -> bool:
    """Emit one ``UserWarning`` when remaining quota drops to <= 20% of limit."""
    if status is None or status.limit is None or status.limit <= 0 or status.remaining is None:
        return False
    if status.remaining > status.limit * threshold:
        return False

    dedup_key = f"{status.plan}:{status.reset_at}:{status.limit}"
    if warned is not None:
        if dedup_key in warned:
            return False
        warned.add(dedup_key)

    plan_label = status.plan or "free"
    reset_note = f" (resets {status.reset_at})" if status.reset_at else ""
    warnings.warn(
        f"tiktokflow quota low on plan {plan_label!r}: {status.remaining}/{status.limit} "
        f"requests remaining{reset_note}. Upgrade via @tiktok_private_api_bot (/upgrade).",
        UserWarning,
        stacklevel=3,
    )
    return True


def _safe_json_dict(resp: Any) -> dict[str, Any]:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _safe_retry_after(headers: dict[str, str]) -> float | None:
    raw = headers.get("retry-after", "")
    if not raw:
        return None
    try:
        val = float(raw)
        return val if val >= 0 else None
    except ValueError:
        return None


def parse_retry_after(headers: Any) -> float | None:
    """Parse numeric ``Retry-After`` header seconds safely (returns ``None`` if absent/invalid)."""
    return _safe_retry_after(_read_lower_headers(headers))


def record_quota_from_response(signer: Any, resp: Any) -> QuotaStatus | None:
    """Update ``signer.last_quota`` from response headers and warn once at <=20% remaining."""
    q = parse_quota_headers(getattr(resp, "headers", None))
    if q is None:
        return None
    signer.last_quota = q
    status_code = getattr(resp, "status_code", 200)
    if isinstance(status_code, int) and status_code < 400:
        warned = getattr(signer, "_quota_warned", None)
        maybe_warn_quota(q, warned=warned if isinstance(warned, set) else None)
    return q


def raise_for_signer_error(resp: Any, *, prefix: str = "signing server") -> None:
    """Map signing-server HTTP status codes (401/402/403/429/5xx) to SDK exceptions."""
    status = getattr(resp, "status_code", 200)
    hdrs = _read_lower_headers(getattr(resp, "headers", None))
    q = parse_quota_headers(getattr(resp, "headers", None))

    if status in (402, 429):
        body = _safe_json_dict(resp)
        err_code = _safe_str(body.get("error") or body.get("code") or "")
        detail = _safe_str(body.get("detail") or body.get("message") or "")
        if status == 402 or err_code == "quota_exceeded":
            plan = _safe_str(body.get("plan")) or (q.plan if q else "")
            limit = _safe_int(body.get("limit"))
            if limit is None and q is not None:
                limit = q.limit
            remaining = _safe_int(body.get("remaining"))
            if remaining is None:
                remaining = q.remaining if q is not None and q.remaining is not None else 0
            raw_reset = body.get("reset_at")
            if raw_reset is None:
                raw_reset = body.get("reset")
            reset_at = _safe_reset(raw_reset) or (q.reset_at if q else "")
            upgrade_url = _safe_str(body.get("upgrade_url")) or DEFAULT_UPGRADE_URL
            plan_label = plan or "free"
            limit_str = f" (limit={limit})" if limit is not None else ""
            reset_str = f" resets {reset_at};" if reset_at else ""
            msg = f"{prefix}: monthly quota exceeded on plan {plan_label!r}{limit_str}.{reset_str} Upgrade at {upgrade_url}"
            if detail and detail != "quota_exceeded":
                msg = f"{prefix}: {detail} (plan={plan_label!r}; upgrade at {upgrade_url})"
            raise QuotaExceededError(
                msg,
                plan=plan,
                limit=limit,
                remaining=remaining,
                reset_at=reset_at,
                upgrade_url=upgrade_url,
                code="quota_exceeded",
                http_status=status,
            )
        if not detail:
            raw_text = getattr(resp, "text", "")
            detail = raw_text.strip() if isinstance(raw_text, str) and raw_text.strip() else "rate limit exceeded"
        raise RateLimitError(
            f"{prefix}: {detail}",
            retry_after=_safe_retry_after(hdrs),
            http_status=429,
        )

    if status in (401, 403):
        raise AuthError(f"{prefix}: invalid or revoked API key", http_status=status)
    if isinstance(status, int) and status >= 500:
        body = _safe_json_dict(resp)
        err_code = _safe_str(body.get("error") or body.get("code") or "") or None
        detail = _safe_str(body.get("detail") or body.get("message") or "")
        retry_after = _safe_retry_after(hdrs)
        msg = f"{prefix} error: {status}"
        if detail:
            msg = f"{msg}: {detail}"
        elif err_code:
            msg = f"{msg}: {err_code}"
        if status == 503 and err_code == "managed_read_unavailable":
            raise ManagedReadUnavailableError(
                msg,
                code=err_code,
                retry_after=retry_after,
                charged=False,
                http_status=503,
            )
        raise ServerError(msg, code=err_code, retry_after=retry_after, http_status=status)
    if isinstance(status, int) and status < 400:
        return
    if getattr(resp, "_request", None) is not None:
        resp.raise_for_status()
    raise InvalidRequest(f"{prefix} error: {status}", http_status=status if isinstance(status, int) else None)
