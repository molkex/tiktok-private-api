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

import inspect
import re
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
    error_code: str = ""
    error_class: str = ""
    error_detail: str = ""
    user_id: str = ""
    session_id: str = ""
    enrollment: dict[str, Any] = field(default_factory=dict)
    # True when TikTok risk control suspended/banned the freshly created
    # account (envelope status_code=9 / account standing blocked). ``ok`` stays
    # True because registration + session creation succeeded — check
    # ``ok and not suspended`` before treating the account as usable.
    suspended: bool = False
    suspension: dict[str, Any] = field(default_factory=dict)
    # Phone-verification gate: register_verify_login answered 2100
    # is_register_for_verify=true, or the phone bind completed afterwards.
    phone_gate: bool = False
    phone_verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "email": self.email,
            "step": self.step,
            "error": self.error,
            "error_code": self.error_code,
            "error_class": self.error_class,
            "error_detail": self.error_detail,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "enrollment": self.enrollment,
            "suspended": self.suspended,
            "suspension": self.suspension,
            "phone_gate": self.phone_gate,
            "phone_verified": self.phone_verified,
        }


# TikTok passport error_code -> taxonomy used by the registration flow.
# Ground truth for passport error_code meanings:
#   6    -> signature/device-attestation rejected (device trust wall)
#   7    -> "Maximum number of attempts reached" (registration attempt quota)
#   1388 -> "Couldn't create account. Try again." (account creation blocked)
#   2013 -> register request body/flow rejected (signature accepted)
#   2100 -> "update app" = normal pending-phone branch (is_register_for_verify)
#   1104/1105/1107/1108/3058/3059 -> bdturing image captcha challenge
_ERROR_CLASS_BY_CODE: dict[str, str] = {
    "6": "device_trust",
    "7": "attempt_quota",
    "2013": "bad_body_or_flow",
    "2100": "phone_gate",
    "1388": "account_creation_blocked",
    "9": "account_suspended",
    "1104": "captcha_challenge",
    "1105": "captcha_challenge",
    "1106": "captcha_challenge",
    "1107": "captcha_challenge",
    "1108": "captcha_challenge",
    "3058": "captcha_challenge",
    "3059": "captcha_challenge",
}

_ERROR_DETAIL_BY_CLASS: dict[str, str] = {
    "device_trust": "device/attestation trust rejected (error 6); the passport request was not trusted",
    "attempt_quota": "registration attempt quota reached (error 7); cooldown required",
    "bad_body_or_flow": "register request body/flow rejected (error 2013)",
    "phone_gate": "account pending phone verification (error 2100)",
    "account_creation_blocked": "account creation refused by risk control (error 1388)",
    "account_suspended": "account suspended/blocked by TikTok risk control (status_code=9)",
    "captcha_challenge": "bdturing captcha challenge required",
    "unknown_error": "unclassified TikTok error",
}


def _error_meta(code: Any, data: dict[str, Any], resp: dict[str, Any]) -> tuple[str, str, str]:
    """Return (error_code, error_class, error_detail) for one error response."""
    code_str = str(code)
    klass = _ERROR_CLASS_BY_CODE.get(code_str, "unknown_error")
    detail = str(
        data.get("description") or data.get("desc") or resp.get("description") or ""
    ).strip()
    if not detail:
        message = str(resp.get("message") or "").strip()
        if message and message.lower() not in ("error", "success", "ok"):
            detail = message
    if not detail:
        detail = _ERROR_DETAIL_BY_CLASS.get(klass, "")
    return code_str, klass, detail


