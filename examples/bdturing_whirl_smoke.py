"""Live smoke helper for the 48.x bdturing Whirl/Rotate captcha path.

The whirl URL is served by ``GET /captcha/get`` only when TikTok's risk
engine selects ``mode="whirl"`` (it is not guaranteed from a plain GET —
most requests return ``slide``). Point this script at a PL/MadFrog proxy and
run it only when you have a proxy; it is intentionally NOT part of the
offline test suite.

Usage::

    set -a; source ~/.secrets.env; set +a
    python examples/bdturing_whirl_smoke.py --proxy "$AGY_PROXY_PL_URL"

or pass ``--proxy`` explicitly (never commit proxy credentials). No tokens,
challenge IDs, cookies or proxy URLs are printed. The script fetches one
48.x challenge, decrypts the ChaCha20 ``edata`` envelope, runs
``solve_whirl`` + ``gen_trajectory_whirl``, submits ``POST /captcha/verify``
with encrypted ``{"edata": ...}`` and reports only the normalized outcome.
"""
from __future__ import annotations

import argparse
import os
import sys

import httpx

from tiktokflow.core import bdturing
from tiktokflow.ios.device import IOSDevice


class _ProxyTransport:
    """Minimal transport surface used by bdturing's 48.x helpers."""

    def __init__(self, device: IOSDevice, proxy: str = ""):
        self.device = device
        self.client = httpx.Client(
            proxy=proxy or None,
            timeout=30.0,
            follow_redirects=True,
        )

    def _get_client(self, _proxy):
        return self.client

    def close(self) -> None:
        self.client.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--proxy",
        default=os.environ.get("AGY_PROXY_PL_URL")
        or os.environ.get("TIKTOKFLOW_PROXY", ""),
        help="PL proxy URL (defaults to AGY_PROXY_PL_URL / TIKTOKFLOW_PROXY)",
    )
    ap.add_argument("--region", default="PL")
    ap.add_argument("--drag-width", type=int, default=bdturing.H5_SLIDE_CSS_WIDTH)
    ap.add_argument("--mode", default="whirl", help="requested mode (server may still return slide)")
    ap.add_argument("--detail", default="", help="risk blob from a live challenge trigger, if any")
    args = ap.parse_args(argv)

    if not args.proxy:
        print("no proxy configured: set AGY_PROXY_PL_URL or pass --proxy", file=sys.stderr)
        return 2

    device = IOSDevice(region=args.region)
    transport = _ProxyTransport(device, args.proxy)
    try:
        challenge = bdturing.fetch_challenge(
            transport,
            challenge_code=None,
            detail=args.detail,
            mode=args.mode,
            use_48=True,
        )
        parsed = bdturing.parse_challenge_response(challenge)
        print(
            f"challenge: mode={parsed['mode']!r} "
            f"verify_id={'present' if parsed['verify_id'] else 'missing'} "
            f"objects={'embedded' if parsed['bg_bytes'] else 'url'}"
        )
        if parsed["mode"] != "whirl":
            print(
                "server returned mode="
                f"{parsed['mode']!r}; whirl is assigned server-side. Re-run with a "
                "live whirl challenge/decision_conf to exercise solve_whirl."
            )
            return 2

        question = parsed["question"]
        outer = parsed["bg_bytes"] or transport.client.get(question["url1"]).content
        inner = parsed["piece_bytes"] or transport.client.get(question["url2"]).content
        angle = bdturing.solve_whirl(outer, inner)
        reply = bdturing.gen_trajectory_whirl(angle, drag_width=args.drag_width)
        verify_resp = bdturing.verify(
            transport,
            captcha_id=parsed["captcha_id"],
            mode="whirl",
            reply=reply,
            challenge_code=parsed["challenge_code"],
            detail=args.detail,
            verify_id=parsed["verify_id"],
            modified_img_width=args.drag_width,
            drag_width=args.drag_width,
            use_48=True,
        )
        outcome = bdturing.parse_verify_response(verify_resp)
        print(
            f"angle={angle} drag_x={reply[-1]['x']}/{args.drag_width} "
            f"passed={outcome.passed} code={outcome.code} "
            f"msg_sub_code={outcome.msg_sub_code!r}"
        )
        return 0 if outcome.passed else 1
    finally:
        transport.close()


if __name__ == "__main__":
    raise SystemExit(main())
