"""Web signing protocol and remote X-Bogus / X-Gnarly signer client."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from ..errors import AuthError, RateLimitError, ServerError


@dataclass(frozen=True)
class WebSignature:
    """Signature artifacts returned for a TikTok Web API request."""

    signed_url: str
    x_bogus: str = ""
    x_gnarly: str = ""
    ms_token: str = ""


class WebSigner(Protocol):
    """Protocol for Web request signers returning WebSignature."""

    def sign(
        self,
        url: str,
        *,
        body: str = "",
        user_agent: str = "",
        timestamp: int | None = None,
        canvas_value: int = 0,
    ) -> WebSignature: ...


def _handle_error(resp: httpx.Response) -> None:
    if resp.status_code == 429:
        ct = resp.headers.get("content-type", "")
        detail = resp.json().get("detail", "rate limit exceeded") if ct.startswith("application/json") else resp.text
        raise RateLimitError(f"web signing server: {detail}", http_status=429)
    if resp.status_code in (401, 403):
        raise AuthError("web signing server: invalid or revoked API key", http_status=resp.status_code)
    if resp.status_code >= 500:
        raise ServerError(f"web signing server error: {resp.status_code}", http_status=resp.status_code)
    resp.raise_for_status()


class RemoteWebSigner:
    """Calls a remote web signing endpoint (e.g. /algorithm/signature) for X-Bogus & X-Gnarly."""

    def __init__(
        self,
        server_url: str,
        api_key: str | None = None,
        *,
        endpoint: str = "/algorithm/signature",
        timeout: float = 10.0,
    ) -> None:
        self._url = server_url.rstrip("/")
        self._endpoint = "/" + endpoint.lstrip("/")
        self._api_key = api_key
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["x-api-key"] = api_key
        self._client = httpx.Client(timeout=timeout, headers=headers)

    def sign(
        self,
        url: str,
        *,
        body: str = "",
        user_agent: str = "",
        timestamp: int | None = None,
        canvas_value: int = 0,
    ) -> WebSignature:
        payload: dict[str, Any] = {
            "url": url,
            "body": body or "",
            "user_agent": user_agent or "",
            "timestamp": int(timestamp if timestamp is not None else time.time()),
            "canvas_value": int(canvas_value or 0),
        }
        resp = self._client.post(f"{self._url}{self._endpoint}", json=payload)
        _handle_error(resp)
        data = resp.json()
        return WebSignature(
            signed_url=str(data.get("signed_url") or url),
            x_bogus=str(data.get("x_bogus") or ""),
            x_gnarly=str(data.get("x_gnarly") or ""),
            ms_token=str(data.get("ms_token") or ""),
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "RemoteWebSigner":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
