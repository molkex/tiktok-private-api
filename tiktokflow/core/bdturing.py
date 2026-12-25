"""Headless bdturing / ttcaptcha solver for our own zero-device Android
register/login flow.

Scope: THIS is the passport/login captcha wall (bdturing "risk control"
challenge), not the separate proven-unbreakable engagement-write gate
(follow/like/save). See docs/... and memory: write-persistence-verdict —
do NOT conflate the two. This module only needs to get send_code/login
past a captcha so zero-device account provisioning can proceed.

Ground truth this builds on (do not re-derive, see
tools/writetest/bdturing_static.md):
  * The challenge is detected by inspecting JSON RESPONSE bodies, not by
    injecting anything into requests. bdturing's own request-side
    footprint is a single header (`x-vc-bdturing-sdk-version`) added by
    a global TTNet interceptor — no risk token, no verifyFp, on the
    request itself.
  * Decision logic (X.C2546209zH.LJ / DmtSec, decompiled):
      - status_code == 0 or message == "success"  -> no verify (short circuit)
      - top-level error_code in {3058, 3059, 1104, 1105} (DmtSec.needVerifyImage)
        -> pop a blocking image captcha (challenge_code = that code)
      - isCaptchaUrl(url) (path contains "/passport/" or "/login/") AND
        message == "error" -> read data.verify_center_decision_conf
        (or _secondary_decision_conf) -> popCaptchaV2(decisionConf)
      - RiskControlService.isProcess() types 1/2/12 = captcha webview/image;
        6/7/10 = "twice verify" (different flow, not implemented here)
  * On solve, the ORIGINAL request is replayed with the ticket obtained
    from verify.

Current (2025-2026) native ttcaptcha protocol — researched via WebSearch
against public RE writeups, cross-checked across three independent repos
(xtekky/TikTok-Captcha-Solver `solver.py` + `updated.py`, and
justscrapeme/tiktok-captcha-solver docs). All three agree on the same
shape, which also matches our own static notes on hosts/params:

  GET  https://<verify-host>/captcha/get?<query>
  POST https://<verify-host>/captcha/verify?<query>   (JSON body)

  <verify-host> candidates (region-sharded): rc-verification-va.tiktokv.com,
  rc-verification-sg.tiktokv.com, rc-verification-i18n.tiktokv.com,
  verification-va.tiktokv.com. Pick by region like the rest of this SDK
  picks api hosts.

  Shared query params (both GET and POST) — plain, UNSIGNED (no Gorgon/
  Argus observed on this host in any of the three captured implementations;
  the only bdturing-owned header is `x-vc-bdturing-sdk-version`):
    lang, app_name=musical_ly, h5_sdk_version, sdk_version, iid, did,
    device_id, ch, aid=1233, os_type=0, mode, tmp=<epoch+rand>,
    platform=app, webdriver=false, verify_host=https://<host>/, locale,
    channel, app_key, vc=<app_version>, app_version, session_id,
    region, use_native_report, use_jsb_request, orientation, resolution,
    os_version, device_brand, device_model, os_name=Android, version_code,
    device_type, device_platform=Android, type=verify, detail=<risk blob>,
    server_sdk_env=<json: idc/region/server_type>, subtype, challenge_code,
    triggered_region, device_redirect_info

  `detail` carries the risk blob handed to us in the triggering response
  (our `verify_center_decision_conf` / the static doc's "verify_data" param
  family — same slot, i18n builds call it `detail`).

  GET .../captcha/get response (challenge descriptor):
    data.id                      -> captcha session id, echoed back on verify
    data.question.url1           -> background/outer image URL
    data.question.url2           -> piece/inner image URL
    data.question.tip_y          -> fixed Y for the slide gesture (slide type)
    (whirl swaps url1/url2 semantics to outer/inner ring images; icon/3d
     serve a single composite image plus a text prompt — not independently
     confirmed in current sources, see gaps below)

  POST .../captcha/verify body (mode="slide", the only mode with a fully
  confirmed body shape across all three sources):
    {
      "modified_img_width": 552,
      "id": "<data.id from get>",
      "mode": "slide",
      "reply": [{"relative_time": <ms>, "x": <px>, "y": <tip_y>}, ...]
    }
  "reply" is the drag trajectory: one point per simulated frame, NOT a
  single offset. No client-side crypto (no `secode`, no `models`, no
  encrypted payload) appears anywhere in the confirmed shape — this is a
  materially simpler protocol than GeeTest/Akamai-style behavioral
  captchas. That said, none of the sources are dated past ~2024
  (app versions 18.x-31.x in the captured code); TikTok may have added
  a secode-style field since, so treat this as unconfirmed-current and
  verify byte-for-byte against a live captured challenge before relying
  on it (see GAPS below).

Sources (WebSearch, cross-checked, treated skeptically — see gaps):
  - https://github.com/xtekky/TikTok-Captcha-Solver (solver.py, updated.py)
    — two independent implementations in the same repo, consistent shape,
    app versions 18.2.15 and 31.5.3.
  - https://github.com/justscrapeme/tiktok-captcha-solver — confirms the
    same field family (device_id, iid, verify_fp, region, detail,
    server_sdk_env, subtype, ms_token) and the puzzle/whirl/3d/icon
    subtype split, but is a wrapper around a paid solving API and does not
    itself expose verify()'s wire body.
  - https://github.com/gbiz123/tiktok-captcha-solver (SadCaptcha client) —
    confirms puzzle/rotate/3d/icon exist as distinct challenge types, but
    that project targets the WEB captcha widget (screenshot-driven), not
    this native endpoint; used only for subtype-taxonomy corroboration.

GAPS (honest, not stubbed silently):
  - No live 2025/2026 capture of a real `verify_center_decision_conf` /
    `detail` blob or a real captcha/get response was available in this
    session (no network calls were made — task requires no device use).
    Every field name above is corroborated across independently-written
    solvers but NOT verified against current traffic. Treat as
    "best current public knowledge", confirm before relying on it.
  - `verify()`'s SUCCESS response shape (the ticket to replay the original
    request with) is not documented in any source found — none of the
    reference solvers show what a successful verify response looks like
    (they just return `.json()` and stop). `extract_ticket()` below is a
    best-effort guess over common field names and MUST be checked against
    a real captured response.
  - whirl (rotate) and icon/3d/select verify body shapes are inferred by
    analogy with slide (same query params, mode="whirl"/"click"/"3d", a
    single-value payload instead of a trajectory) — NOT independently
    confirmed for the verify POST body. Marked as stubs below. (Update:
    mode="whirl" is now implemented from the public H5 goofy-captcha
    bundle 1.0.0.135; icon/3d remain stubs. See "Whirl/Rotate" below.)
  - If TikTok has since added a `secode`/`models`-style encrypted field
    (common in GeeTest-derived anti-bot verify payloads) to close the gap
    these old solvers exploited, none of that crypto has been RE'd here —
    this would need a live capture + static RE pass, same as the argus/
    mssdk work elsewhere in this repo.
  - Whether these endpoints are unsigned in the CURRENT app build (46.x)
    is unverified; solve()/verify() below best-effort attach transport
    signing headers if available, but do not depend on them being required.

Live iOS 48.0.0 capture update (H5 SDK 2.35.11 / bdturing 2.4.4, Spark WebView):
  * What IS confirmed from live capture:
    - GET  https://rc-verification-sg.tiktokv.com/captcha/get?<query>
      Returns {"edata":"<base64>","data":{"verify_id":"Verify_<uuid>"}}.
      Decrypted `edata` contains {code: 200, data: {challenges: [{id,
      challenge_code: 99999, mode: "slide", question: {url1, url2,
      backup_url1, backup_url2, tip_y, object1, object2, objects}}],
      verify_id, version: 2, expire_time, start_time, cyfreso}}.
    - POST https://rc-verification-sg.tiktokv.com/captcha/verify?<query>
      Content-Type: application/json; encoding=utf-8
      Wire body: {"edata": "<base64>"} (no x-argus/x-gorgon/x-ladon on BDT
      host; header x-vc-bdturing-sdk-version: 2.4.4, x-tt-request-tag: n=0).
    - Inner verify plaintext before `edata` encryption:
      {
        "modified_img_width": 288,
        "id": "<challenge_id>",
        "mode": "slide",
        "reply": [{"x": <css_px>, "y": 0, "relative_time": <ms>}, ...],
        "models": {},
        "log_params": {},
        "reply2": [],
        "models2": {},
        "drag_width": 288,
        "version": 2,
        "verify_id": "Verify_<uuid>",
        "verify_requests": [
          {
            "id": "<challenge_id>",
            "modified_img_width": 288,
            "drag_width": 288,
            "mode": "slide",
            "reply": [...],
            "models": {},
            "reply2": [],
            "models2": {},
            "events": "{\"userMode\":0}"
          }
        ],
        "events": "{\"userMode\":0}"
      }
      No `secode` and no `scaling` field exist in 48.0.0.
    - Coordinate scaling: live images are 552x344 (piece 110x110), while
      H5 renders at CSS width 288 (`modified_img_width` = `drag_width` = 288).
      Solver offsets in native image pixels must be scaled by
      `scale = drag_width / bg_width` (e.g. round(237 * 288 / 552) == 124).
    - Verify response wire: {"edata": "<base64>"}, decrypting to:
      * Success: {"code": 200, "data": null, "msg_code": "200",
        "msg_sub_code": "success", "message": "..."} — server-side pass
        keyed by verify_id; NO ticket / verify_ticket in body or headers.
      * Failure: {"code": 500, "data": {"msg": "VerifyFailedErr"},
        "msg_code": "500", "msg_sub_code": "verify_err", "message": "..."}.
  * H5 `edata` codec (recovered from the public H5 `goofy-captcha` bundle,
    webpack module `56142` VM bytecode IDs 49 encrypt / 50 decrypt, with
    ChaCha20 in module `73172`):
    - Wire `edata` is standard base64 of:
        `0x01 || key(32 bytes) || nonce(12 bytes) || ciphertext`
      where `ciphertext = ChaCha20(key, nonce, counter=0) XOR
      utf8(JSON.stringify(payload))` (IETF 12-byte nonce, little-endian
      words, empty AAD/poly1305).
    - Decode extracts key/nonce from the envelope, updates the browser-equivalent
      global state (`yt.key`/`yt.nonce`), decrypts and `JSON.parse`s.
      Encode reuses that state if present (otherwise fresh random key/nonce),
      prepends `0x01 || key || nonce`, and returns `{"edata": <base64>}`.
    - `encode_edata_48` / `decode_edata_48` implement this in pure Python;
      `fetch_challenge(..., use_48=True)`, `verify(..., use_48=True)`,
      `parse_challenge_response` and `parse_verify_response` use them by
      default (explicit `edata_encoder`/`edata_decoder`/`edata` still override).

Whirl/Rotate captcha (`mode="whirl"`) — recovered from the same public H5
`goofy-captcha` bundle (`captcha.js` 1.0.0.135, challenge code `99996`):
  - Question has two concentric circular WebP images: `question.url1` =
    outer ring (transparent centre, rendered taller/larger) and
    `question.url2` = inner disc (rendered overlaid at ~61% diameter). The
    legacy byte object map is `objects[object1]` / `objects[object2]`.
  - The slider drag stores normalized track x (`frac = drag_x / slider_bound`
    in [0, 1]); the outer ring rotates `-180 * frac` degrees and the inner
    disc rotates `+180 * frac` degrees, i.e. relative rotation
    `360 * frac` degrees.  On submit H5 maps it to
    `x = round(frac * modified_img_width)` with `modified_img_width ==
    drag_width` (288 CSS px in the 48.x capture; 348 on wider layouts).
  - Verify inner payload is the same 48.x envelope as slide, except
    `mode="whirl"`, no `tip_y`, and `reply` points carry only
    `{x, y: 0, relative_time}` with the final `x` encoding the angle:
    `x_target = round(angle_deg / 360 * drag_width)`. Verify response shape
    is unchanged (`code=200, data=null, msg_sub_code="success"`).
  - `solve_whirl()` computes the relative angle (0..359) by correlating the
    inner disc's rim band against the outer ring's inner rim band;
    `whirl_drag_distance()`, `gen_trajectory_whirl()` and
    `build_whirl_verify_payload_48()` (wrapping `build_verify_payload_48`)
    generate the 48.x verify payload; `solve_and_replay()` handles
    `mode="whirl"` end-to-end. A PL-proxy smoke helper lives at
    `examples/bdturing_whirl_smoke.py`.

Reuses the transport's existing signing (all requests go through
`MobileTransport`, which signs everything via the remote signer) — no
signature scheme is reimplemented here. Needs numpy + Pillow for the slide
solve (`pip install tiktok-private-api[captcha]`); cv2 is used if present.
Ported from the private core so the open SDK can get past the passport
captcha wall without a device.
"""
from __future__ import annotations

