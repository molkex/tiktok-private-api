"""MSSDK security lifecycle endpoints.

Cold-start order captured from the real app (frida startup capture):

    ms/get_seed -> ms/dyn/task -> ms/dyn/report -> ri/report
    (iOS also needs ms/get_token -> dc/get_dctoken -> dc_at)
    and optionally xdevice/boot/ (did_cert)

Endpoints: get_seed, get_token, dyn_task, dyn_report, ri_report,
common_setting, get_dctoken, dc_at, did_cert.
"""
from __future__ import annotations

import json as _json
from typing import Any

from ..core.region import resolve_domain_selection

DEFAULT_MSSDK_BASE = "https://mssdk16-normal-useast1a.tiktokv.com"
MSSDK_VERSION = "v05.02.09-alpha.3-ov-android"
MSSDK_VERSION_CODE = "84019488"
MSSDK_LC_ID = "2142840551"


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


def _payload_bytes(payload: bytes | dict[str, Any] | None) -> bytes:
    """Encode an MSSDK body: raw bytes stay raw, dicts become compact JSON."""
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    if isinstance(payload, dict):
        return _json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return b""


def _mssdk_params(device: Any) -> dict[str, str]:
    """Query params the real app sends on every mssdk/ri call (captured)."""
    return {
        "lc_id": MSSDK_LC_ID,
        "platform": "android",
        "device_platform": "android",
        "sdk_ver": MSSDK_VERSION,
        "sdk_ver_code": MSSDK_VERSION_CODE,
        "app_ver": str(getattr(device, "app_version", "") or ""),
        "version_code": str(getattr(device, "manifest_version_code", "") or ""),
        "aid": "1233",
        "sdkid": "",
        "subaid": "",
        "iid": str(getattr(device, "iid", "") or ""),
        "did": str(getattr(device, "device_id", "") or ""),
        "bd_did": "",
        "client_type": "inhouse",
        "region_type": "ov",
        "mode": "2",
    }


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


def _apply_dc_response(device: Any, resp: Any) -> None:
    """Store dctoken / dc_at from a DC response on the device mssdk state."""
    data = _extract_payload(resp)
    values = {
        "dctoken": data.get("dctoken") or data.get("dc_token") or "",
        "dc_at": data.get("dc_at") or data.get("dcat") or "",
    }
    mssdk = getattr(device, "mssdk", None)
    if mssdk is None:
        return
    for field_name, value in values.items():
        if not value:
            continue
        if isinstance(mssdk, dict):
            mssdk[field_name] = str(value)
        else:
            setattr(mssdk, field_name, str(value))


