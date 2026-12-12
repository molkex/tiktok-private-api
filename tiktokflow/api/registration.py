"""Account creation flow (email) over pure HTTP, no device.

The SDK ships the passport endpoints; this module is the missing *flow*:
allocate a mailbox, ask TikTok for a code, wait for it, register, then leave
the session enrolled so it can act straight away.

    from tiktokflow.core.mailbox import MailTm
    from tiktokflow.api.registration import register_email_account

    result = register_email_account(client, mailbox=MailTm(), password="...")
    if result.ok:
        print(result.email, result.password)

Captcha: send_code / register go through PassportAPI's auto-solve (bdturing
slide, solved locally). Pass captcha=<ticket> to bypass it.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class RegistrationResult:
    """Outcome of one email registration attempt."""

    ok: bool = False
    email: str = ""
    password: str = ""
    step: str = ""
    error: str = ""
    user_id: str = ""
    session_id: str = ""
    enrollment: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "email": self.email,
            "step": self.step,
            "error": self.error,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "enrollment": self.enrollment,
        }


def _status(resp: Any) -> tuple[bool, str]:
    if not isinstance(resp, dict):
        return False, "no_response"
    if resp.get("_empty"):
        return False, "empty_body"
    code = resp.get("status_code")
    if code not in (0, None):
        return False, "status_code=" + str(code)
    message = str(resp.get("message", "") or "")
    if message and message.lower() not in ("success", "ok"):
        return False, "message=" + message[:60]
    return True, ""


def register_email_account(
    client: Any,
    *,
    mailbox: Any,
    password: str,
    captcha: str | None = None,
    wait_code_timeout: float = 180.0,
    enroll: bool = True,
    include_dc: bool = True,
    pre_enroll: bool = True,
    pre_enroll_wait: float = 15.0,
) -> RegistrationResult:
    """Register a TikTok account with an email from ``mailbox``.

    Steps: send_email_code(scene=register) -> wait for the 6-digit code ->
    email_register -> optional enrollment pass (MSSDK cold start) so the new
    account can write immediately. A rejected step is reported in ``step`` /
    ``error`` instead of raising.
    """
    result = RegistrationResult(password=password)

    email = mailbox.address() if hasattr(mailbox, "address") else str(mailbox)
    result.email = email

    result.step = "pre_enroll"
    if pre_enroll and hasattr(client, "enroll"):
        # The real app registers the device and files a risk report before
        # it asks for a code; doing the same measurably raises acceptance.
        try:
            client.enroll(include_dc=False)
        except Exception as exc:
            result.error = f"pre_enroll:{type(exc).__name__}"
        if pre_enroll_wait:
            time.sleep(pre_enroll_wait)

    result.step = "send_code"
    resp = client.passport.send_email_code(email, scene="register", captcha=captcha)
    ok, why = _status(resp)
    if not ok:
        result.error = why
        return result

    result.step = "wait_code"
    code = ""
    if hasattr(mailbox, "wait_code"):
        code = mailbox.wait_code(timeout=wait_code_timeout)
    if not code:
        result.error = "no_code_in_mailbox"
        return result

    result.step = "register"
    resp = client.passport.email_register(email, password, code, captcha=captcha)
    ok, why = _status(resp)
    if not ok:
        result.error = why
        return result

    device = getattr(client, "device", None)
    result.session_id = str(getattr(device, "session_id", "") or "")
    result.user_id = str(getattr(device, "user_id", "") or "")

    if enroll and hasattr(client, "enroll"):
        result.step = "enroll"
        try:
            report = client.enroll(include_dc=include_dc)
            result.enrollment = (
                report.to_dict() if hasattr(report, "to_dict") else dict(report or {})
            )
        except Exception as exc:
            result.enrollment = {"error": type(exc).__name__}

    result.ok = True
    result.step = "done"
    return result
