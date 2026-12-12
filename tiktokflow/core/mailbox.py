"""Disposable mailbox adapters used by the account-registration flow.

Both adapters are sync (httpx) and expose the same tiny surface:

    address()            -> str          the email to give TikTok
    wait_code(timeout=..)-> str          the verification code from the inbox

Nothing here touches TikTok; the flow in api/registration.py drives it.
"""
from __future__ import annotations

import random
import re
import string
import time
from typing import Any, Callable

import httpx

CODE_RE = re.compile(r"\b(\d{6})\b")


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
