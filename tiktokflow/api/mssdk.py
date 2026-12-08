"""MSSDK security lifecycle endpoints (get_seed, get_token, ri_report, common_setting, did_cert)."""
from __future__ import annotations

import json as _json
from typing import Any

from ..core.region import resolve_domain_selection

DEFAULT_MSSDK_BASE = "https://mssdk16-normal-useast1a.tiktokv.com"


def _resolve_mssdk_base(device: Any) -> str:
    dom = getattr(device, "domain_selection", None)
    if dom is not None:
        mssdk_url = getattr(dom, "mssdk", "") if not isinstance(dom, dict) else dom.get("mssdk", "")
        if mssdk_url:
            return str(mssdk_url).rstrip("/")
    store_idc = getattr(device, "store_idc", "") or ""
    if store_idc:
        selected = resolve_domain_selection(store_idc).get("mssdk")
        if selected:
            return selected.rstrip("/")
    return DEFAULT_MSSDK_BASE


def _resolve_normal_base(device: Any) -> str:
    dom = getattr(device, "domain_selection", None)
    if dom is not None:
        normal_url = getattr(dom, "normal", "") if not isinstance(dom, dict) else dom.get("normal", "")
        if normal_url:
            return str(normal_url).rstrip("/")
    store_idc = getattr(device, "store_idc", "") or ""
    if store_idc:
        selected = resolve_domain_selection(store_idc).get("normal")
        if selected:
            return selected.rstrip("/")
    return ""


def _build_url(base: str, path: str) -> str:
    return f"{base.rstrip('/')}{path}" if base else path


