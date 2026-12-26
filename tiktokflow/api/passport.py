"""Passport (auth) endpoints: login, register, device register, email/sms.

/passport/auth/login/ — login with third-party (Google/Facebook/Apple).
/passport/email/login/ — login with email+password.
/passport/mobile/sms_login/ — login with SMS code.
/passport/mobile/send_code/ — send SMS verification code.
/passport/email/send_code/ — send email verification code.
/passport/account/info/v2/ — account info.
/passport/user/logout/ — logout.
/passport/token/beat/v2/ — token heartbeat/refresh.

NB: Device register goes through log.snssdk.com, not the main API host.

Additional endpoints below (mobile/username/QR/OAuth login, registration,
password reset/change) were extracted from the APK
(com.zhiliaoapp.musically.apk, classes25.dex — the passport SDK module) via
jadx decompilation. Each method's docstring says whether the exact request
shape was found in decompiled source ("Verified: <ClassName>") or only the
endpoint path was confirmed present in the APK's string table, in which case
params are inferred by symmetry with a verified sibling endpoint and the
docstring is marked "# UNVERIFIED".

/passport/user/login/ — unified login: email OR mobile OR username + password
    (confirmed via X.C0rHR.LJIIJJI(), which all three login flows share).
Username availability for the public @handle is checked via
user.check_unique_id() in user.py (not duplicated here); this module's
set_login_name() sets the passport *login* username, a different field.
A client can also be built directly from raw cookies via
Device.import_cookies() (see device.py) instead of going through any login
call here — useful when cookies were captured out-of-band."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from typing import Any, Callable
from urllib.parse import urlencode

from ..errors import AuthError, IdentityVerificationRequired, InvalidRequest
from ..transport.base import MobileTransport, _parse_aweme_envelope

_logger = logging.getLogger(__name__)

IDV_REQUIRED_ERROR_CODE = 2135
IDV_DECISION_CONF_HEADER = "x-tt-verify-idv-decision-conf"
IDV_DEFAULT_API_DOMAIN = "api16-normal-c-alisg.tiktokv.com"
# Factor types from TikTok's IDV web app (tiktok_account_idv/verification.js).
_IDV_FACTOR_NAMES = {
    1: "sms", 2: "email", 3: "password", 4: "sms", 5: "email",
    6: "device_approval", 7: "passkey", 8: "trusted_friend",
    9: "security_question", 10: "sms", 11: "email", 12: "pin",
    13: "third_party", 14: "totp",
}
CAPTCHA_MAX_RETRIES = 2
CAPTCHA_INITIAL_BACKOFF = 1.0
# The slide solver ships with the SDK, so auto-solve is on by default.
# Set TIKTOKFLOW_AUTO_CAPTCHA=0 to disable and pass your own captcha= ticket.
AUTO_CAPTCHA_ENV = "TIKTOKFLOW_AUTO_CAPTCHA"
# Kept for backward compatibility: the local solver does not need a paid key.
RUCAPTCHA_ENV = "TIKTOKFLOW_RUCAPTCHA_KEY"


def _is_captcha_blocked(resp: Any) -> tuple[bool, dict | None]:
    """Classify a passport response as captcha-blocked.

    Returns (needs_captcha, challenge_hint). challenge_hint carries
    ``kind``, ``challenge_code``, ``decision_conf``, and ``verify_ticket``
    when bdturing's detector surfaces them; ``(False, None)`` when the body
    is an opaque empty/-1 silent device-trust drop or a clean response.
    """
    if not isinstance(resp, dict):
        return False, None
    if resp.get("_empty") and resp.get("status_code") == -1:
        return False, None
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    if str(data.get("error_code")) == str(IDV_REQUIRED_ERROR_CODE):
        # 2135 is identity verification (IDV), not a bdturing captcha.
        return False, None

    from ..core import bdturing

    desc = bdturing.detect_challenge(resp, url="/passport/")
    if desc.present:
        hint = {
            "kind": desc.kind,
            "challenge_code": desc.challenge_code,
            "decision_conf": desc.decision_conf or desc.secondary_decision_conf,
            "verify_ticket": desc.verify_ticket,
        }
        return True, hint
    return False, None


def _normalize_idv_factor(item: Any) -> dict[str, Any] | None:
    """Normalize one IDV factor entry (``{"type": 2, "pseudo_id": ...}``)."""
    if not isinstance(item, dict):
        return None
    try:
        ftype = int(item.get("type")) if item.get("type") is not None else None
    except (TypeError, ValueError):
        ftype = None
    name = item.get("factor")
    if not isinstance(name, str) or not name:
        name = _IDV_FACTOR_NAMES.get(ftype, "unknown")
    return {
        "type": ftype,
        "factor": name,
        "info": item.get("info", "") or "",
        "pseudo_id": item.get("pseudo_id", "") or "",
        "is_default": bool(item.get("is_default")),
        "is_rate_limited": bool(item.get("is_rate_limited")),
    }


def idv_factors(source: Any) -> list[dict[str, Any]]:
    """Extract normalized IDV factors from any IDV-shaped payload.

    Accepts a 2135 login response (``resp["idv"]`` or raw response with
    ``x-tt-verify-idv-decision-conf``), an ``resp["idv"]`` dict, a
    ``GET /passport/aaas/challenges/`` response (``data.challenges``), a raw
    decision-conf dict, a factor dict, or a list of factor dicts. Returns
    ``[]`` for anything else (never raises).
    """
    if source is None:
        return []
    if isinstance(source, (list, tuple)):
        out: list[dict[str, Any]] = []
        for item in source:
            factor = _normalize_idv_factor(item)
            if factor is not None:
                out.append(factor)
        return out
    if not isinstance(source, dict):
        return []

    # Already-normalized idv state attached to a login response.
    if isinstance(source.get("idv"), (dict, list)):
        return idv_factors(source["idv"])
    # Raw 2135 response (data.error_code=2135 + decision-conf header).
    hint = parse_idv_challenge(source)
    if hint and hint.get("factors"):
        return list(hint["factors"])
    # GET /passport/aaas/challenges/ payload (or its ``data`` object).
    for key in ("challenges", "factors", "extra"):
        if isinstance(source.get(key), list):
            return idv_factors(source[key])
    if isinstance(source.get("decision_conf"), dict):
        return idv_factors(source["decision_conf"])
    if isinstance(source.get("data"), dict):
        return idv_factors(source["data"])
    if source.get("type") is not None:
        factor = _normalize_idv_factor(source)
        return [factor] if factor is not None else []
    return []


def idv_factor(
    source: Any,
    *,
    factor: str | None = None,
    type_: int | None = None,
) -> dict[str, Any] | None:
    """Pick one IDV factor from any payload accepted by :func:`idv_factors`.

    Filters by factor name (``"email"``, ``"sms"``, ``"password"``, ``"totp"``,
    ...) and/or numeric ``type_``. Prefers ``is_default`` among matches.
    Returns ``None`` when no factor matches.
    """
    matches = idv_factors(source)
    if factor is not None:
        want = factor.strip().lower()
        matches = [f for f in matches if str(f.get("factor", "")).lower() == want]
    if type_ is not None:
        matches = [f for f in matches if f.get("type") == type_]
    if not matches:
        return None
    for item in matches:
        if item.get("is_default"):
            return item
    return matches[0]


def _idv_api_base(api_domain: str = "") -> str:
    """Return ``https://<api_domain>`` for the IDV AAAS endpoints."""
    host = (api_domain or IDV_DEFAULT_API_DOMAIN).strip()
    if host.startswith(("https://", "http://")):
        return host.rstrip("/")
    return f"https://{host.strip('/')}"


def _idv_js_mix(value: str) -> str:
    """XOR-0x05 hex encoding exactly as TikTok's IDV web JS does it.

    ``verification.*.js`` pushes ``(5 ^ byte).toString(16)`` without zero
    padding, so bytes < 0x10 become a single hex digit (unlike the SDK's
    ``_mix`` used by /passport/user/login/, which zero-pads).
    """
    return "".join(format(b ^ 0x05, "x") for b in value.encode("utf-8"))


def _coerce_idv_passport_ticket(passport_ticket: Any) -> str:
    """Best-effort extraction of passport_ticket from a string/dict payload."""
    if isinstance(passport_ticket, str):
        return passport_ticket.strip()
    if not isinstance(passport_ticket, dict):
        return ""
    for key in ("passport_ticket", "ticket"):
        value = passport_ticket.get(key)
        if isinstance(value, str) and value:
            return value
    for key in ("decision_conf", "idv", "raw"):
        value = passport_ticket.get(key)
        if isinstance(value, dict):
            ticket = _coerce_idv_passport_ticket(value)
            if ticket:
                return ticket
    return ""