import base64
import io
import json
import os
import random
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

EdataEncoder = Callable[[dict[str, Any]], str]
EdataDecoder = Callable[[str], dict[str, Any]]

# 48.x live-captured slide dimensions & defaults (iOS 48.0.0 / H5 SDK 2.35.11).
NATIVE_SLIDE_IMG_WIDTH = 552
H5_SLIDE_CSS_WIDTH = 288
H5_SLIDE_TRACK_BOUND = 224  # trackWidth(288) - buttonWidth(64)
DEFAULT_48_CHALLENGE_CODE = 99999
DEFAULT_48_WHIRL_CHALLENGE_CODE = 99996
# H5 goofy-captcha mode -> challenge_code mapping (captcha.js 1.0.0.135).
MODE_CHALLENGE_CODES = {
    "slide": DEFAULT_48_CHALLENGE_CODE,
    "whirl": DEFAULT_48_WHIRL_CHALLENGE_CODE,
    "3d": 99997,
    "icon": 99995,
    "voice": 99994,
    "hashcash": 99993,
    "hcaptcha": 89992,
    "arkose": 89991,
    "geetest": 89993,
    "none": 10000,
}
DEFAULT_48_H5_SDK_VERSION = "2.35.11"
DEFAULT_48_BDTURING_SDK_VERSION = "2.4.4"
DEFAULT_48_EVENTS = '{"userMode":0}'
DEFAULT_48_BROWSER_UA = (
    "5.0 (iPhone; CPU iPhone OS 15_8_8 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 musical_ly_48.0.0 JsSdk/2.0 "
    "NetType/MOBILE Channel/App Store AppVersion/48.0.0 AppName/musical_ly "
    "WKWebView/1 musical_ly/48.0.0"
)

# Response codes that trigger a blocking image captcha (DmtSec.needVerifyImage).
IMAGE_CAPTCHA_CODES = {3058, 3059, 1104, 1105, 1107, 1108}

# RiskControlService.isProcess() types: 1/2/12 = captcha webview/image,
# 6/7/10 = "twice verify" (SMS/email re-auth, different flow — not solved here).
CAPTCHA_VERIFY_TYPES = {1, 2, 12}
TWICE_VERIFY_TYPES = {6, 7, 10}

# Region-sharded verify hosts observed across captured traffic / RE writeups.
VERIFY_HOSTS = {
    "va": "rc-verification-va.tiktokv.com",
    "sg": "rc-verification-sg.tiktokv.com",
    "i18n": "rc-verification-i18n.tiktokv.com",
    "eu": "verification16-normal-useastred.tiktokv.eu",
    "pl": "verification16-normal-useastred.tiktokv.eu",
    "default": "verification-va.tiktokv.com",
}

_EU_VERIFY_REGIONS = {
    "pl", "de", "fr", "it", "es", "nl", "be", "at", "ch", "se", "no", "fi",
    "dk", "cz", "sk", "hu", "ro", "bg", "gr", "hr", "rs", "lt", "lv", "ee",
    "gb", "uk", "ie", "pt", "eu", "useastred", "no1a",
}


def _is_captcha_url(url: str) -> bool:
    """DmtSec.isCaptchaUrl: only /passport/ or /login/ paths are eligible
    for the decision-conf challenge path."""
    return "/passport/" in url or "/login/" in url


@dataclass
class ChallengeDescriptor:
    """Parsed result of detect_challenge(): what kind of challenge (if any)
    the response is asking for, and the data needed to fetch it."""
    present: bool
    kind: str = ""              # "image_captcha" | "decision_conf" | "twice_verify" | ""
    challenge_code: int | None = None
    decision_conf: str = ""
    secondary_decision_conf: str = ""
    verify_ticket: str = ""
    triggered_by: str = ""      # which field/rule matched, for debugging
    raw: dict = field(default_factory=dict)


def detect_challenge(response_json: dict, url: str = "") -> ChallengeDescriptor:
    """Mirror of X.C2546209zH.LJ's decision logic (see bdturing_static.md).

    Call this on every parsed JSON response body. Returns a
    ChallengeDescriptor with present=False when the response is clean
    (this includes the sc==0/message=="success" short-circuit — a
    successful write/read is NEVER treated as a challenge, matching the
    decompiled behavior exactly)."""
    if not isinstance(response_json, dict):
        return ChallengeDescriptor(present=False)

    status_code = response_json.get("status_code")
    message = response_json.get("message")

    # FIRST GATE: success short-circuits everything, exactly like the
    # decompiled client. Do this before looking at anything else.
    if status_code == 0 or message == "success":
        return ChallengeDescriptor(present=False, triggered_by="success_short_circuit")

    data = response_json.get("data")
    data_dict = data if isinstance(data, dict) else {}

    for source_name, err_val in (
        ("error_code", response_json.get("error_code")),
        ("data.error_code", data_dict.get("error_code")),
    ):
        if err_val is not None:
            try:
                code = int(err_val)
            except (TypeError, ValueError):
                code = None
            if code in IMAGE_CAPTCHA_CODES:
                return ChallengeDescriptor(
                    present=True, kind="image_captcha", challenge_code=code,
                    triggered_by=source_name, raw=response_json,
                )

    if status_code is not None:
        try:
            code = int(status_code)
        except (TypeError, ValueError):
            code = None
        if code in IMAGE_CAPTCHA_CODES:
            return ChallengeDescriptor(
                present=True, kind="image_captcha", challenge_code=code,
                triggered_by="status_code", raw=response_json,
            )

    if (_is_captcha_url(url) or (url == "" and message == "error")) and data_dict:
        decision_conf = data_dict.get("verify_center_decision_conf", "")
        secondary_conf = data_dict.get("verify_center_secondary_decision_conf", "")
        if decision_conf or secondary_conf:
            return ChallengeDescriptor(
                present=True, kind="decision_conf",
                decision_conf=decision_conf,
                secondary_decision_conf=secondary_conf,
                verify_ticket=data_dict.get("verify_ticket", ""),
                triggered_by="verify_center_decision_conf",
                raw=response_json,
            )

    return ChallengeDescriptor(present=False, triggered_by="no_match")


# ---------------------------------------------------------------------
# Fetch challenge (captcha/get)
# ---------------------------------------------------------------------

def _verify_host(region: str = "") -> str:
    reg = (region or "").strip().lower()
    if reg in VERIFY_HOSTS:
        return VERIFY_HOSTS[reg]
    if reg in _EU_VERIFY_REGIONS:
        return VERIFY_HOSTS["eu"]
    return VERIFY_HOSTS["default"]


def _backup_verify_host(host: str) -> str:
    if host.startswith("rc-verification-"):
        return host.replace("rc-verification-", "verify-", 1)
    return host


def _safe_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _default_challenge_code_for_mode(mode: str = "", subtype: str = "") -> int:
    """Resolve the H5 challenge_code for a mode (whirl=99996, slide=99999)."""
    key = (mode or subtype or "").strip().lower()
    return MODE_CHALLENGE_CODES.get(key, DEFAULT_48_CHALLENGE_CODE)


