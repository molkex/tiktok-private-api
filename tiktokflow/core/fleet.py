"""OS-agnostic multi-account SessionBundle stores and async fleet rotation."""
from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
import os
import re
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Protocol, runtime_checkable

from ..errors import RateLimitError
from .session import SessionBundle

_DEFAULT_SIGNING_SERVER = "https://sign.54-38-243-162.nip.io"
_TABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@runtime_checkable
class AccountStore(Protocol):
    """Persistence contract for TikTok ``SessionBundle`` accounts."""

    def save(self, account_id: str, bundle: SessionBundle) -> Any:
        ...

    def load(self, account_id: str) -> Any:
        ...

    def delete(self, account_id: str) -> Any:
        ...

    def list_ids(self) -> Any:
        ...


def bundle_to_dict(bundle: SessionBundle) -> dict[str, Any]:
    """Serialize a ``SessionBundle`` into a JSON-safe plain dict."""
    return dataclasses.asdict(bundle)


def bundle_from_device(device: Any, *, platform: str = "") -> SessionBundle:
    """Extract a ``SessionBundle`` snapshot from an Android or iOS device object."""
    if hasattr(device, "to_dict"):
        data = dict(device.to_dict())
    else:
        data = {
            "device_id": getattr(device, "device_id", ""),
            "install_id": getattr(device, "install_id", getattr(device, "iid", "")),
            "region": getattr(device, "region", getattr(device, "store_country_code", "")),
            "store_idc": getattr(device, "store_idc", ""),
        }
    if platform and not data.get("platform") and not data.get("device_platform"):
        data["platform"] = platform
    if not data.get("_raw_cookies") and hasattr(device, "cookie_string"):
        ck = device.cookie_string()
        if ck:
            data["_raw_cookies"] = ck
    return SessionBundle.from_dict(data)


def resolve_session_input(
    session: Any,
    *,
    cookies: dict[str, str] | str | None = None,
    user_id: str | None = None,
) -> tuple[SessionBundle, str]:
    """Normalize ``SessionBundle``, dict, path, cookie header, or raw ``sessionid``."""
    if session is None:
        raise ValueError("from_session requires a non-empty session")

    raw_sessionid = ""
    if isinstance(session, str):
        candidate = session.strip()
        if not candidate:
            raise ValueError("from_session requires a non-empty session")
        is_cookie_hdr = "=" in candidate
        exists_as_file = False
        if not is_cookie_hdr:
            try:
                exists_as_file = Path(candidate).expanduser().is_file()
            except OSError:
                exists_as_file = False
        if not is_cookie_hdr and not exists_as_file:
            raw_sessionid = candidate
            bundle = SessionBundle.from_cookies(f"sessionid={candidate}; sessionid_ss={candidate}")
        else:
            bundle = SessionBundle.from_any(candidate)
    else:
        bundle = SessionBundle.from_any(session)
        raw_sessionid = str(bundle.cookies.get("sessionid") or "")

    if cookies is not None:
        if isinstance(cookies, dict):
            extra = {str(k): str(v) for k, v in cookies.items() if v is not None and v != ""}
        elif isinstance(cookies, str):
            extra = SessionBundle.from_cookies(cookies).cookies
        else:
            raise TypeError(f"Unsupported cookies type: {type(cookies).__name__}")
        merged = dict(bundle.cookies)
        merged.update(extra)
        if raw_sessionid and "sessionid" not in merged:
            merged["sessionid"] = raw_sessionid
        data = bundle_to_dict(bundle)
        data["cookies"] = merged
        data["raw_cookie_header"] = "; ".join(f"{k}={v}" for k, v in merged.items() if v)
        bundle = SessionBundle.from_dict(data)

    if user_id and "uid_tt" not in bundle.cookies:
        # Preserve original bundle without mutating caller's SessionBundle instance.
        data = bundle_to_dict(bundle)
        bundle = SessionBundle.from_dict(data)

    return bundle, raw_sessionid