def _classify(resp: Any) -> tuple[bool, str, str, str, str]:
    """Full status classification: (ok, why, error_code, error_class, error_detail)."""
    if not isinstance(resp, dict):
        return False, "no_response", "", "no_response", "response is not a dict"
    if resp.get("_empty"):
        return False, "empty_body", "", "empty_body", "empty response body"
    if not resp:
        return False, "no_response", "", "no_response", "empty response dict"
    data = resp.get("data")
    if isinstance(data, dict):
        err = data.get("error_code")
        if err not in (None, "", 0, "0"):
            code, klass, detail = _error_meta(err, data, resp)
            if code == "2100" and str(
                data.get("is_register_for_verify", "")
            ).lower() in ("true", "1"):
                # 2100 is the normal pending-phone branch, not a signature reject.
                return False, "phone_gate", code, klass, detail
            return False, f"error_code={err}", code, klass, detail
    top_err = resp.get("error_code")
    if top_err not in (None, "", 0, "0"):
        data_dict = data if isinstance(data, dict) else {}
        code, klass, detail = _error_meta(top_err, data_dict, resp)
        return False, f"error_code={top_err}", code, klass, detail
    code = resp.get("status_code")
    if code not in (0, None):
        why = "status_code=" + str(code)
        detail = str(
            (data.get("description") if isinstance(data, dict) else "")
            or resp.get("description")
            or resp.get("status_msg")
            or ""
        ).strip()
        klass = "status_rejected"
        if str(code) == "9":
            klass = "account_suspended"
            detail = detail or _ERROR_DETAIL_BY_CLASS[klass]
        return False, why, str(code), klass, detail
    message = str(resp.get("message", "") or "")
    if message and message.lower() not in ("success", "ok"):
        return False, "message=" + message[:60], "", "message_rejected", message[:200]
    return True, "", "", "", ""


def _status(resp: Any) -> tuple[bool, str]:
    ok, why, _code, _klass, _detail = _classify(resp)
    return ok, why


def _record_failure(
    result: RegistrationResult,
    classified: tuple[bool, str, str, str, str],
) -> RegistrationResult:
    _ok, why, code, klass, detail = classified
    result.error = why
    result.error_code = code
    result.error_class = klass
    result.error_detail = detail
    if klass == "account_suspended":
        result.suspended = True
    return result


def probe_account_suspension(client: Any) -> dict[str, Any]:
    """Read-only post-registration standing probe; never raises.

    Uses ``client.user.suspension_status()`` (profile_self + account status +
    ban detail) when available and returns its report dict; ``{}`` for clients
    without a user API (e.g. minimal test doubles).
    """
    user = getattr(client, "user", None)
    fn = getattr(user, "suspension_status", None)
    if not callable(fn):
        return {}
    try:
        report = fn()
        return dict(report) if isinstance(report, dict) else {}
    except Exception as exc:  # diagnostics must never break registration
        return {"error": type(exc).__name__}


def _apply_suspension_probe(result: RegistrationResult, client: Any) -> None:
    report = probe_account_suspension(client)
    if not report:
        return
    result.suspension = report
    if report.get("suspended") or report.get("banned") or report.get("blocked"):
        result.suspended = True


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
    check_suspension: bool = True,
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
    pre_enroll_error = ""
    if pre_enroll and hasattr(client, "enroll"):
        # The real app registers the device and files a risk report before
        # it asks for a code; doing the same measurably raises acceptance.
        try:
            _call_enroll(client, include_dc=False)
        except Exception as exc:
            pre_enroll_error = f"pre_enroll:{type(exc).__name__}"
        if pre_enroll_wait:
            time.sleep(pre_enroll_wait)

    result.step = "send_code"
    resp = client.passport.send_email_code(email, scene="register", captcha=captcha)
    classified = _classify(resp)
    if not classified[0]:
        return _record_failure(result, classified)

    result.step = "wait_code"
    code = ""
    if hasattr(mailbox, "wait_code"):
        code = mailbox.wait_code(timeout=wait_code_timeout)
    if not code:
        result.error = "no_code_in_mailbox"
        result.error_class = "mailbox_timeout"
        result.error_detail = "no verification code arrived before timeout"
        return result

    result.step = "register"
    resp = client.passport.email_register(email, password, code, captcha=captcha)
    classified = _classify(resp)
    if not classified[0]:
        return _record_failure(result, classified)

    device = getattr(client, "device", None)
    result.session_id = str(getattr(device, "session_id", "") or "")
    result.user_id = str(getattr(device, "user_id", "") or "")

    if check_suspension:
        result.step = "check_suspension"
        _apply_suspension_probe(result, client)

    if enroll and hasattr(client, "enroll"):
        result.step = "enroll"
        try:
            report = _call_enroll(client, include_dc=include_dc)
            result.enrollment = (
                report.to_dict() if hasattr(report, "to_dict") else dict(report or {})
            )
        except Exception as exc:
            result.enrollment = {"error": type(exc).__name__}

    if pre_enroll_error:
        if isinstance(result.enrollment, dict):
            result.enrollment.setdefault("pre_enroll_error", pre_enroll_error)
        else:
            result.enrollment = {"pre_enroll_error": pre_enroll_error}
    result.ok = True
    result.step = "done"
    return result


