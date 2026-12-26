"""Disposable mailbox adapters used by the account-registration flow.

All adapters are sync (httpx) and expose the same tiny surface:

    address()            -> str          the email to give TikTok
    wait_code(timeout=..)-> str          the verification code from the inbox
    close()              -> None         release the HTTP client

Nothing here touches TikTok; the flow in api/registration.py drives it.
"""
from __future__ import annotations

import html as _html
import json
import logging
import os
import random
import re
import string
import time
from typing import Any, Callable

import httpx

logger = logging.getLogger(__name__)

CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
# Real TikTok emails sometimes split the 6 digits across styled spans (e.g.
# 2+1+3): <span style="letter-spacing…">12</span><span>3</span><span>456</span>.
SPAN_DIGITS_RE = re.compile(r"<span[^>]*>\s*(\d{1,6})\s*</span>", re.I)
_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_SECRETS_PATH = os.path.expanduser("~/.secrets.env")
# TikTok verification emails render the 6-digit code inside adjacent
# <span style="letter-spacing:...px"> elements (e.g. 2 + 1 + 3 digits).
_SPACED_SPAN_RE = re.compile(
    r"<span\b[^>]*letter-spacing[^>]*>\s*([0-9]+)\s*</span>", re.IGNORECASE,
)
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style)\b[^>]*>.*?</\1>")
# Digits separated only by whitespace ("12 3 456" / "1 2 3 4 5 6").
_SPACED_DIGITS_RE = re.compile(r"(?<=\d)[\s\u00a0\u202f]+(?=\d)")


def mask_email(email: Any) -> str:
    """Return a log-safe form of an email address (``a***@gmail.com``)."""
    text = str(email or "")
    return _EMAIL_RE.sub(lambda m: m.group(1) + "***" + m.group(2), text)


def mask_text(text: Any) -> str:
    """Redact email addresses and 6-digit codes from arbitrary text."""
    s = mask_email(text)
    s = CODE_RE.sub("******", s)
    return s[:240]