def resolve_client_signer(
    *,
    signer: Any | None = None,
    api_key: str | None = None,
    signing_server: str | None = None,
    is_async: bool = False,
    timeout: float = 10.0,
) -> Any | None:
    """Resolve an explicit signer or construct a hosted signer when ``api_key`` is supplied."""
    if signer is not None:
        return signer
    if api_key is None and signing_server is None:
        return None
    server = (
        signing_server
        or os.environ.get("TIKTOKFLOW_SIGNING_SERVER")
        or _DEFAULT_SIGNING_SERVER
    )
    key = (api_key or "").strip()
    if is_async:
        from ..transport.signer import AsyncRemoteSigner

        return AsyncRemoteSigner(server, key, timeout=timeout)
    from ..transport.signer import RemoteSigner

    return RemoteSigner(server, key, timeout=timeout)


def prepare_session_client_args(
    platform: str,
    session: Any,
    *,
    cookies: dict[str, str] | str | None = None,
    api_key: str | None = None,
    proxy: str | None = None,
    signing_server: str | None = None,
    build: str | None = None,
    region: str | None = None,
    network_region: str | None = None,
    device: Any | None = None,
    user_id: str | None = None,
    signer: Any | None = None,
    is_async: bool = False,
    client_kwargs: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Shared ``from_session`` preparation across Android/iOS sync and async clients."""
    kwargs = dict(client_kwargs or {})
    if session is None:
        session = kwargs.pop("sessionid", None)
    bundle, raw_sid = resolve_session_input(session, cookies=cookies, user_id=user_id)

    if device is None:
        target_device = bundle.to_device(platform, build=build, region=region)
    else:
        target_device = device
        bundle.apply_to(target_device)

    if raw_sid and not getattr(target_device, "session_id", ""):
        target_device.session_id = raw_sid
    if user_id:
        target_device.user_id = str(user_id)
    if network_region and hasattr(target_device, "set_network_region"):
        target_device.set_network_region(network_region)

    resolved_signer = resolve_client_signer(
        signer=signer if signer is not None else kwargs.pop("signer", None),
        api_key=api_key,
        signing_server=signing_server,
        is_async=is_async,
    )
    if resolved_signer is not None:
        kwargs["signer"] = resolved_signer
    if proxy is not None and "proxy" not in kwargs:
        kwargs["proxy"] = proxy
    return target_device, kwargs


def _coerce_bundle(bundle: Any) -> SessionBundle:
    if isinstance(bundle, SessionBundle):
        return bundle
    return SessionBundle.from_any(bundle)


def _maybe_await(result: Any, transform: Callable[[Any], Any]) -> Any:
    if inspect.isawaitable(result):
        async def _finish() -> Any:
            return transform(await result)

        return _finish()
    return transform(result)


async def _call_store(store: Any, method: str, *args: Any) -> Any:
    res = getattr(store, method)(*args)
    if inspect.isawaitable(res):
        return await res
    return res


class MemoryAccountStore:
    """In-memory thread-safe ``AccountStore``."""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def save(self, account_id: str, bundle: SessionBundle) -> None:
        coerced = _coerce_bundle(bundle)
        with self._lock:
            self._items[str(account_id)] = bundle_to_dict(coerced)

    def load(self, account_id: str) -> SessionBundle | None:
        with self._lock:
            raw = self._items.get(str(account_id))
            return SessionBundle.from_dict(raw) if raw is not None else None

    def delete(self, account_id: str) -> bool:
        with self._lock:
            return self._items.pop(str(account_id), None) is not None

    def list_ids(self) -> list[str]:
        with self._lock:
            return list(self._items.keys())


class JsonAccountStore:
    """File-backed JSON ``AccountStore`` using atomic temp-file replacement."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.RLock()

    def _read_map(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        text = self.path.read_text(encoding="utf-8").strip()
        if not text:
            return {}
        data = json.loads(text)
        if not isinstance(data, dict):
            return {}
        return {str(k): v for k, v in data.items() if isinstance(v, dict)}

    def _write_map(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, indent=2, ensure_ascii=False)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            suffix=".tmp",
            dir=str(self.path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def save(self, account_id: str, bundle: SessionBundle) -> None:
        coerced = _coerce_bundle(bundle)
        with self._lock:
            data = self._read_map()
            data[str(account_id)] = bundle_to_dict(coerced)
            self._write_map(data)

    def load(self, account_id: str) -> SessionBundle | None:
        with self._lock:
            raw = self._read_map().get(str(account_id))
            return SessionBundle.from_dict(raw) if raw is not None else None

    def delete(self, account_id: str) -> bool:
        with self._lock:
            data = self._read_map()
            existed = str(account_id) in data
            if existed:
                del data[str(account_id)]
                self._write_map(data)
            return existed

    def list_ids(self) -> list[str]:
        with self._lock:
            return list(self._read_map().keys())


class RedisAccountStore:
    """Duck-typed Redis ``AccountStore`` supporting both sync and async clients."""

    def __init__(self, redis_client: Any, *, prefix: str = "tiktokflow:acct:") -> None:
        self._client = redis_client
        self.prefix = prefix

    def _key(self, account_id: str) -> str:
        return f"{self.prefix}{account_id}"

    @staticmethod
    def _decode_bundle(raw: Any) -> SessionBundle | None:
        if raw is None:
            return None
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8")
        if isinstance(raw, str):
            data = json.loads(raw)
        elif isinstance(raw, dict):
            data = raw
        else:
            return None
        return SessionBundle.from_dict(data)

    def _strip_keys(self, keys: Any) -> list[str]:
        out: list[str] = []
        for k in keys or ():
            s = k.decode("utf-8") if isinstance(k, (bytes, bytearray)) else str(k)
            out.append(s[len(self.prefix):] if s.startswith(self.prefix) else s)
        return sorted(dict.fromkeys(out))

    def save(self, account_id: str, bundle: SessionBundle) -> Any:
        payload = json.dumps(bundle_to_dict(_coerce_bundle(bundle)), ensure_ascii=False)
        res = self._client.set(self._key(account_id), payload)
        return _maybe_await(res, lambda _: None)

    def load(self, account_id: str) -> Any:
        res = self._client.get(self._key(account_id))
        return _maybe_await(res, self._decode_bundle)

    def delete(self, account_id: str) -> Any:
        res = self._client.delete(self._key(account_id))
        return _maybe_await(res, lambda n: bool(n))

    def list_ids(self) -> Any:
        pattern = f"{self.prefix}*"
        scan_fn = getattr(self._client, "scan_iter", None)
        if callable(scan_fn):
            it = scan_fn(match=pattern)
            if hasattr(it, "__aiter__"):
                async def _collect() -> list[str]:
                    found = [k async for k in it]
                    return self._strip_keys(found)

                return _collect()
            return self._strip_keys(it)

        res = self._client.keys(pattern)
        return _maybe_await(res, self._strip_keys)


class PostgresAccountStore:
    """Duck-typed SQL/Postgres ``AccountStore`` supporting sync DB-API and async drivers/pools."""

    def __init__(self, conn_or_pool: Any, *, table: str = "tiktokflow_accounts") -> None:
        if not _TABLE_NAME_RE.fullmatch(table):
            raise ValueError(f"Invalid SQL table identifier: {table!r}")
        self._conn = conn_or_pool
        self.table = table
        self._initialized = False

    def _is_async(self) -> bool:
        if hasattr(self._conn, "acquire") and callable(self._conn.acquire):
            return True
        if callable(getattr(self._conn, "fetchrow", None)) or inspect.iscoroutinefunction(
            getattr(self._conn, "execute", None)
        ):
            return True
        return False

    def _placeholder_style(self, target: Any | None = None) -> str:
        obj = target or self._conn
        mod = type(obj).__module__.lower()
        if "sqlite" in mod:
            return "?"
        if callable(getattr(obj, "fetchrow", None)) and callable(getattr(obj, "fetch", None)):
            return "$n"
        return "%s"

    def _sql_placeholders(self, count: int, style: str) -> tuple[str, ...]:
        if style == "$n":
            return tuple(f"${i}" for i in range(1, count + 1))
        return tuple(style for _ in range(count))

    def _ddl_sql(self) -> str:
        return (
            f"CREATE TABLE IF NOT EXISTS {self.table} ("
            "account_id TEXT PRIMARY KEY, "
            "payload TEXT NOT NULL, "
            "updated_at DOUBLE PRECISION NOT NULL"
            ")"
        )

    def _sync_exec(self, fn: Callable[[Any, str], Any]) -> Any:
        style = self._placeholder_style(self._conn)
        cur = self._conn.cursor()
        try:
            if not self._initialized:
                cur.execute(self._ddl_sql())
                self._initialized = True
            result = fn(cur, style)
            if callable(getattr(self._conn, "commit", None)):
                self._conn.commit()
            return result
        finally:
            if callable(getattr(cur, "close", None)):
                cur.close()

    async def _with_async_conn(self, fn: Callable[[Any, str], Any]) -> Any:
        acquire = getattr(self._conn, "acquire", None)
        if callable(acquire):
            async with acquire() as conn:
                return await self._run_async_on_conn(conn, fn)
        return await self._run_async_on_conn(self._conn, fn)

    async def _run_async_on_conn(self, conn: Any, fn: Callable[[Any, str], Any]) -> Any:
        style = self._placeholder_style(conn)
        if not self._initialized:
            await conn.execute(self._ddl_sql())
            self._initialized = True
        return await fn(conn, style)

    @staticmethod
    def _decode_row(row: Any) -> SessionBundle | None:
        if row is None:
            return None
        if isinstance(row, dict):
            raw = row.get("payload")
        else:
            raw = row[0] if len(row) else None
        if raw is None:
            return None
        data = json.loads(raw) if isinstance(raw, str) else raw
        return SessionBundle.from_dict(data)

    def save(self, account_id: str, bundle: SessionBundle) -> Any:
        payload = json.dumps(bundle_to_dict(_coerce_bundle(bundle)), ensure_ascii=False)
        now = time.time()

        if self._is_async():
            async def _op(conn: Any, style: str) -> None:
                p1, p2, p3 = self._sql_placeholders(3, style)
                sql = (
                    f"INSERT INTO {self.table} (account_id, payload, updated_at) "
                    f"VALUES ({p1}, {p2}, {p3}) "
                    "ON CONFLICT (account_id) DO UPDATE "
                    "SET payload = EXCLUDED.payload, updated_at = EXCLUDED.updated_at"
                )
                await conn.execute(sql, str(account_id), payload, now)

            return self._with_async_conn(_op)

        def _sync_op(cur: Any, style: str) -> None:
            p1, p2, p3 = self._sql_placeholders(3, style)
            sql = (
                f"INSERT INTO {self.table} (account_id, payload, updated_at) "
                f"VALUES ({p1}, {p2}, {p3}) "
                "ON CONFLICT (account_id) DO UPDATE "
                "SET payload = EXCLUDED.payload, updated_at = EXCLUDED.updated_at"
            )
            cur.execute(sql, (str(account_id), payload, now))

        return self._sync_exec(_sync_op)

    def load(self, account_id: str) -> Any:
        if self._is_async():
            async def _op(conn: Any, style: str) -> SessionBundle | None:
                (p1,) = self._sql_placeholders(1, style)
                sql = f"SELECT payload FROM {self.table} WHERE account_id = {p1}"
                row = await conn.fetchrow(sql, str(account_id))
                return self._decode_row(row)

            return self._with_async_conn(_op)

        def _sync_op(cur: Any, style: str) -> SessionBundle | None:
            (p1,) = self._sql_placeholders(1, style)
            cur.execute(f"SELECT payload FROM {self.table} WHERE account_id = {p1}", (str(account_id),))
            return self._decode_row(cur.fetchone())

        return self._sync_exec(_sync_op)

    def delete(self, account_id: str) -> Any:
        if self._is_async():
            async def _op(conn: Any, style: str) -> bool:
                (p1,) = self._sql_placeholders(1, style)
                row = await conn.fetchrow(
                    f"DELETE FROM {self.table} WHERE account_id = {p1} RETURNING account_id",
                    str(account_id),
                )
                return row is not None

            return self._with_async_conn(_op)

        def _sync_op(cur: Any, style: str) -> bool:
            (p1,) = self._sql_placeholders(1, style)
            cur.execute(f"DELETE FROM {self.table} WHERE account_id = {p1}", (str(account_id),))
            return bool(getattr(cur, "rowcount", 0) and cur.rowcount > 0)

        return self._sync_exec(_sync_op)

    def list_ids(self) -> Any:
        if self._is_async():
            async def _op(conn: Any, _style: str) -> list[str]:
                rows = await conn.fetch(f"SELECT account_id FROM {self.table} ORDER BY account_id")
                return [
                    str(r["account_id"] if isinstance(r, dict) or hasattr(r, "keys") else r[0])
                    for r in (rows or ())
                ]

            return self._with_async_conn(_op)

        def _sync_op(cur: Any, _style: str) -> list[str]:
            cur.execute(f"SELECT account_id FROM {self.table} ORDER BY account_id")
            rows = cur.fetchall() or ()
            return [str(r[0]) for r in rows]

        return self._sync_exec(_sync_op)


class FleetAccountHealth:
    """Per-account health & cooldown tracking for :class:`AsyncAccountFleet`."""

    def __init__(self) -> None:
        self.last_request_time: float = 0.0
        self.total_requests: int = 0
        self.total_successes: int = 0
        self.error_count: int = 0
        self.consecutive_errors: int = 0
        self.rate_limit_hits: int = 0
        self.cooldown_until: float = 0.0
        self.banned: bool = False

    def is_cooling_down(self, now: float | None = None) -> bool:
        return (now if now is not None else time.time()) < self.cooldown_until

    def is_healthy(self, now: float | None = None) -> bool:
        return not self.banned and not self.is_cooling_down(now)


class AsyncAccountFleet:
    """Async multi-account pool backed by an ``AccountStore``."""

    def __init__(
        self,
        store: AccountStore,
        *,
        platform: str = "android",
        api_key: str | None = None,
        signing_server: str | None = None,
        cooldown: float = 60.0,
        ban_threshold: int = 5,
        client_factory: Callable[[str, SessionBundle], Any] | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.store = store
        self.platform = (platform or "android").strip().lower()
        self.api_key = api_key
        self.signing_server = signing_server
        self.cooldown = cooldown
        self.ban_threshold = ban_threshold
        self._client_factory = client_factory
        self._client_kwargs = dict(client_kwargs)

        self._clients: dict[str, Any] = {}
        self._bundles: dict[str, SessionBundle] = {}
        self._health: dict[str, FleetAccountHealth] = {}
        self._order: list[str] = []
        self._in_use: set[str] = set()
        self._rr_index = 0
        self._lock = asyncio.Lock()

    def _build_client(self, account_id: str, bundle: SessionBundle, overrides: dict[str, Any] | None = None) -> Any:
        if self._client_factory is not None:
            return self._client_factory(account_id, bundle)
        from .. import _create_async_client

        merged = dict(self._client_kwargs)
        if overrides:
            merged.update(overrides)
        return _create_async_client(
            platform=self.platform,
            session=bundle,
            api_key=self.api_key,
            signing_server=self.signing_server,
            **merged,
        )

    @staticmethod
    async def _close_client(client: Any) -> None:
        for attr in ("aclose", "close"):
            fn = getattr(client, attr, None)
            if callable(fn):
                res = fn()
                if inspect.isawaitable(res):
                    await res
                return

    async def add(
        self,
        account_id: str,
        session: SessionBundle | dict[str, Any] | str | Path,
        *,
        persist: bool = True,
        **override_kwargs: Any,
    ) -> Any:
        """Add or replace an account client in the fleet (optionally persisting to store)."""
        aid = str(account_id)
        bundle, _ = resolve_session_input(session)
        if persist:
            await _call_store(self.store, "save", aid, bundle)
        client = self._build_client(aid, bundle, override_kwargs or None)

        old: Any = None
        async with self._lock:
            old = self._clients.get(aid)
            self._clients[aid] = client
            self._bundles[aid] = bundle
            if aid not in self._order:
                self._order.append(aid)
                self._health[aid] = FleetAccountHealth()
        if old is not None and old is not client:
            await self._close_client(old)
        return client

    async def load_all(self) -> list[str]:
        """Load every account in ``store`` into the active pool."""
        ids = list(await _call_store(self.store, "list_ids") or ())
        loaded: list[str] = []
        for aid in ids:
            bundle = await _call_store(self.store, "load", aid)
            if bundle is None:
                continue
            await self.add(aid, bundle, persist=False)
            loaded.append(str(aid))
        return loaded

    async def save_all(self) -> list[str]:
        """Persist current device/session snapshots for all active accounts to ``store``."""
        async with self._lock:
            snapshot = [
                (aid, self._clients[aid], self._bundles.get(aid))
                for aid in self._order
                if aid in self._clients
            ]
        saved: list[str] = []
        for aid, client, cached in snapshot:
            dev = getattr(client, "device", None)
            if dev is not None:
                bundle = bundle_from_device(dev, platform=self.platform)
            elif cached is not None:
                bundle = cached
            else:
                continue
            await _call_store(self.store, "save", aid, bundle)
            async with self._lock:
                self._bundles[aid] = bundle
            saved.append(aid)
        return saved

    async def remove(self, account_id: str, *, delete_from_store: bool = False) -> None:
        aid = str(account_id)
        async with self._lock:
            client = self._clients.pop(aid, None)
            self._bundles.pop(aid, None)
            self._health.pop(aid, None)
            self._in_use.discard(aid)
            if aid in self._order:
                self._order.remove(aid)
        if delete_from_store:
            await _call_store(self.store, "delete", aid)
        if client is not None:
            await self._close_client(client)

    def get(self, account_id: str) -> Any:
        aid = str(account_id)
        if aid not in self._clients:
            raise KeyError(f"no account with id={aid!r} in fleet")
        return self._clients[aid]

    def healthy_ids(self) -> list[str]:
        now = time.time()
        return [
            aid for aid in self._order
            if aid in self._clients and self._health[aid].is_healthy(now)
        ]

    async def checkout(self, account_id: str | None = None, *, exclusive: bool = False) -> tuple[str, Any]:
        """Check out a healthy account via round-robin (preferring idle accounts)."""
        now = time.time()
        async with self._lock:
            if account_id is not None:
                aid = str(account_id)
                if aid not in self._clients:
                    raise KeyError(f"no account with id={aid!r} in fleet")
                if not self._health[aid].is_healthy(now):
                    raise RuntimeError(f"account {aid!r} is cooling down or banned")
                if exclusive and aid in self._in_use:
                    raise RuntimeError(f"account {aid!r} is currently checked out")
                self._in_use.add(aid)
                return aid, self._clients[aid]

            n = len(self._order)
            if n == 0:
                raise RuntimeError("fleet is empty")

            fallback_aid: str | None = None
            for _ in range(n):
                aid = self._order[self._rr_index % n]
                self._rr_index += 1
                if not self._health[aid].is_healthy(now):
                    continue
                if aid not in self._in_use:
                    self._in_use.add(aid)
                    return aid, self._clients[aid]
                if not exclusive and fallback_aid is None:
                    fallback_aid = aid

            if fallback_aid is not None:
                self._in_use.add(fallback_aid)
                return fallback_aid, self._clients[fallback_aid]

            if exclusive and any(self._health[a].is_healthy(now) for a in self._order):
                raise RuntimeError("all healthy accounts are currently checked out")
            raise RuntimeError("no healthy accounts in fleet (all cooling down or banned)")

    async def release(
        self,
        account_id: str,
        *,
        success: bool = True,
        exc: Exception | None = None,
    ) -> None:
        aid = str(account_id)
        async with self._lock:
            self._in_use.discard(aid)
        if exc is not None:
            await self.mark_exception(aid, exc)
        elif success:
            await self.mark_success(aid)

    @asynccontextmanager
    async def acquire(
        self,
        account_id: str | None = None,
        *,
        exclusive: bool = False,
    ) -> AsyncIterator[tuple[str, Any]]:
        aid, client = await self.checkout(account_id, exclusive=exclusive)
        try:
            yield aid, client
        except Exception as exc:
            await self.release(aid, success=False, exc=exc)
            raise
        else:
            await self.release(aid, success=True)

    async def mark_success(self, account_id: str) -> None:
        async with self._lock:
            h = self._health.get(str(account_id))
            if h is None:
                return
            h.last_request_time = time.time()
            h.total_requests += 1
            h.total_successes += 1
            h.consecutive_errors = 0

    async def mark_error(
        self,
        account_id: str,
        *,
        rate_limited: bool = False,
        retry_after: float | None = None,
    ) -> None:
        async with self._lock:
            h = self._health.get(str(account_id))
            if h is None:
                return
            now = time.time()
            h.last_request_time = now
            h.total_requests += 1
            h.error_count += 1
            h.consecutive_errors += 1
            if rate_limited:
                h.rate_limit_hits += 1
                delay = retry_after if retry_after is not None else self.cooldown
                h.cooldown_until = max(h.cooldown_until, now + delay)
            if h.consecutive_errors >= self.ban_threshold:
                h.banned = True

    async def mark_exception(self, account_id: str, exc: Exception) -> None:
        if isinstance(exc, RateLimitError):
            await self.mark_error(account_id, rate_limited=True, retry_after=exc.retry_after)
        else:
            await self.mark_error(account_id)

    async def unban(self, account_id: str) -> None:
        async with self._lock:
            h = self._health.get(str(account_id))
            if h is not None:
                h.banned = False
                h.consecutive_errors = 0
                h.cooldown_until = 0.0

    def status(self) -> dict[str, dict[str, Any]]:
        now = time.time()
        return {
            aid: {
                "banned": h.banned,
                "cooling_down": h.is_cooling_down(now),
                "cooldown_remaining_s": max(0.0, round(h.cooldown_until - now, 1)),
                "in_use": aid in self._in_use,
                "total_requests": h.total_requests,
                "total_successes": h.total_successes,
                "error_count": h.error_count,
                "consecutive_errors": h.consecutive_errors,
                "rate_limit_hits": h.rate_limit_hits,
            }
            for aid, h in self._health.items()
        }

    def __len__(self) -> int:
        return len(self._clients)

    def __contains__(self, account_id: str) -> bool:
        return str(account_id) in self._clients

    async def close(self) -> None:
        async with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
            self._bundles.clear()
            self._health.clear()
            self._order.clear()
            self._in_use.clear()
        for client in clients:
            await self._close_client(client)

    async def __aenter__(self) -> "AsyncAccountFleet":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


__all__ = [
    "AccountStore",
    "AsyncAccountFleet",
    "FleetAccountHealth",
    "JsonAccountStore",
    "MemoryAccountStore",
    "PostgresAccountStore",
    "RedisAccountStore",
    "bundle_from_device",
    "bundle_to_dict",
    "resolve_client_signer",
    "resolve_session_input",
]