def _resolve_use_48(device: Any, use_48: bool | None) -> bool:
    """Resolve explicit or auto (``use_48=None``) 48.x bdturing mode.

    When ``use_48`` is ``None``, automatically enables 48.x mode for devices
    with ``app_version`` major >= 48. Explicit ``True`` / ``False`` values are
    always honored for backwards compatibility.
    """
    if use_48 is not None:
        return bool(use_48)
    raw_ver = str(getattr(device, "app_version", "") or "").strip()
    major = raw_ver.split(".", 1)[0].strip() if raw_ver else ""
    return major.isdigit() and int(major) >= 48


def _captcha_query_params(device: Any, *, challenge_code: int | None,
                           detail: str, subtype: str = "",
                           mode: str = "", verify_id: str = "",
                           use_48: bool = False) -> dict[str, str]:
    """Build the shared query params for captcha/get + captcha/verify.

    Legacy mode (`use_48=False`) preserves the 2024 public field shape.
    48.x mode (`use_48=True`) matches the live iOS 48.0.0 / H5 SDK 2.35.11
    Spark WebView capture (`mobile_container=spark`, `h5_sdk_use_type=goofy`,
    `challenge_code=99999` for slide / `99996` for whirl, `verify_id`, etc.)."""
    region = (getattr(device, "region", "") or "US").lower()
    host = _verify_host(region)
    is_ios = str(getattr(device, "device_platform", "") or "").lower() in ("iphone", "ios")
    if use_48:
        lang = getattr(device, "language", "en") or "en"
        app_version = getattr(device, "app_version", "48.0.0") or "48.0.0"
        channel = getattr(device, "channel", "App Store" if is_ios else "googleplay")
        did = getattr(device, "device_id", "")
        sdk_ver = (
            getattr(device, "bdturing_sdk_version", DEFAULT_48_BDTURING_SDK_VERSION)
            or DEFAULT_48_BDTURING_SDK_VERSION
        )
        eff_mode = mode or (subtype or "unset")
        eff_code = (
            _default_challenge_code_for_mode(eff_mode, subtype)
            if challenge_code is None
            else challenge_code
        )
        hw = getattr(device, "hardware_info", None)
        screen_width = (
            getattr(device, "screen_width", 0)
            or getattr(hw, "logical_width", 0)
            or 414
        )
        screen_height = (
            getattr(device, "screen_height", 0)
            or getattr(hw, "logical_height", 0)
            or 736
        )
        store_reg = (
            getattr(device, "store_region", "")
            or getattr(device, "store_country_code", "")
            or region
        )
        locale_val = getattr(device, "ua_locale", "") or getattr(device, "locale", lang) or lang
        params: dict[str, str] = {
            "aid": str(getattr(device, "aid", "1233") or "1233"),
            "app_name": getattr(device, "app_name", "musical_ly") or "musical_ly",
            "app_version": app_version,
            "appkey": "",
            "back_up_host": f"https://{_backup_verify_host(host)}/",
            "browser_language": lang,
            "browser_name": "Mozilla",
            "browser_platform": "iPhone" if is_ios else "Linux",
            "browser_version": getattr(device, "browser_version", "") or DEFAULT_48_BROWSER_UA,
            "bundle": "index.html",
            "ch": channel,
            "challenge_code": str(eff_code),
            "channel": channel,
            "cookie_enabled": "1",
            "device_brand": getattr(device, "device_brand", "iPhone" if is_ios else ""),
            "device_id": did,
            "device_model": getattr(device, "device_type", ""),
            "did": did,
            "enable_image": "1",
            "h5_sdk_use_type": "goofy",
            "h5_sdk_version": DEFAULT_48_H5_SDK_VERSION,
            "iid": getattr(device, "install_id", ""),
            "imagex_domain": "",
            "lang": lang,
            "locale": locale_val,
            "mobile_container": "spark",
            "mode": eff_mode,
            "orientation": "2",
            "os_name": "iOS" if is_ios else "Android",
            "os_type": "1" if is_ios else "0",
            "os_version": getattr(device, "os_version", ""),
            "platform": "app",
            "region": region,
            "resolution": getattr(device, "resolution_qs", getattr(device, "resolution", "")),
            "screen_height": str(screen_height),
            "screen_width": str(screen_width),
            "sdk_version": sdk_ver,
            "store_region": str(store_reg).lower(),
            "subtype": subtype,
            "tmp": str(int(time.time() * 1000)),
            "triggered_region": region,
            "ui_source_mobile": getattr(device, "ui_source_mobile", ""),
            "use_jsb_request": "1",
            "use_native_report": "1",
            "vc": app_version,
            "verify_host": f"https://{host}/",
            "webdriver": "false",
        }
        if verify_id:
            params["verify_id"] = verify_id
        if detail:
            params["detail"] = detail
        return params

    idc_name = "useastred" if region in _EU_VERIFY_REGIONS else "useast2a"
    server_sdk_env = json.dumps(
        {"idc": idc_name, "region": "I18N", "server_type": "passport"},
        separators=(",", ":"),
    )
    return {
        "lang": getattr(device, "language", "en"),
        "app_name": "musical_ly",
        "h5_sdk_version": "2.40.0" if is_ios else "2.31.2",
        "h5_sdk_use_type": "cdn",
        "sdk_version": "2.4.4" if is_ios else "2.4.2.i18n",
        "iid": getattr(device, "install_id", ""),
        "did": getattr(device, "device_id", ""),
        "device_id": getattr(device, "device_id", ""),
        "ch": getattr(device, "channel", "App Store" if is_ios else "googleplay"),
        "aid": "1233",
        "os_type": "1" if is_ios else "0",
        "mode": "",
        "tmp": f"{int(time.time())}{random.randint(111, 999)}",
        "platform": "app",
        "webdriver": "false",
        "verify_host": f"https://{host}/",
        "locale": getattr(device, "language", "en"),
        "channel": getattr(device, "channel", "App Store" if is_ios else "googleplay"),
        "app_key": "",
        "vc": getattr(device, "app_version", ""),
        "app_version": getattr(device, "app_version", ""),
        "session_id": getattr(device, "session_id", ""),
        "region": region,
        "use_native_report": "1",
        "use_jsb_request": "1",
        "orientation": "1",
        "resolution": getattr(device, "resolution_qs", getattr(device, "resolution", "")),
        "os_version": getattr(device, "os_version", ""),
        "device_brand": getattr(device, "device_brand", ""),
        "device_model": getattr(device, "device_type", ""),
        "os_name": "iOS" if is_ios else "Android",
        "version_code": getattr(device, "version_code", ""),
        "device_type": getattr(device, "device_type", ""),
        "device_platform": "iphone" if is_ios else "Android",
        "type": "verify",
        "detail": detail,
        "server_sdk_env": server_sdk_env,
        "subtype": subtype,
        "challenge_code": str(challenge_code or ""),
        "triggered_region": region,
        "device_redirect_info": "",
    }


def _captcha_headers(device: Any, host: str, *,
                     use_48: bool = False, method: str = "GET") -> dict[str, str]:
    is_ios = str(getattr(device, "device_platform", "") or "").lower() in ("iphone", "ios")
    if use_48:
        sdk_ver = (
            getattr(device, "bdturing_sdk_version", DEFAULT_48_BDTURING_SDK_VERSION)
            or DEFAULT_48_BDTURING_SDK_VERSION
        )
        headers = {
            "accept": "application/json",
            "accept-encoding": "gzip",
            "connection": "keep-alive",
            "host": host,
            "sdk-version": "2",
            "tt-request-time": str(int(time.time() * 1000)),
            "user-agent": getattr(device, "user_agent", "") or "",
            "x-tt-pba-encode": "0020",
            "x-tt-request-tag": "n=0",
            "x-ttnet-request-api-type": "request_api_type_binary",
            "x-vc-bdturing-sdk-version": sdk_ver,
        }
        if method.upper() == "POST":
            headers["content-type"] = "application/json; encoding=utf-8"
        return headers

    return {
        "accept-encoding": "gzip",
        "x-tt-request-tag": "n=1;t=0",
        "x-vc-bdturing-sdk-version": "2.4.4" if is_ios else "2.4.2.i18n",
        "x-ss-req-ticket": str(int(time.time() * 1000)),
        "content-type": "application/json; charset=utf-8",
        "user-agent": getattr(device, "user_agent", "") or "",
        "host": host,
        "connection": "Keep-Alive",
    }


def _transport_http_client(transport: Any) -> Any:
    """Return the transport's httpx client, honoring configured proxies.

    Falls back to ``None`` for minimal fake transports used in tests.
    """
    if not hasattr(transport, "_get_client"):
        return None
    proxy = None
    next_proxy = getattr(transport, "_next_proxy", None)
    if callable(next_proxy):
        try:
            proxy = next_proxy()
        except Exception:
            proxy = None
    try:
        return transport._get_client(proxy)
    except TypeError:
        return transport._get_client(None)


def encode_edata_payload(
    payload: dict[str, Any],
    *,
    edata_encoder: EdataEncoder | None = None,
    edata: str | None = None,
) -> dict[str, str]:
    """Wrap a 48.x verify plaintext dict into the wire ``{"edata": "<base64>"}``.

    If ``edata`` is passed directly it is validated and wrapped; otherwise
    ``edata_encoder(payload)`` is invoked. When neither is supplied, the
    built-in H5 VM module ``56142`` bytecode ID ``49`` codec is used when its
    key/nonce state has been seeded by a prior ``decode_edata_48`` /
    ``GET /captcha/get`` decode; without state it raises ``NotImplementedError``
    (callers can also pass ``edata_encoder`` or pre-encrypted ``edata``).
    """
    if edata is not None:
        if not isinstance(edata, str) or not edata.strip():
            raise ValueError("edata must be a non-empty base64 string")
        return {"edata": edata.strip()}
    if edata_encoder is None:
        if _DEFAULT_48_EDATA_STATE.key and _DEFAULT_48_EDATA_STATE.nonce:
            edata_encoder = encode_edata_48
        else:
            raise NotImplementedError(
                "48.x bdturing wire encryption (`edata`) uses H5 JS VM module 56142 "
                "bytecode ID 49 (`ht.v(49, ...)`); pass `edata_encoder`, pre-encrypted "
                "`edata`, or decode a /captcha/get response first to seed key/nonce."
            )
    encoded = edata_encoder(payload)
    if not isinstance(encoded, str) or not encoded.strip():
        raise ValueError("edata_encoder must return a non-empty base64 string")
    return {"edata": encoded.strip()}


