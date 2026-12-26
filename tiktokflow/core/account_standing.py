"""Account standing / suspension diagnostics (status_code=9).

TikTok risk control can suspend or ban an account right after signup.
Authenticated endpoints (``profile_self``, ``user/settings``, ...) then answer
HTTP 200 with envelope ``status_code=9`` and a generic status message
("temporarily suspended"), which says nothing about severity or appeal.

Two read-only endpoints carry the authoritative state:

* ``GET /tiktok/account/status/get/v1`` —
  ``account_status_info`` (localized title/description/links),
  ``account_appeal_info`` (``appeal_status``, ``appeal_url``).
* ``GET /tiktok/account/ban/detail/get/v1/`` —
  ``ban_infos``: list of ``{"ban_type": <int>}`` restrictions.

This module only parses responses and raises a typed error on demand; it
never calls TikTok and never attempts to bypass risk control.  Legitimate
remediation is an appeal through TikTok's own surfaces (``appeal_url`` when
non-empty, in-app appeal, or the support/community-guidelines links returned
in ``account_status_info``); phone/email binding or password reset are not
available while the account is suspended.
"""
from __future__ import annotations

from typing import Any

from ..errors import AccountSuspendedError

SUSPENDED_STATUS_CODE = 9


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _nested_text(node: Any) -> str:
    if isinstance(node, dict):
        return str(node.get("text") or "").strip()
    if isinstance(node, str):
        return node.strip()
    return ""


def _log_id(resp: Any) -> str:
    if isinstance(resp, dict):
        hdrs = resp.get("_headers")
        if isinstance(hdrs, dict):
            for k, v in hdrs.items():
                if str(k).lower() == "x-tt-logid" and v:
                    return str(v)
        log_pb = resp.get("log_pb")
        if isinstance(log_pb, dict) and log_pb.get("impr_id"):
            return str(log_pb["impr_id"])
    for attr in ("log_id",):
        val = getattr(resp, attr, "")
        if val:
            return str(val)
    return ""


def is_suspended_response(resp: Any) -> bool:
    """True when *resp* (dict envelope or exception) carries status_code=9."""
    if isinstance(resp, dict):
        return _as_int(resp.get("status_code")) == SUSPENDED_STATUS_CODE
    return _as_int(getattr(resp, "status_code", None)) == SUSPENDED_STATUS_CODE


def suspended_info(resp: Any) -> dict[str, Any]:
    """Normalized suspension metadata from an envelope or AccountSuspendedError."""
    if isinstance(resp, dict):
        status_code = _as_int(resp.get("status_code"))
        status_msg = str(resp.get("status_msg") or resp.get("message") or "")
        log_id = _log_id(resp)
    elif isinstance(resp, BaseException):
        status_code = _as_int(getattr(resp, "status_code", None))
        status_msg = str(
            getattr(resp, "status_msg", "") or getattr(resp, "message", "") or resp
        )
        log_id = _log_id(resp)
    else:
        status_code, status_msg, log_id = None, "", ""
    return {
        "suspended": status_code == SUSPENDED_STATUS_CODE,
        "status_code": status_code,
        "status_msg": status_msg,
        "log_id": log_id,
    }


def raise_if_suspended(resp: Any) -> Any:
    """Raise :class:`AccountSuspendedError` if *resp* has status_code=9.

    Returns *resp* unchanged otherwise, so it can wrap any envelope check.
    """
    if not is_suspended_response(resp):
        return resp
    info = suspended_info(resp)
    msg = info["status_msg"] or "account suspended (status_code=9)"
    raise AccountSuspendedError(
        msg,
        status_msg=info["status_msg"] or msg,
        log_id=info["log_id"],
        http_status=_as_int(resp.get("_http_status")) if isinstance(resp, dict) else None,
        code="9",
    )


def parse_account_status(resp: Any) -> dict[str, Any]:
    """Summarize ``/tiktok/account/status/get/v1`` (standing + appeal info)."""
    if not isinstance(resp, dict):
        return {
            "status_code": None,
            "blocked": False,
            "title": "",
            "description": "",
            "warning": "",
            "links": [],
            "appeal_status": None,
            "appeal_url": "",
            "log_id": "",
        }
    info = resp.get("account_status_info")
    info = info if isinstance(info, dict) else {}
    appeal = resp.get("account_appeal_info")
    appeal = appeal if isinstance(appeal, dict) else {}
    title = str(info.get("title") or "").strip()
    description = _nested_text(info.get("description_v2")) or str(
        info.get("description") or ""
    ).strip()
    warning = _nested_text(info.get("warning_v2")) or str(
        info.get("warning") or ""
    ).strip()
    links: list[dict[str, str]] = []
    warning_v2 = info.get("warning_v2")
    if isinstance(warning_v2, dict) and isinstance(warning_v2.get("links"), list):
        for item in warning_v2["links"]:
            if isinstance(item, dict) and (item.get("url") or item.get("link_text")):
                links.append({
                    "url": str(item.get("url") or ""),
                    "text": str(item.get("link_text") or ""),
                    "placeholder": str(item.get("placeholder") or ""),
                })
    return {
        "status_code": _as_int(resp.get("status_code")),
        "blocked": bool(title or description),
        "title": title,
        "description": description,
        "warning": warning,
        "links": links,
        "appeal_status": _as_int(appeal.get("appeal_status")),
        "appeal_url": str(appeal.get("appeal_url") or ""),
        "log_id": _log_id(resp),
    }


def parse_ban_detail(resp: Any) -> dict[str, Any]:
    """Summarize ``/tiktok/account/ban/detail/get/v1/`` (``ban_infos``)."""
    if not isinstance(resp, dict):
        return {"status_code": None, "banned": False, "ban_types": [],
                "ban_infos": [], "log_id": ""}
    infos = resp.get("ban_infos")
    infos = [i for i in infos if isinstance(i, dict)] if isinstance(infos, list) else []
    ban_types = [t for t in (_as_int(i.get("ban_type")) for i in infos) if t is not None]
    return {
        "status_code": _as_int(resp.get("status_code")),
        "banned": bool(infos),
        "ban_types": ban_types,
        "ban_infos": infos,
        "log_id": _log_id(resp),
    }


def summarize_suspension(
    profile_resp: Any = None,
    account_status_resp: Any = None,
    ban_detail_resp: Any = None,
) -> dict[str, Any]:
    """Combine profile + standing + ban-detail into one diagnostic report.

    ``suspended`` is True when any source indicates a restriction:
    profile/settings envelope with status_code=9, non-empty ``ban_infos``,
    or blocked ``account_status_info``.
    """
    profile = suspended_info(profile_resp) if profile_resp is not None else {
        "suspended": False, "status_code": None, "status_msg": "", "log_id": "",
    }
    standing = parse_account_status(account_status_resp)
    ban = parse_ban_detail(ban_detail_resp)
    suspended = bool(profile["suspended"] or standing["blocked"] or ban["banned"])
    return {
        "suspended": suspended,
        "status_code": profile["status_code"],
        "status_msg": profile["status_msg"],
        "log_id": profile["log_id"] or standing["log_id"] or ban["log_id"],
        "profile_suspended": profile["suspended"],
        "banned": ban["banned"],
        "ban_types": ban["ban_types"],
        "blocked": standing["blocked"],
        "title": standing["title"],
        "description": standing["description"],
        "warning": standing["warning"],
        "links": standing["links"],
        "appeal_status": standing["appeal_status"],
        "appeal_url": standing["appeal_url"],
    }