def _body_kwargs(payload: bytes | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(payload, (bytes, bytearray)):
        return {
            "content": bytes(payload),
            "headers": {"Content-Type": "application/octet-stream"},
        }
    if isinstance(payload, dict):
        return {
            "content": _json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            "headers": {"Content-Type": "application/json"},
        }
    return {"content": b""}


def _extract_payload(resp: Any) -> dict[str, Any]:
    if not isinstance(resp, dict):
        return {}
    inner = resp.get("data")
    if isinstance(inner, dict):
        return {**resp, **inner}
    return resp


def _apply_seed_response(device: Any, resp: Any) -> None:
    data = _extract_payload(resp)
    seed = data.get("dynamic_seed") or data.get("seed") or ""
    dyn_ver = data.get("dynamic_version") or data.get("version")
    mssdk = getattr(device, "mssdk", None)
    if mssdk is not None and seed:
        if isinstance(mssdk, dict):
            mssdk["dynamic_seed"] = str(seed)
            if isinstance(dyn_ver, int):
                mssdk["dynamic_version"] = dyn_ver
        else:
            mssdk.dynamic_seed = str(seed)
            if isinstance(dyn_ver, int):
                mssdk.dynamic_version = dyn_ver
    if seed and hasattr(device, "mssdk_seed"):
        device.mssdk_seed = str(seed)


def _apply_token_response(device: Any, resp: Any) -> None:
    data = _extract_payload(resp)
    tok = data.get("token") or data.get("sdk_token") or data.get("f16_token") or ""
    f16 = data.get("f16_token") or tok
    mssdk = getattr(device, "mssdk", None)
    if mssdk is not None and (tok or f16):
        if isinstance(mssdk, dict):
            if tok:
                mssdk["token"] = str(tok)
            if f16 and (data.get("f16_token") or not mssdk.get("f16_token")):
                mssdk["f16_token"] = str(f16)
        else:
            if tok:
                mssdk.token = str(tok)
            if f16 and (data.get("f16_token") or not getattr(mssdk, "f16_token", "")):
                mssdk.f16_token = str(f16)


def _is_report_ok(resp: Any) -> bool:
    if not isinstance(resp, dict) or resp.get("_empty"):
        return False
    code = resp.get("status_code")
    if code is not None and code != 0:
        return False
    err_no = resp.get("err_no")
    if err_no is not None and err_no != 0:
        return False
    return True


def _bump_setting(device: Any) -> None:
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_setting"):
        rec.bump_setting()


def _bump_report(device: Any, resp: Any) -> None:
    ok = _is_report_ok(resp)
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_report"):
        rec.bump_report(ok)
    data = _extract_payload(resp)
    ms_tok = data.get("ms_token") or data.get("msToken") or ""
    if ms_tok and hasattr(device, "msToken"):
        device.msToken = str(ms_tok)


def _bump_action(device: Any) -> None:
    rec = getattr(device, "record", None)
    if rec is not None and hasattr(rec, "bump_action"):
        rec.bump_action()


def _state_snapshot(device: Any) -> dict[str, Any]:
    mssdk = getattr(device, "mssdk", None)
    rec = getattr(device, "record", None)
    return {
        "mssdk": mssdk.to_dict() if hasattr(mssdk, "to_dict") else (dict(mssdk) if isinstance(mssdk, dict) else {}),
        "record": rec.to_dict() if hasattr(rec, "to_dict") else (dict(rec) if isinstance(rec, dict) else {}),
    }


class MSSDKAPI:
    """Synchronous MSSDK lifecycle client (OS-agnostic)."""

    def __init__(self, transport: Any):
        self._t = transport

    def get_seed(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/get_seed — fetch dynamic MSSDK seed and bump setting_count."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/ms/get_seed"), **_body_kwargs(payload))
        _apply_seed_response(device, resp)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def get_token(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /sdi/get_token — fetch SDI SDK token and update device.mssdk."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/sdi/get_token"), **_body_kwargs(payload))
        _apply_token_response(device, resp)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def ri_report(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ri/report — submit device telemetry report and update report counters."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/ri/report"), **_body_kwargs(payload))
        _bump_report(device, resp)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def common_setting(self, *, base_url: str | None = None) -> dict[str, Any]:
        """POST /ms/common_setting — fetch MSSDK remote settings."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/ms/common_setting"), content=b"")
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def did_cert(self, *, base_url: str | None = None) -> dict[str, Any]:
        """GET /xdevice/boot/ — fetch iOS xdevice-boot DID certificate."""
        device = self._t.device
        base = base_url if base_url is not None else _resolve_normal_base(device)
        resp = self._t.get(_build_url(base, "/xdevice/boot/"))
        _bump_action(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def bootstrap(self, *, include_did_cert: bool = False) -> dict[str, Any]:
        """Run full MSSDK startup sequence: get_seed -> get_token -> ri_report."""
        device = self._t.device
        seed = self.get_seed()
        token = self.get_token()
        report = self.ri_report()
        result: dict[str, Any] = {
            "seed": seed,
            "token": token,
            "report": report,
            **_state_snapshot(device),
        }
        if include_did_cert:
            result["did_cert"] = self.did_cert()
            result["record"] = _state_snapshot(device)["record"]
        return result


class AsyncMSSDKAPI:
    """Async MSSDK lifecycle client (OS-agnostic)."""

    def __init__(self, transport: Any):
        self._t = transport

    async def get_seed(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/get_seed — fetch dynamic MSSDK seed and bump setting_count."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/ms/get_seed"), **_body_kwargs(payload))
        _apply_seed_response(device, resp)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def get_token(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /sdi/get_token — fetch SDI SDK token and update device.mssdk."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/sdi/get_token"), **_body_kwargs(payload))
        _apply_token_response(device, resp)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def ri_report(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ri/report — submit device telemetry report and update report counters."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/ri/report"), **_body_kwargs(payload))
        _bump_report(device, resp)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def common_setting(self, *, base_url: str | None = None) -> dict[str, Any]:
        """POST /ms/common_setting — fetch MSSDK remote settings."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/ms/common_setting"), content=b"")
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def did_cert(self, *, base_url: str | None = None) -> dict[str, Any]:
        """GET /xdevice/boot/ — fetch iOS xdevice-boot DID certificate."""
        device = self._t.device
        base = base_url if base_url is not None else _resolve_normal_base(device)
        resp = await self._t.get(_build_url(base, "/xdevice/boot/"))
        _bump_action(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def bootstrap(self, *, include_did_cert: bool = False) -> dict[str, Any]:
        """Run full async MSSDK startup sequence: get_seed -> get_token -> ri_report."""
        device = self._t.device
        seed = await self.get_seed()
        token = await self.get_token()
        report = await self.ri_report()
        result: dict[str, Any] = {
            "seed": seed,
            "token": token,
            "report": report,
            **_state_snapshot(device),
        }
        if include_did_cert:
            result["did_cert"] = await self.did_cert()
            result["record"] = _state_snapshot(device)["record"]
        return result
