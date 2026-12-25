"""Production OAuth Direct Post helpers: token refresh, token store, retries and polling.

Everything here is pure HTTP/JSON on top of :mod:`tiktokflow.api.direct_post` and is
independent of mobile sessions, devices, cookies or signing keys. Secrets are never
included in logs, error messages, reprs or public summaries.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import stat
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx

from ..errors import AuthError, InvalidRequest, RateLimitError, ServerError, TikTokError
from .direct_post import AsyncDirectPostAPI, DirectPostAPI, PostStatus, VideoPost, VideoTransferError

OAUTH_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
DEFAULT_ACCOUNTS_FILE_ENVS = (
    "TIKTOK_DIRECT_POST_ACCOUNTS_FILE",
    "TIKTOK_OAUTH_ACCOUNTS_FILE",
    "TIKTOK_ACCOUNTS_FILE",
    "TIKTOK_TOKEN_STORE",
)
DEFAULT_ACCOUNT_ENVS = ("TIKTOK_DIRECT_POST_ACCOUNT", "TIKTOK_ACCOUNT")
CLIENT_KEY_ENVS = ("TIKTOK_CLIENT_KEY", "TIKTOK_OAUTH_CLIENT_KEY")
CLIENT_SECRET_ENVS = ("TIKTOK_CLIENT_SECRET", "TIKTOK_OAUTH_CLIENT_SECRET")
TOKEN_STORE_VERSION = 1

_TOKEN_RE = re.compile(r"[!-~]+")
_CODE_RE = re.compile(r"[a-z0-9_]{1,80}")
_DEFAULT_REFRESH_LEEWAY = 60.0


def _env_first(names: tuple[str, ...]) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def resolve_accounts_file(path: str = "") -> str:
    """Resolve the token store path from an explicit argument or supported env vars."""
    value = (path or "").strip()
    if value:
        return value
    return _env_first(DEFAULT_ACCOUNTS_FILE_ENVS)


def resolve_default_account(account: str = "") -> str:
    value = (account or "").strip()
    if value:
        return value
    return _env_first(DEFAULT_ACCOUNT_ENVS)


def mask_token(token: str) -> str:
    """Return a non-reversible-enough preview for display; never the full secret."""
    if not isinstance(token, str) or not token:
        return ""
    if len(token) <= 8:
        return "***"
    return "***" + token[-4:]


def _validate_secret(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or not _TOKEN_RE.fullmatch(value):
        raise AuthError(f"{label} is missing or contains invalid characters")
    return value


def _positive_float(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return 0.0
    return number


def _parse_expiry(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return 0.0
    return number


@dataclass(frozen=True, kw_only=True)
class OAuthTokens:
    """OAuth token bundle returned by TikTok's token endpoint."""

    access_token: str = field(repr=False)
    refresh_token: str = field(default="", repr=False)
    expires_at: float = 0.0
    refresh_expires_at: float = 0.0
    open_id: str = ""
    scope: str = ""
    token_type: str = "Bearer"
    obtained_at: float = 0.0

    def __post_init__(self) -> None:
        _validate_secret(self.access_token, "OAuth access token")
        if self.refresh_token:
            _validate_secret(self.refresh_token, "OAuth refresh token")

    def needs_refresh(self, *, now: float | None = None, leeway: float = _DEFAULT_REFRESH_LEEWAY) -> bool:
        if self.expires_at <= 0:
            return False
        current = time.time() if now is None else float(now)
        return current + max(0.0, leeway) >= self.expires_at

    def can_refresh(self, *, now: float | None = None) -> bool:
        if not self.refresh_token:
            return False
        if self.refresh_expires_at <= 0:
            return True
        current = time.time() if now is None else float(now)
        return current < self.refresh_expires_at

    def to_public_dict(self, *, now: float | None = None) -> dict[str, Any]:
        return {
            "access_token": mask_token(self.access_token),
            "refresh_token": mask_token(self.refresh_token),
            "has_refresh_token": bool(self.refresh_token),
            "expires_at": self.expires_at,
            "refresh_expires_at": self.refresh_expires_at,
            "open_id": self.open_id,
            "scope": self.scope,
            "token_type": self.token_type,
            "expired": self.needs_refresh(now=now, leeway=0.0),
        }