def _is_report_ok(resp: Any) -> bool:
    status = getattr(resp, "status_code", None)
    if isinstance(status, int):
        return 200 <= status < 300
    if isinstance(resp, (bytes, bytearray)):
        return bool(resp)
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
        resp = self._t.post(_build_url(base, "/ms/get_seed"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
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
        resp = self._t.post(_build_url(base, "/sdi/get_token"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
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
        resp = self._t.post(_build_url(base, "/ri/report"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        _bump_report(device, resp)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def dyn_task(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/dyn/task — MSSDK dynamic task exchange (2nd cold-start call)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/ms/dyn/task"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def dyn_report(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/dyn/report — MSSDK dynamic report (3rd cold-start call)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/ms/dyn/report"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def get_dctoken(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /dc/get_dctoken — device DC token (feeds the Argus f-fields)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/dc/get_dctoken"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        _apply_dc_response(device, resp)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def dc_at(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /dc_at — device attestation token (feeds the Argus f-fields)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/dc_at"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        _apply_dc_response(device, resp)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def common_setting(self, *, base_url: str | None = None) -> dict[str, Any]:
        """POST /ms/common_setting — fetch MSSDK remote settings."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = self._t.post(_build_url(base, "/ms/common_setting"), params=_mssdk_params(device), content=b"", bare=True, raw=True)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def did_cert(self, *, base_url: str | None = None) -> dict[str, Any]:
        """GET /xdevice/boot/ — fetch iOS xdevice-boot DID certificate."""
        device = self._t.device
        base = base_url if base_url is not None else _resolve_normal_base(device)
        resp = self._t.get(_build_url(base, "/xdevice/boot/"), params=_mssdk_params(device), bare=True, raw=True)
        _bump_action(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    def bootstrap(
        self, *, include_did_cert: bool = False, include_dc: bool = False,
    ) -> dict[str, Any]:
        """Run the MSSDK cold-start sequence in the captured app order.

        get_seed -> dyn_task -> dyn_report -> get_token -> ri_report,
        optionally followed by get_dctoken -> dc_at (include_dc) and
        xdevice/boot/ (include_did_cert). Order matters: the real app sends
        the dyn pair right after the seed and only then reports.
        """
        device = self._t.device
        seed = self.get_seed()
        dyn_task = self.dyn_task()
        dyn_report = self.dyn_report()
        token = self.get_token()
        report = self.ri_report()
        result: dict[str, Any] = {
            "seed": seed,
            "dyn_task": dyn_task,
            "dyn_report": dyn_report,
            "token": token,
            "report": report,
            **_state_snapshot(device),
        }
        if include_dc:
            result["dctoken"] = self.get_dctoken()
            result["dc_at"] = self.dc_at()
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
        resp = await self._t.post(_build_url(base, "/ms/get_seed"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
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
        resp = await self._t.post(_build_url(base, "/sdi/get_token"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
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
        resp = await self._t.post(_build_url(base, "/ri/report"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        _bump_report(device, resp)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def dyn_task(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/dyn/task — MSSDK dynamic task exchange (2nd cold-start call)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/ms/dyn/task"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def dyn_report(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /ms/dyn/report — MSSDK dynamic report (3rd cold-start call)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/ms/dyn/report"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def get_dctoken(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /dc/get_dctoken — device DC token (feeds the Argus f-fields)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/dc/get_dctoken"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        _apply_dc_response(device, resp)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def dc_at(
        self,
        payload: bytes | dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """POST /dc_at — device attestation token (feeds the Argus f-fields)."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/dc_at"), params=_mssdk_params(device), content=_payload_bytes(payload), bare=True, raw=True)
        _apply_dc_response(device, resp)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def common_setting(self, *, base_url: str | None = None) -> dict[str, Any]:
        """POST /ms/common_setting — fetch MSSDK remote settings."""
        device = self._t.device
        base = base_url or _resolve_mssdk_base(device)
        resp = await self._t.post(_build_url(base, "/ms/common_setting"), params=_mssdk_params(device), content=b"", bare=True, raw=True)
        _bump_setting(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def did_cert(self, *, base_url: str | None = None) -> dict[str, Any]:
        """GET /xdevice/boot/ — fetch iOS xdevice-boot DID certificate."""
        device = self._t.device
        base = base_url if base_url is not None else _resolve_normal_base(device)
        resp = await self._t.get(_build_url(base, "/xdevice/boot/"), params=_mssdk_params(device), bare=True, raw=True)
        _bump_action(device)
        return resp if isinstance(resp, dict) else {"raw": resp}

    async def bootstrap(
        self, *, include_did_cert: bool = False, include_dc: bool = False,
    ) -> dict[str, Any]:
        """Run the async MSSDK cold-start sequence in the captured app order.

        get_seed -> dyn_task -> dyn_report -> get_token -> ri_report,
        then optionally get_dctoken -> dc_at and xdevice/boot/.
        """
        device = self._t.device
        seed = await self.get_seed()
        dyn_task = await self.dyn_task()
        dyn_report = await self.dyn_report()
        token = await self.get_token()
        report = await self.ri_report()
        result: dict[str, Any] = {
            "seed": seed,
            "dyn_task": dyn_task,
            "dyn_report": dyn_report,
            "token": token,
            "report": report,
            **_state_snapshot(device),
        }
        if include_dc:
            result["dctoken"] = await self.get_dctoken()
            result["dc_at"] = await self.dc_at()
        if include_did_cert:
            result["did_cert"] = await self.did_cert()
            result["record"] = _state_snapshot(device)["record"]
        return result
