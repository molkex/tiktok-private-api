"""Zero-device enrollment: make a pure-HTTP session look like a live app.

The wall that stops writes is not the signature (that is handled by the remote
signer) but session-level device trust: TikTok wants a device that booted the
security SDK before it accepts engagement. The captured cold start is

    device_register -> ms/get_seed -> ms/dyn/task -> ms/dyn/report
    -> ms/get_token -> ri/report [-> dc/get_dctoken -> dc_at] [-> xdevice/boot/]

This module runs that sequence against an existing transport and reports what
succeeded, so callers can decide whether to attempt a write at all.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from .mssdk import (
    IOS_MSSDK_SKIP_STATUS,
    IOS_MSSDK_UNSUPPORTED_REASON,
    AsyncMSSDKAPI,
    MSSDKAPI,
    _is_android_48_device,
    _is_ios_device,
)


@dataclass
class EnrollmentReport:
    """Outcome of one enrollment pass."""

    device_id: str = ""
    install_id: str = ""
    seed_ok: bool = False
    dyn_ok: bool = False
    token_ok: bool = False
    ri_report_ok: bool = False
    dctoken_ok: bool = False
    dc_at_ok: bool = False
    did_cert_ok: bool = False
    dtoken_sign_ok: bool = False
    ts_sign_ok: bool = False
    steps: dict[str, str] = field(default_factory=dict)
    platform: str = ""
    mssdk_supported: bool = True
    diagnostics: dict[str, str] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        """Enough of the chain completed to attempt a write.

        Android uses the MSSDK seed/token/report chain. iOS cannot use the
        hosted Android-only ``/v1/mssdk/build`` builder, so its supported
        enrollment is the ``/service/2/dsign/`` device-guard pair
        (``device_token`` + ``dtoken_sign``).
        """
        if self.platform == "ios":
            return self.dtoken_sign_ok
        return self.seed_ok and self.token_ok and self.ri_report_ok

    @property
    def attested(self) -> bool:
        """True only when the full guarded-attestation chain is present."""
        return self.ready and self.dtoken_sign_ok and self.ts_sign_ok

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["ready"] = self.ready
        data["attested"] = self.attested
        return data


def _ok(resp: Any) -> bool:
    """True when a step looks successful.

    mssdk endpoints answer with protobuf bytes (HTTP 200) while passport
    style endpoints answer with JSON, so both shapes are accepted.
    """
    if resp is None:
        return False
    status = getattr(resp, "status_code", None)
    if isinstance(status, int):
        return 200 <= status < 300
    if isinstance(resp, (bytes, bytearray)):
        return bool(resp)
    if not isinstance(resp, dict) or resp.get("_empty") or not resp:
        return False
    if "status_code" in resp and resp["status_code"] not in (0, None):
        return False
    return True


def _step_failure_detail(resp: Any) -> str:
    """Extract a safe diagnostic from a non-successful step response."""
    if not isinstance(resp, dict):
        return ""
    status = resp.get("status_code")
    if isinstance(status, int) and not isinstance(status, bool) and status != 0:
        return f"status_code={status}"
    err = resp.get("error_code")
    if isinstance(err, int) and not isinstance(err, bool) and err != 0:
        return f"error_code={err}"
    if resp.get("_empty"):
        return "empty_response"
    return ""


def _format_step_error(exc: Exception) -> str:
    """Format an enrollment step exception while preserving status, code, and message."""
    name = type(exc).__name__
    http_status = getattr(exc, "http_status", None)
    code = getattr(exc, "code", None)
    log_id = getattr(exc, "log_id", None)
    raw_msg = getattr(exc, "message", None)
    if not isinstance(raw_msg, str):
        raw_msg = str(exc)
    msg = " ".join(raw_msg.split())
    if len(msg) > 160:
        msg = msg[:157] + "..."

    meta: list[str] = []
    if isinstance(http_status, int) and not isinstance(http_status, bool):
        meta.append(str(http_status))
    if isinstance(code, str) and code.strip():
        meta.append(f"code={code.strip()}")
    if isinstance(log_id, str) and log_id.strip():
        meta.append(f"log_id={log_id.strip()}")

    prefix = f"error:{name}[{','.join(meta)}]" if meta else f"error:{name}"
    return f"{prefix}: {msg}" if msg else prefix


class Enrollment:
    """Runs the MSSDK cold start against a client transport."""

    def __init__(self, transport: Any, mssdk: MSSDKAPI | None = None) -> None:
        # Unwrap client wrappers (which expose ``.transport``) without being
        # fooled by mock auto-attributes in tests.
        t = transport
        attrs = getattr(transport, "__dict__", {}) or {}
        if "transport" in attrs and getattr(transport, "transport", None) is not None:
            t = transport.transport
        elif "_transport" in attrs and getattr(transport, "_transport", None) is not None:
            t = transport._transport
        self._t = t
        self.mssdk = mssdk or MSSDKAPI(t)

    def run(
        self,
        *,
        include_dc: bool = True,
        include_did_cert: bool = False,
    ) -> EnrollmentReport:
        """Execute the cold-start chain once and report per-step status."""
        device = self._t.device
        is_ios = _is_ios_device(device)
        report = EnrollmentReport(
            device_id=str(getattr(device, "device_id", "") or ""),
            install_id=str(getattr(device, "install_id", "") or ""),
            platform="ios" if is_ios else "android",
            mssdk_supported=not is_ios,
        )

        def step(name: str, fn) -> Any:
            try:
                resp = fn()
                ok = _ok(resp)
                report.steps[name] = "ok" if ok else "failed"
                if not ok:
                    detail = _step_failure_detail(resp)
                    if detail:
                        report.diagnostics[name] = detail
                return resp
            except Exception as exc:  # network, auth, signing
                report.steps[name] = _format_step_error(exc)
                return None

        if is_ios:
            # /v1/mssdk/build only produces Android 48.x bodies; sending one to
            # the iOS MSSDK host yields envelope status_code=9 / AuthError.
            report.diagnostics["mssdk"] = IOS_MSSDK_UNSUPPORTED_REASON
            for name in ("get_seed", "dyn_task", "dyn_report", "get_token", "ri_report"):
                report.steps[name] = IOS_MSSDK_SKIP_STATUS
            if include_dc:
                for name in ("get_dctoken", "dc_at"):
                    report.steps[name] = IOS_MSSDK_SKIP_STATUS
        elif _is_android_48_device(device):
            report.dyn_ok = _ok(step("dyn_task", self.mssdk.dyn_task))
            seed_resp = step("get_seed", self.mssdk.get_seed)
            if isinstance(seed_resp, dict) and seed_resp.get("status_code") == 13:
                time.sleep(0.8)
                seed_resp = step("get_seed", self.mssdk.get_seed)
            report.seed_ok = _ok(seed_resp)
            report.ri_report_ok = _ok(step("ri_report", self.mssdk.ri_report))
            report.token_ok = _ok(step("get_token", self.mssdk.get_token))
            if include_dc:
                report.dctoken_ok = _ok(step("get_dctoken", self.mssdk.get_dctoken))
                report.dc_at_ok = _ok(step("dc_at", self.mssdk.dc_at))
        else:
            report.seed_ok = _ok(step("get_seed", self.mssdk.get_seed))
            dyn_task = step("dyn_task", self.mssdk.dyn_task)
            dyn_report = step("dyn_report", self.mssdk.dyn_report)
            report.dyn_ok = _ok(dyn_task) or _ok(dyn_report)
            report.token_ok = _ok(step("get_token", self.mssdk.get_token))
            report.ri_report_ok = _ok(step("ri_report", self.mssdk.ri_report))
            if include_dc:
                report.dctoken_ok = _ok(step("get_dctoken", self.mssdk.get_dctoken))
                report.dc_at_ok = _ok(step("dc_at", self.mssdk.dc_at))
        if include_did_cert:
            report.did_cert_ok = _ok(step("did_cert", self.mssdk.did_cert))
        report.dtoken_sign_ok = bool(getattr(device, "dtoken_sign", "") or "")
        report.ts_sign_ok = bool(getattr(device, "ts_sign", "") or "")
        return report


class AsyncEnrollment:
    """Async counterpart of :class:`Enrollment`."""

    def __init__(self, transport: Any, mssdk: AsyncMSSDKAPI | None = None) -> None:
        t = transport
        attrs = getattr(transport, "__dict__", {}) or {}
        if "transport" in attrs and getattr(transport, "transport", None) is not None:
            t = transport.transport
        elif "_transport" in attrs and getattr(transport, "_transport", None) is not None:
            t = transport._transport
        self._t = t
        self.mssdk = mssdk or AsyncMSSDKAPI(t)

    async def run(
        self,
        *,
        include_dc: bool = True,
        include_did_cert: bool = False,
    ) -> EnrollmentReport:
        """Execute the cold-start chain once asynchronously and report per-step status."""
        device = self._t.device
        is_ios = _is_ios_device(device)
        report = EnrollmentReport(
            device_id=str(getattr(device, "device_id", "") or ""),
            install_id=str(getattr(device, "install_id", "") or ""),
            platform="ios" if is_ios else "android",
            mssdk_supported=not is_ios,
        )

        async def step(name: str, fn) -> Any:
            try:
                resp = await fn()
                ok = _ok(resp)
                report.steps[name] = "ok" if ok else "failed"
                if not ok:
                    detail = _step_failure_detail(resp)
                    if detail:
                        report.diagnostics[name] = detail
                return resp
            except Exception as exc:
                report.steps[name] = _format_step_error(exc)
                return None

        if is_ios:
            report.diagnostics["mssdk"] = IOS_MSSDK_UNSUPPORTED_REASON
            for name in ("get_seed", "dyn_task", "dyn_report", "get_token", "ri_report"):
                report.steps[name] = IOS_MSSDK_SKIP_STATUS
            if include_dc:
                for name in ("get_dctoken", "dc_at"):
                    report.steps[name] = IOS_MSSDK_SKIP_STATUS
        elif _is_android_48_device(device):
            report.dyn_ok = _ok(await step("dyn_task", self.mssdk.dyn_task))
            seed_resp = await step("get_seed", self.mssdk.get_seed)
            if isinstance(seed_resp, dict) and seed_resp.get("status_code") == 13:
                await asyncio.sleep(0.8)
                seed_resp = await step("get_seed", self.mssdk.get_seed)
            report.seed_ok = _ok(seed_resp)
            report.ri_report_ok = _ok(await step("ri_report", self.mssdk.ri_report))
            report.token_ok = _ok(await step("get_token", self.mssdk.get_token))
            if include_dc:
                report.dctoken_ok = _ok(await step("get_dctoken", self.mssdk.get_dctoken))
                report.dc_at_ok = _ok(await step("dc_at", self.mssdk.dc_at))
        else:
            report.seed_ok = _ok(await step("get_seed", self.mssdk.get_seed))
            dyn_task = await step("dyn_task", self.mssdk.dyn_task)
            dyn_report = await step("dyn_report", self.mssdk.dyn_report)
            report.dyn_ok = _ok(dyn_task) or _ok(dyn_report)
            report.token_ok = _ok(await step("get_token", self.mssdk.get_token))
            report.ri_report_ok = _ok(await step("ri_report", self.mssdk.ri_report))
            if include_dc:
                report.dctoken_ok = _ok(await step("get_dctoken", self.mssdk.get_dctoken))
                report.dc_at_ok = _ok(await step("dc_at", self.mssdk.dc_at))
        if include_did_cert:
            report.did_cert_ok = _ok(await step("did_cert", self.mssdk.did_cert))
        report.dtoken_sign_ok = bool(getattr(device, "dtoken_sign", "") or "")
        report.ts_sign_ok = bool(getattr(device, "ts_sign", "") or "")
        return report
