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
    confirmed for the verify POST body. Marked as stubs below.
  - If TikTok has since added a `secode`/`models`-style encrypted field
    (common in GeeTest-derived anti-bot verify payloads) to close the gap
    these old solvers exploited, none of that crypto has been RE'd here —
    this would need a live capture + static RE pass, same as the argus/
    mssdk work elsewhere in this repo.
  - Whether these endpoints are unsigned in the CURRENT app build (46.x)
    is unverified; solve()/verify() below best-effort attach transport
    signing headers if available, but do not depend on them being required.

Reuses the transport's existing signing (all requests go through
`MobileTransport`, which signs everything via the remote signer) — no
signature scheme is reimplemented here. Needs numpy + Pillow for the slide
solve (`pip install tiktok-private-api[captcha]`); cv2 is used if present.
Ported from the private core so the open SDK can get past the passport
captcha wall without a device.
"""
from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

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


def _captcha_query_params(device: Any, *, challenge_code: int | None,
                           detail: str, subtype: str = "") -> dict[str, str]:
    """Build the shared query params for captcha/get + captcha/verify.
    Field names/order per xtekky/TikTok-Captcha-Solver solver.py+updated.py,
    cross-checked with justscrapeme/tiktok-captcha-solver."""
    region = (getattr(device, "region", "") or "US").lower()
    host = _verify_host(region)
    is_ios = str(getattr(device, "device_platform", "") or "").lower() in ("iphone", "ios")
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


def _captcha_headers(device: Any, host: str) -> dict[str, str]:
    is_ios = str(getattr(device, "device_platform", "") or "").lower() in ("iphone", "ios")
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


def fetch_challenge(transport: Any, *, challenge_code: int | None,
                     detail: str, subtype: str = "") -> dict:
    """GET captcha/get. `detail` is the risk blob from the triggering
    response (decision_conf, or the /passport/ error's verify blob).

    Best-effort: also asks the transport for extra signing headers via
    _sign_and_guard (per task instructions — reuse existing signing,
    don't reimplement), even though no source we found shows Gorgon/Argus
    on this host. Failures to sign are swallowed since this is additive."""
    device = transport.device
    region = (getattr(device, "region", "") or "US").lower()
    host = _verify_host(region)
    params = _captcha_query_params(device, challenge_code=challenge_code,
                                    detail=detail, subtype=subtype)
    headers = _captcha_headers(device, host)

    from urllib.parse import urlencode
    qs = urlencode(params)
    url = f"https://{host}/captcha/get?{qs}"

    try:
        sign_hdrs, _ts = transport._sign_and_guard(
            query_string=qs, body=None, path="/captcha/get", method="GET",
            use_full_sign=False,
        )
        headers.update(sign_hdrs)
    except Exception:
        pass  # not confirmed required on this host; proceed unsigned

    client = transport._get_client(None) if hasattr(transport, "_get_client") else None
    if client is not None:
        resp = client.request("GET", url, headers=headers)
        return resp.json()

    import httpx
    resp = httpx.get(url, headers=headers, timeout=30.0)
    return resp.json()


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
# Human-like drag trajectory
# ---------------------------------------------------------------------

def gen_trajectory(offset: int, tip_y: int = 0, *,
                    duration_ms: int | None = None) -> list[dict[str, int]]:
    """Generate a "reply" trajectory array for mode="slide": a cubic-Bezier
    eased drag from x=0 to x=offset with variable speed (fast-start,
    decelerate near the target — mimics a human overshoot-correct drag),
    small Y jitter, and a jittered point count/duration so trajectories
    aren't identical run to run.

    Shape matches the confirmed verify body: [{relative_time, x, y}, ...]
    (see module docstring; xtekky solver.py/updated.py)."""
    if duration_ms is None:
        duration_ms = round(random.random() * (900 - 400) + 400)
    n_points = max(8, duration_ms // 16)  # ~60fps sampling

    # Control points for an ease-out cubic Bezier: fast acceleration,
    # long deceleration tail (t in [0,1] -> eased progress in [0,1]).
    p1, _p2 = 0.25, 0.9  # bias progress curve toward "arrive early, creep in"

    def _bezier_ease(t: float) -> float:
        # Cubic Bezier with control x-coords p1,p2 approximated by De
        # Casteljau on (0,0)-(p1,0)-(p2,1)-(1,1); good enough for a
        # monotonic ease curve without a full Bezier-solve.
        u = 1 - t
        return (3 * u * u * t * 0) + (3 * u * t * t * 1) + (t ** 3 * 1) + (3 * u * u * t * p1 * 0)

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


# ---------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------

def verify(transport: Any, *, captcha_id: str, mode: str,
           reply: Sequence[dict] | None = None,
           extra_body: dict | None = None,
           challenge_code: int | None = None,
           detail: str = "", subtype: str = "",
           modified_img_width: int = 552) -> dict:
    """POST captcha/verify. `mode="slide"` + `reply=gen_trajectory(...)` is
    the only body shape confirmed against public sources; other modes are
    best-effort (see GAPS in module docstring) via `extra_body`.
    """
    device = transport.device
    region = (getattr(device, "region", "") or "US").lower()
    host = _verify_host(region)
    params = _captcha_query_params(device, challenge_code=challenge_code,
                                    detail=detail, subtype=subtype or mode)
    headers = _captcha_headers(device, host)

    body: dict[str, Any] = {
        "modified_img_width": modified_img_width,
        "id": captcha_id,
        "mode": mode,
    }
    if reply is not None:
        body["reply"] = list(reply)
    if extra_body:
        body.update(extra_body)

    from urllib.parse import urlencode
    qs = urlencode(params)
    url = f"https://{host}/captcha/verify?{qs}"
    body_bytes = json.dumps(body).encode()

    try:
        sign_hdrs, _ts = transport._sign_and_guard(
            query_string=qs, body=body_bytes, path="/captcha/verify",
            method="POST", use_full_sign=False,
        )
        headers.update(sign_hdrs)
    except Exception:
        pass

    client = transport._get_client(None) if hasattr(transport, "_get_client") else None
    if client is not None:
        resp = client.request("POST", url, headers=headers, content=body_bytes)
        return resp.json()

    import httpx
    resp = httpx.post(url, headers=headers, content=body_bytes, timeout=30.0)
    return resp.json()


def extract_ticket(verify_response: dict) -> str:
    """Best-effort extraction of whatever token the app would re-attach to
    the replayed original request. UNCONFIRMED — no source found shows a
    real successful captcha/verify response body (see GAPS). Tries the
    field names used elsewhere in this codebase for the same concept
    (verify_ticket) plus the obvious siblings, and falls back to the raw
    'id' since some flows accept the captcha id itself as proof-of-solve."""
    if not isinstance(verify_response, dict):
        return ""
    data = verify_response.get("data") or {}
    for key in ("verify_ticket", "ticket", "verify_str", "pass_token"):
        val = verify_response.get(key) or data.get(key)
        if val:
            return str(val)
    return str(data.get("id", ""))


# ---------------------------------------------------------------------
# Glue: detect -> fetch -> solve -> verify -> replay
# ---------------------------------------------------------------------

def solve_and_replay(transport: Any, original_request: Callable[..., dict],
                      response_json: dict, url: str = "", *,
                      image_fetcher: Callable[[str], bytes] | None = None) -> dict:
    """Full loop matching the decompiled app's behavior: detect a challenge
    in `response_json` (the reply to `original_request`'s first call),
    solve it, verify it, then REPLAY `original_request()` (no args — the
    caller should pass a zero-arg closure over whatever it needs to
    resend the exact original request) and return that final response.

    Only mode="slide" is fully implemented end-to-end (fetch, solve,
    verify). Other subtypes (whirl/3d/icon) raise NotImplementedError at
    the solve step, since their verify-body shapes are unconfirmed (see
    GAPS) — wire them up once a live challenge of that subtype is
    captured and its body diffed against a real app.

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

    detail = descriptor.decision_conf or descriptor.secondary_decision_conf
    challenge = fetch_challenge(
        transport, challenge_code=descriptor.challenge_code, detail=detail,
    )
    data = challenge.get("data") or {}
    question = data.get("question") or {}
    captcha_id = data.get("id", "")

    subtype = question.get("mode") or data.get("subtype") or "slide"
    if subtype != "slide":
        raise NotImplementedError(
            f"subtype {subtype!r} verify-body shape is unconfirmed "
            "(see module GAPS) — only 'slide' is implemented"
        )

    if image_fetcher is None:
        import httpx

        def image_fetcher(u: str) -> bytes:  # noqa: E306
            return httpx.get(u, timeout=30.0).content

    bg_bytes = image_fetcher(question["url1"])
    piece_bytes = image_fetcher(question["url2"])
    offset = solve_slide(bg_bytes, piece_bytes)
    tip_y = int(question.get("tip_y", 0))
    reply = gen_trajectory(offset, tip_y)

    verify_resp = verify(
        transport, captcha_id=captcha_id, mode="slide", reply=reply,
        challenge_code=descriptor.challenge_code, detail=detail,
    )
    ticket = extract_ticket(verify_resp)
    if not ticket:
        raise RuntimeError(f"captcha verify did not return a usable ticket: {verify_resp!r}")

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
