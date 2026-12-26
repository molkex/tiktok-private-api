"""Единый набор ошибок SDK. Один слой маппинга — HTTP-транспорт и API-обёртки
поднимают только эти типы, а не голые httpx.HTTPStatusError, чтобы MCP/вызывающий
код ловил предсказуемое дерево исключений."""


class TikTokError(Exception):
    """Базовая ошибка. code — машиночитаемый код из ответа TikTok (log_id для трассировки)."""

    def __init__(self, message: str, *, code: str | None = None, log_id: str | None = None,
                 http_status: int | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.log_id = log_id
        self.http_status = http_status

    def __str__(self) -> str:
        parts = [self.message]
        if self.code:
            parts.append(f"code={self.code}")
        if self.log_id:
            parts.append(f"log_id={self.log_id}")
        return " ".join(parts)


class AuthError(TikTokError):
    """Токен протух/невалиден/нет нужного scope. Вызывающий должен обновить или переавторизовать."""


class IdentityVerificationRequired(AuthError):
    """Passport login accepted the credentials but requires IDV (error_code 2135).

    TikTok returns HTTP 200 with ``data.error_code == 2135``, a ``verify_ticket``
    and the ``x-tt-verify-idv-decision-conf`` JSON header (passport_ticket,
    factor list such as email OTP / SMS / password / TOTP, and an in-app web
    URL). This is identity verification for a suspicious/login-from-new-device
    challenge — NOT "account doesn't exist" (1011) and not a captcha.
    """

    def __init__(
        self,
        message: str = "Identity verification required (IDV, error_code 2135)",
        *,
        verify_ticket: str = "",
        passport_ticket: str = "",
        decision_conf: dict | None = None,
        factors: list | None = None,
        web_url: str = "",
        desc_url: str = "",
        need_replay: bool = False,
        log_id: str = "",
        **kw,
    ):
        kw.setdefault("code", "2135")
        if log_id:
            kw.setdefault("log_id", log_id)
        super().__init__(message, **kw)
        self.verify_ticket = verify_ticket
        self.passport_ticket = passport_ticket
        self.decision_conf = decision_conf or {}
        self.factors = factors or []
        self.web_url = web_url
        self.desc_url = desc_url
        self.need_replay = need_replay


class RateLimitError(TikTokError):
    """429 или daily-quota. retry_after — секунды до следующей попытки, если TikTok их отдал."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kw):
        super().__init__(message, **kw)
        self.retry_after = retry_after


class QuotaExceededError(RateLimitError):
    """Monthly signing quota or PAYG credits exhausted (HTTP 402 / quota_exceeded)."""

    def __init__(
        self,
        message: str,
        *,
        plan: str = "",
        limit: int | None = None,
        remaining: int | None = None,
        reset_at: str = "",
        upgrade_url: str = "",
        retry_after: float | None = None,
        **kw,
    ):
        super().__init__(message, retry_after=retry_after, **kw)
        self.plan = plan
        self.limit = limit
        self.remaining = remaining
        self.reset_at = reset_at
        self.upgrade_url = upgrade_url


class InvalidRequest(TikTokError):
    """4xx кроме auth/rate — кривые параметры, отклонённый контент, неверный creator_info."""


class AccountSuspendedError(AuthError, InvalidRequest):
    """TikTok risk control suspended/banned the account (envelope status_code=9).

    ``profile_self``/``settings`` on a suspended account return HTTP 200 with
    ``status_code=9`` and a generic status message (e.g. "Twoje konto zostało
    tymczasowo zawieszone." / "Your account is temporarily suspended.").  The
    authoritative state lives in ``/tiktok/account/status/get/v1`` (standing +
    appeal info) and ``/tiktok/account/ban/detail/get/v1/`` (``ban_infos``).

    Subclasses both :class:`AuthError` (account/session state) and
    :class:`InvalidRequest` (the previous classification of ``status_code=9``)
    so existing ``except InvalidRequest`` handlers keep working.
    """

    def __init__(
        self,
        message: str = "",
        *,
        status_msg: str = "",
        ban_infos: list | None = None,
        account_status: dict | None = None,
        log_id: str = "",
        **kw,
    ):
        status_msg = status_msg or message or "account suspended (status_code=9)"
        kw.setdefault("code", "9")
        if log_id:
            kw.setdefault("log_id", log_id)
        super().__init__(message or status_msg, **kw)
        self.status_code = 9
        self.status_msg = status_msg
        self.ban_infos = list(ban_infos or [])
        self.account_status = dict(account_status or {})


class ServerError(TikTokError):
    """5xx на стороне TikTok — имеет смысл ретраить."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kw):
        super().__init__(message, **kw)
        self.retry_after = retry_after


class ManagedReadUnavailableError(ServerError):
    """HTTP 503 от managed-read эндпоинтов (например ``managed_read_unavailable``).

    Ошибки 503 на managed reads не списывают квоту (``charged=False``).
    """

    def __init__(
        self,
        message: str,
        *,
        endpoint: str = "",
        retry_after: float | None = None,
        charged: bool = False,
        **kw,
    ):
        super().__init__(message, retry_after=retry_after, **kw)
        self.endpoint = endpoint
        self.charged = charged


class WebUnavailableError(ServerError):
    """Веб-фронт TikTok вернул ``Site Maintenance`` HTML или пустой HTTP 200."""

    def __init__(
        self,
        message: str,
        *,
        url: str = "",
        reason: str = "",
        retry_after: float | None = None,
        **kw,
    ):
        super().__init__(message, retry_after=retry_after, **kw)
        self.url = url
        self.reason = reason
