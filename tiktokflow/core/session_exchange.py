"""Import/export of TikTok sessions across storage formats (zero-device restart).

Supported formats
-----------------
``json``            Flat device JSON (``IOSDevice.to_dict()`` / ``Device.to_dict()``).
``bundle``          Canonical platform-agnostic ``tiktokflow.session/1`` JSON
                    (``SessionBundle.to_dict()``, lossless incl. MSSDK/record/guard).
``env``             ``KEY=VALUE`` env file (``TIKTOK_IOS_*`` / ``TIKTOK_ANDROID_*``,
                    legacy ``TIKTOK_*``/``TK_*`` aliases written for Android and
                    synced for iOS so existing loaders keep working).
``account-export``  ``lc-account-export/1`` iOS account export document
                    (defaults/user/identity/export/session/keychain).
``store``           Multi-account JSON ``{account_id: bundle_dict}``
                    (same layout as ``JsonAccountStore``).
``cookies``         Raw Cookie header only (explicitly partial: no guard/token).

All file writers use atomic replace and ``0600`` permissions. Public helpers never
print secret values; :func:`session_summary` returns a redacted structural view.
"""
from __future__ import annotations

import base64
import json
import os
import plistlib
import re
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .session import SESSION_SCHEMA, SessionBundle, _parse_cookie_header, unwrap_ts_sign

SESSION_FORMATS: tuple[str, ...] = (
    "json",
    "bundle",
    "env",
    "account-export",
    "store",
    "cookies",
)

ACCOUNT_EXPORT_FORMAT = "lc-account-export/1"

# ---------------------------------------------------------------------------
# Env format
# ---------------------------------------------------------------------------

_ENV_SCALARS: tuple[tuple[str, str], ...] = (
    ("region", "REGION"),
    ("store_country_code", "STORE_COUNTRY_CODE"),
    ("store_idc", "STORE_IDC"),
    ("store_country_sign", "STORE_COUNTRY_SIGN"),
    ("app_version", "APP_VERSION"),
    ("build_number", "BUILD_NUMBER"),
    ("device_type", "DEVICE_TYPE"),
    ("os_version", "OS_VERSION"),
    ("os_api", "OS_API"),
    ("resolution", "RESOLUTION"),
    ("language", "LANGUAGE"),
    ("locale", "LOCALE"),
    ("content_language", "CONTENT_LANGUAGE"),
    ("tz_name", "TZ_NAME"),
    ("timezone_offset", "TZ_OFFSET"),
    ("carrier", "CARRIER"),
    ("carrier_region", "CARRIER_REGION"),
    ("mcc_mnc", "MCC_MNC"),
    ("sys_region", "SYS_REGION"),
    ("op_region", "OP_REGION"),
    ("residence", "RESIDENCE"),
    ("current_region", "CURRENT_REGION"),
    ("pns_region", "PNS_REGION"),
    ("openudid", "OPENUDID"),
    ("cdid", "CDID"),
    ("idfv", "IDFV"),
    ("clientudid", "CLIENTUDID"),
    ("idfa", "IDFA"),
    ("user_agent", "USER_AGENT"),
    ("version_code", "VERSION_CODE"),
    ("manifest_version_code", "MANIFEST_VERSION_CODE"),
    ("channel", "CHANNEL"),
    ("device_brand", "DEVICE_BRAND"),
    ("user_id", "USER_ID"),
    ("opti_ut", "OPTI_UT"),
    ("bd_client_key", "BD_CLIENT_KEY"),
    ("build_id", "BUILD_ID"),
    ("rom", "ROM"),
    ("rom_version", "ROM_VERSION"),
    ("cpu_abi", "CPU_ABI"),
    ("cpu_abilist", "CPU_ABILIST"),
    ("soc", "SOC"),
    ("google_aid", "GOOGLE_AID"),
    ("mssdk_seed", "MSSDK_SEED"),
)
_ENV_JSON: tuple[tuple[str, str], ...] = (
    ("mssdk", "MSSDK_JSON"),
    ("record", "RECORD_JSON"),
    ("domain_selection", "DOMAIN_SELECTION_JSON"),
    ("hardware_info", "HARDWARE_JSON"),
    ("system_info", "SYSTEM_JSON"),
    ("network_info", "NETWORK_JSON"),
    ("extra_info", "EXTRA_INFO_JSON"),
    ("device_state", "DEVICE_STATE_JSON"),
)

_ENV_LINE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# Aliases synced in-place (only if the key already exists in the env file) so a
# stale legacy value can never shadow a freshly saved one on load.
_IOS_SYNC_ALIASES: tuple[tuple[str, str], ...] = (
    ("TIKTOK_IOS_GUARD_XTT_TOKEN", "token"),
    ("TIKTOK_IOS_GUARD_TICKET", "token"),
    ("kTTAccountTokenGuardXTTToken", "token"),
    ("kTTAccountTokenGuardTicket", "token"),
    ("TIKTOK_IOS_GUARD_TS_SIGN", "ts_sign"),
    ("kTTAccountTokenGuardTsSign", "ts_sign"),
    ("kTTAccountTokenGuardTSSign", "ts_sign"),
    ("TIKTOK_IOS_GUARD_PRIV_D", "guard_priv_d"),
    ("TIKTOK_IOS_REE_PRIV_D", "guard_priv_d"),
    ("kTTAccountTokenGuardPrivD", "guard_priv_d"),
    ("TIKTOK_IOS_SAFEMODE_CACHE_DEVICE_ID", "device_id"),
    ("TIKTOK_IOS_DEVICE_ID", "device_id"),
    ("TK_IOS_DEVICE_ID", "device_id"),
    ("TIKTOK_IOS_INSTALL_ID", "install_id"),
    ("TK_IOS_INSTALL_ID", "install_id"),
    ("TIKTOK_IOS_SESSIONID", "sessionid"),
    ("TIKTOK_IOS_SESSIONID_SS", "sessionid"),
    ("TIKTOK_IOS_SID_TT", "sid_tt"),
    ("TIKTOK_IOS_SID_GUARD", "sid_guard"),
    ("TIKTOK_IOS_UID_TT", "uid_tt"),
    ("TIKTOK_IOS_ODIN_TT", "odin_tt"),
    ("TIKTOK_IOS_TTREQ", "ttreq"),
    ("TIKTOK_IOS_CMPL_TOKEN", "cmpl_token"),
    ("TIKTOK_IOS_MSTOKEN", "msToken"),
    ("TIKTOK_IOS_BUYER_TOKEN", "BUYER_TOKEN"),
    ("TIKTOK_IOS_PASSPORT_CSRF_TOKEN", "passport_csrf_token"),
    ("TIKTOK_IOS_PASSPORT_CSRF_TOKEN_DEFAULT", "passport_csrf_token_default"),
    ("TIKTOK_IOS_SESSION_TLB_TAG", "tt_session_tlb_tag"),
    ("TIKTOK_IOS_STORE_IDC", "store-idc"),
)