def build_idv_authenticate_payload(
    passport_ticket: str,
    pseudo_id: str,
    challenge_type: int,
    action: int,
    *,
    code: str | None = None,
    password: str | None = None,
    pin: str | None = None,
    questions: Any = None,
    record_id: str | None = None,
    aid: str | None = None,
    credential_assertion_data: str | None = None,
    webauthn_ticket: str | None = None,
    passkey: str | None = None,
    platform: str | None = None,
    access_token: str | None = None,
    access_token_secret: str | None = None,
    id_token: str | None = None,
    platform_app_id: str | None = None,
    nonce: str | None = None,
    skip_handler: str | None = "error_handler",
    extra_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the ``POST /passport/aaas/authenticate/`` payload.

    Mirrors ``tc()`` from TikTok's ``tiktok_account_idv/verification.js``:

    - actions ``22`` (third-party OAuth) and ``23`` (TOTP code) send their
      fields **plaintext**; action ``23`` sends only ``code``;
    - every other action mixes ``code``/``password``/``pin`` with XOR-0x05
      hex (:func:`_idv_js_mix`, no zero-padding) and sets
      ``mix_mode``/``fixed_mix_mode`` (``1`` when any of the three is
      present, else ``0``);
    - action ``14`` sends ``questions`` as a JSON string;
    - action ``17`` (device approval poll) sends ``record_id``;
    - ``skip_handler=error_handler`` is added by default.

    Raises :class:`InvalidRequest` on missing required fields so callers get
    a clear error before spending a signed network request.
    """
    ticket = _coerce_idv_passport_ticket(passport_ticket)
    if not ticket:
        raise InvalidRequest("idv_authenticate requires a non-empty passport_ticket")
    pseudo = str(pseudo_id or "").strip()
    if not pseudo:
        raise InvalidRequest("idv_authenticate requires pseudo_id from the IDV factor")
    if challenge_type is None:
        raise InvalidRequest("idv_authenticate requires challenge_type (factor type, e.g. 2=email)")
    if action is None:
        raise InvalidRequest("idv_authenticate requires action (1=send code, 2/4=verify, 5=password, 23=TOTP)")
    try:
        ctype_int = int(challenge_type)
        action_int = int(action)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("challenge_type and action must be integers") from exc

    if action_int in (2, 4) and code in (None, ""):
        raise InvalidRequest(f"IDV action {action_int} requires code")
    if action_int == 5 and password in (None, ""):
        raise InvalidRequest("IDV action 5 (password) requires password")
    if action_int == 15 and pin in (None, ""):
        raise InvalidRequest("IDV action 15 (PIN) requires pin")
    if action_int == 23 and code in (None, ""):
        raise InvalidRequest("IDV action 23 (TOTP) requires code")
    if action_int == 17 and record_id in (None, ""):
        raise InvalidRequest("IDV action 17 (device approval poll) requires record_id")

    payload: dict[str, Any] = {
        "passport_ticket": ticket,
        "pseudo_id": pseudo,
        "challenge_type": ctype_int,
        "action": action_int,
    }
    if skip_handler:
        payload["skip_handler"] = skip_handler

    def _put(key: str, value: Any, *, mix: bool = False) -> None:
        if value is None:
            return
        payload[key] = _idv_js_mix(str(value)) if mix else value

    if action_int == 22:
        _put("platform", platform)
        _put("code", code)
        _put("access_token", access_token)
        _put("access_token_secret", access_token_secret)
        _put("id_token", id_token)
        _put("platform_app_id", platform_app_id)
        _put("nonce", nonce)
    elif action_int == 23:
        _put("code", code)
    else:
        mixed_fields = 0
        for key, value in (("code", code), ("password", password), ("pin", pin)):
            if value is not None:
                mixed_fields = 1
                _put(key, value, mix=True)
        payload["mix_mode"] = mixed_fields
        payload["fixed_mix_mode"] = mixed_fields
        _put("credential_assertion_data", credential_assertion_data)
        _put("webauthn_ticket", webauthn_ticket)
        _put("passkey", passkey)
        _put("aid", aid)
        if isinstance(questions, str):
            _put("questions", questions)
        elif questions is not None:
            _put("questions", json.dumps(questions, separators=(",", ":")))
        _put("record_id", record_id)

    if extra_params:
        for key, value in extra_params.items():
            if value is not None:
                payload[str(key)] = value
    return payload


def _log_idv_authenticate(action: int, challenge_type: int, response: Any, *, stage: str = "authenticate") -> None:
    """Redacted log for IDV AAAS calls (never logs codes/passwords/tickets)."""
    data = response.get("data") if isinstance(response, dict) and isinstance(response.get("data"), dict) else {}
    error_code = data.get("error_code") if isinstance(data, dict) else None
    description = data.get("description") if isinstance(data, dict) else None
    _logger.info(
        "Passport IDV %s: action=%s challenge_type=%s error_code=%s status=%s%s",
        stage,
        action,
        challenge_type,
        error_code if error_code is not None else "-",
        data.get("status") if isinstance(data, dict) and data.get("status") is not None else "-",
        f" description={description}" if description else "",
    )


def parse_idv_decision_conf(value: Any) -> dict | None:
    """Parse the ``x-tt-verify-idv-decision-conf`` response header.

    The header is a JSON object::

        {"passport_ticket": "...", "need_replay": true, "code": 0,
         "version": "v2.0.0", "extra": [{"type": 2, "info": "c***1@x.com",
         "pseudo_id": "...", "is_default": false, "is_rate_limited": false}],
         "url": "aweme://webview?...&url=https%3A%2F%2Finapp.tiktokv.com%2F
                 ucenter_web%2Fidv_inapp%2Fverification..."}

    Returns a normalized dict (factors with names, parsed ``web_url`` and
    its query such as ``api_domain``/``enter_from``/``page``), or ``None``
    when the value is empty/invalid.
    """
    from urllib.parse import parse_qs, unquote, urlparse

    obj = value
    if isinstance(obj, str):
        raw = obj.strip()
        if not raw:
            return None
        try:
            obj = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if not isinstance(obj, dict):
        return None

    factors: list[dict[str, Any]] = []
    for item in obj.get("extra") or obj.get("factors") or []:
        factor = _normalize_idv_factor(item)
        if factor is not None:
            factors.append(factor)

    web_url = ""
    web_query: dict[str, str] = {}
    raw_url = obj.get("url") or ""
    if isinstance(raw_url, str) and raw_url:
        outer_q = parse_qs(urlparse(raw_url).query)
        inner = unquote((outer_q.get("url") or [""])[0])
        if inner:
            web_url = inner.split("#", 1)[0]
            web_query = {k: v[0] for k, v in parse_qs(urlparse(inner).query).items() if v}

    return {
        "passport_ticket": obj.get("passport_ticket", "") or "",
        "need_replay": bool(obj.get("need_replay")),
        "code": obj.get("code"),
        "version": obj.get("version", "") or "",
        "factors": factors,
        "web_url": web_url,
        "api_domain": web_query.get("api_domain", "") or IDV_DEFAULT_API_DOMAIN,
        "enter_from": web_query.get("enter_from", ""),
        "page": web_query.get("page", ""),
        "faq_id": web_query.get("faq_id", ""),
        "raw_url": raw_url,
        "raw": obj,
    }


def _header_value(headers: Any, name: str) -> str:
    if not isinstance(headers, dict):
        return ""
    want = name.lower()
    for k, v in headers.items():
        if str(k).lower() == want:
            return str(v or "")
    return ""


def parse_idv_challenge(resp: Any) -> dict | None:
    """Return a normalized IDV challenge if ``resp`` is TikTok error 2135.

    Detection is by ``data.error_code == 2135`` (or a non-empty
    ``verify_ticket`` together with the IDV decision-conf header). Returns
    ``None`` for ordinary responses, captchas (1105/verify_center), and
    1011 "Account doesn't exist". The decision-conf header's factor list
    tells which identity check TikTok wants (for autoreg accounts the live
    response offered only ``email`` OTP to the account's bound mailbox).
    """
    if not isinstance(resp, dict):
        return None
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    headers = resp.get("_headers") if isinstance(resp.get("_headers"), dict) else {}
    error_code = data.get("error_code")
    try:
        is_2135 = error_code is not None and int(error_code) == IDV_REQUIRED_ERROR_CODE
    except (TypeError, ValueError):
        is_2135 = False
    header_raw = _header_value(headers, IDV_DECISION_CONF_HEADER)
    verify_ticket = data.get("verify_ticket", "") or ""
    if not is_2135 and not (verify_ticket and header_raw):
        return None

    decision = parse_idv_decision_conf(header_raw) or {}
    return {
        "error_code": IDV_REQUIRED_ERROR_CODE,
        "verify_ticket": verify_ticket,
        "passport_ticket": decision.get("passport_ticket", ""),
        "need_replay": bool(decision.get("need_replay")),
        "decision_conf": decision,
        "factors": decision.get("factors", []),
        "web_url": decision.get("web_url", ""),
        "api_domain": decision.get("api_domain", ""),
        "enter_from": decision.get("enter_from", ""),
        "page": decision.get("page", ""),
        "desc_url": data.get("desc_url", "") or "",
        "description": data.get("description", "") or "",
        "log_id": _header_value(headers, "x-tt-logid"),
        "message": resp.get("message", ""),
    }


def idv_error_from_response(resp: Any) -> IdentityVerificationRequired | None:
    """Build :class:`IdentityVerificationRequired` from a 2135 response, else None."""
    hint = parse_idv_challenge(resp)
    if not hint:
        return None
    factors = hint.get("factors") or []
    names = ", ".join(sorted({f.get("factor", "unknown") for f in factors})) or "unknown"
    return IdentityVerificationRequired(
        f"TikTok requires identity verification (IDV, error_code 2135); "
        f"available factors: {names}. Open the IDV challenge / complete the "
        f"verification factor, then replay login (need_replay={hint['need_replay']}).",
        verify_ticket=hint.get("verify_ticket", ""),
        passport_ticket=hint.get("passport_ticket", ""),
        decision_conf=hint.get("decision_conf") or None,
        factors=factors,
        web_url=hint.get("web_url", ""),
        desc_url=hint.get("desc_url", ""),
        need_replay=bool(hint.get("need_replay")),
        log_id=hint.get("log_id", ""),
        http_status=resp.get("_http_status") if isinstance(resp, dict) else None,
    )


def _log_idv_warning(hint: dict) -> None:
    names = sorted({f.get("factor", "unknown") for f in (hint.get("factors") or [])})
    _logger.warning(
        "Passport requires IDV verification (error_code=2135): "
        "verify_ticket=%s factors=%s need_replay=%s log_id=%s",
        "present" if hint.get("verify_ticket") else "missing",
        names or ["unknown"],
        hint.get("need_replay"),
        hint.get("log_id") or "-",
    )


def _transport_proxy(transport: Any) -> str | None:
    """Resolve an active proxy URL from a transport when configured."""
    proxy_list = getattr(transport, "_proxy_list", None)
    if proxy_list:
        if hasattr(transport, "_next_proxy"):
            try:
                return transport._next_proxy()
            except Exception:
                return proxy_list[0]
        return proxy_list[0]
    return getattr(transport, "_proxy", None) or getattr(transport, "proxy", None) or None


def _solve_bdturing_ticket(
    transport: MobileTransport,
    *,
    detail: str,
    challenge_code: int | None,
    use_48: bool = True,
) -> str:
    """Run one end-to-end bdturing slide-captcha solve, return the ticket.

    Defaults to the live 48.x flow (``use_48=True``): ChaCha20 ``edata``
    request/response encryption, inline challenge images, 288px H5
    coordinate scaling, and ``gen_trajectory_48``. On a 48.x server-side
    pass (``code=200, data=null, msg_sub_code="success"``) there is no wire
    ticket; the empty string is returned and the caller replays the
    original request without a ``captcha=`` field.

    With ``use_48=False`` the legacy 2024 plaintext flow is kept unchanged:
    the returned ticket is always non-empty, otherwise this raises.

    Raises when the challenge descriptor is incomplete or verify fails,
    in which case `_captcha_retry` gives up and returns the blocked
    response unchanged.

    The solver needs numpy + Pillow (extra: `pip install
    tiktok-private-api[captcha]`); cv2 is used when available.
    """
    from ..core import bdturing

    def _fetch_images(
        bg: bytes | None, piece: bytes | None, url1: str | None, url2: str | None,
    ) -> tuple[bytes, bytes]:
        need_bg = bg is None
        need_piece = piece is None
        if need_bg or need_piece:
            import httpx as _httpx

            proxy = _transport_proxy(transport)
            if proxy:
                with _httpx.Client(timeout=30.0, proxy=proxy) as _http:
                    if need_bg:
                        bg = _http.get(url1 or '').content
                    if need_piece:
                        piece = _http.get(url2 or '').content
            else:
                if need_bg:
                    bg = _httpx.get(url1 or '', timeout=30.0).content
                if need_piece:
                    piece = _httpx.get(url2 or '', timeout=30.0).content
        return bg, piece  # type: ignore[return-value]

    if not use_48:
        challenge = bdturing.fetch_challenge(
            transport, challenge_code=challenge_code, detail=detail or '',
        )
        data = challenge.get('data') or {}
        question = data.get('question') or {}
        captcha_id = data.get('id', '')
        url1 = question.get('url1')
        url2 = question.get('url2')
        if not (captcha_id and url1 and url2):
            raise RuntimeError('bdturing: challenge descriptor missing id/url1/url2')

        bg_bytes, piece_bytes = _fetch_images(None, None, url1, url2)
        offset = bdturing.solve_slide(bg_bytes, piece_bytes)
        tip_y = int(question.get('tip_y', 0))
        reply = bdturing.gen_trajectory(offset, tip_y)
        verify_resp = bdturing.verify(
            transport, captcha_id=captcha_id, mode='slide', reply=reply,
            challenge_code=challenge_code, detail=detail or '',
        )
        ticket = bdturing.extract_ticket(verify_resp)
        if not ticket:
            raise RuntimeError('bdturing: verify did not return a usable ticket')
        return ticket

    challenge = bdturing.fetch_challenge(
        transport, challenge_code=challenge_code, detail=detail or '',
        use_48=True,
    )
    parsed = bdturing.parse_challenge_response(challenge)
    captcha_id = parsed.get('captcha_id') or ''
    question = parsed.get('question') or {}
    verify_id = parsed.get('verify_id') or ''
    mode = parsed.get('mode') or 'slide'
    if mode != 'slide':
        raise RuntimeError(f'bdturing: unsupported challenge mode {mode!r}')
    bg_bytes = parsed.get('bg_bytes')
    piece_bytes = parsed.get('piece_bytes')
    url1 = question.get('url1')
    url2 = question.get('url2')
    if not captcha_id or (bg_bytes is None and not url1) or (
        piece_bytes is None and not url2
    ):
        raise RuntimeError('bdturing: challenge descriptor missing id/url1/url2')
    bg_bytes, piece_bytes = _fetch_images(bg_bytes, piece_bytes, url1, url2)

    offset = bdturing.solve_slide(bg_bytes, piece_bytes)
    bg_width = bdturing._image_width(
        bg_bytes, default=bdturing.NATIVE_SLIDE_IMG_WIDTH,
    )
    drag_width = bdturing.H5_SLIDE_CSS_WIDTH
    scaled_offset = bdturing.scale_slide_offset(
        offset, bg_width=bg_width, drag_width=drag_width,
    )
    tip_y = int(parsed.get('tip_y', question.get('tip_y', 0)) or 0)
    reply = bdturing.gen_trajectory_48(scaled_offset, tip_y)
    verify_resp = bdturing.verify(
        transport, captcha_id=captcha_id, mode='slide', reply=reply,
        challenge_code=challenge_code, detail=detail or '',
        modified_img_width=drag_width, use_48=True, verify_id=verify_id,
        drag_width=drag_width,
    )
    outcome = bdturing.parse_verify_response(verify_resp)
    if not outcome.passed:
        # Live 48.x pass is `code=200` + `data=null`; accept the minimal
        # shape even when msg_code/msg_sub_code are absent (errors never 200).
        raw = outcome.raw if isinstance(outcome.raw, dict) else {}
        bare_48_pass = (
            outcome.code == 200
            and raw.get("data") is None
            and not outcome.error_msg
            and outcome.msg_sub_code != "verify_err"
        )
        if not bare_48_pass:
            reason = outcome.error_msg or outcome.msg_sub_code or outcome.message
            details = f"code={outcome.code}" if outcome.code is not None else "no code"
            raise RuntimeError(
                f'bdturing: verify did not pass ({details}: {reason or "unknown"})',
            )
    if outcome.ticket:
        return outcome.ticket
    if outcome.server_side_pass or outcome.code == 200:
        return ''
    raise RuntimeError('bdturing: verify did not return a usable ticket')


def _captcha_retry(
    transport: MobileTransport,
    call: Callable[[str | None], Any],
    *,
    label: str,
    initial_captcha: str | None = None,
    max_retries: int = CAPTCHA_MAX_RETRIES,
    use_48: bool = True,
) -> Any:
    """Call `call(captcha_arg)` with auto-captcha retry.

    Flow:
      1. Try `call(initial_captcha)`.
      2. If the response reads as captcha-blocked (opaque empty/-1 body,
         or bdturing-detected decision_conf/image_captcha), solve the slide
         captcha locally (``tiktokflow.core.bdturing``) and retry with the
         resulting ticket (or without a ticket on a 48.x server-side pass).
         Disable with ``TIKTOKFLOW_AUTO_CAPTCHA=0``.
      3. Up to ``max_retries`` extra attempts, exponential backoff.

    Logs retry attempts without ever logging the response body or the
    captcha ticket itself. Returns the last response (or raises the last
    exception) when retries are exhausted.
    """
    auto_solve = os.environ.get(AUTO_CAPTCHA_ENV, "1").strip().lower() not in (
        "0", "false", "no", "off",
    )
    captcha_arg = initial_captcha
    backoff = CAPTCHA_INITIAL_BACKOFF
    last_resp: Any = None
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        resp: Any = None
        exc: Exception | None = None
        try:
            resp = call(captcha_arg)
        except AuthError as e:
            exc = e
            if e.http_status not in (401, 403):
                raise

        last_resp = resp
        last_exc = exc

        if exc is not None:
            needs = True
            hint = None
        else:
            if isinstance(resp, dict) and resp.get("_empty") and resp.get("status_code") == -1:
                _logger.warning(
                    "%s: empty/-1 response (silent device-trust drop, no captcha descriptor); skipping bdturing",
                    label,
                )
                return resp

            needs, hint = _is_captcha_blocked(resp)

        if not needs:
            return resp

        if attempt >= max_retries:
            _logger.warning(
                "%s: captcha retry exhausted after %d attempt(s)", label, attempt + 1,
            )
            if exc is not None:
                raise exc
            return resp

        if not auto_solve:
            _logger.info(
                "%s: captcha challenge detected but %s=0; returning as-is",
                label, AUTO_CAPTCHA_ENV,
            )
            if exc is not None:
                raise exc
            return resp

        detail = (hint or {}).get("decision_conf", "") or ""
        challenge_code = (hint or {}).get("challenge_code")
        _logger.info(
            "%s: captcha challenge, solving (attempt=%d, has_hint=%s)",
            label, attempt + 1, bool(hint),
        )
        try:
            ticket = _solve_bdturing_ticket(
                transport, detail=detail, challenge_code=challenge_code or 1105,
                use_48=use_48,
            )
            captcha_arg = ticket or None
        except Exception as se:
            _logger.warning(
                "%s: captcha solve failed (%s); giving up",
                label, type(se).__name__,
            )
            if exc is not None:
                raise exc
            return resp

        time.sleep(backoff)
        backoff *= 2

    if last_exc is not None:
        raise last_exc
    return last_resp


def _mix(value: str) -> str:
    """mix_mode=1 field encoding: XOR each byte with 0x05, then lowercase hex.
    Confirmed correct via jadx decompilation (X.C038F.LIZIZ in classes2.dex)."""
    return "".join("%02x" % (b ^ 0x05) for b in value.encode("utf-8"))


def _email_send_code_data(email: str, scene: str) -> dict[str, Any]:
    """Build the email/send_code form body.

    The register payload is a verbatim match of the live TikTok Android 48.2.4
    request (captured 2026-12-21): the app hex-mixes the email and sends the
    numeric scene/type plus the account-selection flags.  Sending just
    ``email`` + ``scene=register`` (the old shape) got an HTTP 200 empty body.
    """
    if scene != "register":
        return {"email": email, "scene": scene}
    return {
        "account_sdk_source": "app",
        "rule_strategies": "2",
        "mix_mode": "1",
        "enable_account_selection": "1",
        "multi_login": "1",
        "type": "3433",
        "email": _mix(email),
        "email_theme": "2",
        "use_passport_ticket": "1",
        "scene": "3",
    }


# RSA public keys embedded in the v46.7.3 APK (base64 DER SubjectPublicKeyInfo),
# candidates for password encryption (RSA/ECB/OAEPWithSHA*). classes3 key is
# co-located with /passport/user/login/ → primary passport candidate.
RSA_KEYS = {
    "classes3": "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAi15r9zfdlMuE3zfC3ZZEA4U0ursaCpeXTw024ezGLKOVz7E+hBgbAhsONpfZ9tTqzEm+nc48hSs0gvhbWxFd8wSelqqJQhpSaVFLwC8VKA/oPDL7MAwbGfnlaAADwer4EOZ29KJFRiWWxolOvw9Vpzfrca6JvxSe87Y2buZp+z9kFxlGfUpyPpTkqh/8IuvZnQRTVnlOtZ1aV0urNjHgwj760LlCGO6Mwta82YTIrHIFO7JKhT5aXcrnrb7WnlojKtM3mNZ6q157D2fGiv+Gsule/ullOmXLvSkW0bJXCoQRnE9HxzmRKNss4ekmX3Vr+jmEcw1esSJ6V6LtY4JAeQIDAQAB",
    "classes8_a": "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAmrjnhFSv3K66fyKzNJkZq2Xq5sMAcRJhRVWHFzg6mxT2lymt8O27TA5wAiFlqwdDhZDDANb6jTk87nqokFT/SOzoniGgMVauhsVdk3sVGlivrePs35o03+N7iN7ApJ4R0i8RTuSi+zidZyylFLkoR+H/guusjNxZiIhRm9g2i9/ur18dYbz/g4XoKLMsnTWBubtjAEjtzIOX6zsJqrwkfEmHgdnokvC7xQjSnE3fWulXavwNTtabXcTIa0Rn4YQWazB56kTKel4dS5zoghys5IvH1kqjte+Yu3qoitnph69jxXukSl08jQzY1aE1OP4misJ3zUKoZOvzHBR5iedhQQIDAQAB",
    "classes8_b": "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAvekhb6Oaujs72xv5MW1iJqD17eE9dgUyEMPBa6RMu4yk8ByG7CeKRl4hFPa7NcF2U79EjKg4lXOh7mtoyPH87ZZSLzdPd3lk4o86saVwoNGNJDUJmYbGjj7331dJLtIw6SGbfHNUcWietWfkjA4nkw2an2d7adbHbDc3MB6G9kxtseUtlMRTYhfRBU9im3kicNv55fhFHbxfMtlaJQGMCiuP4q9ZiLp6+1JQql0UnlZXIN/GZB+/htlh9BRRZfL0bsRpXfVenzM88wB3DUmeTLBy/tPbwzzJm0J1C+Bmf8HmCjJmKNij/bCAOC2L0mSck9OPTQMUoDqPwBgzsYZfnwIDAQAB",
}


def encrypt_password_rsa(password: str, key_name: str = "classes3",
                         sha: str = "sha1", *,
                         pkcs1v15: bool = False,
                         encoding: str = "b64") -> str:
    """RSA encrypt the password with an embedded APK public key.
    padding: OAEP (default) or PKCS1v15 (pkcs1v15=True).
    encoding: 'b64' (default) or 'hex'.
    """
    import base64 as _b64
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding as _pad
    key = serialization.load_der_public_key(_b64.b64decode(RSA_KEYS[key_name]))
    if pkcs1v15:
        pad = _pad.PKCS1v15()
    else:
        algo = hashes.SHA256() if sha == "sha256" else hashes.SHA1()
        pad = _pad.OAEP(mgf=_pad.MGF1(algo), algorithm=algo, label=None)
    ct = key.encrypt(password.encode("utf-8"), pad)
    if encoding == "hex":
        return ct.hex()
    return _b64.b64encode(ct).decode()


PASSPORT_HOST = "api-va.tiktokv.com"
PASSPORT_BASE = f"https://{PASSPORT_HOST}"
PASSPORT_EU_BASE = "https://api16-normal-no1a.tiktokv.eu"

# Consent SDK constants captured from the live 48.2.4 signup flow.
CONSENT_COLL_POINT_ID = "747248640772"
CONSENT_SDK_VERSION = "2.7.4.4"
CONSENT_SDK_NAME = "pns_consent_sdk"


def build_consent_data(
    *,
    records: Any = None,
    coll_point_id: str = CONSENT_COLL_POINT_ID,
    flow: str = "age_gate_pass",
    entity_key: str = "conditions-policy-device-consent",
    status: int = 1,
    sdk_version: str = CONSENT_SDK_VERSION,
    sdk_name: str = CONSENT_SDK_NAME,
) -> dict[str, str]:
    """Build the form fields for ``/consent/api/record/create/v2``."""
    if records is None:
        rec_list = [{
            "flow": flow,
            "coll_point_id": str(coll_point_id),
            "entity_key": entity_key,
            "status": int(status),
        }]
        records = json.dumps(rec_list, separators=(",", ":"))
    elif not isinstance(records, str):
        records = json.dumps(records, separators=(",", ":"))
    return {
        "records": records,
        "sdk_version": sdk_version,
        "sdk_name": sdk_name,
    }


def _ios_483_passport_params(device: Any) -> dict[str, str]:
    """Extra AccountSDK/passport query params observed on genuine iOS 48.x.

    Live iOS 48.0.0 capture (W62-C) of ``GET /passport/popup/configuration/``
    carries ``multi_login=1``, ``from_accountsdk=1``, ``app_id=1233``,
    ``install_id=<iid>``, ``support_webview=1``, ``ssmix=a`` and
    ``resolution=<W>*<H>``; W66-A saw the same passport params on an
    authenticated ``profile_self``. Genuine Android 48.2.4 passport calls
    (r33/r37/r38) also send ``support_webview=1`` on send_code / code_login /
    register_verify_login. Our iOS signup previously sent none of these.
    """
    if getattr(device, "uses_live_483_wire", False) is not True:
        return {}
    out: dict[str, str] = {
        "support_webview": "1",
        "multi_login": "1",
        "from_accountsdk": "1",
        "app_id": str(getattr(device, "aid", "") or "1233"),
        "ssmix": "a",
    }
    install_id = str(getattr(device, "install_id", "") or "")
    if install_id:
        out["install_id"] = install_id
    res = str(getattr(device, "resolution", "") or "")
    if res:
        out["resolution"] = res.replace("x", "*", 1)
    return out


def _ios_483_passport_headers(device: Any) -> dict[str, str]:
    """Passport/AccountSDK headers observed on genuine iOS 48.x (W62-C/W69).

    ``passport-sdk-settings`` / ``passport-sdk-sign`` are also sent by genuine
    Android 48.2.4 passport calls (r33/r37/r38). ``passport-sdk-serializer: 1``
    is iOS-only (W62-C). The remaining headers are the lower TTNet wire layer
    observed on iOS 48.3.0 HTTP/2 writes (W69/W72/W74): ``x-ss-dp``,
    ``x-bd-kmsv``, ``x-tt-store-region(-src)``, ``x-tt-trace-id`` and
    ``accept-encoding``.
    """
    if getattr(device, "uses_live_483_wire", False) is not True:
        return {}
    hdrs: dict[str, str] = {
        "passport-sdk-settings": "x-tt-token",
        "passport-sdk-sign": "x-tt-token",
        "passport-sdk-serializer": "1",
        "x-ss-dp": "1233",
        "x-bd-kmsv": "0",
        "accept-encoding": "gzip, deflate, br",
    }
    tok = str(getattr(device, "passport_csrf_token", "") or "")
    if tok:
        hdrs["x-tt-passport-csrf-token"] = tok
    store_region = str(
        getattr(device, "store_country_code", "")
        or getattr(device, "region", "")
        or ""
    ).lower()
    if store_region:
        hdrs["x-tt-store-region"] = store_region
        hdrs["x-tt-store-region-src"] = "uid" if getattr(device, "is_authenticated", False) else "did"
    trace_hex = os.urandom(16).hex()
    hdrs["x-tt-trace-id"] = f"00-{trace_hex}-{trace_hex[:16]}-01"
    return hdrs


def _merge_ios_passport_params(device: Any, params: dict[str, Any] | None) -> dict[str, Any] | None:
    """Prepend iOS 48.3 passport query params; explicit ``params`` win."""
    ios_params = _ios_483_passport_params(device)
    if not ios_params:
        return params
    merged: dict[str, Any] = dict(ios_params)
    if params:
        merged.update(params)
    return merged


def _merge_ios_passport_headers(device: Any, headers: dict[str, str] | None) -> dict[str, str] | None:
    """Prepend iOS 48.3 passport headers; explicit ``headers`` win."""
    ios_headers = _ios_483_passport_headers(device)
    if not ios_headers:
        return headers
    merged: dict[str, str] = dict(ios_headers)
    if headers:
        merged.update(headers)
    return merged


def _is_android_482_wire(device: Any) -> bool:
    """True for the Android 48.2.4 native passport wire."""
    if getattr(device, "uses_live_483_wire", False) is True:
        return False
    if getattr(device, "bundle_id", "") or getattr(device, "ios_version", ""):
        return False
    plat = str(getattr(device, "device_platform", "") or "").lower()
    if plat and plat != "android":
        return False
    parts = str(getattr(device, "app_version", "") or "").split(".")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return (int(parts[0]), int(parts[1])) >= (48, 2)
    return False


def _android_482_passport_headers(device: Any) -> dict[str, str]:
    """Passport headers observed on genuine Android 48.2.4 signup calls (W99-A).

    ``x-tt-bypass-dp: 1`` and ``passport-sdk-settings/sign: x-tt-token`` are
    required by ``/passport/email/send_code/``; without them the endpoint
    answers ``message=error`` / ``error_code=6``.
    """
    if not _is_android_482_wire(device):
        return {}
    hdrs: dict[str, str] = {
        "x-tt-bypass-dp": "1",
        "passport-sdk-settings": "x-tt-token",
        "passport-sdk-sign": "x-tt-token",
    }
    tok = str(getattr(device, "passport_csrf_token", "") or "")
    if tok:
        hdrs["x-tt-passport-csrf-token"] = tok
    return hdrs


def _passport_base_for(device: Any) -> str:
    """Regional passport host: EU/EEA devices use the no1a EU host.

    Captured live App 48.x (PL) posts passport endpoints to
    ``api16-normal-no1a.tiktokv.eu``; the global ``api-va.tiktokv.com`` host
    answers those requests with an empty HTTP 200 body (silent drop).
    """
    from ..core.region import EU_EEA_REGIONS

    region = str(getattr(device, "region", "") or "").upper()
    store_idc = str(getattr(device, "store_idc", "") or "").lower()
    if region in EU_EEA_REGIONS or store_idc in ("no1a", "eu-ttp"):
        return PASSPORT_EU_BASE
    return PASSPORT_BASE


class PassportAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    def _p(self, path: str) -> str:
        """Route passport paths to the device's regional passport host."""
        if path.startswith("http://") or path.startswith("https://"):
            return path
        base = _passport_base_for(getattr(self._t, "device", None))
        return f"{base}{path}"

    def _login_request(
        self,
        path: str,
        data: dict[str, Any],
        *,
        sign_mode: str = "login",
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send a login request, capture session cookies, update device.

        Signs with the ``login`` Argus proto set by default (register flows
        override it). On the live iOS 48.3.0 wire the request must keep
        aid/app_name (and the aid inside X-Argus): stripping them via
        skip_app_id makes Passport answer 1011 "Account doesn't exist" even
        for existing accounts with valid credentials.
        """
        is_ios_483 = getattr(self._t.device, "uses_live_483_wire", False) is True
        headers = _merge_ios_passport_headers(self._t.device, headers)
        android_hdrs = _android_482_passport_headers(self._t.device)
        if android_hdrs:
            headers = {**(headers or {}), **android_hdrs}
        params = _merge_ios_passport_params(self._t.device, params)
        kw: dict[str, Any] = {
            "data": data,
            "raw": True,
            "skip_app_id": not (is_ios_483 or _is_android_482_wire(self._t.device)),
            "sign_mode": sign_mode,
        }
        if headers:
            kw["headers"] = headers
        if params:
            kw["params"] = params
        resp = self._t.post(self._p(path), **kw)
        cookies = dict(resp.cookies)
        body = _parse_aweme_envelope(resp)
        response_data = body.get("data") if isinstance(body, dict) else None
        self._t.device.update_session(response_data, cookies)
        if isinstance(body, dict):
            idv = parse_idv_challenge(body)
            if idv:
                _log_idv_warning(idv)
                body.setdefault("idv", idv)
        return body

    @staticmethod
    def raise_if_idv(resp: Any) -> Any:
        """Raise :class:`IdentityVerificationRequired` when ``resp`` is 2135 IDV.

        Returns ``resp`` unchanged for any non-IDV response (including
        captcha challenges), so callers can do ``resp = api.raise_if_idv(resp)``.
        """
        err = idv_error_from_response(resp)
        if err is not None:
            raise err
        return resp

    def idv_challenges(self, passport_ticket: str, *, api_domain: str = "") -> dict[str, Any]:
        """GET ``/passport/aaas/challenges/`` for an IDV ``passport_ticket``.

        Read-only pure-HTTP probe of the factors TikTok offers in a 2135 IDV
        challenge. ``passport_ticket`` comes from
        ``resp["idv"]["passport_ticket"]`` (or ``decision_conf``); the
        default host matches the webview's ``api_domain`` query parameter.
        Completing IDV itself needs the account's verification factor (e.g.
        email/SMS code, password, TOTP) via ``/passport/aaas/authenticate/``.
        """
        base = _idv_api_base(api_domain)
        return self._t.get(
            f"{base}/passport/aaas/challenges/",
            params={"passport_ticket": passport_ticket, "skip_handler": "error_handler"},
            full_sign=True,
        )

    def idv_authenticate(
        self,
        passport_ticket: str | dict[str, Any],
        pseudo_id: str,
        challenge_type: int,
        action: int,
        *,
        code: str | None = None,
        password: str | None = None,
        pin: str | None = None,
        questions: Any = None,
        record_id: str | None = None,
        aid: str | None = None,
        credential_assertion_data: str | None = None,
        webauthn_ticket: str | None = None,
        passkey: str | None = None,
        platform: str | None = None,
        access_token: str | None = None,
        access_token_secret: str | None = None,
        id_token: str | None = None,
        platform_app_id: str | None = None,
        nonce: str | None = None,
        skip_handler: str | None = "error_handler",
        api_domain: str = "",
        extra_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST ``/passport/aaas/authenticate/`` — complete an IDV factor.

        Pure-HTTP equivalent of ``tc()`` from TikTok's IDV web app
        (``tiktok_account_idv/verification.js``). ``passport_ticket`` comes
        from ``resp["idv"]["passport_ticket"]`` (also accepts the ``idv``
        dict itself); ``pseudo_id``/``challenge_type`` come from a factor
        returned by :func:`idv_factors` / :func:`idv_factor` (or
        ``idv_challenges()["data"]["challenges"]``). ``api_domain`` defaults
        to ``api16-normal-c-alisg.tiktokv.com`` (the webview's value).

        Actions (from the IDV web JS)::

            1  send code (SMS/generic)        3  send/resend code (email)
            2  verify code (SMS/generic)      4  verify code (email)
            5  password                       15 PIN
            23 TOTP code (plaintext)          6/7 passkey
            12/7 trusted friend               13/14 security questions
            16/17 device approval (17 polls record_id)
            22 third-party OAuth

        ``code``/``password``/``pin`` are encoded exactly like the web app
        (XOR-0x05 hex without zero-padding + ``mix_mode``/
        ``fixed_mix_mode``); actions 22/23 send fields plaintext. Use
        ``extra_params`` for anything not covered explicitly.

        The response is returned as-is (pass it to
        ``raise_if_idv()``/inspect ``data.error_code``). Logging is redacted:
        codes, passwords, PINs and tickets are never written to logs.
        """
        payload = build_idv_authenticate_payload(
            passport_ticket,
            pseudo_id,
            challenge_type,
            action,
            code=code,
            password=password,
            pin=pin,
            questions=questions,
            record_id=record_id,
            aid=aid,
            credential_assertion_data=credential_assertion_data,
            webauthn_ticket=webauthn_ticket,
            passkey=passkey,
            platform=platform,
            access_token=access_token,
            access_token_secret=access_token_secret,
            id_token=id_token,
            platform_app_id=platform_app_id,
            nonce=nonce,
            skip_handler=skip_handler,
            extra_params=extra_params,
        )
        resp = self._t.post(
            f"{_idv_api_base(api_domain)}/passport/aaas/authenticate/",
            data=payload,
            params=payload,
            full_sign=True,
        )
        _log_idv_authenticate(int(action), int(challenge_type), resp)
        return resp

    def replay_login(
        self,
        *,
        email: str | None = None,
        mobile: str | None = None,
        username: str | None = None,
        account: str | None = None,
        password: str | None = None,
        base_data: dict[str, Any] | None = None,
        passport_ticket: str | None = None,
        verify_ticket: str | None = None,
        use_passport_ticket: bool | str | None = None,
        passport_ticket_field: str = "passport_ticket",
        verify_ticket_field: str = "verify_ticket",
        use_passport_ticket_field: str = "use_passport_ticket",
        login_path: str = "/passport/user/login/",
        extra_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Replay the login after IDV success when ``need_replay=True``.

        The IDV decision-conf asks the client to repeat the original login
        with the verification tickets attached. This rebuilds the unified
        ``/passport/user/login/`` body (same ``_mix`` password encoding as
        :meth:`user_login`) and appends:

        - ``passport_ticket_field`` (default ``passport_ticket``) when
          ``passport_ticket`` is given (from ``resp["idv"]
          ["passport_ticket"]``);
        - ``verify_ticket_field`` (default ``verify_ticket``) when
          ``verify_ticket`` is given (from the 2135 ``data.verify_ticket``);
        - ``use_passport_ticket_field`` = ``"1"`` when
          ``use_passport_ticket`` is truthy (a string is sent verbatim).

        ASSUMPTION / not yet verified on the live wire: the exact ticket
        field names the server expects for replay are unknown (only the
        decision-conf header's ``passport_ticket``/``need_replay`` are
        confirmed). Every name/value is therefore parameterizable via
        ``passport_ticket_field``, ``verify_ticket_field``,
        ``use_passport_ticket_field``, and ``extra_params``. For non-password
        logins (SMS/email-code/OAuth) pass ``base_data`` (verbatim login
        body) and optionally ``login_path``. A 2135 response here will again
        carry ``resp["idv"]`` for the next round.
        """
        if base_data is not None:
            data: dict[str, Any] = dict(base_data)
        else:
            if not password:
                raise InvalidRequest("replay_login requires password (or base_data with the original login body)")
            if not any((email, mobile, username, account)):
                raise InvalidRequest(
                    "replay_login requires one of email/mobile/username/account (or base_data)"
                )
            data = {"password": _mix(password), "mix_mode": "1"}
            if email:
                data["email"] = email
            if mobile:
                data["mobile"] = mobile
            if username:
                data["username"] = username.lower()
            if account:
                data["account"] = account

        ticket = _coerce_idv_passport_ticket(passport_ticket)
        if ticket:
            data[passport_ticket_field] = ticket
        if verify_ticket:
            data[verify_ticket_field] = verify_ticket
        if use_passport_ticket:
            data[use_passport_ticket_field] = use_passport_ticket if isinstance(use_passport_ticket, str) else "1"
        if extra_params:
            for key, value in extra_params.items():
                if value is not None:
                    data[str(key)] = value
        if not ticket and not verify_ticket and not extra_params:
            raise InvalidRequest(
                "replay_login requires passport_ticket and/or verify_ticket (or extra_params)"
            )

        identifier = next(
            (k for k, v in (("email", email), ("mobile", mobile), ("username", username), ("account", account)) if v),
            "base_data" if base_data is not None else "-",
        )
        _logger.info(
            "Passport IDV replay login: identifier=%s passport_ticket=%s verify_ticket=%s "
            "use_passport_ticket=%s path=%s",
            identifier,
            "present" if ticket else "missing",
            "present" if verify_ticket else "missing",
            "yes" if use_passport_ticket else "no",
            login_path,
        )
        return self._login_request(login_path, data)

    def account_info(self) -> dict[str, Any]:
        """/passport/account/info/v2/"""
        return self._t.get("/passport/account/info/v2/", full_sign=True)

    def token_beat(self) -> dict[str, Any]:
        """/passport/token/beat/v2/ — token keepalive."""
        return self._t.get("/passport/token/beat/v2/", full_sign=True)

    def email_login(self, email: str, password: str) -> dict[str, Any]:
        """/passport/email/login/ — captures session cookies.
        email + password are mix_mode-encoded (XOR0x05+hex)."""
        return self._login_request("/passport/email/login/", {
            "mix_mode": "1",
            "email": email,
            "password": _mix(password),
            "account_sdk_source": "app",
        })

    def sms_login(self, mobile: str, code: str) -> dict[str, Any]:
        """/passport/mobile/sms_login/ — captures session cookies."""
        return self._login_request("/passport/mobile/sms_login/", {
            "mobile": mobile,
            "code": code,
        })

    def send_sms_code(
        self,
        mobile: str,
        *,
        scene: str = "register",
        type_: int | None = None,
        captcha: str | None = None,
        auto_captcha: bool = True,
        reg_store_region: str | None = None,
        user_selected_region: Any = None,
    ) -> dict[str, Any]:
        """/passport/mobile/send_code/v1/ — request SMS verification code.
        Encodes mobile, type, unbind_exist with mix_mode=1 per decompiled C09400rGa.

        On ``scene="register"`` with ``auto_captcha=True`` (default) and
        ``TIKTOKFLOW_RUCAPTCHA_KEY`` set, a captcha-blocked response is
        solved via bdturing and the request is replayed up to
        ``CAPTCHA_MAX_RETRIES`` times.

        iOS 48.3.0 parity (W103-B): genuine 48.x body also carries
        ``account_sdk_source=app`` and ``multi_login=1``, and the request uses
        the AccountSDK query params/headers from :func:`_ios_483_passport_params`
        / :func:`_ios_483_passport_headers` plus the signup region params."""
        is_ios_483 = getattr(self._t.device, "uses_live_483_wire", False) is True
        if type_ is None:
            type_ = 24 if scene == "register" else 1

        extra_params: dict[str, Any] = {}
        if is_ios_483:
            extra_params.update(_ios_483_passport_params(self._t.device))
        if reg_store_region:
            extra_params["reg_store_region"] = str(reg_store_region).lower()
        if user_selected_region is not None:
            extra_params["user_selected_region"] = str(user_selected_region)
        extra_headers = _ios_483_passport_headers(self._t.device) or None

        def _call(cap: str | None) -> dict[str, Any]:
            data: dict[str, Any] = {
                "mobile": _mix(mobile),
                "type": _mix(str(type_)),
                "unbind_exist": _mix("0"),
                "mix_mode": "1",
                "is6Digits": "1",
                "auto_read": "0",
            }
            if scene == "register":
                data["check_register"] = "1"
            elif scene == "login":
                data["check_register"] = "0"
            if is_ios_483:
                data["account_sdk_source"] = "app"
                data["multi_login"] = "1"
            if cap:
                data["captcha"] = cap
            kw: dict[str, Any] = {
                "data": data,
                "full_sign": True,
                "sign_mode": "sms" if scene == "login" else "register",
            }
            if _is_android_482_wire(self._t.device):
                kw["skip_app_id"] = False
                android_hdrs = _android_482_passport_headers(self._t.device)
                if android_hdrs:
                    kw["headers"] = android_hdrs
            if extra_params:
                kw["params"] = extra_params
            if extra_headers:
                kw["headers"] = extra_headers
            return self._t.post(self._p("/passport/mobile/send_code/v1/"), **kw)

        if auto_captcha and scene == "register":
            return _captcha_retry(self._t, _call, label="send_sms_code(register)", initial_captcha=captcha)
        return _call(captcha)

    def send_phone_bind_code(
        self,
        mobile: str,
        *,
        type_: int = 42,
        captcha: str | None = None,
        reg_store_region: str | None = None,
        user_selected_region: Any = None,
    ) -> dict[str, Any]:
        """``/passport/mobile/send_code/v1/`` for the conditional phone-bind gate.

        Genuine 48.x capture (r37/r38 ``/passport/mobile/send_code/v1/`` after
        ``register_verify_login`` answered 2100 ``is_register_for_verify=true``):
        ``auto_read=0&account_sdk_source=app&unbind_exist=<mix 0>&mix_mode=1&
        mobile=<mix>&is6Digits=1&multi_login=1&type=<mix 42>`` — i.e. type 42
        (``ACTIVATION_BIND_V2``) so the mixed value is ``3137``. The legacy
        :meth:`send_sms_code` body (type 24, ``check_register=1``, plain
        ``account_sdk_source`` absent) does not match this flow.

        ``mobile`` is the formatted number as typed by the user (e.g.
        ``"+48 123456789"``); it is XOR-mixed like the genuine client.
        """
        data: dict[str, Any] = {
            "auto_read": "0",
            "account_sdk_source": "app",
            "unbind_exist": _mix("0"),
            "mix_mode": "1",
            "mobile": _mix(mobile),
            "is6Digits": "1",
            "multi_login": "1",
            "type": _mix(str(type_)),
        }
        if captcha:
            data["captcha"] = captcha
        params: dict[str, Any] = {}
        if reg_store_region:
            params["reg_store_region"] = str(reg_store_region).lower()
        if user_selected_region is not None:
            params["user_selected_region"] = str(user_selected_region)
        kw: dict[str, Any] = {
            "data": data,
            "full_sign": True,
            "sign_mode": "register",
        }
        if params:
            kw["params"] = params
        if _is_android_482_wire(self._t.device):
            kw["skip_app_id"] = False
            android_hdrs = _android_482_passport_headers(self._t.device)
            if android_hdrs:
                kw["headers"] = android_hdrs
        return self._t.post(self._p("/passport/mobile/send_code/v1/"), **kw)

    def send_email_code(
        self,
        email: str,
        *,
        scene: str = "login",
        captcha: str | None = None,
        auto_captcha: bool = True,
        reg_store_region: str | None = None,
        user_selected_region: Any = None,
    ) -> dict[str, Any]:
        """/passport/email/send_code/

        On ``scene="register"`` with ``auto_captcha=True`` (default) and
        ``TIKTOKFLOW_RUCAPTCHA_KEY`` set, a captcha-blocked response (empty
        body / ``status_code=-1`` / HTTP 403 / bdturing decision_conf) is
        solved via bdturing and the request is replayed up to
        ``CAPTCHA_MAX_RETRIES`` times."""
        is_ios_483 = getattr(self._t.device, "uses_live_483_wire", False) is True

        # Genuine 48.2.4 register requests carry the signup region in the
        # query string (``reg_store_region=pl&user_selected_region=0``).
        extra_params: dict[str, Any] = {}
        if is_ios_483:
            extra_params.update(_ios_483_passport_params(self._t.device))
        if reg_store_region:
            extra_params["reg_store_region"] = str(reg_store_region).lower()
        if user_selected_region is not None:
            extra_params["user_selected_region"] = str(user_selected_region)
        extra_headers = _android_482_passport_headers(self._t.device) or None
        if is_ios_483:
            extra_headers = _ios_483_passport_headers(self._t.device) or None

        def _call(cap: str | None) -> dict[str, Any]:
            data: dict[str, Any] = _email_send_code_data(email, scene)
            if cap:
                data["captcha"] = cap
            kw: dict[str, Any] = {
                "data": data,
                "full_sign": True,
                "skip_app_id": not (is_ios_483 or _is_android_482_wire(self._t.device)),
                "sign_mode": "register" if scene == "register" else "login",
            }
            if extra_params:
                kw["params"] = extra_params
            if extra_headers:
                kw["headers"] = extra_headers
            return self._t.post(self._p("/passport/email/send_code/"), **kw)

        if auto_captcha and scene == "register":
            return _captcha_retry(self._t, _call, label="send_email_code(register)", initial_captcha=captcha)
        return _call(captcha)

    def email_register(
        self,
        email: str,
        password: str,
        code: str,
        *,
        recaptcha_token: str = "",
        captcha: str | None = None,
        auto_captcha: bool = True,
    ) -> dict[str, Any]:
        """/passport/email/register/v2/ — captures session cookies.

        Real client also sends mix_mode=1/fixed_mix_mode=1 (encrypted-field
        envelope flag); include them so the server accepts the request.

        With ``auto_captcha=True`` (default) and ``TIKTOKFLOW_RUCAPTCHA_KEY``
        set, a captcha-blocked response is solved via bdturing and replayed
        up to ``CAPTCHA_MAX_RETRIES`` times."""
        def _call(cap: str | None) -> dict[str, Any]:
            data: dict[str, Any] = {
                "email": _mix(email),
                "password": _mix(password),
                "code": _mix(code),
                "mix_mode": "1",
                "fixed_mix_mode": "1",
                "type": "34",
            }
            if recaptcha_token:
                data["recaptcha_token"] = recaptcha_token
            if cap:
                data["captcha"] = cap
            return self._login_request("/passport/email/register/v2/", data, sign_mode="register")

        if auto_captcha:
            return _captcha_retry(self._t, _call, label="email_register", initial_captcha=captcha)
        return _call(captcha)

    def logout(self) -> dict[str, Any]:
        """/passport/user/logout/"""
        return self._t.post("/passport/user/logout/", full_sign=True)

    def check_email(self, email: str, code: str | None = None) -> dict[str, Any]:
        """/passport/email/check_code/ — verify email code."""
        params: dict[str, Any] = {"email": email}
        if code:
            params["code"] = code
        return self._t.get("/passport/email/check_code/", params=params, full_sign=True)

    def account_set(self, **fields: Any) -> dict[str, Any]:
        """/passport/account/set/ — update account fields."""
        return self._t.post("/passport/account/set/", data=fields, full_sign=True)

    def available_ways(self) -> dict[str, Any]:
        """/passport/auth/available_ways/ — available login methods."""
        return self._t.get("/passport/auth/available_ways/", full_sign=True)

    def raise_if_suspended(self, resp: Any) -> Any:
        """Raise :class:`AccountSuspendedError` when ``resp`` has status_code=9.

        Thin Passport-side alias of
        :func:`tiktokflow.core.account_standing.raise_if_suspended`; returns
        ``resp`` unchanged otherwise. Note: on a suspended account passport
        endpoints answer as if logged out (error_code 1/13 "session expired"),
        so suspension is reliably detected on aweme endpoints such as
        ``profile_self`` and ``/tiktok/account/status/get/v1``.
        """
        from ..core.account_standing import raise_if_suspended
        return raise_if_suspended(resp)

    def password_check(self) -> dict[str, Any]:
        """/passport/password/check/ — check if password is set."""
        return self._t.get("/passport/password/check/", full_sign=True)

    def user_settings(self) -> dict[str, Any]:
        """/passport/user/setting/ — account security settings."""
        return self._t.get("/passport/user/setting/", full_sign=True)

    def switch_account(self) -> dict[str, Any]:
        """/passport/account/switch/v2/"""
        return self._t.post("/passport/account/switch/v2/", full_sign=True)

    # ------------------------------------------------------------------
    # LOGIN — mobile / username / passwordless-email / OAuth / QR-code
    # ------------------------------------------------------------------

    def user_login(
        self,
        *,
        email: str | None = None,
        mobile: str | None = None,
        username: str | None = None,
        account: str | None = None,
        password: str,
        token: str | None = None,
        captcha: str | None = None,
        scene: int | None = None,
    ) -> dict[str, Any]:
        """/passport/user/login/ — unified login endpoint. Pass exactly one
        of email/mobile/username/account plus a password; captures session
        cookies.

        Verified: X.C0rHR.LJIIJJI() in the APK (classes25.dex) — the same
        static builder backs email-login, mobile-login, and username-login
        internally (params: email|mobile|username|account, password,
        mix_mode=1, optional token/captcha/scene). username is lowercased
        before sending, matching the client."""
        # mix_mode=1: only the PASSWORD is XOR0x05+hex encoded; the login
        # identifier is sent plaintext (server matched hex-encoded identifiers
        # as literal usernames -> error 1011 "Account doesn't exist").
        data: dict[str, Any] = {"password": _mix(password), "mix_mode": "1"}
        if email:
            data["email"] = email
        if mobile:
            data["mobile"] = mobile
        if username:
            data["username"] = username.lower()
        if account:
            data["account"] = account
        if token:
            data["token"] = token
        if captcha:
            data["captcha"] = captcha
        if scene:
            data["scene"] = str(scene)
        return self._login_request("/passport/user/login/", data)

    def mobile_login(
        self, mobile: str, password: str, *, captcha: str | None = None,
        scene: int | None = None,
    ) -> dict[str, Any]:
        """Login by phone/mobile + password. See user_login() —
        /passport/user/login/. Verified via X.C0rHR.LJIIJJI() (same builder
        as email/username login, mobile branch)."""
        return self.user_login(mobile=mobile, password=password, captcha=captcha, scene=scene)

    def username_login(
        self, username: str, password: str, *, captcha: str | None = None,
    ) -> dict[str, Any]:
        """Login by username + password. See user_login() —
        /passport/user/login/. Verified via X.C0rHR.LJIIJJI() (same builder
        as email/mobile login, username branch)."""
        return self.user_login(username=username, password=password, captcha=captcha)

    def email_code_login(
        self,
        email: str,
        code: str,
        *,
        type_: int = 13,
        account_sdk_source: str | None = None,
        mix_mode: str = "1",
        enable_account_selection: Any = None,
        multi_login: Any = None,
        scene: Any = None,
        captcha: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """/passport/app/email/code_login/ — passwordless login: email +
        verification code (send the code first via
        send_email_code(email, scene="login")). Captures session cookies.

        Verified: X.C09200rFg.LIZ() in the APK — params: email, code, type,
        mix_mode=1. `type_` mirrors the client's
        AccountLoginSignupUnificationExperiment flag: 13 = legacy flow,
        16 = the newer unified login/signup flow; both were seen as literal
        constants in the decompiled source.

        The 48.2.4 signup flow calls this endpoint with type=3433 plus
        account_sdk_source=app, enable_account_selection=1, multi_login=1
        and scene=0; pass those through when driving that flow."""
        # Live 48.2.4 capture (W96-B, /passport/app/email/code_login/): with
        # mix_mode=1 BOTH email and code are XOR0x05+hex encoded, not plaintext.
        enc = _mix if str(mix_mode) == "1" else (lambda v: v)
        data: dict[str, Any] = {
            "email": enc(email),
            "code": enc(code),
            "type": str(type_),
            "mix_mode": mix_mode,
        }
        if account_sdk_source is not None:
            data["account_sdk_source"] = account_sdk_source
        if enable_account_selection is not None:
            data["enable_account_selection"] = str(enable_account_selection)
        if multi_login is not None:
            data["multi_login"] = str(multi_login)
        if scene is not None:
            data["scene"] = str(scene)
        if captcha:
            data["captcha"] = captcha
        data.update({k: v for k, v in extra.items() if v is not None})
        return self._login_request("/passport/app/email/code_login/", data)

    def _oauth_params(
        self,
        platform: str,
        access_token: str | None,
        code: str | None,
        expires_in: int | None,
        platform_app_id: str | None,
        extra: dict[str, str] | None,
    ) -> dict[str, str]:
        """Build the shared OAuth param set. Verified: X.C09980rIg.LIZIZ()
        in the APK — param order/names: platform, access_token, expires_in,
        code, platform_app_id, then any extra provider-specific fields."""
        data: dict[str, str] = {"platform": platform}
        if access_token:
            data["access_token"] = access_token
        if expires_in:
            data["expires_in"] = str(expires_in)
        if code:
            data["code"] = code
        if platform_app_id:
            data["platform_app_id"] = platform_app_id
        if extra:
            data.update(extra)
        return data

    def oauth_login(
        self,
        platform: str,
        *,
        access_token: str | None = None,
        code: str | None = None,
        expires_in: int | None = None,
        platform_app_id: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """/passport/auth/login/ — third-party OAuth login (Google, Facebook,
        Apple, Twitter, ...); creates a TikTok account if none is bound to
        the provider identity yet. Captures session cookies.

        Verified: X.C12890rTl.LJFF()/LIZLLL() + X.C09980rIg.LIZIZ() in the
        APK — params: platform, access_token, code, expires_in,
        platform_app_id. The caller supplies the provider's own
        access_token/code (obtained from that provider's SDK/OAuth flow
        outside this SDK); this method only performs TikTok's half of the
        exchange."""
        data = self._oauth_params(platform, access_token, code, expires_in, platform_app_id, extra)
        return self._login_request("/passport/auth/login/", data)

    def oauth_login_only(
        self,
        platform: str,
        *,
        access_token: str | None = None,
        code: str | None = None,
        expires_in: int | None = None,
        platform_app_id: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """/passport/auth/login_only/ — third-party OAuth login WITHOUT
        auto-creating a new account (fails if no TikTok account is already
        bound to the provider identity). Same params as oauth_login().

        Verified: X.C12890rTl.LIZJ()/LJ() in the APK."""
        data = self._oauth_params(platform, access_token, code, expires_in, platform_app_id, extra)
        return self._login_request("/passport/auth/login_only/", data)

    def qr_get_qrcode(self, *, service: str | None = "https://www.tiktok.com") -> dict[str, Any]:
        """/passport/mobile/get_qrcode/ — request a login QR code/token.
        Poll the result with qr_check_qrconnect(token) using the `token`
        field from this response; render/display the accompanying
        qrcode/url field for the user to scan with an already-logged-in
        device.

        Verified: X.QRCodeLoginViewModelV2.MU2()/TU2() in the APK — params:
        scene="0", use_native ("1" only under a client-side experiment, "0"
        otherwise), optional service/token. `service` identifies the
        polling channel; safe to omit for a single-app flow."""
        data = {"scene": "0", "use_native": "0"}
        if service:
            data["service"] = service
        return self._t.post("/passport/mobile/get_qrcode/", data=data, full_sign=True)

    def qr_check_qrconnect(self, token: str, *, service: str | None = "https://www.tiktok.com") -> dict[str, Any]:
        """/passport/mobile/check_qrconnect/ — poll QR login status. Call
        repeatedly with the token from qr_get_qrcode() until the status
        turns "confirmed"; captures session cookies once that happens.

        Verified: X.QRCodeLoginViewModelV2.QU2()/TU2() in the APK — params:
        token, scene="0", use_native, optional service."""
        data = {"token": token, "scene": "0", "use_native": "0"}
        if service:
            data["service"] = service
        return self._login_request("/passport/mobile/check_qrconnect/", data)

    get_qrcode = qr_get_qrcode

    def qr_confirm(self, token: str, csrf_token: str, *, approve: bool = True) -> dict[str, Any]:
        """/passport/mobile/confirm_qrcode/ — approve or refuse a pending QR
        login request. Runs on the device that SCANNED the code (i.e. this
        Device must already carry an authenticated session) — it does not
        log in the current device.

        Verified: X.QRCodeLoginVerifyViewModel.MU2() in the APK — params:
        token, decision ("0"=approve, "1"=refuse), csrf_token (obtained by
        scanning the QR code's URL, which is out of scope for this SDK)."""
        return self._t.post("/passport/mobile/confirm_qrcode/", data={
            "token": token,
            "decision": "0" if approve else "1",
            "csrf_token": csrf_token,
        }, full_sign=True)

    def refresh_session(self) -> dict[str, Any]:
        """Renew/keep-alive the current session. TikTok's Android client has
        no separate 'refresh token' endpoint — /passport/token/beat/v2/
        (token_beat()) both keeps the session alive and rotates short-lived
        tokens server-side, so this is just a descriptively-named alias.
        Call it periodically instead of re-authenticating."""
        return self.token_beat()

    # ------------------------------------------------------------------
    # REGISTRATION — phone / username; setting the login username
    # ------------------------------------------------------------------

    def mobile_register(
        self,
        mobile: str,
        code: str,
        *,
        password: str | None = None,
        captcha: str | None = None,
        auto_captcha: bool = True,
    ) -> dict[str, Any]:
        """/passport/mobile/register/ — register by phone + SMS code
        (+ optional password). Send the code first via
        send_sms_code(mobile, scene="register"). Captures session cookies.

        With ``auto_captcha=True`` (default) and ``TIKTOKFLOW_RUCAPTCHA_KEY``
        set, a captcha-blocked response is solved via bdturing and replayed
        up to ``CAPTCHA_MAX_RETRIES`` times.

        # UNVERIFIED: the endpoint path is confirmed present in the APK's
        passport path table (X.C10740rLe, classes25.dex), but the specific
        request-builder class wasn't located in the decompiled module.
        Params are inferred by symmetry with the confirmed
        /passport/email/register/v2/ builder (X.C0rGX.LIZJ())."""
        def _call(cap: str | None) -> dict[str, Any]:
            data: dict[str, Any] = {
                "mobile": _mix(mobile),
                "code": _mix(code),
                "mix_mode": "1",
                "fixed_mix_mode": "1",
            }
            if password:
                data["password"] = _mix(password)
            if cap:
                data["captcha"] = cap
            return self._login_request("/passport/mobile/register/", data, sign_mode="register")

        if auto_captcha:
            return _captcha_retry(self._t, _call, label="mobile_register", initial_captcha=captcha)
        return _call(captcha)

    def username_register(self, username: str, password: str) -> dict[str, Any]:
        """/passport/username/register/ — register a new account with just a
        username + password (no email/phone required). Captures session
        cookies.

        Verified: X.C0rGX.LIZLLL() in the APK — params: username, password,
        mix_mode=1."""
        return self._login_request("/passport/username/register/", {
            "username": username,
            "password": password,
            "mix_mode": "1",
        })

    def set_login_name(self, username: str) -> dict[str, Any]:
        """/passport/login_name/update/ — set/change the account's passport
        *login* username. This is distinct from the public @handle
        (unique_id): see user.check_unique_id() in user.py to check @handle
        availability, and /aweme/v1/user/set/ (also in user.py) to change
        the public @handle itself.

        # UNVERIFIED: path confirmed present in the APK's passport path
        table and in StoreRegionInterceptor's endpoint allow-list
        (classes25.dex), but the request-builder class wasn't located; the
        param name "login_name" is a best guess based on the path segment."""
        return self._t.post("/passport/login_name/update/", data={
            "login_name": username,
            "mix_mode": "1",
        }, full_sign=True)

    # ------------------------------------------------------------------
    # 48.2.4 EMAIL SIGNUP FLOW — age / consent / register_verify_login
    # ------------------------------------------------------------------

    def verify_age(
        self,
        birthday: str,
        *,
        update_birthdate_type: Any = 1,
        session_registered: Any = 1,
        is_guest: Any = "false",
        birthday_confidence: Any = 0,
        reg_store_region: str | None = None,
        user_selected_region: Any = None,
        **params: Any,
    ) -> dict[str, Any]:
        """/aweme/v3/verification/age/ — submit the birthdate collected on
        the signup birthday screen. Returns is_eligible + the resulting
        age bucket. Used by the 48.2.4 email signup flow between
        email_code_login and register_verify_login.

        Genuine 48.2.4 capture (r33/r37): POST with an empty body, query
        ``birthday, update_birthdate_type=1, session_registered=1,
        is_guest=false, birthday_confidence=0`` plus signup-region params.
        The old GET shape answered ``status_msg="url doesn't match"``.
        """
        q: dict[str, Any] = {
            "birthday": birthday,
            "update_birthdate_type": str(update_birthdate_type),
            "session_registered": str(session_registered),
            "is_guest": str(is_guest).lower() if isinstance(is_guest, bool) else str(is_guest),
            "birthday_confidence": str(birthday_confidence),
        }
        if reg_store_region:
            q["reg_store_region"] = str(reg_store_region).lower()
        if user_selected_region is not None:
            q["user_selected_region"] = str(user_selected_region)
        for k, v in params.items():
            q[k] = v if isinstance(v, str) else str(v)
        headers = None
        if getattr(self._t.device, "uses_live_483_wire", False) is True:
            q = _merge_ios_passport_params(self._t.device, q) or q
            headers = _ios_483_passport_headers(self._t.device)
        elif _is_android_482_wire(self._t.device):
            headers = _android_482_passport_headers(self._t.device) or None
        kw: dict[str, Any] = {"params": q, "full_sign": True, "content": b""}
        if headers:
            kw["headers"] = headers
        return self._t.post("/aweme/v3/verification/age/", **kw)

    def record_consent(
        self,
        *,
        birthday: str | None = None,
        records: Any = None,
        coll_point_id: str = CONSENT_COLL_POINT_ID,
        flow: str = "age_gate_pass",
        entity_key: str = "conditions-policy-device-consent",
        status: int = 1,
        sdk_version: str = CONSENT_SDK_VERSION,
        sdk_name: str = CONSENT_SDK_NAME,
        **fields: Any,
    ) -> dict[str, Any]:
        """/consent/api/record/create/v2 — record the user's consent to the
        terms/privacy policy collected during signup. Used by the 48.2.4
        email signup flow.

        Captured live 48.2.4 request (PL, age gate) — gzip form body with
        ``x-ss-stub = md5(plaintext).upper()``::

            records=[{"flow":"age_gate_pass","coll_point_id":"747248640772",
                      "entity_key":"conditions-policy-device-consent","status":1}]
            &sdk_version=2.7.4.4&sdk_name=pns_consent_sdk

        The old ``{"birthday": ...}`` shape was rejected with status_code 5
        ("invalid parameters"). ``birthday`` is accepted for backward
        compatibility but is not part of the consent record."""
        del birthday  # not a consent API field
        if fields:
            # Legacy/custom callers: send explicit fields verbatim.
            return self._t.post(
                "/consent/api/record/create/v2", data=fields, full_sign=True,
            )
        data = build_consent_data(
            records=records, coll_point_id=coll_point_id, flow=flow,
            entity_key=entity_key, status=status,
            sdk_version=sdk_version, sdk_name=sdk_name,
        )
        stub = hashlib.md5(urlencode(data).encode()).hexdigest().upper()
        headers = {"x-ss-stub": stub}
        headers.update(_android_482_passport_headers(self._t.device))
        return self._t.post(
            "/consent/api/record/create/v2", data=data, full_sign=True,
            gzip_body=True, headers=headers,
        )

    def register_verify_login(
        self,
        email: str,
        email_code_key: str,
        *,
        birthday: str | None = None,
        type_: int = 3433,
        account_sdk_source: str = "app",
        mix_mode: str = "1",
        fixed_mix_mode: str = "1",
        multi_login: Any = 1,
        captcha: str | None = None,
        reg_store_region: str | None = None,
        user_selected_region: Any = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """/passport/email/register_verify_login/ — final registration step
        of the 48.2.4 email signup flow. Takes the email_code_key returned
        by email_code_login() plus the birthdate and completes account
        creation. Captures session cookies. Typically answers with
        error_code 2100 (phone_gate) on success, i.e. the account is
        created but pending phone verification."""
        data: dict[str, Any] = {
            "email_code_key": email_code_key,
            "fixed_mix_mode": fixed_mix_mode,
            "account_sdk_source": account_sdk_source,
            "mix_mode": mix_mode,
            "multi_login": str(multi_login),
            "type": str(type_),
            "email": _mix(email),
        }
        if birthday is not None:
            data["birthday"] = birthday
        if captcha:
            data["captcha"] = captcha
        data.update({k: v for k, v in extra.items() if v is not None})
        params: dict[str, Any] = {}
        if reg_store_region:
            params["reg_store_region"] = str(reg_store_region).lower()
        if user_selected_region is not None:
            params["user_selected_region"] = str(user_selected_region)
        return self._login_request(
            "/passport/email/register_verify_login/", data, sign_mode="register",
            params=params or None,
        )

    def conditional_bind_login(
        self,
        email: str,
        email_code_key: str,
        mobile: str,
        sms_code: str,
        *,
        birthday: str | None = None,
        verify_logic_type: Any = 1,
        phone_number_source: Any = 15,
        type_: int = 42,
        mix_mode: str = "1",
        fixed_mix_mode: str = "1",
        account_sdk_source: str = "app",
        multi_login: Any = 1,
        **extra: Any,
    ) -> dict[str, Any]:
        """``/passport/mobile/conditional_bind_login/`` — complete the phone gate.

        Genuine 48.x flow (decompiled ``X.14GR`` / ``ForceVerifyPhoneInputCodeFragment``):
        ``register_verify_login`` answers 2100 with ``is_register_for_verify=true``
        and a fresh ``email_code_key``; the app asks for an SMS code
        (:meth:`send_phone_bind_code`, type 42), then replays the original
        register request params plus the mixed mobile/SMS code:

        - ``originParam`` from ``register_verify_login`` (email, birthday,
          ``fixed_mix_mode=1``, ``account_sdk_source=app``, ``mix_mode=1``,
          ``multi_login=1``);
        - ``email_code_key`` replaced by the fresh key from the 2100 answer;
        - ``mobile`` / ``sms_code`` XOR-mixed, ``type=mix("42")`` (``3137``);
        - ``verify_logic_type`` = 1 when ``profile_key`` is absent
          (``isRegister ? 1 : 3``, bumped by +1 when ``profile_key`` is set);
        - ``phone_number_source`` = 15 (``DYA_BIND_PHONE_CONDITIONAL_BIND_PHONE``).

        Captures the resulting session cookies/token.
        """
        data: dict[str, Any] = {
            "email_code_key": email_code_key,
            "fixed_mix_mode": fixed_mix_mode,
            "account_sdk_source": account_sdk_source,
            "mix_mode": mix_mode,
            "multi_login": str(multi_login),
            "type": _mix(str(type_)),
            "email": _mix(email),
        }
        if birthday is not None:
            data["birthday"] = birthday
        data.update({
            "mobile": _mix(mobile),
            "sms_code": _mix(sms_code),
            "verify_logic_type": str(verify_logic_type),
            "phone_number_source": str(phone_number_source),
        })
        data.update({k: v for k, v in extra.items() if v is not None})
        return self._login_request(
            "/passport/mobile/conditional_bind_login/", data, sign_mode="register",
        )

    # Backward/alias names for the 48.2.4 steps above.
    age_verify = verify_age
    verification_age = verify_age
    check_age = verify_age
    age_verification = verify_age
    consent_record = record_consent
    create_consent = record_consent
    consent_create = record_consent
    record_consent_v2 = record_consent
    email_register_verify_login = register_verify_login
    email_verify_register_login = register_verify_login
    register_verify = register_verify_login

    def bind_mobile(
        self,
        mobile: str,
        code: str,
        *,
        phone_number_source: Any = 15,
        unbind_exist: Any = "0",
        mix_mode: str = "1",
        **extra: Any,
    ) -> dict[str, Any]:
        """``/passport/mobile/bind/v1/`` — bind a phone to the logged-in account.

        Decompiled 48.2.4 builder (``X.C298114Al``): ``mobile``, ``code`` and
        ``unbind_exist`` XOR-mixed with ``mix_mode=1``, plus
        ``phone_number_source`` (``C14JM.LIZIZ``; 6 = signup, 15 = conditional
        bind). Fallback when the account was already created directly (iOS
        48.3.0 ``new_user=1``) and ``conditional_bind_login`` does not apply.
        """
        data: dict[str, Any] = {
            "mobile": _mix(mobile),
            "code": _mix(code),
            "unbind_exist": _mix(str(unbind_exist)),
            "phone_number_source": str(phone_number_source),
            "mix_mode": mix_mode,
        }
        data.update({k: v for k, v in extra.items() if v is not None})
        return self._login_request(
            "/passport/mobile/bind/v1/", data, sign_mode="register",
        )

    # ------------------------------------------------------------------
    # ACCOUNT / PASSWORD — code verification tickets, reset, change, set
    # ------------------------------------------------------------------

    def verify_email_code(self, code: str, *, type_: int) -> dict[str, Any]:
        """/passport/email/verify/ — verify an email code sent to the
        session's own email address and receive a `ticket` for a follow-up
        action (e.g. reset_password_by_email_ticket()).

        Verified: X.C0rGX.LJII() in the APK — params: type, code,
        mix_mode=1. `type_` selects which flow the code was sent for; exact
        integer values weren't enumerated in the APK strings — reuse
        whatever value the corresponding send_email_code() call used."""
        return self._t.post("/passport/email/verify/", data={
            "type": str(type_),
            "code": code,
            "mix_mode": "1",
        }, full_sign=True)

    def validate_mobile_code(
        self, code: str, type_: int, *, need_ticket: bool = True,
        scene: int | None = None, shark_ticket: str | None = None,
    ) -> dict[str, Any]:
        """/passport/mobile/validate_code/v1/ — validate an SMS code and
        receive a `ticket` for a follow-up action (e.g.
        reset_password_by_ticket(), change_mobile()).

        Verified: X.C0rGY.LJI() in the APK — params: code, type,
        need_ticket=1, mix_mode=1, fixed_mix_mode=1, optional
        scene/shark_ticket."""
        data: dict[str, Any] = {
            "code": code,
            "type": str(type_),
            "need_ticket": "1" if need_ticket else "0",
            "mix_mode": "1",
            "fixed_mix_mode": "1",
        }
        if scene:
            data["scene"] = str(scene)
        if shark_ticket:
            data["shark_ticket"] = shark_ticket
        return self._t.post("/passport/mobile/validate_code/v1/", data=data, full_sign=True)

    def check_mobile_code(self, mobile: str, code: str, *, type_: int) -> dict[str, Any]:
        """/passport/mobile/check_code/ — verify an SMS code (the mobile
        counterpart of check_email()).

        Verified: X.C0rGY.LJII() in the APK — params: mobile, code, type,
        mix_mode=1, fixed_mix_mode=1."""
        return self._t.post("/passport/mobile/check_code/", data={
            "mobile": mobile,
            "code": code,
            "type": str(type_),
            "mix_mode": "1",
            "fixed_mix_mode": "1",
        }, full_sign=True)

    def check_mobile_code48(
        self,
        mobile: str,
        code: str,
        *,
        type_: int = 24,
        x_flow_key: str | None = None,
        account_sdk_source: str = "app",
        multi_login: Any = 1,
        mix_mode: str = "1",
        fixed_mix_mode: str = "1",
        **extra: Any,
    ) -> dict[str, Any]:
        """iOS/Android 48.x mobile signup code check (``/passport/mobile/check_code/``).

        Genuine 48.x mobile signup flow (TikAPIs reference ``mobile_check_code``
        and decompiled ``X.C0rGY.LJII()``): after ``send_sms_code(scene="register")``
        the code is submitted with mixed ``mobile``/``code``/``type`` (type 24 =
        ``_mix("24") == "3731"``), ``mix_mode=1`` and ``fixed_mix_mode=1``; an
        ``x_flow_key`` returned by send_code is echoed verbatim. Captures the
        session cookies on success. A new-user reply carries ``sms_code_key``
        for :meth:`sms_login_continue`."""
        enc = _mix if str(mix_mode) == "1" else (lambda v: v)
        data: dict[str, Any] = {
            "account_sdk_source": account_sdk_source,
            "fixed_mix_mode": fixed_mix_mode,
            "mix_mode": mix_mode,
            "multi_login": str(multi_login),
            "mobile": enc(mobile),
            "code": enc(code),
            "type": enc(str(type_)),
        }
        if x_flow_key:
            data["x_flow_key"] = x_flow_key
        data.update({k: v for k, v in extra.items() if v is not None})
        return self._login_request(
            "/passport/mobile/check_code/", data, sign_mode="register",
        )

    def sms_login_continue(
        self,
        mobile: str,
        sms_code_key: str,
        birthday: str,
        *,
        type_: int = 24,
        account_sdk_source: str = "app",
        multi_login: Any = 1,
        mix_mode: str = "1",
        fixed_mix_mode: str = "1",
        **extra: Any,
    ) -> dict[str, Any]:
        """``/passport/mobile/sms_login_continue/`` — finish the mobile
        signup/login flow for a new phone number: ``mobile``, ``sms_code_key``
        (from :meth:`check_mobile_code48`) and the signup ``birthday``.
        Captures the session cookies on success."""
        enc = _mix if str(mix_mode) == "1" else (lambda v: v)
        data: dict[str, Any] = {
            "account_sdk_source": account_sdk_source,
            "birthday": birthday,
            "fixed_mix_mode": fixed_mix_mode,
            "mix_mode": mix_mode,
            "multi_login": str(multi_login),
            "mobile": enc(mobile),
            "sms_code_key": sms_code_key,
            "type": enc(str(type_)),
        }
        data.update({k: v for k, v in extra.items() if v is not None})
        return self._login_request(
            "/passport/mobile/sms_login_continue/", data, sign_mode="register",
        )

    def reset_password_by_email_ticket(self, password: str, ticket: str) -> dict[str, Any]:
        """/passport/password/reset_by_email_ticket/ — reset the password
        using a `ticket` from verify_email_code(); captures the new session
        cookies.

        Verified: X.C0rGX.LIZIZ() in the APK — params: password, ticket,
        mix_mode=1."""
        return self._login_request("/passport/password/reset_by_email_ticket/", {
            "password": password,
            "ticket": ticket,
            "mix_mode": "1",
        })

    def reset_password_by_ticket(self, password: str, ticket: str) -> dict[str, Any]:
        """/passport/password/reset_by_ticket/ — reset the password using a
        `ticket` from validate_mobile_code(); captures the new session
        cookies.

        Verified: X.C0rGY.LJIIJJI() in the APK — params: password, ticket,
        mix_mode=1."""
        return self._login_request("/passport/password/reset_by_ticket/", {
            "password": password,
            "ticket": ticket,
            "mix_mode": "1",
        })

    def change_password(self, current_password: str, new_password: str) -> dict[str, Any]:
        """/passport/password/update/ — change password while logged in
        (requires the current password).

        Verified: X.C0rGY.LJFF() in the APK — params: current_password,
        password, mix_mode=1."""
        return self._t.post("/passport/password/update/", data={
            "current_password": current_password,
            "password": new_password,
            "mix_mode": "1",
        }, full_sign=True)

    def change_password_v2(
        self, new_password: str, *, rule_strategies: str | None = None,
        passport_ticket: str | None = None,
    ) -> dict[str, Any]:
        """/passport/password/change/v2/ — newer change-password endpoint;
        pass rule_strategies from the server's password-rules response, or a
        passport_ticket from a prior verification step, in place of
        re-sending the current password.

        Verified: com.ss.android.ugc.aweme.account.api.ChangePasswordV2Api
        in the APK — params: password, mix_mode=1, rules_version="v2"
        (default) or rule_strategies, optional passport_ticket."""
        data: dict[str, Any] = {"password": new_password, "mix_mode": "1"}
        if rule_strategies:
            data["rule_strategies"] = rule_strategies
        else:
            data["rules_version"] = "v2"
        if passport_ticket:
            data["passport_ticket"] = passport_ticket
        return self._t.post("/passport/password/change/v2/", data=data, full_sign=True)

    def set_password(self, password: str) -> dict[str, Any]:
        """/passport/password/set/ — set a password for an account created
        without one (e.g. pure SMS/QR-code accounts).

        Verified: X.C0rGY.LJIILJJIL() in the APK — params: password,
        mix_mode=1."""
        return self._t.post("/passport/password/set/", data={
            "password": password,
            "mix_mode": "1",
        }, full_sign=True)

    def verify_password(self, password: str) -> dict[str, Any]:
        """/passport/password/check/ — verify a password against the
        current session's account. Distinct from password_check() above,
        which is a parameterless GET that only reports whether a password
        is set at all.

        Verified: X.C0rGY.LIZLLL() in the APK — params: password,
        mix_mode=1."""
        return self._t.post("/passport/password/check/", data={
            "password": _mix(password),
            "mix_mode": "1",
        }, full_sign=True)

    def change_mobile(
        self, mobile: str, code: str, *, captcha: str | None = None,
        ticket: str | None = None,
    ) -> dict[str, Any]:
        """/passport/mobile/change/v1/ — change the account's bound phone
        number. Send the code first via send_sms_code(new_mobile, ...).

        Verified: X.C0rGY.LJIILIIL() in the APK — params: mobile, code,
        mix_mode=1, optional captcha, optional ticket (from
        validate_mobile_code())."""
        data: dict[str, Any] = {"mobile": mobile, "code": code, "mix_mode": "1"}
        if captcha:
            data["captcha"] = captcha
        if ticket:
            data["ticket"] = ticket
        return self._t.post("/passport/mobile/change/v1/", data=data, full_sign=True)

    # ------------------------------------------------------------------
    # TWO-STEP VERIFICATION (TOTP / Authenticator App)
    # ------------------------------------------------------------------

    def _csrf_headers(self) -> dict[str, str]:
        tok = getattr(self._t.device, "passport_csrf_token", "")
        return {"x-tt-passport-csrf-token": tok} if tok else {}

    def totp_status(self) -> dict[str, Any]:
        """/passport/totp/status/ — check if TOTP authenticator is configured/active."""
        return self._t.get(
            self._p("/passport/totp/status/"),
            headers=self._csrf_headers(),
            full_sign=True,
        )

    def totp_register(self, *, ticket: str | None = None) -> dict[str, Any]:
        """/passport/totp/register/v2/ — initiate TOTP enrollment.
        Returns the shared secret key, URI, and QR metadata for authenticator apps.
        Verified from TwoStepAuthApi.java."""
        data: dict[str, Any] = {
            "aid": getattr(self._t.device, "aid", "") or "1233",
            "device_id": self._t.device.device_id,
        }
        if ticket:
            data["verify_ticket"] = ticket
        return self._t.post(
            self._p("/passport/totp/register/v2/"),
            data=data,
            headers=self._csrf_headers(),
            full_sign=True,
        )

    def totp_bind_verify(self, code: str, *, ticket: str | None = None) -> dict[str, Any]:
        """/passport/totp/bind_verify/ — confirm TOTP enrollment by submitting the 6-digit code.
        Activates TOTP two-step verification on the account.
        Verified from TwoStepAuthApi.java."""
        data: dict[str, Any] = {
            "aid": getattr(self._t.device, "aid", "") or "1233",
            "code": code,
        }
        if ticket:
            data["verify_ticket"] = ticket
        return self._t.post(
            self._p("/passport/totp/bind_verify/"),
            data=data,
            headers=self._csrf_headers(),
            full_sign=True,
        )

    def totp_enable_2sv(self) -> dict[str, Any]:
        """/passport/safe/two_step_verification/add_verification/v2/ — activate TOTP 2-step verification."""
        data: dict[str, Any] = {
            "verify_way": "totp",
            "is_default": "1",
        }
        return self._t.post(
            self._p("/passport/safe/two_step_verification/add_verification/v2/"),
            data=data,
            headers=self._csrf_headers(),
            full_sign=True,
        )

    def totp_verify(self, code: str, *, ticket: str | None = None) -> dict[str, Any]:
        """/passport/totp/verify/ — verify 6-digit TOTP code during two-factor challenge."""
        data: dict[str, Any] = {
            "aid": getattr(self._t.device, "aid", "") or "1233",
            "code": code,
        }
        if ticket:
            data["ticket"] = ticket
        return self._login_request("/passport/totp/verify/", data, headers=self._csrf_headers())

    def two_step_verification_list(self) -> dict[str, Any]:
        """/passport/safe/two_step_verification/get_verification_list/ — list active 2SV methods."""
        return self._t.get(
            self._p("/passport/safe/two_step_verification/get_verification_list/"),
            headers=self._csrf_headers(),
            full_sign=True,
        )
