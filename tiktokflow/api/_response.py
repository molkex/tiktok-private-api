"""Shared checks for transport metadata and API error envelopes."""
from __future__ import annotations

from typing import Any


def has_error(response: dict[str, Any]) -> bool:
    """Reject missing payloads and explicit errors. Side effects need independent verification."""
    payload = response.keys() - {"_headers", "_http_status"}
    if not payload or (payload == {"data"} and not response["data"]):
        return True
    status = response.get("_http_status")
    if status is not None and (not isinstance(status, int) or not 200 <= status < 300):
        return True
    for data in (response, response.get("data")):
        if not isinstance(data, dict):
            continue
        if data.get("_empty") or data.get("error"):
            return True
        if data.get("ok") is False or data.get("success") is False:
            return True
        if str(data.get("message", "")).strip().lower() in ("error", "failed", "failure", "fail"):
            return True
        for field in ("status_code", "statusCode", "error_code", "errorCode", "err_no"):
            if field in data and str(data[field]) != "0":
                return True
    return False