def _resolve_secret(name: str) -> str:
    """Read ``name`` from the environment, then from ``~/.secrets.env``."""
    val = os.environ.get(name, "").strip()
    if val:
        return val
    try:
        with open(_SECRETS_PATH, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                key, _, value = line.partition("=")
                if key.strip() != name:
                    continue
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                if value:
                    return value
    except OSError:
        pass
    return ""


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _rand(n: int) -> str:
    return "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(n))


class Mailbox:
    """Protocol-ish base class."""

    address_value: str = ""

    def address(self) -> str:
        return self.address_value

    def wait_code(self, *, timeout: float = 180.0, interval: float = 5.0,
                  sleep: Callable[[float], None] = time.sleep) -> str:
        raise NotImplementedError

    def close(self) -> None:
        return None


class MailTm(Mailbox):
    """mail.tm account created on the fly (no signup form)."""

    BASE = "https://api.mail.tm"

    def __init__(self, *, domain: str = "", timeout: float = 20.0) -> None:
        self._c = httpx.Client(timeout=timeout)
        dom = domain or self._pick_domain()
        self.address_value = f"{_rand(10)}@{dom}"
        password = _rand(16)
        self._c.post(f"{self.BASE}/accounts", json={
            "address": self.address_value, "password": password,
        })
        token = self._c.post(f"{self.BASE}/token", json={
            "address": self.address_value, "password": password,
        }).json().get("token", "")
        self._c.headers["Authorization"] = f"Bearer {token}"

    def _pick_domain(self) -> str:
        try:
            items = self._c.get(f"{self.BASE}/domains").json().get("hydra:member", [])
            active = [d["domain"] for d in items if d.get("isActive")]
            return active[0] if active else "mail.tm"
        except Exception:
            return "mail.tm"

    def wait_code(self, *, timeout: float = 180.0, interval: float = 5.0,
                  sleep: Callable[[float], None] = time.sleep) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msgs = self._c.get(f"{self.BASE}/messages").json().get("hydra:member", [])
            except Exception:
                msgs = []
            for msg in msgs:
                mid = msg.get("id")
                if not mid:
                    continue
                try:
                    body = self._c.get(f"{self.BASE}/messages/{mid}").json()
                except Exception:
                    continue
                text = " ".join([
                    str(body.get("subject", "")),
                    " ".join(str(p) for p in body.get("text", "") or []),
                    str(body.get("intro", "")),
                ])
                match = CODE_RE.search(text)
                if match:
                    return match.group(1)
            sleep(interval)
        return ""


class InboxKitten(Mailbox):
    """Public InboxKitten mailbox: readable without any registration."""

    BASE = "https://inboxkitten.com/api/v1/mail"

    def __init__(self, name: str = "", *, timeout: float = 20.0) -> None:
        self._c = httpx.Client(timeout=timeout)
        self._name = name or _rand(12)
        self.address_value = f"{self._name}@inboxkitten.com"

    def wait_code(self, *, timeout: float = 180.0, interval: float = 5.0,
                  sleep: Callable[[float], None] = time.sleep) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                items = self._c.get(self.BASE, params={"mailbox": self._name}).json()
            except Exception:
                items = []
            if isinstance(items, dict):
                items = items.get("data") or []
            for item in items or []:
                text = " ".join(str(v) for v in item.values())[:4000]
                match = CODE_RE.search(text)
                if match:
                    return match.group(1)
            sleep(interval)
        return ""


class HeroSmsMailbox(Mailbox):
    """HeroSMS email activation mailbox (``https://hero-sms.com/api/v1``).

    WARNING — balance is charged per purchased email: constructing this class
    without ``activation_id`` calls ``POST /emails/batch`` and HeroSMS
    **spends money** for each purchased email (``count`` emails, price per
    email is returned by the API as ``cost`` / ``meta`` and stored in
    ``self.cost``). To reuse an already bought email pass ``activation_id``
    (no purchase is made even with the default ``purchase=True``). To make a
    purchase impossible, pass ``purchase=False``; then ``activation_id`` is
    mandatory.

    Auth: ``Authorization: ApiKey <key>`` where key comes from ``api_key``,
    else ``HERO_SMS_API_KEY`` in the environment, else ``~/.secrets.env``.
    The key and the full email address are never logged.

    Example::

        mb = HeroSmsMailbox()  # buys 1 gmail activation for tiktok.com
        email = mb.address()
        code = mb.wait_code(timeout=180, interval=5)
        mb.close()
    """

    BASE = "https://hero-sms.com/api/v1"
    FAIL_STATUSES = frozenset({
        "CANCEL", "CANCELED", "CANCELLED", "TIMEOUT", "EXPIRED",
        "ERROR", "FAILED", "REFUND", "REFUNDED",
    })
    CODE_FIELDS = ("value", "message", "code", "status", "text")

    def __init__(
        self,
        *,
        api_key: str = "",
        site: str = "tiktok.com",
        domain: str = "gmail.com",
        count: int = 1,
        activation_id: int | str | None = None,
        purchase: bool = True,
        base_url: str = "",
        timeout: float = 20.0,
        max_retries: int = 2,
        retry_backoff: float = 0.25,
    ) -> None:
        key = api_key.strip() or _resolve_secret("HERO_SMS_API_KEY")
        if not key:
            raise ValueError("HeroSMS API key is required: pass api_key= or set HERO_SMS_API_KEY")
        aid = str(activation_id).strip() if activation_id is not None else ""
        if not aid and not purchase:
            raise ValueError("activation_id is required when purchase=False")
        self._api_key = key
        self.site = site
        self.domain = domain
        self.count = max(1, int(count))
        self.base_url = (base_url or self.BASE).rstrip("/")
        self.timeout = timeout
        self._max_retries = max(0, int(max_retries))
        self._retry_backoff = max(0.0, float(retry_backoff))
        self._c = httpx.Client(timeout=timeout)
        self.activation_id: str = aid
        self.address_value: str = ""
        self.status: str = ""
        self.cost: float | None = None
        self.currency: Any = None
        self.purchased = False
        self.polls = 0
        self.last_state: dict[str, Any] = {}
        self._code = ""
        if self.activation_id:
            # Existing activation: never spend balance, even with purchase=True.
            return
        self._purchase()

    # ---- low-level ----
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"ApiKey {self._api_key}", "Accept": "application/json"}

    def _retry_sleep(self, attempt: int) -> None:
        delay = self._retry_backoff * (attempt + 1)
        if delay > 0:
            time.sleep(delay)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        retries: int | None = None,
    ) -> httpx.Response:
        attempts = (self._max_retries if retries is None else max(0, int(retries))) + 1
        url = f"{self.base_url}{path}"
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                resp = self._c.request(method, url, headers=self._headers(), params=params, json=json_body)
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    self._retry_sleep(attempt)
                    continue
                break
            if resp.status_code in (429, 500, 502, 503, 504) and attempt + 1 < attempts:
                self._retry_sleep(attempt)
                continue
            return resp
        reason = type(last_exc).__name__ if last_exc is not None else "HTTPError"
        raise RuntimeError(f"HeroSMS request failed: {method} {path} ({reason})")

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        retries: int | None = None,
    ) -> dict[str, Any]:
        resp = self._request(method, path, params=params, json_body=json_body, retries=retries)
        if resp.status_code >= 400:
            raise RuntimeError(f"HeroSMS API error: HTTP {resp.status_code} ({method} {path})")
        try:
            body = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"HeroSMS API returned non-JSON ({method} {path})") from exc
        if isinstance(body, dict):
            return body
        return {"data": body}

    def _apply_state(self, data: dict[str, Any]) -> None:
        raw_id = data.get("id")
        if raw_id is not None and not self.activation_id:
            self.activation_id = str(raw_id)
        email = data.get("email")
        if isinstance(email, str) and email:
            self.address_value = email
        status = data.get("status")
        if status is not None:
            self.status = str(status).strip().upper()
        cost = _as_float(data.get("cost"))
        if cost is not None:
            self.cost = cost
        if data.get("currency") is not None:
            self.currency = data.get("currency")

    def _purchase(self) -> None:
        """POST /emails/batch — SPENDS BALANCE (one charge per email)."""
        payload = {"site": self.site, "domain": self.domain, "count": self.count}
        body = self._request_json("POST", "/emails/batch", json_body=payload)
        items = body.get("data")
        if isinstance(items, dict):
            items = [items]
        first = next((it for it in items if isinstance(it, dict)), None) if isinstance(items, list) else None
        if not first or first.get("id") is None or not first.get("email"):
            raise RuntimeError("HeroSMS purchase failed: no activation returned")
        self.purchased = True
        self._apply_state(first)
        meta = body.get("meta")
        if isinstance(meta, dict):
            if self.cost is None:
                self.cost = _as_float(meta.get("cost"))
            if self.currency is None:
                self.currency = meta.get("currency")
        logger.info(
            "herosms purchase: id=%s email=%s cost=%s (balance charged per email)",
            self.activation_id, mask_email(self.address_value), self.cost,
        )

    @staticmethod
    def _textify(value: Any) -> str:
        if isinstance(value, (dict, list)):
            try:
                return json.dumps(value, ensure_ascii=False)
            except (TypeError, ValueError):
                return str(value)
        return str(value)

    @classmethod
    def _extract_from_html(cls, raw: Any) -> str:
        """Extract a 6-digit code from email HTML/text.

        Handles codes split across ``letter-spacing`` spans (adjacent spans in
        one text block) and visible text where digits are space separated.
        HTML tags/styles are stripped first so CSS colours like ``#123456``
        cannot be mistaken for the code.
        """
        text_raw = cls._textify(raw)
        # 1) adjacent <span style="letter-spacing:...">12</span><span>3</span>...
        last_end = None
        group: list[str] = []

        def _flush(parts: list[str]) -> str:
            joined = "".join(parts)
            if len(joined) == 6 and joined.isdigit():
                return joined
            return ""

        for m in _SPACED_SPAN_RE.finditer(text_raw):
            gap = text_raw[last_end:m.start()] if last_end is not None else ""
            # Only whitespace or closing/opening tags may separate the spans;
            # any visible text (e.g. a label) starts a new group.
            gap_text = _TAG_RE.sub("", gap).strip()
            if last_end is not None and gap_text:
                found = _flush(group)
                if found:
                    return found
                group = []
            group.append(m.group(1))
            last_end = m.end()
        if group:
            found = _flush(group)
            if found:
                return found

        # 2) visible text with tags/styles/comments removed
        text = _SCRIPT_STYLE_RE.sub(" ", text_raw)
        text = re.sub(r"(?s)<!--.*?-->", " ", text)
        text = _html.unescape(_TAG_RE.sub(" ", text))
        text = _SPACED_DIGITS_RE.sub("", text)
        match = CODE_RE.search(text)
        if match:
            return match.group(1)
        # 3) plain (non-HTML) payload fallback
        if "<" not in text_raw:
            match = CODE_RE.search(text_raw)
            if match:
                return match.group(1)
        return ""

    @classmethod
    def extract_code(cls, data: dict[str, Any]) -> str:
        """Find a standalone 6-digit code in the activation fields.

        ``value`` is sometimes a deeplink URL (UUID ``code=`` parameter, no
        6-digit code) while the real code lives in the rich HTML ``message``;
        URL values are therefore deferred until after ``message`` is parsed.
        """
        deferred_url = ""
        for field in cls.CODE_FIELDS:
            value = data.get(field)
            if value is None:
                continue
            text = cls._textify(value)
            if field == "message":
                found = cls._extract_from_html(text)
                if found:
                    return found
                continue
            if field == "value" and text.strip().lower().startswith(("http://", "https://")):
                deferred_url = text
                continue
            spans = SPAN_DIGITS_RE.findall(text)
            if spans:
                joined = "".join(spans)
                if len(joined) == 6 and joined.isdigit():
                    return joined
            match = CODE_RE.search(text)
            if match:
                return match.group(1)
        if deferred_url:
            match = CODE_RE.search(deferred_url)
            if match:
                return match.group(1)
        return ""

    # ---- API ----
    def refresh(self, *, retries: int | None = None) -> dict[str, Any]:
        """GET /emails/{id} (read-only). Returns the raw ``data`` dict, ``{}`` on failure."""
        if not self.activation_id:
            raise RuntimeError("HeroSMS activation_id is not set")
        self.polls += 1
        path = f"/emails/{self.activation_id}"
        try:
            body = self._request_json("GET", path, retries=retries)
        except RuntimeError as exc:
            logger.warning("herosms poll failed: id=%s error=%s", self.activation_id, exc)
            self.last_state = {"error": str(exc)}
            return {}
        data = body.get("data")
        if not isinstance(data, dict):
            logger.warning("herosms poll: id=%s unexpected payload type %s", self.activation_id, type(data).__name__)
            self.last_state = {}
            return {}
        self._apply_state(data)
        self.last_state = dict(data)
        logger.debug(
            "herosms poll: id=%s status=%s email=%s has_code=%s",
            self.activation_id, self.status or "-", mask_email(self.address_value),
            bool(self.extract_code(data)),
        )
        return data

    def list_activations(self, page: int = 1, size: int = 20) -> dict[str, Any]:
        """GET /emails?page=&size= (read-only; does not spend balance)."""
        return self._request_json("GET", "/emails", params={"page": int(page), "size": int(size)})

    # ---- Mailbox surface ----
    def address(self) -> str:
        if not self.address_value and self.activation_id:
            self.refresh()
        return self.address_value

    def wait_code(
        self,
        *,
        timeout: float = 180.0,
        interval: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> str:
        """Poll GET /emails/{id} until a 6-digit code appears, failure status, or timeout."""
        interval = max(0.0, float(interval))
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            data = self.refresh()
            code = self.extract_code(data) if data else ""
            if code:
                self._code = code
                logger.info("herosms code received: id=%s status=%s", self.activation_id, self.status or "-")
                return code
            if data and self.status in self.FAIL_STATUSES:
                logger.info("herosms terminal status: id=%s status=%s", self.activation_id, self.status)
                return ""
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return ""
            sleep(min(interval, remaining) if interval > 0 else 0.0)

    def close(self) -> None:
        try:
            self._c.close()
        except Exception:
            pass

    def __enter__(self) -> HeroSmsMailbox:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()
