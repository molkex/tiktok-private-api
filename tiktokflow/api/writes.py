"""Sticky writes: perform an engagement action and prove it persisted.

TikTok answers engagement calls with status_code 0 even when it silently drops
them, so a 200 means nothing. A write is only considered done once a read
confirms it. On failure the caller may re-enroll the session and try again.
"""
from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class WriteResult:
    """Outcome of a sticky write."""

    ok: bool = False
    attempts: int = 0
    verified: bool = False
    reason: str = ""
    responses: list[Any] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "attempts": self.attempts,
            "verified": self.verified,
            "reason": self.reason,
        }


def sticky_write(
    action: Callable[[], Any],
    verify: Callable[[], bool],
    *,
    attempts: int = 3,
    reenroll: Callable[[], Any] | None = None,
    backoff: float = 1.5,
    sleep: Callable[[float], None] = time.sleep,
) -> WriteResult:
    """Run action(), then verify(); retry with a re-enroll between attempts.

    Args:
        action: zero-arg callable performing the write, returns the raw response.
        verify: zero-arg callable returning True when the write is visible.
        attempts: total tries (1 = no retry).
        reenroll: optional zero-arg callable run before retry 2..N.
        backoff: seconds multiplied by the attempt number between tries.
        sleep: injectable sleep (tests pass a no-op).
    """
    result = WriteResult()
    total = max(1, int(attempts))
    for attempt in range(1, total + 1):
        result.attempts = attempt
        try:
            result.responses.append(action())
        except Exception as exc:
            result.reason = f"action:{type(exc).__name__}"
        else:
            try:
                if verify():
                    result.ok = result.verified = True
                    result.reason = "persisted"
                    return result
            except Exception as exc:
                result.reason = f"verify:{type(exc).__name__}"
            else:
                result.reason = "not_persisted"
        if attempt < total:
            if reenroll is not None:
                try:
                    reenroll()
                except Exception:
                    pass
            sleep(backoff * attempt)
    return result


async def _maybe_await(val: Any) -> Any:
    if inspect.isawaitable(val):
        return await val
    return val


async def sticky_write_async(
    action: Callable[[], Any],
    verify: Callable[[], Any],
    *,
    attempts: int = 3,
    reenroll: Callable[[], Any] | None = None,
    backoff: float = 1.5,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> WriteResult:
    """Async counterpart of :func:`sticky_write` supporting sync or async callables."""
    result = WriteResult()
    total = max(1, int(attempts))
    for attempt in range(1, total + 1):
        result.attempts = attempt
        try:
            result.responses.append(await _maybe_await(action()))
        except Exception as exc:
            result.reason = f"action:{type(exc).__name__}"
        else:
            try:
                if await _maybe_await(verify()):
                    result.ok = result.verified = True
                    result.reason = "persisted"
                    return result
            except Exception as exc:
                result.reason = f"verify:{type(exc).__name__}"
            else:
                result.reason = "not_persisted"
        if attempt < total:
            if reenroll is not None:
                try:
                    await _maybe_await(reenroll())
                except Exception:
                    pass
            await _maybe_await(sleep(backoff * attempt))
    return result