def decode_edata_response(
    response_json: dict[str, Any],
    *,
    edata_decoder: EdataDecoder | None = None,
) -> dict[str, Any]:
    """Unwrap a 48.x ``{"edata": "<base64>", ...}`` wire response.

    If ``response_json`` has no ``"edata"`` field (already plaintext or legacy
    shape), it is returned unchanged. Otherwise ``edata_decoder(edata)`` is
    called and outer ``data.verify_id`` (if present on GET responses) is
    preserved when absent from the decrypted ``data`` dict.
    """
    if not isinstance(response_json, dict):
        raise TypeError("response_json must be a dict")
    raw_edata = response_json.get("edata")
    if not raw_edata:
        return response_json
    if not isinstance(raw_edata, str):
        raise ValueError("response_json['edata'] must be a base64 string")
    if edata_decoder is None:
        # Use the built-in H5 VM module 56142 bytecode ID 50 codec by default
        # for valid envelopes; preserve the legacy guidance error when the
        # envelope is not a valid 48.x edata blob.
        try:
            decoded = decode_edata_48(raw_edata)
        except Exception as exc:
            raise NotImplementedError(
                "48.x bdturing wire decryption (`edata`) uses H5 JS VM module 56142 "
                "bytecode ID 50 (`ht.v(50, ...)`); pass `edata_decoder` or a valid "
                "48.x edata envelope."
            ) from exc
    else:
        decoded = edata_decoder(raw_edata)
    if not isinstance(decoded, dict):
        raise ValueError("edata_decoder must return a dict")

    outer_data = response_json.get("data")
    outer_verify_id = (
        outer_data.get("verify_id") if isinstance(outer_data, dict) else ""
    )
    if outer_verify_id and isinstance(decoded.get("data"), dict) and not decoded["data"].get("verify_id"):
        merged = dict(decoded)
        merged["data"] = {**decoded["data"], "verify_id": outer_verify_id}
        return merged
    return decoded


# ---------------------------------------------------------------------
# 48.x H5 VM edata codec (module 56142, bytecode IDs 49/50)
# ---------------------------------------------------------------------
#
# Recovered from the public H5 ``goofy-captcha`` / ``ttcaptcha`` bundle
# (webpack module 56142 = VM interpreter, 73172 = ChaCha20 stream cipher):
#
#   edata = base64( 0x01 || key(32 bytes) || nonce(12 bytes) || ciphertext )
#   ciphertext = ChaCha20(key, nonce, counter=0) XOR utf8(JSON.stringify(data))
#
# Bytecode ID 49 (encode) reads ``key``/``nonce`` from VM state (populated by
# the previous decode / GET response) and emits ``{"edata": <base64>}``;
# bytecode ID 50 (decode) parses the envelope, updates state.key/state.nonce,
# decrypts, UTF-8 decodes and JSON.parses the plaintext.  The envelope is
# self-describing, so decoding any response also seeds the key/nonce for the
# next request (matching the browser's global ``yt`` state object).

EDATA_48_HEADER = 0x01
EDATA_48_KEY_LEN = 32
EDATA_48_NONCE_LEN = 12
EDATA_48_PREFIX_LEN = 1 + EDATA_48_KEY_LEN + EDATA_48_NONCE_LEN


@dataclass
class EdataState:
    """Mutable key/nonce state mirroring H5 ``yt`` (func 56/57)."""

    key: bytes | None = None
    nonce: bytes | None = None

    def reset(self) -> None:
        self.key = None
        self.nonce = None


_DEFAULT_48_EDATA_STATE = EdataState()


def _rotl32(value: int, shift: int) -> int:
    return ((value << shift) & 0xFFFFFFFF) | (value >> (32 - shift))


def _chacha20_qround(state: list[int], a: int, b: int, c: int, d: int) -> None:
    state[a] = (state[a] + state[b]) & 0xFFFFFFFF
    state[d] = _rotl32(state[d] ^ state[a], 16)
    state[c] = (state[c] + state[d]) & 0xFFFFFFFF
    state[b] = _rotl32(state[b] ^ state[c], 12)
    state[a] = (state[a] + state[b]) & 0xFFFFFFFF
    state[d] = _rotl32(state[d] ^ state[a], 8)
    state[c] = (state[c] + state[d]) & 0xFFFFFFFF
    state[b] = _rotl32(state[b] ^ state[c], 7)


def _chacha20_block(state_words: Sequence[int]) -> bytes:
    """One 64-byte ChaCha20 block, matching H5 module 73172 exactly."""
    words = [int(w) & 0xFFFFFFFF for w in state_words]
    working = list(words)
    for _ in range(10):
        _chacha20_qround(working, 0, 4, 8, 12)
        _chacha20_qround(working, 1, 5, 9, 13)
        _chacha20_qround(working, 2, 6, 10, 14)
        _chacha20_qround(working, 3, 7, 11, 15)
        _chacha20_qround(working, 0, 5, 10, 15)
        _chacha20_qround(working, 1, 6, 11, 12)
        _chacha20_qround(working, 2, 7, 8, 13)
        _chacha20_qround(working, 3, 4, 9, 14)
    out = [(working[i] + words[i]) & 0xFFFFFFFF for i in range(16)]
    return struct.pack("<16I", *out)


def _chacha20_xor(data: bytes, key: bytes, nonce: bytes, counter: int = 0) -> bytes:
    """ChaCha20 XOR stream (H5 module 73172: 32-byte key, 8/12-byte nonce).

    The JS implementation increments only ``state[12]`` per 64-byte block;
    for the 12-byte IETF nonce used by edata this is the standard 32-bit
    block counter starting at 0.
    """
    if len(key) != 32:
        raise ValueError("edata key must be 32 bytes")
    if len(nonce) not in (8, 12):
        raise ValueError("edata nonce must be 8 or 12 bytes")
    key_words = struct.unpack("<8I", key)
    if len(nonce) == 12:
        nw = struct.unpack("<3I", nonce)
        base = [
            0x61707865, 0x3320646E, 0x79622D32, 0x6B206574,
            *key_words,
            counter & 0xFFFFFFFF, nw[0], nw[1], nw[2],
        ]
    else:
        nw = struct.unpack("<2I", nonce)
        base = [
            0x61707865, 0x3320646E, 0x79622D32, 0x6B206574,
            *key_words,
            counter & 0xFFFFFFFF, (counter >> 32) & 0xFFFFFFFF,
            nw[0], nw[1],
        ]

    out = bytearray(len(data))
    pos = 0
    ctr = counter
    while pos < len(data):
        state = list(base)
        state[12] = ctr & 0xFFFFFFFF
        if len(nonce) == 8:
            state[13] = (ctr >> 32) & 0xFFFFFFFF
        keystream = _chacha20_block(state)
        chunk = data[pos:pos + 64]
        for i, value in enumerate(chunk):
            out[pos + i] = value ^ keystream[i]
        pos += len(chunk)
        ctr += 1
    return bytes(out)