@dataclass(frozen=True, kw_only=True)
class OAuthAccount:
    """One stored OAuth account with its Direct Post tokens."""

    account_id: str
    access_token: str = field(repr=False)
    refresh_token: str = field(default="", repr=False)
    expires_at: float = 0.0
    refresh_expires_at: float = 0.0
    open_id: str = ""
    scope: str = ""
    token_type: str = "Bearer"
    username: str = ""
    updated_at: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.account_id, str) or not self.account_id.strip():
            raise InvalidRequest("Stored OAuth account needs a non-empty account_id")
        _validate_secret(self.access_token, "OAuth access token")
        if self.refresh_token:
            _validate_secret(self.refresh_token, "OAuth refresh token")

    def tokens(self) -> OAuthTokens:
        return OAuthTokens(
            access_token=self.access_token,
            refresh_token=self.refresh_token,
            expires_at=self.expires_at,
            refresh_expires_at=self.refresh_expires_at,
            open_id=self.open_id,
            scope=self.scope,
            token_type=self.token_type,
            obtained_at=self.updated_at,
        )

    def needs_refresh(self, *, now: float | None = None, leeway: float = _DEFAULT_REFRESH_LEEWAY) -> bool:
        return self.tokens().needs_refresh(now=now, leeway=leeway)

    def can_refresh(self, *, now: float | None = None) -> bool:
        return self.tokens().can_refresh(now=now)

    def with_tokens(self, tokens: OAuthTokens, *, now: float | None = None) -> OAuthAccount:
        current = time.time() if now is None else float(now)
        return replace(
            self,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token or self.refresh_token,
            expires_at=tokens.expires_at,
            refresh_expires_at=tokens.refresh_expires_at or self.refresh_expires_at,
            open_id=tokens.open_id or self.open_id,
            scope=tokens.scope or self.scope,
            token_type=tokens.token_type or self.token_type,
            updated_at=current,
        )

    def to_public_dict(self, *, now: float | None = None) -> dict[str, Any]:
        """Masked summary safe for CLI/MCP output and logs (never contains raw tokens)."""
        return {
            "account_id": self.account_id,
            "username": self.username,
            "open_id": self.open_id,
            "scope": self.scope,
            "access_token": mask_token(self.access_token),
            "refresh_token": mask_token(self.refresh_token),
            "has_refresh_token": bool(self.refresh_token),
            "expires_at": self.expires_at,
            "refresh_expires_at": self.refresh_expires_at,
            "expired": self.needs_refresh(now=now, leeway=0.0),
            "can_refresh": self.can_refresh(now=now),
            "updated_at": self.updated_at,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "refresh_expires_at": self.refresh_expires_at,
            "open_id": self.open_id,
            "scope": self.scope,
            "token_type": self.token_type,
            "username": self.username,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, account_id: str, data: Any) -> OAuthAccount:
        if not isinstance(data, dict):
            raise InvalidRequest("Invalid token store account entry")
        access_token = data.get("access_token")
        refresh_token = data.get("refresh_token", "")
        if not isinstance(access_token, str) or not isinstance(refresh_token, str):
            raise InvalidRequest("Invalid token store account entry")
        username = data.get("username", "")
        open_id = data.get("open_id", "")
        scope = data.get("scope", "")
        token_type = data.get("token_type", "Bearer")
        if not all(isinstance(v, str) for v in (username, open_id, scope, token_type)):
            raise InvalidRequest("Invalid token store account entry")
        try:
            return cls(
                account_id=account_id,
                access_token=access_token,
                refresh_token=refresh_token,
                expires_at=_parse_expiry(data.get("expires_at", 0.0)),
                refresh_expires_at=_parse_expiry(data.get("refresh_expires_at", 0.0)),
                open_id=open_id,
                scope=scope,
                token_type=token_type or "Bearer",
                username=username,
                updated_at=_parse_expiry(data.get("updated_at", 0.0)),
            )
        except AuthError:
            raise InvalidRequest("Invalid token store account entry") from None