# email_code_login answers "account doesn't exist" (1011) for a fresh email
# right after a valid code, together with an ``email_code_key`` that the
# genuine app feeds into register_verify_login. That is the normal signup
# branch, not a rejection.
_SIGNUP_CODE_LOGIN_CODES = frozenset({"1011"})


def _accepts_kwarg(fn: Any, name: str) -> bool:
    """True when *fn* accepts keyword *name* (explicit or via ``**kwargs``)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


def _region_query(client: Any, *, user_selected_region: Any = 0) -> dict[str, Any]:
    """Signup-region query params the genuine 48.x app sends on register calls.

    Derived from the device's store/region; mock or minimal devices without a
    real ISO-3166 region simply get no extra params.
    """
    device = getattr(client, "device", None)
    region = ""
    for attr in ("store_country_code", "region"):
        val = getattr(device, attr, "")
        if isinstance(val, str) and re.fullmatch(r"[A-Za-z]{2}", val.strip()):
            region = val.strip().lower()
            break
    if not region:
        return {}
    out: dict[str, Any] = {"reg_store_region": region}
    if user_selected_region is not None:
        out["user_selected_region"] = str(user_selected_region)
    return out


def _extract_email_code_key(resp: Any) -> str:
    if not isinstance(resp, dict):
        return ""
    data = resp.get("data")
    if isinstance(data, dict):
        for key in ("email_code_key", "email_code", "code_key"):
            val = data.get(key)
            if val:
                return str(val)
    return ""


@dataclass
class PhoneBindResult:
    """Outcome of the conditional phone-bind step (2100 phone gate)."""

    ok: bool = False
    step: str = ""
    error: str = ""
    error_code: str = ""
    error_class: str = ""
    error_detail: str = ""
    phone_verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "step": self.step,
            "error": self.error,
            "error_code": self.error_code,
            "error_class": self.error_class,
            "error_detail": self.error_detail,
            "phone_verified": self.phone_verified,
        }


def _phone_number(provider: Any) -> str:
    for name in ("number", "address", "phone"):
        val = getattr(provider, name, None)
        if callable(val):
            out = val()
            if out:
                return str(out)
        elif isinstance(val, str) and val:
            return val
    if isinstance(provider, str):
        return provider
    return ""


def _phone_wait_code(provider: Any, *, timeout: float) -> str:
    fn = getattr(provider, "wait_code", None)
    if not callable(fn):
        return ""
    for kwargs in ({"timeout": timeout}, {}):
        try:
            return str(fn(**kwargs) or "")
        except TypeError:
            continue
        except Exception:
            return ""
    return ""


def bind_phone_conditional(
    client: Any,
    *,
    email: str,
    email_code_key: str,
    mobile: str,
    sms_code_provider: Any = None,
    sms_code: str = "",
    birthday: str | None = "2000-12-22",
    reg_params: dict[str, Any] | None = None,
    sms_wait_timeout: float = 180.0,
    verify_logic_type: Any = 1,
    phone_number_source: Any = 15,
) -> PhoneBindResult:
    """Phone-verification gate after 2100 ``is_register_for_verify=true``.

    Genuine 48.x sequence: ``send_phone_bind_code(mobile)`` (type 42) ->
    wait for the SMS code -> ``conditional_bind_login`` with the fresh
    ``email_code_key`` from the 2100 answer. ``sms_code_provider`` is any
    object exposing ``number()`` (optional when *mobile* is given) and
    ``wait_code(timeout=...)``; otherwise pass *sms_code* explicitly.
    """
    result = PhoneBindResult()

    result.step = "phone_bind_send_code"
    send_kw: dict[str, Any] = {}
    for key in ("reg_store_region", "user_selected_region"):
        if reg_params and key in reg_params:
            fn = getattr(client.passport, "send_phone_bind_code", None)
            if _accepts_kwarg(fn, key):
                send_kw[key] = reg_params[key]
    try:
        resp = client.passport.send_phone_bind_code(mobile, **send_kw)
    except Exception as exc:
        result.error = f"send_phone_bind_code:{type(exc).__name__}"
        result.error_class = "exception"
        result.error_detail = str(exc)
        return result
    classified = _classify(resp)
    if not classified[0]:
        result.step = "phone_bind_send_code"
        _ok, why, code, klass, detail = classified
        result.error = why
        result.error_code = code
        result.error_class = klass
        result.error_detail = detail
        return result

    result.step = "phone_bind_wait_code"
    code = str(sms_code or "")
    if not code and sms_code_provider is not None:
        code = _phone_wait_code(sms_code_provider, timeout=sms_wait_timeout)
    if not code:
        result.error = "no_sms_code"
        result.error_class = "sms_timeout"
        result.error_detail = "no SMS verification code arrived before timeout"
        return result

    result.step = "conditional_bind_login"
    try:
        resp = client.passport.conditional_bind_login(
            email,
            email_code_key,
            mobile,
            code,
            birthday=birthday,
            verify_logic_type=verify_logic_type,
            phone_number_source=phone_number_source,
        )
    except Exception as exc:
        result.error = f"conditional_bind_login:{type(exc).__name__}"
        result.error_class = "exception"
        result.error_detail = str(exc)
        return result
    classified = _classify(resp)
    if not classified[0]:
        _ok, why, cstr, klass, detail = classified
        result.error = why
        result.error_code = cstr
        result.error_class = klass
        result.error_detail = detail
        return result

    result.ok = True
    result.phone_verified = True
    result.step = "phone_bind_done"
    return result


def register_email_account_48(
    client: Any,
    *,
    mailbox: Any,
    password: str,
    birthday: str = "2000-12-22",
    captcha: str | None = None,
    wait_code_timeout: float = 180.0,
    enroll: bool = True,
    include_dc: bool = True,
    pre_enroll: bool = True,
    pre_enroll_wait: float = 15.0,
    consent_fields: dict[str, Any] | None = None,
    check_suspension: bool = True,
    phone: Any = None,
    sms_wait_timeout: float = 180.0,
) -> RegistrationResult:
    """Register a TikTok account following the real Android 48.2.4 flow:

    send_email_code(scene=register) -> wait for the 6-digit code ->
    email_code_login(type=3433, ...) -> age verification -> consent record ->
    register_verify_login -> (typically) phone_gate (error 2100).

    Backward-compatible: does not alter register_email_account(). A rejected
    step is reported in ``step`` / ``error`` instead of raising.

    After a successful registration a read-only standing probe
    (``check_suspension=True``, only when the client exposes
    ``user.suspension_status``) fills ``suspended`` / ``suspension``. TikTok
    risk control frequently answers ``profile_self`` with ``status_code=9``
    right after email-only signup; ``ok`` stays True (the account was created
    and the session is live) — treat the account as usable only when
    ``ok and not suspended``.
    """
    result = RegistrationResult(password=password)

    email = mailbox.address() if hasattr(mailbox, "address") else str(mailbox)
    result.email = email

    result.step = "pre_enroll"
    pre_enroll_error = ""
    if pre_enroll and hasattr(client, "enroll"):
        try:
            _call_enroll(client, include_dc=False)
        except Exception as exc:
            pre_enroll_error = f"pre_enroll:{type(exc).__name__}"
        if pre_enroll_wait:
            time.sleep(pre_enroll_wait)

    reg_params = _region_query(client)
    result.step = "send_code"
    send_kw: dict[str, Any] = {"scene": "register", "captcha": captcha}
    for key, val in reg_params.items():
        if _accepts_kwarg(client.passport.send_email_code, key):
            send_kw[key] = val
    resp = client.passport.send_email_code(email, **send_kw)
    classified = _classify(resp)
    if not classified[0]:
        return _record_failure(result, classified)

    result.step = "wait_code"
    code = ""
    if hasattr(mailbox, "wait_code"):
        code = mailbox.wait_code(timeout=wait_code_timeout)
    if not code:
        result.error = "no_code_in_mailbox"
        result.error_class = "mailbox_timeout"
        result.error_detail = "no verification code arrived before timeout"
        return result

    result.step = "email_code_login"
    resp = client.passport.email_code_login(
        email,
        code,
        type_=3433,
        account_sdk_source="app",
        enable_account_selection=1,
        multi_login=1,
        scene=0,
        captcha=captcha,
    )
    classified = _classify(resp)
    ok, why, code_str, _klass, _detail = classified
    email_code_key = _extract_email_code_key(resp)
    signup_branch = bool(email_code_key) and code_str in _SIGNUP_CODE_LOGIN_CODES
    if not ok and why != "phone_gate" and not signup_branch:
        return _record_failure(result, classified)

    result.step = "verify_age"
    age_kw: dict[str, Any] = {}
    for key, val in reg_params.items():
        if _accepts_kwarg(client.passport.verify_age, key):
            age_kw[key] = val
    try:
        resp = client.passport.verify_age(birthday, **age_kw)
    except Exception as exc:
        result.error = f"verify_age:{type(exc).__name__}"
        result.error_class = "exception"
        result.error_detail = str(exc)
        return result
    classified = _classify(resp)
    if not classified[0] and classified[1] != "phone_gate":
        return _record_failure(result, classified)

    result.step = "record_consent"
    fields = dict(consent_fields or {})
    fields.setdefault("birthday", birthday)
    try:
        resp = client.passport.record_consent(**fields)
    except Exception as exc:
        result.error = f"record_consent:{type(exc).__name__}"
        result.error_class = "exception"
        result.error_detail = str(exc)
        return result
    classified = _classify(resp)
    if not classified[0] and classified[1] != "phone_gate":
        return _record_failure(result, classified)

    result.step = "register_verify_login"
    rvl_kw: dict[str, Any] = {}
    for key, val in reg_params.items():
        if _accepts_kwarg(client.passport.register_verify_login, key):
            rvl_kw[key] = val
    resp = client.passport.register_verify_login(
        email,
        email_code_key or "",
        birthday=birthday,
        captcha=captcha,
        **rvl_kw,
    )
    classified = _classify(resp)
    phone_gate = classified[1] == "phone_gate"
    result.phone_gate = phone_gate
    if not classified[0] and not (phone_gate and phone is not None):
        return _record_failure(result, classified)

    # 2100 answers carry a fresh email_code_key for conditional_bind_login.
    bind_key = _extract_email_code_key(resp) or email_code_key or ""

    if phone is not None:
        mobile = _phone_number(phone)
        if not mobile:
            result.step = "phone_bind_send_code"
            result.error = "no_phone_number"
            result.error_class = "phone_provider"
            result.error_detail = "phone provider returned no mobile number"
            return result
        bind = bind_phone_conditional(
            client,
            email=email,
            email_code_key=bind_key,
            mobile=mobile,
            sms_code_provider=phone,
            birthday=birthday,
            reg_params=reg_params,
            sms_wait_timeout=sms_wait_timeout,
        )
        result.phone_verified = bind.phone_verified
        if not bind.ok:
            result.step = bind.step
            result.error = bind.error
            result.error_code = bind.error_code
            result.error_class = bind.error_class
            result.error_detail = bind.error_detail
            return result

    device = getattr(client, "device", None)
    result.session_id = str(getattr(device, "session_id", "") or "")
    result.user_id = str(getattr(device, "user_id", "") or "")

    if check_suspension:
        result.step = "check_suspension"
        _apply_suspension_probe(result, client)

    if enroll and hasattr(client, "enroll"):
        result.step = "enroll"
        try:
            report = _call_enroll(client, include_dc=include_dc)
            result.enrollment = (
                report.to_dict() if hasattr(report, "to_dict") else dict(report or {})
            )
        except Exception as exc:
            result.enrollment = {"error": type(exc).__name__}

    if pre_enroll_error:
        if isinstance(result.enrollment, dict):
            result.enrollment.setdefault("pre_enroll_error", pre_enroll_error)
        else:
            result.enrollment = {"pre_enroll_error": pre_enroll_error}
    result.ok = True
    result.step = "done"
    return result


def register_phone_account_48(
    client: Any,
    *,
    sms_provider: Any,
    password: str = "",
    captcha: str | None = None,
    type_: int = 24,
    wait_code_timeout: float = 180.0,
    check_suspension: bool = True,
) -> RegistrationResult:
    """Register a TikTok account by phone (SMS) following the Android 48.x flow.

    ``send_sms_code(scene="register")`` (type 24, mixed ``mobile``/``type``/
    ``unbind_exist`` + ``check_register=1``; genuine APK builder ``X.148u``)
    -> wait for the 6-digit SMS code -> ``mobile_register()``
    (``/passport/mobile/register/``) -> optional read-only standing probe.
    ``sms_provider`` exposes ``number()`` and ``wait_code(timeout=...)``
    (e.g. a HeroSMS activation wrapper). Failures are reported in ``step`` /
    ``error`` instead of raising.
    """
    result = RegistrationResult(password=password)

    mobile = ""
    for attr in ("number", "mobile", "address"):
        fn = getattr(sms_provider, attr, None)
        if callable(fn):
            mobile = str(fn() or "")
            if mobile:
                break
    if not mobile:
        result.step = "send_sms_code"
        result.error = "no_phone_number"
        result.error_class = "phone_provider"
        result.error_detail = "sms provider returned no mobile number"
        return result

    result.step = "send_sms_code"
    try:
        resp = client.passport.send_sms_code(
            mobile, scene="register", type_=type_, captcha=captcha,
        )
    except Exception as exc:
        result.error = f"send_sms_code:{type(exc).__name__}"
        result.error_class = "exception"
        result.error_detail = str(exc)
        return result
    classified = _classify(resp)
    if not classified[0]:
        return _record_failure(result, classified)

    result.step = "wait_sms_code"
    code = ""
    wait = getattr(sms_provider, "wait_code", None)
    if callable(wait):
        code = str(wait(timeout=wait_code_timeout) or "")
    if not code:
        result.error = "no_sms_code"
        result.error_class = "sms_timeout"
        result.error_detail = "no SMS verification code arrived before timeout"
        return result

    result.step = "mobile_register"
    try:
        resp = client.passport.mobile_register(
            mobile, code, password=password or None, captcha=captcha,
            auto_captcha=False,
        )
    except Exception as exc:
        result.error = f"mobile_register:{type(exc).__name__}"
        result.error_class = "exception"
        result.error_detail = str(exc)
        return result
    classified = _classify(resp)
    if not classified[0]:
        return _record_failure(result, classified)

    device = getattr(client, "device", None)
    result.session_id = str(getattr(device, "session_id", "") or "")
    result.user_id = str(getattr(device, "user_id", "") or "")

    if check_suspension:
        result.step = "check_suspension"
        _apply_suspension_probe(result, client)

    result.ok = True
    result.step = "done"
    return result


def _call_enroll(client: Any, *, include_dc: bool = True) -> Any:
    """Run client.enroll(), enabling iOS 48.3 dsign (device guard) when present.

    Live iOS 48.3.0 sends ``tt-device-guard-client-data``; without
    ``include_dsign=True`` enroll omits it and passport drops the request.
    """
    try:
        return client.enroll(include_dc=include_dc, include_dsign=True)
    except TypeError:
        return client.enroll(include_dc=include_dc)


# Aliases for the 48.2.4 flow.
register_email_account_v2 = register_email_account_48
register_email_account_code_login = register_email_account_48
register_email_account_48_2_4 = register_email_account_48
register_email_account_full = register_email_account_48