def encode_edata_48(
    payload: dict[str, Any],
    *,
    key: bytes | None = None,
    nonce: bytes | None = None,
    state: EdataState | None = None,
) -> str:
    """Encrypt a 48.x bdturing JSON payload into the base64 ``edata`` string.

    Uses explicit ``key``/``nonce`` when given, otherwise the supplied
    ``state`` (or the module default state populated by ``decode_edata_48``).
    If neither has a key/nonce yet, generates a fresh random pair and stores
    it in the state, mirroring the H5 envelope's self-describing design.
    """
    st = state if state is not None else _DEFAULT_48_EDATA_STATE
    eff_key = bytes(key) if key is not None else st.key
    eff_nonce = bytes(nonce) if nonce is not None else st.nonce
    if eff_key is None or len(eff_key) != EDATA_48_KEY_LEN:
        eff_key = os.urandom(EDATA_48_KEY_LEN)
        st.key = eff_key
    if eff_nonce is None or len(eff_nonce) not in (8, EDATA_48_NONCE_LEN):
        eff_nonce = os.urandom(EDATA_48_NONCE_LEN)
        st.nonce = eff_nonce
    if key is not None:
        st.key = eff_key
    if nonce is not None:
        st.nonce = eff_nonce

    plaintext = json.dumps(
        payload, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    ciphertext = _chacha20_xor(plaintext, eff_key, eff_nonce, 0)
    envelope = b"\x01" + eff_key + eff_nonce + ciphertext
    return base64.b64encode(envelope).decode("ascii")


def decode_edata_48(
    edata: str,
    *,
    state: EdataState | None = None,
) -> dict[str, Any]:
    """Decrypt a 48.x bdturing base64 ``edata`` string into its JSON dict.

    Parses ``0x01 || key(32) || nonce(12) || ciphertext``, updates the
    state key/nonce (H5 func 53), decrypts with ChaCha20 and JSON-parses.
    """
    if not isinstance(edata, str) or not edata.strip():
        raise ValueError("edata must be a non-empty base64 string")
    try:
        envelope = base64.b64decode(edata.strip(), validate=True)
    except Exception as exc:
        raise ValueError("edata is not valid base64") from exc
    if len(envelope) < EDATA_48_PREFIX_LEN:
        raise ValueError("edata envelope is too short")
    if envelope[0] != EDATA_48_HEADER:
        raise ValueError(
            f"unsupported edata header byte 0x{envelope[0]:02x} (expected 0x01)"
        )
    key = envelope[1:1 + EDATA_48_KEY_LEN]
    nonce = envelope[1 + EDATA_48_KEY_LEN:EDATA_48_PREFIX_LEN]
    ciphertext = envelope[EDATA_48_PREFIX_LEN:]

    st = state if state is not None else _DEFAULT_48_EDATA_STATE
    st.key = key
    st.nonce = nonce

    plaintext = _chacha20_xor(ciphertext, key, nonce, 0)
    try:
        decoded = json.loads(plaintext.decode("utf-8"))
    except Exception as exc:
        raise ValueError("decrypted edata payload is not valid UTF-8 JSON") from exc
    if not isinstance(decoded, dict):
        raise ValueError("decrypted edata payload must be a JSON object")
    return decoded


def reset_edata_48_state() -> None:
    """Clear the default encoder/decoder key/nonce state (H5 func 57)."""
    _DEFAULT_48_EDATA_STATE.reset()


def extract_verify_id(response_json: dict[str, Any]) -> str:
    """Extract ``Verify_<uuid>`` from an outer or decrypted 48.x response."""
    if not isinstance(response_json, dict):
        return ""
    if response_json.get("verify_id"):
        return str(response_json["verify_id"])
    data = response_json.get("data")
    if isinstance(data, dict) and data.get("verify_id"):
        return str(data["verify_id"])
    return ""


def parse_challenge_response(
    challenge_response: dict[str, Any],
    *,
    edata_decoder: EdataDecoder | None = None,
) -> dict[str, Any]:
    """Normalize a 48.x or legacy ``GET /captcha/get`` response.

    Supports both 48.x (`{"edata": ..., "data": {"verify_id": ...}}` with
    ``data.challenges[0]`` and optional base64 WebP ``question.objects``) and
    legacy (``data.id`` / ``data.question``) shapes.
    """
    if challenge_response.get("edata") and edata_decoder is None:
        edata_decoder = decode_edata_48
    decoded = decode_edata_response(challenge_response, edata_decoder=edata_decoder)
    verify_id = extract_verify_id(decoded) or extract_verify_id(challenge_response)
    data = decoded.get("data")
    data_dict = data if isinstance(data, dict) else {}

    challenges = data_dict.get("challenges")
    if isinstance(challenges, list) and challenges and isinstance(challenges[0], dict):
        challenge = challenges[0]
    else:
        challenge = data_dict

    question = challenge.get("question")
    question_dict = question if isinstance(question, dict) else {}

    bg_bytes: bytes | None = None
    piece_bytes: bytes | None = None
    objects = question_dict.get("objects")
    if isinstance(objects, dict):
        obj1 = question_dict.get("object1", "")
        obj2 = question_dict.get("object2", "")
        if obj1 and isinstance(objects.get(obj1), str):
            try:
                bg_bytes = base64.b64decode(objects[obj1])
            except Exception:
                bg_bytes = None
        if obj2 and isinstance(objects.get(obj2), str):
            try:
                piece_bytes = base64.b64decode(objects[obj2])
            except Exception:
                piece_bytes = None

    return {
        "verify_id": verify_id,
        "captcha_id": str(challenge.get("id", "")),
        "mode": str(challenge.get("mode") or question_dict.get("mode") or data_dict.get("subtype") or "slide"),
        "challenge_code": challenge.get("challenge_code"),
        "question": question_dict,
        "tip_y": _safe_int(question_dict.get("tip_y")) or 0,
        "expire_time": data_dict.get("expire_time"),
        "start_time": data_dict.get("start_time"),
        "version": data_dict.get("version"),
        "bg_bytes": bg_bytes,
        "piece_bytes": piece_bytes,
        "raw": decoded,
    }


def fetch_challenge(transport: Any, *, challenge_code: int | None,
                     detail: str, subtype: str = "",
                     mode: str = "",
                     use_48: bool | None = False,
                     edata_decoder: EdataDecoder | None = None) -> dict:
    """GET captcha/get. `detail` is the risk blob from the triggering
    response (decision_conf, or the /passport/ error's verify blob).

    In legacy mode (`use_48=False`, default for backwards compatibility),
    best-effort asks the transport for signing headers via `_sign_and_guard`.
    Pass `use_48=None` to auto-select 48.x when `device.app_version >= 48`.
    In 48.x mode (`use_48=True` or auto on >=48), no Argus/Gorgon signing is
    sent on the BDT host, and the `edata` response envelope is decrypted
    automatically."""
    device = transport.device
    eff_use_48 = _resolve_use_48(device, use_48)
    region = (getattr(device, "region", "") or "US").lower()
    host = _verify_host(region)
    params = _captcha_query_params(
        device,
        challenge_code=challenge_code,
        detail=detail,
        subtype=subtype,
        mode=mode or ("unset" if eff_use_48 else ""),
        use_48=eff_use_48,
    )
    headers = _captcha_headers(device, host, use_48=eff_use_48, method="GET")

    from urllib.parse import urlencode
    qs = urlencode(params)
    url = f"https://{host}/captcha/get?{qs}"

    if not eff_use_48:
        try:
            sign_hdrs, _ts = transport._sign_and_guard(
                query_string=qs, body=None, path="/captcha/get", method="GET",
                use_full_sign=False,
            )
            headers.update(sign_hdrs)
        except Exception:
            pass  # not confirmed required on this host; proceed unsigned

    client = _transport_http_client(transport)
    if client is not None:
        resp = client.request("GET", url, headers=headers)
        wire_json = resp.json()
    else:
        import httpx
        resp = httpx.get(url, headers=headers, timeout=30.0)
        wire_json = resp.json()

    if eff_use_48 and isinstance(wire_json, dict) and wire_json.get("edata"):
        return decode_edata_response(
            wire_json, edata_decoder=edata_decoder or decode_edata_48,
        )
    return wire_json


# ---------------------------------------------------------------------
# Slide-puzzle offset solver
# ---------------------------------------------------------------------

def solve_slide(bg_bytes: bytes, piece_bytes: bytes) -> int:
    """Compute the X offset (px) to drag the piece into the background's
    notch. Sobel-edge + template match, per xtekky's PuzzleSolver
    (utils/solver.py) — matches independently across both files in that
    repo. Falls back to a pure-numpy edge-diff scan if cv2 is unavailable."""
    try:
        import cv2
        import numpy as np

        def _sobel_gray(buf: bytes):
            arr = np.frombuffer(buf, dtype="uint8")
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            img = cv2.GaussianBlur(img, (3, 3), 0)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            gx = cv2.Sobel(gray, cv2.CV_16S, 1, 0, ksize=3)
            gy = cv2.Sobel(gray, cv2.CV_16S, 0, 1, ksize=3)
            return cv2.addWeighted(cv2.convertScaleAbs(gx), 0.5, cv2.convertScaleAbs(gy), 0.5, 0)

        bg_edges = _sobel_gray(bg_bytes)
        piece_edges = _sobel_gray(piece_bytes)
        matched = cv2.matchTemplate(bg_edges, piece_edges, cv2.TM_CCOEFF_NORMED)
        _min_val, _max_val, _min_loc, max_loc = cv2.minMaxLoc(matched)
        return int(max_loc[0])
    except ImportError:
        return _solve_slide_numpy(bg_bytes, piece_bytes)


def _solve_slide_numpy(bg_bytes: bytes, piece_bytes: bytes) -> int:
    """Pure-numpy fallback: Pillow decode, gradient magnitude, then a
    two-stage search (row-profile for the vertical band, normalized
    cross-correlation for the horizontal offset).

    The piece is a crop of the background at an unknown (x, y), so scanning
    only the top rows compares it against the wrong band and returns noise.
    Stage 1 picks the row offset whose gradient profile best matches the
    piece; stage 2 runs NCC inside that band. Weaker than the cv2 path but
    dependency-free besides numpy + Pillow.
    """
    import io

    import numpy as np
    from PIL import Image

    def _grad_gray(buf: bytes) -> "np.ndarray":
        img = Image.open(io.BytesIO(buf)).convert("L")
        a = np.asarray(img, dtype="float32")
        gx = np.abs(np.diff(a, axis=1, prepend=a[:, :1]))
        gy = np.abs(np.diff(a, axis=0, prepend=a[:1, :]))
        return gx + gy

    bg = _grad_gray(bg_bytes)
    piece = _grad_gray(piece_bytes)
    bh, bw = bg.shape
    ph, pw = piece.shape
    if ph > bh or pw > bw:
        return 0

    # Stage 1: vertical band via row-energy profile.
    prof_bg = bg.mean(axis=1)
    prof_piece = piece.mean(axis=1)
    best_y, best_y_err = 0, float("inf")
    for y in range(bh - ph + 1):
        err = float(np.abs(prof_bg[y:y + ph] - prof_piece).sum())
        if err < best_y_err:
            best_y, best_y_err = y, err
    band = bg[best_y:best_y + ph]

    # Stage 2: normalized cross-correlation inside the band.
    piece_norm = piece - piece.mean()
    piece_energy = float(np.sqrt((piece_norm ** 2).sum()) or 1.0)
    best_score, best_x = -1e18, 0
    for x in range(max(bw - pw, 0) + 1):
        window = band[:, x:x + pw]
        if window.shape[1] != pw:
            continue
        wnorm = window - window.mean()
        wenergy = float(np.sqrt((wnorm ** 2).sum()) or 1.0)
        score = float((wnorm * piece_norm).sum()) / (wenergy * piece_energy)
        if score > best_score:
            best_score, best_x = score, x
    return best_x


# ---------------------------------------------------------------------
# Whirl / rotate captcha solver
# ---------------------------------------------------------------------

def _load_rgba_image(image_bytes: bytes, *, label: str) -> Any:
    """Decode a whirl image into an RGBA float32 numpy array."""
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        raise ValueError(f"{label} image bytes are empty")
    try:
        import numpy as np
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - optional captcha extras
        raise ImportError(
            "numpy and Pillow are required for whirl captcha solving "
            "(pip install 'tiktok-private-api[captcha]')"
        ) from exc
    try:
        with Image.open(io.BytesIO(bytes(image_bytes))) as img:
            arr = np.asarray(img.convert("RGBA"), dtype=np.float32)
    except Exception as exc:
        raise ValueError(f"{label} image could not be decoded") from exc
    if arr.ndim != 3 or arr.shape[0] < 4 or arr.shape[1] < 4:
        raise ValueError(f"{label} image is too small")
    return arr


def solve_whirl(outer_bytes: bytes, inner_bytes: bytes) -> int:
    """Compute the Whirl/Rotate captcha drag angle (degrees, 0..359).

    TikTok/H5 ``mode="whirl"`` serves two concentric circular images:
    ``question.url1`` is the outer ring (transparent centre) and
    ``question.url2`` is the inner disc.  The slider drag rotates the outer
    ring by ``-180 * frac`` degrees and the inner disc by ``+180 * frac``
    degrees (relative rotation = ``360 * frac``), and verify submits the final
    slider position as ``x = round(frac * modified_img_width)``.  The returned
    angle is that relative rotation in degrees, so the matching drag offset is
    ``whirl_drag_distance(angle, drag_width=drag_width)``.

    The inner disc's outer rim band is correlated against the outer ring's
    inner rim band over 360 one-degree shifts (same numpy/Pillow dependency as
    ``solve_slide``).  The two images need to share the same native scale, as
    they do in live challenges (e.g. outer ~347px with a ~210px hole and inner
    ~211px disc).
    """
    outer = _load_rgba_image(outer_bytes, label="whirl outer")
    inner = _load_rgba_image(inner_bytes, label="whirl inner")

    import numpy as np

    oh, ow, _ = outer.shape
    ih, iw, _ = inner.shape
    ocx, ocy = (ow - 1) / 2.0, (oh - 1) / 2.0
    icx, icy = (iw - 1) / 2.0, (ih - 1) / 2.0

    yy, xx = np.ogrid[:ih, :iw]
    inner_radii = np.hypot(xx - icx, yy - icy)
    inner_alpha = inner[:, :, 3] > 128.0
    half_min = min(iw, ih) / 2.0
    if not inner_alpha.any():
        raise ValueError("whirl inner image has no opaque pixels")
    if inner_alpha.all():
        # Fully opaque fallback (e.g. synthetic/JPEG inner): inscribed circle.
        r_disc = max(2.0, half_min - max(2.0, min(iw, ih) * 0.02))
    else:
        r_disc = float(inner_radii[inner_alpha].max())
        if r_disc > half_min * 1.02:
            # Opaque noise in corners: fall back to the inscribed circle.
            r_disc = max(2.0, half_min - max(2.0, min(iw, ih) * 0.02))
    if r_disc < 4.0:
        raise ValueError("whirl inner image disc is too small")

    n_angles = 360
    thetas = np.linspace(0.0, 2.0 * np.pi, n_angles, endpoint=False)
    # Sample narrow bands just inside the inner rim and just outside the hole.
    scale = max(1.0, r_disc / 105.0)
    in_offsets = (-3.0 * scale, -2.0 * scale, -1.0 * scale)
    out_offsets = (1.0 * scale, 2.0 * scale, 3.0 * scale)

    def _sample_ring_band(
        img: Any, cx: float, cy: float, offsets: Sequence[float],
    ) -> Any:
        h, w, _ = img.shape
        bands = []
        for off in offsets:
            r = r_disc + off
            xs = np.clip(
                np.rint(cx + r * np.cos(thetas)).astype(int), 0, w - 1,
            )
            ys = np.clip(
                np.rint(cy + r * np.sin(thetas)).astype(int), 0, h - 1,
            )
            bands.append(img[ys, xs, :3])
        return np.concatenate(bands, axis=1)

    in_band = _sample_ring_band(inner, icx, icy, in_offsets)
    out_band = _sample_ring_band(outer, ocx, ocy, out_offsets)

    best_deg = 0
    best_score = float("inf")
    for deg in range(n_angles):
        score = float(
            np.mean(np.abs(np.roll(in_band, deg, axis=0) - out_band)),
        )
        if score < best_score:
            best_score = score
            best_deg = deg
    return best_deg


# ---------------------------------------------------------------------
# Coordinate scaling & human-like drag trajectory
# ---------------------------------------------------------------------

def _image_width(img_bytes: bytes, *, default: int = NATIVE_SLIDE_IMG_WIDTH) -> int:
    """Inspect encoded image width via Pillow, falling back to `default`."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(img_bytes)) as img:
            width = int(img.size[0])
            return width if width > 0 else default
    except Exception:
        return default


def scale_slide_offset(
    offset: int | float,
    *,
    bg_width: int = NATIVE_SLIDE_IMG_WIDTH,
    drag_width: int = H5_SLIDE_CSS_WIDTH,
) -> int:
    """Scale a native image X offset into H5 CSS drag coordinates.

    Live 48.0.0 challenges serve a 552x344 background image (`bg_width=552`),
    while the H5 slider renders at 288 CSS px (`drag_width=288`).
    `scale = drag_width / bg_width` (e.g. round(237 * 288 / 552) == 124).
    """
    if bg_width <= 0 or drag_width <= 0:
        raise ValueError("bg_width and drag_width must be positive integers")
    scale = drag_width / bg_width
    return round(offset * scale)


def scale_reply_points(
    reply: Sequence[dict[str, Any]],
    *,
    bg_width: int = NATIVE_SLIDE_IMG_WIDTH,
    drag_width: int = H5_SLIDE_CSS_WIDTH,
) -> list[dict[str, int]]:
    """Scale a sequence of ``{x, y, relative_time}`` points from ``bg_width``
    native pixels into ``drag_width`` CSS pixels without mutating the input.
    """
    if bg_width <= 0 or drag_width <= 0:
        raise ValueError("bg_width and drag_width must be positive integers")
    scale = drag_width / bg_width
    scaled: list[dict[str, int]] = []
    for pt in reply:
        scaled.append({
            "x": round(float(pt.get("x", 0)) * scale),
            "y": int(pt.get("y", 0)),
            "relative_time": int(pt.get("relative_time", 0)),
        })
    return scaled


def _bezier_ease(t: float) -> float:
    """Ease-out cubic Bezier approximation over t in [0, 1]."""
    u = 1.0 - t
    return (3.0 * u * t * t) + (t ** 3)


def gen_trajectory(offset: int, tip_y: int = 0, *,
                    duration_ms: int | None = None) -> list[dict[str, int]]:
    """Generate a "reply" trajectory array for mode="slide": a cubic-Bezier
    eased drag from x=0 to x=offset with variable speed (fast-start,
    decelerate near the target — mimics a human overshoot-correct drag),
    small Y jitter, and a jittered point count/duration so trajectories
    aren't identical run to run.

    Shape matches the legacy verify body: [{relative_time, x, y}, ...]
    (see module docstring; xtekky solver.py/updated.py)."""
    if duration_ms is None:
        duration_ms = round(random.random() * (900 - 400) + 400)
    n_points = max(8, duration_ms // 16)  # ~60fps sampling

    points: list[dict[str, int]] = []
    for i in range(n_points):
        t = i / (n_points - 1) if n_points > 1 else 1.0
        eased = _bezier_ease(t)
        x = round(offset * eased)
        # small overshoot-and-correct near the end, like a real thumb
        if 0.75 < t < 0.95:
            x += random.choice([-1, 0, 1])
        y_jitter = random.choice([-1, 0, 0, 1])
        relative_time = round(t * duration_ms)
        points.append({
            "relative_time": relative_time,
            "x": max(0, x),
            "y": tip_y + y_jitter,
        })
    # ensure the final point lands exactly on the target
    points[-1] = {"relative_time": duration_ms, "x": offset, "y": tip_y}
    return points


def gen_trajectory_48(
    offset: int,
    tip_y: int = 0,
    *,
    duration_ms: int | None = None,
    step_ms: int = 35,
) -> list[dict[str, int]]:
    """Generate a 48.x H5-cadence ``reply`` trajectory (~35 ms per sample).

    Matches the live iOS 48.0.0 capture (`[{"x": 1, "y": 0,
    "relative_time": 35}, ..., {"x": 124, "y": 0, "relative_time": 644}]`):
    strictly increasing ``relative_time`` starting at >0 ms, ``y=tip_y``
    (0 for horizontal drag), and final ``x == offset``.
    """
    if duration_ms is None:
        duration_ms = random.randint(560, 740)
    n_points = max(8, round(duration_ms / max(step_ms, 1)))
    points: list[dict[str, int]] = []
    prev_t = 0
    for i in range(n_points):
        frac = (i + 1) / n_points
        eased = _bezier_ease(frac)
        x = round(offset * eased)
        if offset > 0 and x < 1:
            x = 1
        rel_t = max(prev_t + 1, round(frac * duration_ms))
        prev_t = rel_t
        points.append({
            "x": max(0, x),
            "y": tip_y,
            "relative_time": rel_t,
        })
    points[-1] = {"x": offset, "y": tip_y, "relative_time": max(prev_t, duration_ms)}
    return points


def whirl_drag_distance(
    angle_deg: float,
    *,
    drag_width: int = H5_SLIDE_CSS_WIDTH,
) -> int:
    """Convert a whirl rotation angle (degrees) into the final CSS drag x.

    H5 ``captcha.submit`` sends ``x = round(frac * modified_img_width)`` where
    ``frac = angle / 360`` (the outer/inner rings rotate by -180*frac and
    +180*frac).  ``modified_img_width`` and ``drag_width`` are equal for whirl.
    """
    if drag_width <= 0:
        raise ValueError("drag_width must be a positive integer")
    frac = (float(angle_deg) % 360.0) / 360.0
    return round(frac * drag_width)


def gen_trajectory_whirl(
    angle_deg: float,
    *,
    drag_width: int = H5_SLIDE_CSS_WIDTH,
    duration_ms: int | None = None,
    step_ms: int = 35,
) -> list[dict[str, int]]:
    """Generate a 48.x whirl ``reply`` trajectory for ``angle_deg``.

    Whirl reuses the slide 48.x point shape ``{x, y, relative_time}`` with
    ``y = 0``; only the final ``x = whirl_drag_distance(angle, drag_width)``
    encodes the rotation (no ``tip_y``).  Times start at > 0 ms and increase,
    matching H5 drag events (~35 ms cadence).
    """
    target_x = whirl_drag_distance(angle_deg, drag_width=drag_width)
    return gen_trajectory_48(
        target_x, tip_y=0, duration_ms=duration_ms, step_ms=step_ms,
    )


def build_whirl_verify_payload_48(
    *,
    captcha_id: str,
    verify_id: str,
    angle: float | None = None,
    reply: Sequence[dict[str, Any]] | None = None,
    drag_width: int = H5_SLIDE_CSS_WIDTH,
    modified_img_width: int | None = None,
    models: dict[str, Any] | None = None,
    log_params: dict[str, Any] | None = None,
    reply2: Sequence[dict[str, Any]] | None = None,
    models2: dict[str, Any] | None = None,
    events: str | dict[str, Any] = DEFAULT_48_EVENTS,
    version: int = 2,
    extra_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the 48.x inner plaintext verify payload for ``mode="whirl"``.

    Identical envelope to ``build_verify_payload_48(mode="slide")`` except
    ``mode="whirl"``, no ``tip_y`` in the reply points, and both
    ``modified_img_width`` and ``drag_width`` equal the H5 rendered width
    (288 CSS px in the 48.x capture).  Pass either an ``angle`` (degrees) or
    an explicit ``reply`` trajectory.
    """
    if drag_width <= 0:
        raise ValueError("drag_width must be a positive integer")
    eff_width = drag_width if modified_img_width is None else modified_img_width
    if eff_width <= 0:
        raise ValueError("modified_img_width must be a positive integer")
    if reply is not None and angle is not None:
        raise ValueError("pass either angle or reply, not both")
    if reply is None:
        if angle is None:
            raise ValueError("whirl verify payload requires angle or reply")
        reply = gen_trajectory_whirl(angle, drag_width=drag_width)
    return build_verify_payload_48(
        captcha_id=captcha_id,
        verify_id=verify_id,
        reply=reply,
        mode="whirl",
        modified_img_width=eff_width,
        drag_width=drag_width,
        models=models,
        log_params=log_params,
        reply2=reply2,
        models2=models2,
        events=events,
        version=version,
        extra_body=extra_body,
    )


# ---------------------------------------------------------------------
# Verify (legacy + 48.x)
# ---------------------------------------------------------------------

def build_verify_payload_48(
    *,
    captcha_id: str,
    verify_id: str,
    reply: Sequence[dict[str, Any]],
    mode: str = "slide",
    modified_img_width: int = H5_SLIDE_CSS_WIDTH,
    drag_width: int | None = None,
    bg_width: int | None = None,
    models: dict[str, Any] | None = None,
    log_params: dict[str, Any] | None = None,
    reply2: Sequence[dict[str, Any]] | None = None,
    models2: dict[str, Any] | None = None,
    events: str | dict[str, Any] = DEFAULT_48_EVENTS,
    version: int = 2,
    extra_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the inner plaintext JSON object for 48.x ``POST /captcha/verify``.

    Matches the live iOS 48.0.0 H5 ``captcha.submit`` payload before ``edata``
    encryption (no ``secode`` or ``scaling`` fields). If ``bg_width`` is
    provided and differs from ``drag_width``, ``reply`` points are scaled by
    ``drag_width / bg_width``.
    """
    eff_drag_width = modified_img_width if drag_width is None else drag_width
    if bg_width is not None and bg_width != eff_drag_width:
        norm_reply = scale_reply_points(reply, bg_width=bg_width, drag_width=eff_drag_width)
    else:
        norm_reply = [
            {
                "x": int(pt.get("x", 0)),
                "y": int(pt.get("y", 0)),
                "relative_time": int(pt.get("relative_time", 0)),
            }
            for pt in reply
        ]

    events_str = (
        events
        if isinstance(events, str)
        else json.dumps(events, separators=(",", ":"))
    )
    models_dict = dict(models or {})
    log_params_dict = dict(log_params or {})
    reply2_list = [dict(pt) for pt in (reply2 or [])]
    models2_dict = dict(models2 or {})

    payload: dict[str, Any] = {
        "modified_img_width": modified_img_width,
        "id": captcha_id,
        "mode": mode,
        "reply": norm_reply,
        "models": models_dict,
        "log_params": log_params_dict,
        "reply2": reply2_list,
        "models2": models2_dict,
        "drag_width": eff_drag_width,
        "version": version,
        "verify_id": verify_id,
        "verify_requests": [
            {
                "id": captcha_id,
                "modified_img_width": modified_img_width,
                "drag_width": eff_drag_width,
                "mode": mode,
                "reply": [dict(pt) for pt in norm_reply],
                "models": dict(models_dict),
                "reply2": [dict(pt) for pt in reply2_list],
                "models2": dict(models2_dict),
                "events": events_str,
            }
        ],
        "events": events_str,
    }
    if extra_body:
        payload.update(extra_body)
    return payload


def verify(transport: Any, *, captcha_id: str, mode: str,
           reply: Sequence[dict] | None = None,
           extra_body: dict | None = None,
           challenge_code: int | None = None,
           detail: str = "", subtype: str = "",
           modified_img_width: int | None = None,
           use_48: bool | None = False,
           verify_id: str = "",
           drag_width: int | None = None,
           bg_width: int | None = None,
           models: dict[str, Any] | None = None,
           log_params: dict[str, Any] | None = None,
           reply2: Sequence[dict[str, Any]] | None = None,
           models2: dict[str, Any] | None = None,
           events: str | dict[str, Any] = DEFAULT_48_EVENTS,
           edata_encoder: EdataEncoder | None = None,
           edata_decoder: EdataDecoder | None = None,
           edata: str | None = None) -> dict:
    """POST captcha/verify.

    Legacy mode (`use_48=False`, default) sends the 2024 plaintext JSON
    payload (`modified_img_width=552`) and best-effort attaches transport
    signing headers. Pass `use_48=None` to auto-select 48.x when
    `device.app_version >= 48`.

    48.x mode (`use_48=True` or auto on >=48) builds the live-captured iOS
    48.0.0 inner payload (`modified_img_width=288`, `drag_width=288`,
    `version=2`, `verify_id`, `verify_requests`, `events`), wraps it in
    ``{"edata": "<base64>"}`` via `edata_encoder` (or pre-encrypted
    `edata`), posts with `Content-Type: application/json; encoding=utf-8`
    and NO Argus/Gorgon signing, and optionally decrypts the response
    via `edata_decoder`.
    """
    device = transport.device
    eff_use_48 = _resolve_use_48(device, use_48)
    region = (getattr(device, "region", "") or "US").lower()
    host = _verify_host(region)
    params = _captcha_query_params(
        device,
        challenge_code=challenge_code,
        detail=detail,
        subtype=subtype or mode,
        mode=mode if eff_use_48 else "",
        verify_id=verify_id if eff_use_48 else "",
        use_48=eff_use_48,
    )
    headers = _captcha_headers(device, host, use_48=eff_use_48, method="POST")

    if eff_use_48:
        eff_width = H5_SLIDE_CSS_WIDTH if modified_img_width is None else modified_img_width
        inner = build_verify_payload_48(
            captcha_id=captcha_id,
            verify_id=verify_id,
            reply=reply or (),
            mode=mode,
            modified_img_width=eff_width,
            drag_width=drag_width,
            bg_width=bg_width,
            models=models,
            log_params=log_params,
            reply2=reply2,
            models2=models2,
            events=events,
            extra_body=extra_body,
        )
        eff_encoder = edata_encoder
        if eff_encoder is None and edata is None:
            eff_encoder = encode_edata_48
        wire_body = encode_edata_payload(inner, edata_encoder=eff_encoder, edata=edata)
        body_bytes = json.dumps(wire_body, separators=(",", ":")).encode()
    else:
        eff_width = NATIVE_SLIDE_IMG_WIDTH if modified_img_width is None else modified_img_width
        body: dict[str, Any] = {
            "modified_img_width": eff_width,
            "id": captcha_id,
            "mode": mode,
        }
        if reply is not None:
            body["reply"] = list(reply)
        if extra_body:
            body.update(extra_body)
        body_bytes = json.dumps(body).encode()

    from urllib.parse import urlencode
    qs = urlencode(params)
    url = f"https://{host}/captcha/verify?{qs}"

    if not eff_use_48:
        try:
            sign_hdrs, _ts = transport._sign_and_guard(
                query_string=qs, body=body_bytes, path="/captcha/verify",
                method="POST", use_full_sign=False,
            )
            headers.update(sign_hdrs)
        except Exception:
            pass

    client = _transport_http_client(transport)
    if client is not None:
        resp = client.request("POST", url, headers=headers, content=body_bytes)
        wire_resp = resp.json()
    else:
        import httpx
        resp = httpx.post(url, headers=headers, content=body_bytes, timeout=30.0)
        wire_resp = resp.json()

    if eff_use_48 and isinstance(wire_resp, dict) and wire_resp.get("edata"):
        return decode_edata_response(
            wire_resp, edata_decoder=edata_decoder or decode_edata_48,
        )
    return wire_resp


@dataclass
class VerifyResult:
    """Normalized result of parsing a ``POST /captcha/verify`` response."""

    passed: bool
    code: int | None = None
    msg_code: str = ""
    msg_sub_code: str = ""
    message: str = ""
    ticket: str = ""
    server_side_pass: bool = False
    error_msg: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def extract_ticket(verify_response: dict) -> str:
    """Best-effort extraction of whatever token the app would re-attach to
    the replayed original request.

    In 48.x iOS captures, ``POST /captcha/verify`` returns ``data: null``
    with ``code: 200, msg_sub_code: "success"`` and NO wire ticket (pass
    state is recorded server-side by ``verify_id``); in that case this
    returns ``""`` and callers should check ``parse_verify_response()`` /
    ``is_verify_success()``.
    """
    if not isinstance(verify_response, dict):
        return ""
    data = verify_response.get("data")
    data_dict = data if isinstance(data, dict) else {}
    for key in ("verify_ticket", "ticket", "verify_str", "pass_token"):
        val = verify_response.get(key) or data_dict.get(key)
        if val:
            return str(val)
    return str(data_dict.get("id", ""))


def parse_verify_response(
    verify_response: dict[str, Any],
    *,
    edata_decoder: EdataDecoder | None = None,
) -> VerifyResult:
    """Parse a 48.x or legacy ``POST /captcha/verify`` response.

    Recognizes:
      - 48.x server-side pass: ``code == 200`` and ``msg_sub_code == "success"``
        (with ``data is None``, no wire ticket required -> ``passed=True,
        server_side_pass=True``).
      - 48.x failure: ``code >= 400`` or ``msg_sub_code == "verify_err"`` or
        ``data.msg == "VerifyFailedErr"`` -> ``passed=False``.
      - Legacy ticket pass: non-empty ``extract_ticket(resp)`` -> ``passed=True``.
    """
    if not isinstance(verify_response, dict):
        return VerifyResult(passed=False)

    resp = (
        decode_edata_response(
            verify_response,
            edata_decoder=edata_decoder or decode_edata_48,
        )
        if verify_response.get("edata")
        else verify_response
    )

    code = _safe_int(resp.get("code"))
    msg_code = str(resp.get("msg_code") or "")
    msg_sub_code = str(resp.get("msg_sub_code") or "")
    message = str(resp.get("message") or "")
    data = resp.get("data")
    data_err = data.get("msg", "") if isinstance(data, dict) else ""

    if (
        msg_sub_code == "verify_err"
        or data_err == "VerifyFailedErr"
        or (code is not None and code >= 400)
    ):
        return VerifyResult(
            passed=False,
            code=code,
            msg_code=msg_code,
            msg_sub_code=msg_sub_code,
            message=message,
            error_msg=str(data_err or message),
            raw=resp,
        )

    ticket = extract_ticket(resp)
    if code == 200 and (
        msg_sub_code == "success" or (msg_code == "200" and data is None)
    ):
        return VerifyResult(
            passed=True,
            code=200,
            msg_code=msg_code,
            msg_sub_code=msg_sub_code,
            message=message,
            ticket=ticket,
            server_side_pass=not bool(ticket),
            raw=resp,
        )

    return VerifyResult(
        passed=bool(ticket),
        code=code,
        msg_code=msg_code,
        msg_sub_code=msg_sub_code,
        message=message,
        ticket=ticket,
        server_side_pass=False,
        raw=resp,
    )


def is_verify_success(
    verify_response: dict[str, Any],
    *,
    edata_decoder: EdataDecoder | None = None,
) -> bool:
    """Return True if ``verify_response`` represents a passed captcha check."""
    return parse_verify_response(verify_response, edata_decoder=edata_decoder).passed


# ---------------------------------------------------------------------
# Glue: detect -> fetch -> solve -> verify -> replay
# ---------------------------------------------------------------------

def solve_and_replay(transport: Any, original_request: Callable[..., dict],
                      response_json: dict, url: str = "", *,
                      image_fetcher: Callable[[str], bytes] | None = None,
                      use_48: bool | None = False,
                      edata_encoder: EdataEncoder | None = None,
                      edata_decoder: EdataDecoder | None = None,
                      drag_width: int = H5_SLIDE_CSS_WIDTH) -> dict:
    """Full loop matching the decompiled app's behavior: detect a challenge
    in `response_json` (the reply to `original_request`'s first call),
    solve it, verify it, then REPLAY `original_request()` (no args — the
    caller should pass a zero-arg closure over whatever it needs to
    resend the exact original request) and return that final response.

    Implements mode="slide" and mode="whirl" end-to-end (fetch, solve,
    verify). Whirl uses the H5 goofy-captcha two-ring rotation protocol
    (``url1`` outer ring + ``url2`` inner disc, angle = 360 * drag fraction).
    Other subtypes (3d/icon) raise NotImplementedError at the solve step,
    since their verify-body shapes are unconfirmed (see GAPS).

    `image_fetcher` defaults to a plain httpx GET of the challenge image
    URLs; override if the transport needs a specific client/proxy for
    that.
    """
    descriptor = detect_challenge(response_json, url=url)
    if not descriptor.present:
        return response_json  # nothing to solve; caller's original response stands

    if descriptor.kind == "twice_verify":
        raise NotImplementedError(
            "twice_verify (SMS/email re-auth) is a different flow than "
            "image captcha and is not implemented here."
        )

    eff_use_48 = _resolve_use_48(transport.device, use_48)
    detail = descriptor.decision_conf or descriptor.secondary_decision_conf
    challenge = fetch_challenge(
        transport,
        challenge_code=descriptor.challenge_code,
        detail=detail,
        use_48=eff_use_48,
        edata_decoder=edata_decoder,
    )
    parsed = parse_challenge_response(challenge, edata_decoder=edata_decoder)
    captcha_id = parsed["captcha_id"]
    question = parsed["question"]
    subtype = parsed["mode"]
    if subtype not in ("slide", "whirl"):
        raise NotImplementedError(
            f"subtype {subtype!r} verify-body shape is unconfirmed "
            "(see module GAPS) — only 'slide' and 'whirl' are implemented"
        )

    if image_fetcher is None:
        import httpx

        def image_fetcher(u: str) -> bytes:
            return httpx.get(u, timeout=30.0).content

    if subtype == "whirl":
        outer_bytes = parsed["bg_bytes"] or image_fetcher(question["url1"])
        inner_bytes = parsed["piece_bytes"] or image_fetcher(question["url2"])
        angle = solve_whirl(outer_bytes, inner_bytes)
        reply = gen_trajectory_whirl(angle, drag_width=drag_width)
        verify_resp = verify(
            transport,
            captcha_id=captcha_id,
            mode="whirl",
            reply=reply,
            modified_img_width=drag_width,
            challenge_code=descriptor.challenge_code,
            detail=detail,
            use_48=eff_use_48,
            verify_id=parsed["verify_id"] if eff_use_48 else "",
            drag_width=drag_width if eff_use_48 else None,
            edata_encoder=edata_encoder,
            edata_decoder=edata_decoder,
        )
    elif eff_use_48:
        bg_bytes = parsed["bg_bytes"] or image_fetcher(question["url1"])
        piece_bytes = parsed["piece_bytes"] or image_fetcher(question["url2"])
        offset = solve_slide(bg_bytes, piece_bytes)
        tip_y = parsed["tip_y"]
        bg_width = _image_width(bg_bytes, default=NATIVE_SLIDE_IMG_WIDTH)
        scaled_offset = scale_slide_offset(offset, bg_width=bg_width, drag_width=drag_width)
        reply = gen_trajectory_48(scaled_offset, tip_y)
        verify_resp = verify(
            transport,
            captcha_id=captcha_id,
            mode="slide",
            reply=reply,
            challenge_code=descriptor.challenge_code,
            detail=detail,
            modified_img_width=drag_width,
            use_48=True,
            verify_id=parsed["verify_id"],
            drag_width=drag_width,
            edata_encoder=edata_encoder,
            edata_decoder=edata_decoder,
        )
    else:
        bg_bytes = parsed["bg_bytes"] or image_fetcher(question["url1"])
        piece_bytes = parsed["piece_bytes"] or image_fetcher(question["url2"])
        offset = solve_slide(bg_bytes, piece_bytes)
        tip_y = parsed["tip_y"]
        reply = gen_trajectory(offset, tip_y)
        verify_resp = verify(
            transport,
            captcha_id=captcha_id,
            mode="slide",
            reply=reply,
            challenge_code=descriptor.challenge_code,
            detail=detail,
        )

    outcome = parse_verify_response(verify_resp, edata_decoder=edata_decoder)
    if not outcome.passed:
        raise RuntimeError(f"captcha verify did not pass: {verify_resp!r}")

    return original_request()


if __name__ == "__main__":
    # No-network self-test: parse a representative decision_conf challenge
    # response through detect_challenge() and print the descriptor.
    sample_decision_conf_response = {
        "message": "error",
        "data": {
            "verify_center_decision_conf": "eyJsb2dfaWQiOiAiMjAyNjA5MTExMjAwMDAwMDAxMjM0NTY3ODkiLCAiZGV0YWlsIjogInNhbXBsZSJ9",
            "verify_center_secondary_decision_conf": "",
        },
    }
    sample_url = "https://api16-normal-c-useast2a.tiktokv.com/passport/mobile/send_code/"

    sample_image_captcha_response = {
        "message": "error",
        "error_code": 1105,
        "data": {},
    }

    sample_success_response = {
        "status_code": 0,
        "message": "success",
        "follow_status": 1,
    }

    for label, resp, url in (
        ("decision_conf challenge", sample_decision_conf_response, sample_url),
        ("image captcha (error_code)", sample_image_captcha_response, sample_url),
        ("clean success (must be present=False)", sample_success_response, ""),
    ):
        d = detect_challenge(resp, url=url)
        print(f"[{label}]")
        print(f"  present={d.present} kind={d.kind!r} challenge_code={d.challenge_code} "
              f"triggered_by={d.triggered_by!r}")
        if d.decision_conf:
            print(f"  decision_conf={d.decision_conf[:40]}...")
        print()

    # Trajectory generator sanity check (no network).
    traj = gen_trajectory(offset=137, tip_y=42)
    print(f"[trajectory] {len(traj)} points, first={traj[0]}, last={traj[-1]}")