def parse_env_text(text: str) -> dict[str, str]:
    """Parse ``KEY=VALUE`` lines (quotes around the whole value stripped)."""
    secrets: dict[str, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        secrets[key] = value
    return secrets


def _read_env_file(path: str | Path) -> dict[str, str]:
    p = Path(path).expanduser()
    try:
        return parse_env_text(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _json_loads_or_none(raw: Any) -> Any:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _env_first(secrets: Mapping[str, str], *keys: str) -> str:
    for key in keys:
        val = secrets.get(key)
        if val:
            return str(val)
    return ""


def _env_platform(secrets: Mapping[str, str], platform: str | None) -> str:
    if platform:
        plat = platform.lower()
        if plat in ("iphone",):
            plat = "ios"
        if plat in ("ios", "android"):
            return plat
    ios_keys = [k for k, v in secrets.items() if v and k.startswith("TIKTOK_IOS_")]
    android_keys = [k for k, v in secrets.items() if v and k.startswith("TIKTOK_ANDROID_")]
    if ios_keys:
        return "ios"
    if android_keys:
        return "android"
    return "ios" if _env_first(secrets, "TIKTOK_IOS_COOKIE_STRING", "TIKTOK_IOS_SESSIONID") else "android"


def env_to_bundle(secrets: Mapping[str, str], *, platform: str | None = None) -> SessionBundle:
    """Build a lossless SessionBundle from parsed env keys for one platform."""
    plat = _env_platform(secrets, platform)
    payload: dict[str, Any] = {"platform": plat}
    if plat == "ios":
        prefix = "TIKTOK_IOS_"
        cookie = _env_first(secrets, prefix + "COOKIE_STRING", "TIKTOK_COOKIE_STRING")
        if not cookie and secrets.get(prefix + "SESSIONID"):
            pairs = {
                "sessionid": secrets.get(prefix + "SESSIONID"),
                "sessionid_ss": secrets.get(prefix + "SESSIONID_SS"),
                "sid_tt": secrets.get(prefix + "SID_TT"),
                "sid_guard": secrets.get(prefix + "SID_GUARD"),
                "uid_tt": secrets.get(prefix + "UID_TT"),
                "odin_tt": secrets.get(prefix + "ODIN_TT"),
                "install_id": secrets.get(prefix + "INSTALL_ID"),
                "store-idc": secrets.get(prefix + "STORE_IDC"),
                "ttreq": secrets.get(prefix + "TTREQ"),
                "cmpl_token": secrets.get(prefix + "CMPL_TOKEN"),
                "msToken": secrets.get(prefix + "MSTOKEN"),
                "BUYER_TOKEN": secrets.get(prefix + "BUYER_TOKEN"),
                "passport_csrf_token": secrets.get(prefix + "PASSPORT_CSRF_TOKEN"),
                "passport_csrf_token_default": secrets.get(prefix + "PASSPORT_CSRF_TOKEN_DEFAULT"),
                "tt_session_tlb_tag": secrets.get(prefix + "SESSION_TLB_TAG"),
            }
            cookie = "; ".join(f"{k}={v}" for k, v in pairs.items() if v)
        payload.update({
            "raw_cookie_header": cookie,
            "cookies": cookie,
            "device_id": _env_first(
                secrets, prefix + "SAFEMODE_CACHE_DEVICE_ID", prefix + "DEVICE_ID", "TK_IOS_DEVICE_ID",
            ),
            "install_id": _env_first(secrets, prefix + "INSTALL_ID", "TK_IOS_INSTALL_ID"),
            "token": _env_first(
                secrets,
                prefix + "GUARD_XTT_TOKEN",
                prefix + "GUARD_TICKET",
                "kTTAccountTokenGuardXTTToken",
                "kTTAccountTokenGuardTicket",
                prefix + "X_TT_TOKEN",
                "TIKTOK_X_TT_TOKEN" if not _env_first(secrets, prefix + "COOKIE_STRING", prefix + "SESSIONID") else "",
            ),
            "ts_sign": _env_first(
                secrets,
                prefix + "GUARD_TS_SIGN",
                "kTTAccountTokenGuardTsSign",
                "kTTAccountTokenGuardTSSign",
                prefix + "TS_SIGN",
                "TIKTOK_TS_SIGN" if not _env_first(secrets, prefix + "COOKIE_STRING", prefix + "SESSIONID") else "",
            ),
            "device_token": _env_first(secrets, prefix + "DEVICE_TOKEN", "TIKTOK_DEVICE_TOKEN" if not _env_first(secrets, prefix + "COOKIE_STRING", prefix + "SESSIONID") else ""),
            "dtoken_sign": _env_first(secrets, prefix + "DTOKEN_SIGN", "TIKTOK_DTOKEN_SIGN" if not _env_first(secrets, prefix + "COOKIE_STRING", prefix + "SESSIONID") else ""),
            "guard_priv_d": _env_first(
                secrets,
                prefix + "BDTG_PRIV_D",
                prefix + "REE_PRIV_D",
                prefix + "GUARD_PRIV_D",
                "kTTAccountTokenGuardPrivD",
            ),
        })
    else:
        prefix = "TIKTOK_ANDROID_"
        cookie = _env_first(secrets, prefix + "COOKIE_STRING", "TIKTOK_COOKIE_STRING")
        payload.update({
            "raw_cookie_header": cookie,
            "cookies": cookie,
            "device_id": _env_first(secrets, prefix + "DEVICE_ID", "TK_DEVICE_ID", "TK_IOS_DEVICE_ID"),
            "install_id": _env_first(secrets, prefix + "INSTALL_ID", "TK_INSTALL_ID"),
            "token": _env_first(secrets, prefix + "X_TT_TOKEN", "TIKTOK_X_TT_TOKEN"),
            "ts_sign": _env_first(secrets, prefix + "TS_SIGN", "TIKTOK_TS_SIGN"),
            "device_token": _env_first(secrets, prefix + "DEVICE_TOKEN", "TIKTOK_DEVICE_TOKEN"),
            "dtoken_sign": _env_first(secrets, prefix + "DTOKEN_SIGN", "TIKTOK_DTOKEN_SIGN"),
            "guard_priv_d": _env_first(secrets, prefix + "ECDSA_PRIVATE_KEY", "TIKTOK_ECDSA_PRIVATE_KEY"),
            "opti_ut": _env_first(secrets, prefix + "OPTI_UT", "TIKTOK_OPTI_UT"),
            "bd_client_key": _env_first(secrets, prefix + "BD_CLIENT_KEY", "TIKTOK_BD_CLIENT_KEY"),
        })

    for field_name, suffix in _ENV_SCALARS:
        value = secrets.get(prefix + suffix)
        if field_name in payload and payload[field_name]:
            continue
        if value not in (None, ""):
            payload[field_name] = value
    if secrets.get(prefix + "DPI"):
        payload["dpi"] = secrets.get(prefix + "DPI")
    if secrets.get(prefix + "LAST_INSTALL_TIME"):
        payload["last_install_time"] = secrets.get(prefix + "LAST_INSTALL_TIME")
    for field_name, suffix in _ENV_JSON:
        parsed = _json_loads_or_none(secrets.get(prefix + suffix))
        if isinstance(parsed, dict):
            payload[field_name] = parsed
    dyn_raw = secrets.get(prefix + "DYN_VERSION")
    if dyn_raw not in (None, ""):
        try:
            dyn = int(dyn_raw)
        except (TypeError, ValueError):
            dyn = None
        if dyn is not None:
            mssdk = dict(payload.get("mssdk") or {})
            if mssdk.get("dyn_version") in (None, ""):
                mssdk["dyn_version"] = dyn
            payload["mssdk"] = mssdk
    bundle = SessionBundle.from_dict(payload)
    bundle.platform = plat
    return bundle


def _env_updates(bundle: SessionBundle, plat: str) -> dict[str, str]:
    """Return ordered ``KEY -> value`` pairs for one platform (primary + legacy)."""
    prefix = "TIKTOK_IOS_" if plat == "ios" else "TIKTOK_ANDROID_"
    cookie = bundle.raw_cookie_header or bundle.cookie_header()
    updates: dict[str, str] = {}
    updates[prefix + "COOKIE_STRING"] = cookie
    updates[prefix + "X_TT_TOKEN"] = bundle.token
    if plat == "ios":
        updates[prefix + "GUARD_XTT_TOKEN"] = bundle.token
    updates[prefix + "TS_SIGN"] = bundle.ts_sign
    if plat == "ios":
        updates[prefix + "GUARD_TS_SIGN"] = bundle.ts_sign
    updates[prefix + "DEVICE_TOKEN"] = bundle.device_token
    updates[prefix + "DTOKEN_SIGN"] = bundle.dtoken_sign
    if plat == "ios":
        updates[prefix + "BDTG_PRIV_D"] = bundle.guard_priv_d
    else:
        updates[prefix + "ECDSA_PRIVATE_KEY"] = bundle.guard_priv_d
    updates[prefix + "DEVICE_ID"] = bundle.device_id
    updates[prefix + "INSTALL_ID"] = bundle.install_id
    updates[prefix + "DPI"] = str(bundle.dpi) if bundle.dpi else ""
    updates[prefix + "LAST_INSTALL_TIME"] = str(bundle.last_install_time) if bundle.last_install_time else ""
    dyn = (bundle.mssdk or {}).get("dyn_version") if isinstance(bundle.mssdk, Mapping) else None
    updates[prefix + "DYN_VERSION"] = "" if dyn is None else str(dyn)
    for field_name, suffix in _ENV_SCALARS:
        value = getattr(bundle, field_name, "")
        updates[prefix + suffix] = "" if value in (None, "") else str(value)
    for field_name, suffix in _ENV_JSON:
        value = getattr(bundle, field_name, None)
        updates[prefix + suffix] = "" if value in (None, {}, None) else json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

    if plat == "ios":
        updates["TK_IOS_DEVICE_ID"] = bundle.device_id
        updates["TK_IOS_INSTALL_ID"] = bundle.install_id
    else:
        # Legacy aliases read by older loaders / other tools.
        updates["TIKTOK_COOKIE_STRING"] = cookie
        updates["TIKTOK_X_TT_TOKEN"] = bundle.token
        updates["TIKTOK_TS_SIGN"] = bundle.ts_sign
        updates["TIKTOK_ECDSA_PRIVATE_KEY"] = bundle.guard_priv_d
        updates["TIKTOK_DEVICE_TOKEN"] = bundle.device_token
        updates["TIKTOK_DTOKEN_SIGN"] = bundle.dtoken_sign
        updates["TIKTOK_OPTI_UT"] = bundle.opti_ut
        updates["TIKTOK_BD_CLIENT_KEY"] = bundle.bd_client_key
        updates["TK_DEVICE_ID"] = bundle.device_id
        updates["TK_INSTALL_ID"] = bundle.install_id
    return updates


def _apply_env_updates(content: str, updates: Mapping[str, str]) -> str:
    for key, value in updates.items():
        safe_value = str(value).replace("\r", " ").replace("\n", " ")
        line = f"{key}={safe_value}"
        pattern = re.compile(rf"^[ \t]*(?:export[ \t]+)?{re.escape(key)}=.*$", re.MULTILINE)
        if pattern.search(content):
            content = pattern.sub(lambda _m, _line=line: _line, content)
        else:
            content = content.rstrip("\n") + f"\n{line}\n"
    return content if content.endswith("\n") else content + "\n"


def format_env(source: Any, *, platform: str | None = None) -> str:
    """Render a standalone env snippet (all keys for the platform, no file I/O)."""
    bundle = _coerce_bundle(source, platform=platform)
    plat = _normalize_platform(platform or bundle.platform or "ios")
    return "".join(f"{k}={v}\n" for k, v in _env_updates(bundle, plat).items())


def write_env(
    source: Any,
    path: str | Path = "~/.secrets.env",
    *,
    platform: str | None = None,
) -> Path:
    """Update ``path`` in-place with all session keys for the bundle's platform."""
    bundle = _coerce_bundle(source, platform=platform)
    plat = _normalize_platform(platform or bundle.platform or "ios")
    p = Path(path).expanduser()
    try:
        content = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        content = "# Global secrets — auto-managed\n# DO NOT commit this file to git\n\n"
    updates = _env_updates(bundle, plat)
    if plat == "ios":
        cookie_map = {
            "sessionid": bundle.cookies.get("sessionid") or bundle.session_id,
            "sessionid_ss": bundle.cookies.get("sessionid_ss") or bundle.session_id,
            "sid_tt": bundle.cookies.get("sid_tt") or bundle.sid_tt,
            "sid_guard": bundle.cookies.get("sid_guard") or bundle.sid_guard,
            "uid_tt": bundle.cookies.get("uid_tt") or bundle.uid_tt,
            "odin_tt": bundle.cookies.get("odin_tt") or bundle.odin_tt,
            "ttreq": bundle.cookies.get("ttreq") or bundle.ttreq,
            "cmpl_token": bundle.cookies.get("cmpl_token") or bundle.cmpl_token,
            "msToken": bundle.cookies.get("msToken") or bundle.ms_token,
            "BUYER_TOKEN": bundle.cookies.get("BUYER_TOKEN") or bundle.buyer_token,
            "passport_csrf_token": bundle.cookies.get("passport_csrf_token") or bundle.passport_csrf_token,
            "passport_csrf_token_default": bundle.cookies.get("passport_csrf_token_default") or bundle.passport_csrf_token_default,
            "tt_session_tlb_tag": bundle.cookies.get("tt_session_tlb_tag") or bundle.tt_session_tlb_tag,
            "store-idc": bundle.store_idc,
        }
        attr_by_field = {
            "token": bundle.token,
            "ts_sign": bundle.ts_sign,
            "guard_priv_d": bundle.guard_priv_d,
            "device_id": bundle.device_id,
            "install_id": bundle.install_id,
        }
        attr_by_field.update(cookie_map)
        for alias_key, field_name in _IOS_SYNC_ALIASES:
            if re.search(rf"^[ \t]*(?:export[ \t]+)?{re.escape(alias_key)}=", content, re.MULTILINE):
                updates[alias_key] = str(attr_by_field.get(field_name, ""))
    _write_private(p, _apply_env_updates(content, updates))
    return p


def env_to_bundle_for_device(
    device: Any,
    path: str | Path = "~/.secrets.env",
) -> SessionBundle | None:
    """Read env for ``device`` (iOS falls back to legacy keys when no iOS session)."""
    secrets = _read_env_file(path)
    if not secrets:
        return None
    is_ios = str(getattr(device, "device_platform", "")).lower() in ("iphone", "ios") or type(device).__name__ == "IOSDevice"
    plat = "ios" if is_ios else "android"
    has_ios_session = bool(_env_first(secrets, "TIKTOK_IOS_COOKIE_STRING", "TIKTOK_IOS_SESSIONID") or any(
        v and k.startswith("TIKTOK_IOS_") for k, v in secrets.items()
    ))
    if plat == "ios" and not has_ios_session:
        # Legacy fallback: a plain TIKTOK_* env file loaded into an IOSDevice.
        plat = "android"
    bundle = env_to_bundle(secrets, platform=plat)
    if not (bundle.cookies or bundle.device_id or bundle.install_id or bundle.token or bundle.raw_cookie_header):
        return None
    return bundle


def load_env_into_device(device: Any, path: str | Path = "~/.secrets.env") -> None:
    bundle = env_to_bundle_for_device(device, path)
    if bundle is not None:
        bundle.apply_to(device)


# ---------------------------------------------------------------------------
# Format detection / coercion
# ---------------------------------------------------------------------------


def _normalize_platform(platform: str | None) -> str:
    plat = str(platform or "").lower().strip()
    if plat in ("iphone", "ios"):
        return "ios"
    if plat in ("android",):
        return "android"
    return plat


def is_account_export(doc: Any) -> bool:
    if not isinstance(doc, Mapping):
        return False
    if doc.get("format") == ACCOUNT_EXPORT_FORMAT:
        return True
    exp = doc.get("export")
    if isinstance(exp, Mapping):
        if exp.get("format") == ACCOUNT_EXPORT_FORMAT:
            return True
        if "defaults" in exp and "session" in exp:
            return True
    return False


_BUNDLE_KEYS = frozenset({
    "schema", "device_id", "install_id", "cookies", "raw_cookie_header",
    "platform", "token", "ts_sign", "guard_priv_d",
})


def is_account_store(doc: Any) -> bool:
    """True for ``{account_id: bundle_dict}`` maps (JsonAccountStore layout)."""
    if not isinstance(doc, Mapping) or not doc:
        return False
    if is_account_export(doc):
        return False
    if any(k in doc for k in ("export", "defaults", "cookies", "device_id", "install_id", "schema", "identity")):
        return False
    return all(isinstance(v, Mapping) for v in doc.values())


def _coerce_bundle(source: Any, *, platform: str | None = None) -> SessionBundle:
    if isinstance(source, SessionBundle):
        return source
    if hasattr(source, "to_dict") and hasattr(source, "cookie_string"):
        return SessionBundle.from_device(source, platform=_normalize_platform(platform) if platform else "")
    if isinstance(source, Mapping):
        if is_account_export(source):
            return import_account_export(source)
        if is_account_store(source):
            raise ValueError("multi-account store payload: use import_accounts() / save_accounts()")
        bundle = SessionBundle.from_dict(dict(source))
        if platform and not bundle.platform:
            bundle.platform = _normalize_platform(platform)
        return bundle
    if isinstance(source, os.PathLike):
        return load_session(Path(source), platform=platform)
    if isinstance(source, str):
        candidate = source.strip()
        try:
            if candidate and "\n" not in candidate and Path(candidate).expanduser().is_file():
                return load_session(candidate, platform=platform)
        except OSError:
            pass
        return import_session(candidate, platform=platform)
    raise TypeError(f"Unsupported session source: {type(source).__name__}")


def detect_format(payload: Any) -> str:
    """Detect the session format of text/bytes/dict payloads."""
    if isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload).decode("utf-8", "replace")
    if isinstance(payload, Mapping):
        if is_account_export(payload):
            return "account-export"
        if is_account_store(payload):
            return "store"
        return "bundle" if payload.get("schema") == SESSION_SCHEMA else "json"
    text = str(payload or "").strip()
    if not text:
        return "cookies"
    if text[0] in "{[":
        try:
            return detect_format(json.loads(text))
        except ValueError:
            return "json"
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if lines and all(_ENV_LINE_RE.match(ln) for ln in lines) and (len(lines) > 1 or ";" not in text):
        return "env"
    if "=" in text and "\n" not in text:
        return "cookies"
    return "bundle"


# ---------------------------------------------------------------------------
# lc-account-export/1
# ---------------------------------------------------------------------------


def _decode_export_value(value: Any) -> Any:
    """Decode ``lc-account-export/1`` defaults entry (base64 binary plist list)."""
    if not isinstance(value, str):
        return value
    try:
        raw = base64.b64decode(value, validate=True)
    except Exception:
        return value
    if raw[:8] == b"bplist00":
        try:
            parsed = plistlib.loads(raw)
        except Exception:
            return value
        if isinstance(parsed, (list, tuple)) and len(parsed) == 1:
            return parsed[0]
        return parsed
    return value


def _encode_export_value(value: Any) -> str:
    return base64.b64encode(plistlib.dumps([value], fmt=plistlib.FMT_BINARY)).decode("ascii")


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace").strip("\x00").strip()
    return str(value).strip()


def _export_guard_priv(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    text = _as_text(value)
    if not text:
        return ""
    if len(text) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in text):
        return text.lower()
    try:
        return base64.b64decode(text, validate=True).hex()
    except Exception:
        return text


def import_account_export(doc: Mapping[str, Any]) -> SessionBundle:
    """Convert an ``lc-account-export/1`` document into a lossless SessionBundle."""
    if not isinstance(doc, Mapping):
        raise TypeError("account-export document must be a mapping")
    export = doc.get("export") if isinstance(doc.get("export"), Mapping) else {}
    defaults = export.get("defaults") if isinstance(export.get("defaults"), Mapping) else {}
    raw_values = defaults.get("values") if isinstance(defaults.get("values"), Mapping) else {}
    values = {str(k): _decode_export_value(v) for k, v in raw_values.items()}

    extra_info: dict[str, Any] = {}
    extra_raw = values.get("extra_info")
    if isinstance(extra_raw, Mapping):
        extra_info = dict(extra_raw)
    elif isinstance(extra_raw, str):
        parsed_extra = _json_loads_or_none(extra_raw)
        if isinstance(parsed_extra, dict):
            extra_info = parsed_extra
    device_state: dict[str, Any] = {}
    for key in list(extra_info.keys()):
        if str(key).startswith("_tf_"):
            device_state[str(key)[4:]] = extra_info.pop(key)

    blob = values.get("_tiktokflow_state")
    blob_data = _json_loads_or_none(blob) if isinstance(blob, str) else (blob if isinstance(blob, Mapping) else None)
    if isinstance(blob_data, Mapping):
        base = SessionBundle.from_dict(dict(blob_data))
        base.platform = str(base.platform or "ios")
        return base

    identity = doc.get("identity") if isinstance(doc.get("identity"), Mapping) else {}
    bytedance = export.get("bytedance") if isinstance(export.get("bytedance"), Mapping) else {}
    session = export.get("session") if isinstance(export.get("session"), Mapping) else {}
    key_cookies = session.get("key_cookies") if isinstance(session.get("key_cookies"), Mapping) else {}

    cookie_header = str(session.get("cookie_header") or "")
    cookies: dict[str, str] = {}
    entries = session.get("cookies")
    if isinstance(entries, list):
        for item in entries:
            if isinstance(item, Mapping) and item.get("name") not in (None, "") and item.get("value") is not None:
                cookies[str(item["name"])] = str(item["value"])
    for key, val in key_cookies.items():
        if val not in (None, ""):
            cookies.setdefault(str(key), str(val))
    if not cookie_header and cookies:
        cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items())

    # x-tt-token lives in the keychain item (service TTAExtensionToken).
    keychain_token = ""
    keychain = export.get("keychain")
    if isinstance(keychain, list):
        for item in keychain:
            if not isinstance(item, Mapping):
                continue
            account_name = str(item.get("account") or "").lower()
            service = str(item.get("service") or "")
            if account_name in ("x-tt-token", "xtt_token", "token") or service == "TTAExtensionToken":
                try:
                    decoded = base64.b64decode(str(item.get("value_b64") or "")).decode("utf-8", "replace")
                except Exception:
                    decoded = ""
                if decoded.strip():
                    keychain_token = decoded.strip()
                    break

    token = _as_text(values.get("kTTAccountTokenGuardXTTToken")) or keychain_token
    ts_sign = unwrap_ts_sign(values.get("kTTAccountTokenGuardTsSign"))
    guard_priv_d = _export_guard_priv(values.get("kBDTGCachedReePrivateKey"))

    extra_str = lambda *names: next(  # noqa: E731
        (str(extra_info[n]).strip() for n in names if extra_info.get(n) not in (None, "")), ""
    )
    device_id = str(
        identity.get("device_id")
        or bytedance.get("deviceID")
        or extra_info.get("device_id")
        or _as_text(values.get("safemode_cache_device_id"))
        or ""
    )
    install_id = str(
        identity.get("iid")
        or bytedance.get("installID")
        or extra_info.get("iid")
        or _as_text(values.get("safemode_cache_install_id"))
        or ""
    )
    region = str(
        doc.get("region")
        or _as_text(values.get("safemode_cache_region"))
        or extra_str("sys_region", "account_region")
        or ""
    ).upper()
    language = extra_str("language", "app_language") or _as_text(values.get("kTTInstallAppLaunguage"))
    payload: dict[str, Any] = {
        "platform": "ios",
        "device_id": device_id,
        "install_id": install_id,
        "cookies": cookies,
        "raw_cookie_header": cookie_header,
        "token": token,
        "ts_sign": ts_sign,
        "device_token": _as_text(values.get("kTTInstallDeviceDeviceToken")),
        "dtoken_sign": _as_text(values.get("kTTInstallDeviceDTokenSign")),
        "guard_priv_d": guard_priv_d,
        "user_id": str(doc.get("user_id") if doc.get("user_id") not in (None, "") else (doc.get("userID") or "")),
        "region": region,
        "store_country_code": extra_str("account_region") or region,
        "idfv": str(doc.get("idfv") or extra_info.get("idfv") or ""),
        "cdid": str(identity.get("cdid") or extra_info.get("cdid") or ""),
        "openudid": extra_str("openudid"),
        "sys_region": extra_str("sys_region"),
        "op_region": extra_str("op_region"),
        "residence": extra_str("residence"),
        "current_region": extra_str("current_region"),
        "content_language": extra_str("content_language"),
        "language": language,
        "locale": extra_str("locale"),
        "tz_name": extra_str("tz_name"),
        "timezone_offset": extra_str("tz_offset"),
        "device_type": extra_str("device_type"),
        "os_version": extra_str("os_version"),
        "os_api": extra_str("os_api"),
        "version_code": extra_str("version_code"),
        "app_version": extra_str("app_version") or _as_text(values.get("kTTInstallAppVersion")),
        "build_number": extra_str("build_number"),
        "channel": extra_str("channel") or _as_text(values.get("kTTInstallServiceChannel")),
        "carrier_region": extra_str("carrier_region"),
        "mcc_mnc": extra_str("mcc_mnc"),
        "idfa": extra_str("idfa"),
        "pns_region": _as_text(values.get("PNSRegionHeader")),
        "extra_info": extra_info,
        "device_state": device_state,
    }
    for key in ("screen_width",):
        if extra_info.get(key) not in (None, ""):
            payload.setdefault("extra_info", extra_info)[key] = extra_info[key]
    bundle = SessionBundle.from_dict(payload)
    bundle.platform = "ios"
    return bundle