class OAuthTokenStore:
    """Owner-only (0600) JSON token store for multi-account Direct Post accounts.

    File format::

        {"version": 1, "accounts": {"<account_id>": {...tokens...}, ...}}

    The store refuses to load files readable by group/others and always writes
    atomically with mode 0600.
    """

    def __init__(self, path: str | Path) -> None:
        raw = str(path or "").strip()
        if not raw:
            raise InvalidRequest("Token store path is required")
        self.path = Path(raw).expanduser()
        if self.path.exists() and self.path.is_dir():
            raise InvalidRequest("Token store path is a directory")

    def _check_permissions(self) -> None:
        try:
            mode = stat.S_IMODE(self.path.stat().st_mode)
        except OSError:
            raise InvalidRequest("Could not stat token store") from None
        if os.name != "nt" and mode & 0o077:
            raise InvalidRequest("Token store permissions must be owner-only (chmod 600)")

    def load(self) -> dict[str, OAuthAccount]:
        if not self.path.exists():
            return {}
        self._check_permissions()
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError:
            raise InvalidRequest("Could not read token store") from None
        try:
            data = json.loads(raw)
        except ValueError:
            raise InvalidRequest("Invalid token store JSON") from None
        if not isinstance(data, dict):
            raise InvalidRequest("Invalid token store format")
        accounts_raw = data.get("accounts")
        if not isinstance(accounts_raw, dict):
            raise InvalidRequest("Invalid token store format")
        accounts: dict[str, OAuthAccount] = {}
        for account_id, entry in accounts_raw.items():
            if not isinstance(account_id, str) or not account_id.strip():
                raise InvalidRequest("Invalid token store account id")
            try:
                accounts[account_id] = OAuthAccount.from_dict(account_id, entry)
            except InvalidRequest:
                raise
            except (TypeError, ValueError):
                raise InvalidRequest("Invalid token store account entry") from None
        return accounts

    def save(self, accounts: Mapping[str, OAuthAccount]) -> None:
        payload = {
            "version": TOKEN_STORE_VERSION,
            "accounts": {
                str(account_id): account.to_dict()
                for account_id, account in sorted(accounts.items())
            },
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise InvalidRequest("Could not create token store directory") from None
        tmp_path = self.path.with_name(
            f".{self.path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        )
        fd = None
        try:
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                fd = None
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name != "nt":
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
            if os.name != "nt":
                os.chmod(self.path, 0o600)
        except OSError:
            raise InvalidRequest("Could not write token store") from None
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def accounts(self) -> dict[str, OAuthAccount]:
        return self.load()

    def list_accounts(self, *, now: float | None = None) -> list[OAuthAccount]:
        return list(self.load().values())

    def summary(self, *, now: float | None = None) -> list[dict[str, Any]]:
        return [account.to_public_dict(now=now) for account in self.load().values()]

    def select(self, selector: str = "") -> OAuthAccount:
        accounts = self.load()
        if not accounts:
            raise InvalidRequest("No OAuth accounts in token store")
        value = (selector or "").strip()
        if not value:
            if len(accounts) == 1:
                return next(iter(accounts.values()))
            raise InvalidRequest("Multiple accounts in token store; select one explicitly")
        if value in accounts:
            return accounts[value]
        key = value.lstrip("@").lower()
        matches = [
            account
            for account in accounts.values()
            if account.username.lstrip("@").lower() == key
            or (account.open_id and account.open_id == value)
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise InvalidRequest("Ambiguous account selector")
        raise InvalidRequest(f"Unknown account: {value}")

    def save_account(self, account: OAuthAccount, *, now: float | None = None) -> OAuthAccount:
        accounts = self.load()
        if now is not None:
            account = replace(account, updated_at=float(now))
        accounts[account.account_id] = account
        self.save(accounts)
        return account

    upsert = save_account

    def update_tokens(self, account_id: str, tokens: OAuthTokens, *, now: float | None = None) -> OAuthAccount:
        accounts = self.load()
        account = accounts.get(account_id)
        if account is None:
            raise InvalidRequest(f"Unknown account: {account_id}")
        updated = account.with_tokens(tokens, now=now)
        accounts[account_id] = updated
        self.save(accounts)
        return updated

    def remove(self, selector: str) -> bool:
        accounts = self.load()
        account = None
        try:
            account = self.select(selector)
        except InvalidRequest:
            return False
        if account.account_id not in accounts:
            return False
        del accounts[account.account_id]
        self.save(accounts)
        return True


# ---------------------------------------------------------------------------
# OAuth refresh_token grant
# ---------------------------------------------------------------------------


def _oauth_error(response: httpx.Response, body: Any) -> TikTokError:
    status = response.status_code
    code: str | None = None
    if isinstance(body, dict):
        raw_error = body.get("error")
        if isinstance(raw_error, dict):
            raw_error = raw_error.get("code")
        if isinstance(raw_error, str) and _CODE_RE.fullmatch(raw_error):
            code = raw_error
    if status == 429:
        delay = response.headers.get("retry-after")
        seconds: float | None = None
        if delay is not None:
            try:
                seconds = float(delay)
            except (TypeError, ValueError, OverflowError):
                seconds = None
            if seconds is not None and (not math.isfinite(seconds) or seconds < 0):
                seconds = None
        return RateLimitError("OAuth token request rate limited", http_status=status, retry_after=seconds, code=code)
    if status >= 500:
        return ServerError("OAuth token service error", http_status=status, code=code)
    if status in (400, 401, 403):
        return AuthError("OAuth token refresh rejected", http_status=status, code=code)
    return InvalidRequest(f"Unexpected OAuth token HTTP status {status}", http_status=status, code=code)


def _parse_token_response(response: httpx.Response, *, previous_refresh_token: str, now: float) -> OAuthTokens:
    try:
        body = response.json()
    except ValueError:
        body = None
    if not 200 <= response.status_code < 300:
        raise _oauth_error(response, body)
    if not isinstance(body, dict):
        raise ServerError("Incomplete OAuth token response")
    access_token = body.get("access_token")
    if not isinstance(access_token, str) or not _TOKEN_RE.fullmatch(access_token):
        raise ServerError("Incomplete OAuth token response")
    refresh_token = body.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        refresh_token = previous_refresh_token
    if refresh_token and not _TOKEN_RE.fullmatch(refresh_token):
        raise ServerError("Incomplete OAuth token response")
    expires_in = _positive_float(body.get("expires_in", 0))
    refresh_expires_in = _positive_float(body.get("refresh_token_expires_in", 0))
    open_id = body.get("open_id")
    scope = body.get("scope")
    token_type = body.get("token_type")
    return OAuthTokens(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=(now + expires_in) if expires_in > 0 else 0.0,
        refresh_expires_at=(now + refresh_expires_in) if refresh_expires_in > 0 else 0.0,
        open_id=open_id if isinstance(open_id, str) else "",
        scope=scope if isinstance(scope, str) else "",
        token_type=token_type if isinstance(token_type, str) and token_type else "Bearer",
        obtained_at=now,
    )


def _refresh_request(
    refresh_token: str,
    *,
    client_key: str,
    client_secret: str,
    timeout: float,
) -> httpx.Request:
    _validate_secret(client_key, "OAuth client_key")
    _validate_secret(client_secret, "OAuth client_secret")
    _validate_secret(refresh_token, "OAuth refresh_token")
    request = httpx.Request(
        "POST",
        OAUTH_TOKEN_URL,
        data={
            "client_key": client_key,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Cache-Control": "no-store",
        },
    )
    request.extensions["timeout"] = httpx.Timeout(timeout).as_dict()
    return request


def refresh_oauth_token(
    refresh_token: str,
    *,
    client_key: str,
    client_secret: str,
    timeout: float = 30.0,
    transport: httpx.BaseTransport | None = None,
    now: float | None = None,
) -> OAuthTokens:
    """Exchange a TikTok OAuth refresh_token for a new access token (sync)."""
    request = _refresh_request(
        refresh_token,
        client_key=client_key,
        client_secret=client_secret,
        timeout=timeout,
    )
    owned = transport is None
    active = transport or httpx.HTTPTransport()
    try:
        try:
            response = active.handle_request(request)
            try:
                response.read()
                return _parse_token_response(
                    response,
                    previous_refresh_token=refresh_token,
                    now=time.time() if now is None else float(now),
                )
            finally:
                response.close()
        except httpx.HTTPError:
            raise ServerError("OAuth token request failed. Outcome unknown.") from None
    finally:
        if owned:
            active.close()


async def async_refresh_oauth_token(
    refresh_token: str,
    *,
    client_key: str,
    client_secret: str,
    timeout: float = 30.0,
    transport: httpx.AsyncBaseTransport | None = None,
    now: float | None = None,
) -> OAuthTokens:
    """Exchange a TikTok OAuth refresh_token for a new access token (async)."""
    request = _refresh_request(
        refresh_token,
        client_key=client_key,
        client_secret=client_secret,
        timeout=timeout,
    )
    owned = transport is None
    active = transport or httpx.AsyncHTTPTransport()
    try:
        try:
            response = await active.handle_async_request(request)
            try:
                await response.aread()
                return _parse_token_response(
                    response,
                    previous_refresh_token=refresh_token,
                    now=time.time() if now is None else float(now),
                )
            finally:
                await response.aclose()
        except httpx.HTTPError:
            raise ServerError("OAuth token request failed. Outcome unknown.") from None
    finally:
        if owned:
            await active.aclose()


# ---------------------------------------------------------------------------
# Account/token resolution for CLI/MCP
# ---------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class ResolvedCredentials:
    access_token: str = field(repr=False)
    account_id: str = ""
    username: str = ""
    source: str = ""
    refreshed: bool = False
    expires_at: float = 0.0

    def __repr__(self) -> str:
        return (
            f"ResolvedCredentials(access_token={mask_token(self.access_token)!r}, "
            f"account_id={self.account_id!r}, username={self.username!r}, "
            f"source={self.source!r}, refreshed={self.refreshed!r}, expires_at={self.expires_at!r})"
        )


def resolve_direct_post_credentials(
    *,
    token_env: str = "TIKTOK_ACCESS_TOKEN",
    access_token_file: str = "",
    accounts_file: str = "",
    account: str = "",
    client_key: str = "",
    client_secret: str = "",
    leeway: float = _DEFAULT_REFRESH_LEEWAY,
    refresh_timeout: float = 30.0,
    transport: httpx.BaseTransport | None = None,
    now: float | None = None,
    force_refresh: bool = False,
) -> ResolvedCredentials:
    """Resolve an OAuth access token from an account store or env/token file.

    If an accounts file or account selector is provided, the account store is used
    and an expired access token is refreshed with its stored refresh_token. Otherwise
    the legacy ``access_token_file`` / ``token_env`` resolution is preserved.
    """
    store_path = resolve_accounts_file(accounts_file)
    selector = resolve_default_account(account)
    if store_path or selector:
        if not store_path:
            raise InvalidRequest(
                "Select an accounts file with --accounts-file or TIKTOK_DIRECT_POST_ACCOUNTS_FILE"
            )
        store = OAuthTokenStore(store_path)
        current = time.time() if now is None else float(now)
        acc = store.select(selector)
        refreshed = False
        if force_refresh or acc.needs_refresh(now=current, leeway=leeway):
            if not acc.can_refresh(now=current):
                raise AuthError(
                    "OAuth access token expired and no valid refresh token is stored",
                    http_status=401,
                )
            key = (client_key or _env_first(CLIENT_KEY_ENVS)).strip()
            secret = (client_secret or _env_first(CLIENT_SECRET_ENVS)).strip()
            if not key or not secret:
                raise AuthError(
                    "OAuth access token expired; set TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET to refresh",
                    http_status=401,
                )
            tokens = refresh_oauth_token(
                acc.refresh_token,
                client_key=key,
                client_secret=secret,
                timeout=refresh_timeout,
                transport=transport,
                now=current,
            )
            acc = store.update_tokens(acc.account_id, tokens, now=current)
            refreshed = True
        return ResolvedCredentials(
            access_token=acc.access_token,
            account_id=acc.account_id,
            username=acc.username,
            source="account-store",
            refreshed=refreshed,
            expires_at=acc.expires_at,
        )

    if access_token_file:
        try:
            token = Path(access_token_file).expanduser().read_text(encoding="utf-8").strip()
        except OSError:
            raise AuthError("Could not read --access-token-file", http_status=401) from None
        source = "--access-token-file"
    else:
        token = os.environ.get(token_env, "").strip()
        source = f"${token_env}"
    if not token:
        raise AuthError(
            f"Missing OAuth access token: set {token_env} or pass --access-token-file",
            http_status=401,
        )
    if not _TOKEN_RE.fullmatch(token):
        raise AuthError("OAuth access token contains invalid characters", http_status=401)
    return ResolvedCredentials(access_token=token, source=source)


def resolve_direct_post_token(**kwargs: Any) -> str:
    """Return just the resolved OAuth access token string."""
    return resolve_direct_post_credentials(**kwargs).access_token


# ---------------------------------------------------------------------------
# Sync/async retry, polling and publish confirmation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PublishResult:
    publish_id: str
    attempts: int
    transfer_unconfirmed: bool = False


@dataclass(frozen=True)
class StatusPoll:
    publish_id: str
    status: PostStatus | None
    polls: int
    timed_out: bool
    rate_limit_waits: int = 0

    @property
    def published(self) -> bool:
        return bool(self.status and self.status.published)

    @property
    def failed(self) -> bool:
        return bool(self.status and self.status.status == "FAILED")

    def to_dict(self) -> dict[str, Any]:
        return {
            "publish_id": self.publish_id,
            "status": self.status.status if self.status else "",
            "published": self.published,
            "public_post_ids": list(self.status.public_post_ids) if self.status else [],
            "fail_reason": self.status.fail_reason if self.status else "",
            "timed_out": self.timed_out,
            "polls": self.polls,
            "rate_limit_waits": self.rate_limit_waits,
        }


@dataclass(frozen=True)
class PublishOutcome:
    publish_id: str
    attempts: int
    transfer_unconfirmed: bool = False
    poll: StatusPoll | None = None

    @property
    def status(self) -> PostStatus | None:
        return self.poll.status if self.poll else None

    @property
    def published(self) -> bool:
        return bool(self.poll and self.poll.published)

    @property
    def failed(self) -> bool:
        return bool(self.poll and self.poll.failed)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "publish_id": self.publish_id,
            "attempts": self.attempts,
            "transfer_unconfirmed": self.transfer_unconfirmed,
        }
        if self.poll is not None:
            payload.update(self.poll.to_dict())
        return payload


def _retry_delay(exc: TikTokError, attempt: int, backoff: float) -> float:
    retry_after = getattr(exc, "retry_after", None)
    if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
        value = float(retry_after)
        if math.isfinite(value) and value >= 0:
            return value
    base = max(0.0, float(backoff))
    if base <= 0:
        return 0.0
    return base * (2 ** max(0, attempt - 1))


def publish_video_with_retry(
    api: Any,
    path: str | Path,
    *,
    post: VideoPost,
    max_attempts: int = 3,
    backoff: float = 1.0,
    sleep: Callable[[float], Any] = time.sleep,
) -> PublishResult:
    """Submit a video, retrying only safe pre-submission transient failures.

    ``VideoTransferError`` is never resubmitted: it returns the existing
    ``publish_id`` with ``transfer_unconfirmed=True`` so callers can poll status.
    """
    if type(max_attempts) is not int or max_attempts < 1:
        raise InvalidRequest("max_attempts must be an integer >= 1")
    attempt = 0
    while True:
        attempt += 1
        try:
            publish_id = api.publish_video(path, post=post)
            return PublishResult(publish_id=publish_id, attempts=attempt)
        except VideoTransferError as exc:
            return PublishResult(publish_id=exc.publish_id, attempts=attempt, transfer_unconfirmed=True)
        except (RateLimitError, ServerError) as exc:
            if attempt >= max_attempts:
                raise
            sleep(_retry_delay(exc, attempt, backoff))


async def async_publish_video_with_retry(
    api: Any,
    path: str | Path,
    *,
    post: VideoPost,
    max_attempts: int = 3,
    backoff: float = 1.0,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> PublishResult:
    """Async variant of :func:`publish_video_with_retry`."""
    if type(max_attempts) is not int or max_attempts < 1:
        raise InvalidRequest("max_attempts must be an integer >= 1")
    attempt = 0
    while True:
        attempt += 1
        try:
            publish_id = await api.publish_video(path, post=post)
            return PublishResult(publish_id=publish_id, attempts=attempt)
        except VideoTransferError as exc:
            return PublishResult(publish_id=exc.publish_id, attempts=attempt, transfer_unconfirmed=True)
        except (RateLimitError, ServerError) as exc:
            if attempt >= max_attempts:
                raise
            await sleep(_retry_delay(exc, attempt, backoff))


def _validate_poll_options(interval: float, timeout: float, max_polls: int) -> None:
    if interval < 0 or not math.isfinite(interval):
        raise InvalidRequest("poll interval must be >= 0")
    if timeout < 0 or not math.isfinite(timeout):
        raise InvalidRequest("poll timeout must be >= 0")
    if type(max_polls) is not int or max_polls < 0:
        raise InvalidRequest("max_polls must be an integer >= 0")


def poll_publish_status(
    api: Any,
    publish_id: str,
    *,
    interval: float = 5.0,
    timeout: float = 300.0,
    max_polls: int = 60,
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> StatusPoll:
    """Poll ``get_status`` until complete/failed/budget exhausted, retrying 429/5xx."""
    _validate_poll_options(interval, timeout, max_polls)
    deadline = clock() + timeout
    last: PostStatus | None = None
    polls = 0
    rate_limit_waits = 0
    while True:
        if max_polls > 0 and polls >= max_polls:
            return StatusPoll(publish_id, last, polls, True, rate_limit_waits)
        if polls > 0 and clock() >= deadline:
            return StatusPoll(publish_id, last, polls, True, rate_limit_waits)
        polls += 1
        try:
            status = api.get_status(publish_id)
        except (RateLimitError, ServerError) as exc:
            remaining = deadline - clock()
            if isinstance(exc, RateLimitError):
                rate_limit_waits += 1
            if (max_polls > 0 and polls >= max_polls) or remaining <= 0:
                return StatusPoll(publish_id, last, polls, True, rate_limit_waits)
            wait = max(0.0, float(interval))
            retry_after = getattr(exc, "retry_after", None)
            if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
                value = float(retry_after)
                if math.isfinite(value) and value >= 0:
                    wait = max(wait, value)
            sleep(min(wait, remaining))
            continue
        last = status
        if status.published or status.status == "FAILED":
            return StatusPoll(publish_id, status, polls, False, rate_limit_waits)
        remaining = deadline - clock()
        if remaining <= 0 or (max_polls > 0 and polls >= max_polls):
            return StatusPoll(publish_id, status, polls, True, rate_limit_waits)
        sleep(min(max(0.0, float(interval)), remaining))


async def async_poll_publish_status(
    api: Any,
    publish_id: str,
    *,
    interval: float = 5.0,
    timeout: float = 300.0,
    max_polls: int = 60,
    sleep: Callable[[float], Any] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> StatusPoll:
    """Async variant of :func:`poll_publish_status`."""
    _validate_poll_options(interval, timeout, max_polls)
    deadline = clock() + timeout
    last: PostStatus | None = None
    polls = 0
    rate_limit_waits = 0
    while True:
        if max_polls > 0 and polls >= max_polls:
            return StatusPoll(publish_id, last, polls, True, rate_limit_waits)
        if polls > 0 and clock() >= deadline:
            return StatusPoll(publish_id, last, polls, True, rate_limit_waits)
        polls += 1
        try:
            status = await api.get_status(publish_id)
        except (RateLimitError, ServerError) as exc:
            remaining = deadline - clock()
            if isinstance(exc, RateLimitError):
                rate_limit_waits += 1
            if (max_polls > 0 and polls >= max_polls) or remaining <= 0:
                return StatusPoll(publish_id, last, polls, True, rate_limit_waits)
            wait = max(0.0, float(interval))
            retry_after = getattr(exc, "retry_after", None)
            if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
                value = float(retry_after)
                if math.isfinite(value) and value >= 0:
                    wait = max(wait, value)
            await sleep(min(wait, remaining))
            continue
        last = status
        if status.published or status.status == "FAILED":
            return StatusPoll(publish_id, status, polls, False, rate_limit_waits)
        remaining = deadline - clock()
        if remaining <= 0 or (max_polls > 0 and polls >= max_polls):
            return StatusPoll(publish_id, status, polls, True, rate_limit_waits)
        await sleep(min(max(0.0, float(interval)), remaining))


def publish_and_confirm(
    api: Any,
    path: str | Path,
    *,
    post: VideoPost,
    max_attempts: int = 3,
    backoff: float = 1.0,
    poll: bool = True,
    poll_interval: float = 5.0,
    poll_timeout: float = 300.0,
    max_polls: int = 60,
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> PublishOutcome:
    """Publish with safe retry and optionally poll the resulting publish_id."""
    result = publish_video_with_retry(
        api,
        path,
        post=post,
        max_attempts=max_attempts,
        backoff=backoff,
        sleep=sleep,
    )
    poll_result = None
    if poll:
        poll_result = poll_publish_status(
            api,
            result.publish_id,
            interval=poll_interval,
            timeout=poll_timeout,
            max_polls=max_polls,
            sleep=sleep,
            clock=clock,
        )
    return PublishOutcome(
        publish_id=result.publish_id,
        attempts=result.attempts,
        transfer_unconfirmed=result.transfer_unconfirmed,
        poll=poll_result,
    )


async def async_publish_and_confirm(
    api: Any,
    path: str | Path,
    *,
    post: VideoPost,
    max_attempts: int = 3,
    backoff: float = 1.0,
    poll: bool = True,
    poll_interval: float = 5.0,
    poll_timeout: float = 300.0,
    max_polls: int = 60,
    sleep: Callable[[float], Any] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> PublishOutcome:
    """Async variant of :func:`publish_and_confirm`."""
    result = await async_publish_video_with_retry(
        api,
        path,
        post=post,
        max_attempts=max_attempts,
        backoff=backoff,
        sleep=sleep,
    )
    poll_result = None
    if poll:
        poll_result = await async_poll_publish_status(
            api,
            result.publish_id,
            interval=poll_interval,
            timeout=poll_timeout,
            max_polls=max_polls,
            sleep=sleep,
            clock=clock,
        )
    return PublishOutcome(
        publish_id=result.publish_id,
        attempts=result.attempts,
        transfer_unconfirmed=result.transfer_unconfirmed,
        poll=poll_result,
    )


# ---------------------------------------------------------------------------
# Multi-account sequential publish queues
# ---------------------------------------------------------------------------


@dataclass
class PublishJob:
    job_id: str
    account_id: str
    video_path: str
    post: VideoPost
    poll: bool = True
    state: str = "pending"
    outcome: PublishOutcome | None = None
    error_type: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "job_id": self.job_id,
            "account_id": self.account_id,
            "video_path": self.video_path,
            "title": self.post.title,
            "privacy_level": self.post.privacy_level,
            "duration_sec": self.post.duration_sec,
            "poll": self.poll,
            "state": self.state,
            "error": self.error,
            "error_type": self.error_type,
        }
        if self.outcome is not None:
            payload["outcome"] = self.outcome.to_dict()
        return payload


def _close_api_sync(api: Any) -> None:
    close = getattr(api, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


async def _close_api_async(api: Any) -> None:
    aclose = getattr(api, "aclose", None)
    if callable(aclose):
        try:
            await aclose()
        except Exception:
            pass
        return
    _close_api_sync(api)


def _new_job(
    account_id: str,
    video_path: str | Path,
    post: VideoPost,
    *,
    poll: bool,
    job_id: str,
    existing: set[str],
) -> PublishJob:
    if not isinstance(account_id, str) or not account_id.strip():
        raise InvalidRequest("account_id must be a non-empty string")
    if not isinstance(post, VideoPost):
        raise InvalidRequest("post must be a VideoPost")
    path_str = str(video_path)
    if not path_str.strip():
        raise InvalidRequest("video_path is required")
    jid = job_id.strip() if isinstance(job_id, str) else ""
    if not jid:
        jid = uuid.uuid4().hex
    if jid in existing:
        raise InvalidRequest(f"Duplicate job_id: {jid}")
    return PublishJob(
        job_id=jid,
        account_id=account_id.strip(),
        video_path=path_str,
        post=post,
        poll=bool(poll),
    )


class DirectPostQueue:
    """Sequential multi-account Direct Post queue with safe retry and status polling."""

    def __init__(
        self,
        api_factory: Callable[[str], Any],
        *,
        max_attempts: int = 3,
        backoff: float = 1.0,
        poll_interval: float = 5.0,
        poll_timeout: float = 300.0,
        max_polls: int = 60,
        sleep: Callable[[float], Any] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        close_api: bool = True,
    ) -> None:
        if not callable(api_factory):
            raise InvalidRequest("api_factory must be callable")
        self._factory = api_factory
        self.max_attempts = max_attempts
        self.backoff = backoff
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.max_polls = max_polls
        self._sleep = sleep
        self._clock = clock
        self.close_api = close_api
        self.jobs: list[PublishJob] = []

    def enqueue(
        self,
        account_id: str,
        video_path: str | Path,
        *,
        post: VideoPost,
        poll: bool = True,
        job_id: str = "",
    ) -> PublishJob:
        job = _new_job(
            account_id,
            video_path,
            post,
            poll=poll,
            job_id=job_id,
            existing={existing.job_id for existing in self.jobs},
        )
        self.jobs.append(job)
        return job

    def run_job(self, job: PublishJob) -> PublishJob:
        if job.state not in ("pending", "failed"):
            return job
        api: Any = None
        try:
            if job.state == "failed" and job.outcome is not None and job.outcome.publish_id:
                # Never resubmit a job that already has a publish_id; only poll it.
                job.error = ""
                job.error_type = ""
                job.state = "running"
                api = self._factory(job.account_id)
                job.outcome = replace(
                    job.outcome,
                    poll=poll_publish_status(
                        api,
                        job.outcome.publish_id,
                        interval=self.poll_interval,
                        timeout=self.poll_timeout,
                        max_polls=self.max_polls,
                        sleep=self._sleep,
                        clock=self._clock,
                    ),
                )
                self._set_state(job)
                return job
            job.state = "running"
            job.error = ""
            job.error_type = ""
            api = self._factory(job.account_id)
            job.outcome = publish_and_confirm(
                api,
                job.video_path,
                post=job.post,
                max_attempts=self.max_attempts,
                backoff=self.backoff,
                poll=job.poll,
                poll_interval=self.poll_interval,
                poll_timeout=self.poll_timeout,
                max_polls=self.max_polls,
                sleep=self._sleep,
                clock=self._clock,
            )
            self._set_state(job)
        except TikTokError as exc:
            self._set_error(job, exc)
        except OSError:
            job.state = "failed"
            job.error_type = "OSError"
            job.error = "Video file I/O failed"
        finally:
            if api is not None and self.close_api:
                _close_api_sync(api)
        return job

    def _set_state(self, job: PublishJob) -> None:
        outcome = job.outcome
        if outcome is None:
            job.state = "failed"
            return
        if outcome.transfer_unconfirmed and outcome.poll is None:
            job.state = "transfer_unconfirmed"
        elif outcome.poll is not None:
            if outcome.poll.timed_out:
                job.state = "timeout"
            elif outcome.poll.failed:
                job.state = "failed"
            elif outcome.poll.published:
                job.state = "published"
            else:
                job.state = "submitted"
        else:
            job.state = "submitted"

    @staticmethod
    def _set_error(job: PublishJob, exc: BaseException) -> None:
        job.state = "failed"
        job.error_type = type(exc).__name__
        job.error = str(exc)[:240]

    def run_all(self) -> list[PublishJob]:
        for job in self.jobs:
            if job.state == "pending":
                self.run_job(job)
        return self.jobs


class AsyncDirectPostQueue:
    """Async sequential multi-account Direct Post queue."""

    def __init__(
        self,
        api_factory: Callable[[str], Any],
        *,
        max_attempts: int = 3,
        backoff: float = 1.0,
        poll_interval: float = 5.0,
        poll_timeout: float = 300.0,
        max_polls: int = 60,
        sleep: Callable[[float], Any] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        close_api: bool = True,
    ) -> None:
        if not callable(api_factory):
            raise InvalidRequest("api_factory must be callable")
        self._factory = api_factory
        self.max_attempts = max_attempts
        self.backoff = backoff
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.max_polls = max_polls
        self._sleep = sleep
        self._clock = clock
        self.close_api = close_api
        self.jobs: list[PublishJob] = []

    def enqueue(
        self,
        account_id: str,
        video_path: str | Path,
        *,
        post: VideoPost,
        poll: bool = True,
        job_id: str = "",
    ) -> PublishJob:
        job = _new_job(
            account_id,
            video_path,
            post,
            poll=poll,
            job_id=job_id,
            existing={existing.job_id for existing in self.jobs},
        )
        self.jobs.append(job)
        return job

    async def run_job(self, job: PublishJob) -> PublishJob:
        if job.state != "pending":
            return job
        job.state = "running"
        job.error = ""
        job.error_type = ""
        api: Any = None
        try:
            api = self._factory(job.account_id)
            job.outcome = await async_publish_and_confirm(
                api,
                job.video_path,
                post=job.post,
                max_attempts=self.max_attempts,
                backoff=self.backoff,
                poll=job.poll,
                poll_interval=self.poll_interval,
                poll_timeout=self.poll_timeout,
                max_polls=self.max_polls,
                sleep=self._sleep,
                clock=self._clock,
            )
            self._set_state(job)
        except TikTokError as exc:
            job.state = "failed"
            job.error_type = type(exc).__name__
            job.error = str(exc)[:240]
        except OSError:
            job.state = "failed"
            job.error_type = "OSError"
            job.error = "Video file I/O failed"
        finally:
            if api is not None and self.close_api:
                await _close_api_async(api)
        return job

    @staticmethod
    def _set_state(job: PublishJob) -> None:
        outcome = job.outcome
        if outcome is None:
            job.state = "failed"
        elif outcome.transfer_unconfirmed and outcome.poll is None:
            job.state = "transfer_unconfirmed"
        elif outcome.poll is not None:
            if outcome.poll.timed_out:
                job.state = "timeout"
            elif outcome.poll.failed:
                job.state = "failed"
            elif outcome.poll.published:
                job.state = "published"
            else:
                job.state = "submitted"
        else:
            job.state = "submitted"

    async def run_all(self) -> list[PublishJob]:
        for job in self.jobs:
            if job.state == "pending":
                await self.run_job(job)
        return self.jobs


__all__ = [
    "CLIENT_KEY_ENVS",
    "CLIENT_SECRET_ENVS",
    "DEFAULT_ACCOUNT_ENVS",
    "DEFAULT_ACCOUNTS_FILE_ENVS",
    "DirectPostQueue",
    "AsyncDirectPostQueue",
    "OAUTH_TOKEN_URL",
    "OAuthAccount",
    "OAuthTokenStore",
    "OAuthTokens",
    "PublishJob",
    "PublishOutcome",
    "PublishResult",
    "ResolvedCredentials",
    "StatusPoll",
    "async_poll_publish_status",
    "async_publish_and_confirm",
    "async_publish_video_with_retry",
    "async_refresh_oauth_token",
    "mask_token",
    "poll_publish_status",
    "publish_and_confirm",
    "publish_video_with_retry",
    "refresh_oauth_token",
    "resolve_accounts_file",
    "resolve_default_account",
    "resolve_direct_post_credentials",
    "resolve_direct_post_token",
]