def export_account_export(source: Any, *, account: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Export a session as an ``lc-account-export/1``-compatible document."""
    bundle = _coerce_bundle(source, platform="ios")
    meta = dict(account or {})
    values: dict[str, str] = {}

    def put(key: str, value: Any) -> None:
        values[key] = _encode_export_value(value)

    token = bundle.token
    if token:
        put("kTTAccountTokenGuardXTTToken", token)
    if bundle.ts_sign:
        put("kTTAccountTokenGuardTsSign", json.dumps({"ts_sign": bundle.ts_sign}, ensure_ascii=False))
    if bundle.guard_priv_d:
        raw_priv: Any = bundle.guard_priv_d
        if len(bundle.guard_priv_d) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in bundle.guard_priv_d):
            raw_priv = bytes.fromhex(bundle.guard_priv_d)
        put("kBDTGCachedReePrivateKey", raw_priv)
    if bundle.device_id:
        put("safemode_cache_device_id", bundle.device_id)
    if bundle.install_id:
        put("safemode_cache_install_id", bundle.install_id)
    region = bundle.store_country_code or bundle.region
    if region:
        put("safemode_cache_region", region)
        put("kTTInstallAppRegion", region.lower())
    if bundle.pns_region:
        put("PNSRegionHeader", bundle.pns_region.encode("utf-8"))
    if bundle.language:
        put("kTTInstallAppLaunguage", bundle.language.lower())
    if bundle.app_version:
        put("kTTInstallAppVersion", bundle.app_version)
        put("kTTInstallServiceAppVersion", bundle.app_version)
    if bundle.channel:
        put("kTTInstallServiceChannel", bundle.channel)

    extra_info = dict(bundle.extra_info or {})
    for key, value in (
        ("device_id", bundle.device_id),
        ("iid", bundle.install_id),
        ("cdid", bundle.cdid),
        ("openudid", bundle.openudid),
        ("idfv", bundle.idfv),
        ("idfa", bundle.idfa),
        ("device_type", bundle.device_type),
        ("os_version", bundle.os_version),
        ("os_api", bundle.os_api),
        ("version_code", bundle.version_code),
        ("app_version", bundle.app_version),
        ("build_number", bundle.build_number),
        ("channel", bundle.channel),
        ("language", bundle.language),
        ("app_language", bundle.language),
        ("locale", bundle.locale),
        ("content_language", bundle.content_language),
        ("tz_name", bundle.tz_name),
        ("tz_offset", bundle.timezone_offset),
        ("sys_region", bundle.sys_region),
        ("op_region", bundle.op_region),
        ("residence", bundle.residence),
        ("current_region", bundle.current_region),
        ("carrier_region", bundle.carrier_region),
        ("mcc_mnc", bundle.mcc_mnc),
        ("account_region", (bundle.store_country_code or bundle.region).lower()),
    ):
        if value not in (None, "") and extra_info.get(key) in (None, ""):
            extra_info[key] = value
    for key in ("_carrier_region_explicit", "_mcc_mnc_explicit"):
        if key in (bundle.device_state or {}):
            extra_info[f"_tf_{key}"] = bundle.device_state[key]
    if extra_info:
        put("extra_info", json.dumps(extra_info, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
    if bundle.device_token:
        put("kTTInstallDeviceDeviceToken", bundle.device_token)
    if bundle.dtoken_sign:
        put("kTTInstallDeviceDTokenSign", bundle.dtoken_sign)
    # Lossless round-trip payload (ignored by third-party readers of the format).
    put("_tiktokflow_state", json.dumps(bundle.to_dict(), ensure_ascii=False, separators=(",", ":"), default=str))

    cookie_header = bundle.raw_cookie_header or bundle.cookie_header()
    entries: list[dict[str, Any]] = []
    cookie_pairs = _parse_cookie_header(cookie_header) if cookie_header else dict(bundle.cookies)
    for name, value in cookie_pairs.items():
        if not name:
            continue
        idc_cookie = name in ("store-idc", "tt-target-idc", "store-country-code", "store-country-code-src", "store-country-sign")
        entries.append({
            "domain": ".tiktokv.com" if idc_cookie else ".tiktok.com",
            "secure": True,
            "httpOnly": name in ("sessionid", "sessionid_ss", "sid_tt"),
            "value": value,
            "path": "/",
            "name": name,
            "expires": 0,
        })

    def _cookie(name: str) -> str:
        return str(cookie_pairs.get(name) or bundle.cookies.get(name) or "")

    key_cookies: dict[str, str] = {}
    for name in (
        "uid_tt", "sid_tt", "sessionid", "sessionid_ss", "install_id",
        "ttreq", "store-idc", "multi_sids", "odin_tt", "sid_guard",
    ):
        value = _cookie(name)
        if not value and name == "install_id":
            value = bundle.install_id
        if value:
            key_cookies[name] = value

    uid_str = str(meta.get("user_id") if meta.get("user_id") not in (None, "") else (bundle.user_id or ""))
    uid_int = int(uid_str) if uid_str.isdigit() else 0
    keychain: list[dict[str, str]] = []
    if token:
        keychain.append({
            "account": "x-tt-token",
            "accessible": "ck",
            "class": "genp",
            "service": "TTAExtensionToken",
            "value_b64": base64.b64encode(token.encode("utf-8")).decode("ascii"),
        })

    return {
        "user_id": uid_int,
        "userID": uid_str,
        "username": str(meta.get("username") or ""),
        "email": str(meta.get("email") or ""),
        "password": str(meta.get("password") or ""),
        "birthday": str(meta.get("birthday") or ""),
        "region": bundle.region,
        "idfv": bundle.idfv,
        "ts": time.time(),
        "identity": {
            "device_id": bundle.device_id,
            "iid": bundle.install_id,
            "cdid": bundle.cdid,
        },
        "twofa_secret": meta.get("twofa_secret"),
        "export": {
            "ok": True,
            "exported_at": int(time.time()),
            "format": ACCOUNT_EXPORT_FORMAT,
            "defaults": {
                "count": len(values),
                "values": values,
                "bundle_id": "com.zhiliaoapp.musically",
            },
            "session": {
                "cookies": entries,
                "cookie_header": cookie_header,
                "count": len(entries),
                "ok": True,
                "key_cookies": key_cookies,
            },
            "bytedance": {
                "deviceID": bundle.device_id,
                "installID": bundle.install_id,
            },
            "keychain": keychain,
        },
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def export_session(
    source: Any,
    *,
    format: str = "bundle",
    platform: str | None = None,
    account_id: str = "default",
    account: Mapping[str, Any] | None = None,
) -> str:
    """Serialize a session (device, bundle, dict, file or cookie string) to ``format``."""
    fmt = (format or "bundle").lower()
    if fmt not in SESSION_FORMATS:
        raise ValueError(f"Unknown session format {format!r}; expected one of {', '.join(SESSION_FORMATS)}")
    bundle = _coerce_bundle(source, platform=platform)
    plat = _normalize_platform(platform or bundle.platform or "ios") or "ios"
    if fmt == "bundle":
        return json.dumps(bundle.to_dict(), indent=2, ensure_ascii=False, default=str)
    if fmt == "json":
        device = bundle.to_device(plat)
        return json.dumps(device.to_dict(), indent=2, ensure_ascii=False, default=str)
    if fmt == "env":
        return format_env(bundle, platform=plat)
    if fmt == "account-export":
        return json.dumps(export_account_export(bundle, account=account), indent=2, ensure_ascii=False, default=str)
    if fmt == "cookies":
        return bundle.raw_cookie_header or bundle.cookie_header()
    # store
    return json.dumps({str(account_id or "default"): bundle.to_dict()}, indent=2, ensure_ascii=False, default=str)


def import_session(payload: Any, *, format: str = "auto", platform: str | None = None) -> SessionBundle:
    """Parse any supported session payload into a lossless ``SessionBundle``."""
    fmt = (format or "auto").lower()
    if fmt not in ("auto", *SESSION_FORMATS):
        raise ValueError(f"Unknown session format {format!r}; expected auto or one of {', '.join(SESSION_FORMATS)}")
    if isinstance(payload, SessionBundle):
        return payload
    if hasattr(payload, "to_dict") and hasattr(payload, "cookie_string"):
        return SessionBundle.from_device(payload, platform=_normalize_platform(platform) if platform else "")
    if isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload).decode("utf-8", "replace")
    if isinstance(payload, os.PathLike):
        return import_session(Path(payload).read_text(encoding="utf-8"), format=fmt, platform=platform)
    if isinstance(payload, Mapping):
        if fmt in ("auto", "account-export") and is_account_export(payload):
            return import_account_export(payload)
        if fmt == "account-export":
            raise ValueError("payload is not an lc-account-export/1 document")
        if is_account_store(payload):
            bundles = import_accounts(payload, platform=platform)
            if len(bundles) == 1:
                return next(iter(bundles.values()))
            raise ValueError("multi-account store payload: use import_accounts() / load_accounts()")
        bundle = SessionBundle.from_dict(dict(payload))
        if platform:
            bundle.platform = _normalize_platform(platform)
        return bundle
    text = str(payload or "")
    if fmt == "auto":
        fmt = detect_format(text)
    if fmt in ("json", "bundle"):
        data = json.loads(text)
        if not isinstance(data, Mapping):
            raise ValueError("session JSON must be an object")
        return import_session(data, format="auto", platform=platform)
    if fmt == "account-export":
        data = json.loads(text)
        if not is_account_export(data):
            raise ValueError("payload is not an lc-account-export/1 document")
        return import_account_export(data)
    if fmt == "store":
        return import_session(json.loads(text), format="auto", platform=platform)
    if fmt == "env":
        return env_to_bundle(parse_env_text(text), platform=platform)
    if fmt == "cookies":
        return SessionBundle.from_cookies(text.strip(), platform=_normalize_platform(platform) or "")
    raise ValueError(f"Unsupported session format: {fmt}")


def _write_private(path: str | Path, text: str) -> Path:
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=str(p.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            try:
                os.fchmod(fh.fileno(), 0o600)
            except (AttributeError, OSError):
                pass
        os.replace(tmp_name, p)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return p


def save_session(
    source: Any,
    path: str | Path,
    *,
    format: str = "auto",
    platform: str | None = None,
    account_id: str = "default",
    account: Mapping[str, Any] | None = None,
) -> Path:
    """Write a session to ``path`` (atomic, ``0600``).

    ``format="auto"`` picks ``env`` for ``.env`` files and ``bundle`` otherwise.
    Pass ``format="json"`` for flat device JSON, ``"account-export"`` for GG docs.
    """
    fmt = (format or "auto").lower()
    p = Path(path).expanduser()
    if fmt == "auto":
        fmt = "env" if (p.name.endswith(".env") or p.suffix == ".env") else "bundle"
    if fmt == "env" and platform is None:
        bundle = _coerce_bundle(source)
        plat = _normalize_platform(bundle.platform or "ios")
        return write_env(bundle, p, platform=plat)
    text = export_session(source, format=fmt, platform=platform, account_id=account_id, account=account)
    if fmt == "cookies" and not text.endswith("\n"):
        text += "\n"
    return _write_private(p, text)


def load_session(path: str | Path, *, platform: str | None = None) -> SessionBundle:
    """Read a session file (bundle/device JSON, env, account-export, cookie header)."""
    p = Path(path).expanduser()
    text = p.read_text(encoding="utf-8")
    return import_session(text, format="auto", platform=platform)


def export_accounts(
    accounts: Mapping[str, Any],
    *,
    format: str = "store",
    platform: str | None = None,
) -> str:
    """Serialize ``{account_id: session}`` as a multi-account JSON store."""
    fmt = (format or "store").lower()
    if fmt != "store":
        raise ValueError("export_accounts supports only format='store'")
    out: dict[str, Any] = {}
    for account_id, source in accounts.items():
        bundle = _coerce_bundle(source, platform=platform)
        out[str(account_id)] = bundle.to_dict()
    return json.dumps(out, indent=2, ensure_ascii=False, default=str)


def import_accounts(
    payload: Any,
    *,
    format: str = "auto",
    platform: str | None = None,
) -> dict[str, SessionBundle]:
    """Parse a multi-account store (or single session) into ``{account_id: bundle}``."""
    data: Any = payload
    if isinstance(data, (bytes, bytearray)):
        data = bytes(data).decode("utf-8", "replace")
    if isinstance(data, (str, os.PathLike)):
        text = str(data)
        if isinstance(payload, os.PathLike) or (text.strip() and "\n" not in text and Path(text).expanduser().is_file()):
            text = Path(text).expanduser().read_text(encoding="utf-8")
        data = json.loads(text)
    if not isinstance(data, Mapping):
        raise ValueError("account store payload must be a JSON object")
    if is_account_export(data) or not is_account_store(data):
        bundle = import_session(data, format="auto", platform=platform)
        return {"default": bundle}
    out: dict[str, SessionBundle] = {}
    for account_id, entry in data.items():
        if is_account_export(entry):
            out[str(account_id)] = import_account_export(entry)
        else:
            bundle = SessionBundle.from_dict(dict(entry))
            if platform and not bundle.platform:
                bundle.platform = _normalize_platform(platform)
            out[str(account_id)] = bundle
    return out


def save_accounts(
    accounts: Mapping[str, Any],
    path: str | Path,
    *,
    platform: str | None = None,
) -> Path:
    """Atomically write a multi-account JSON store (``0600``)."""
    return _write_private(path, export_accounts(accounts, platform=platform))


def load_accounts(path: str | Path, *, platform: str | None = None) -> dict[str, SessionBundle]:
    """Load a multi-account JSON store (``JsonAccountStore`` compatible)."""
    return import_accounts(Path(path).expanduser(), platform=platform)


# ---------------------------------------------------------------------------
# Redacted inspection
# ---------------------------------------------------------------------------


def _mask(value: Any, keep: int = 4) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= keep:
        return "*" * len(text)
    return "***" + text[-keep:]


def session_summary(bundle: SessionBundle) -> dict[str, Any]:
    """Return a redacted structural summary (no cookie/token/key values)."""
    mssdk = bundle.mssdk if isinstance(bundle.mssdk, Mapping) else {}
    record = bundle.record if isinstance(bundle.record, Mapping) else {}
    return {
        "schema": SESSION_SCHEMA,
        "platform": bundle.platform,
        "device_id_masked": _mask(bundle.device_id),
        "install_id_masked": _mask(bundle.install_id),
        "region": bundle.region,
        "store_country_code": bundle.store_country_code,
        "store_idc": bundle.store_idc,
        "app_version": bundle.app_version,
        "authenticated": bool(bundle.session_id or bundle.cookies.get("sessionid")),
        "cookie_count": len(bundle.cookies),
        "has_raw_cookie_header": bool(bundle.raw_cookie_header),
        "has_token": bool(bundle.token),
        "has_ts_sign": bool(bundle.ts_sign),
        "has_device_token": bool(bundle.device_token),
        "has_dtoken_sign": bool(bundle.dtoken_sign),
        "has_guard_priv_d": bool(bundle.guard_priv_d),
        "has_mssdk": bool(mssdk),
        "mssdk_nonempty_fields": sorted(k for k, v in mssdk.items() if v not in (None, "")),
        "dyn_version": mssdk.get("dyn_version"),
        "mssdk_version": mssdk.get("version", ""),
        "record": {k: record.get(k) for k in sorted(record) if isinstance(record.get(k), (int, float))},
        "has_domain_selection": bool(bundle.domain_selection),
        "has_hardware_info": bool(bundle.hardware_info),
        "has_system_info": bool(bundle.system_info),
        "has_network_info": bool(bundle.network_info),
        "extra_info_keys": sorted((bundle.extra_info or {}).keys()),
        "device_state_keys": sorted((bundle.device_state or {}).keys()),
    }


__all__ = [
    "ACCOUNT_EXPORT_FORMAT",
    "SESSION_FORMATS",
    "detect_format",
    "env_to_bundle",
    "export_account_export",
    "export_accounts",
    "export_session",
    "format_env",
    "import_account_export",
    "import_accounts",
    "import_session",
    "is_account_export",
    "is_account_store",
    "load_accounts",
    "load_env_into_device",
    "load_session",
    "parse_env_text",
    "save_accounts",
    "save_session",
    "session_summary",
    "write_env",
]
