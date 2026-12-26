#!/usr/bin/env python3
"""iOS 48.3.0 pure-HTTP publish and Passport IDV (2135) handling example.

Demonstrates three ``v0.9.10`` workflows on an imported iOS session:

1. Importing a session with ``IOSClient.from_session(..., build="48.3.0",
   network_region=...)`` and switching egress alignment via
   ``client.device.set_network_region(...)`` without altering store region.
2. Publishing via iOS ``48.3.0`` wire parity (live-verified on imported iOS
   sessions through the prod signing service):
   - Photo carousel: ``upload_photo(..., photo_payload_mode="v084", gzip_body=True)``
   - Mixed Live Photo carousel: ``LivePhotoSlide(still=..., motion=...)``
   - Video: ``upload_video(..., video_parity=True, gzip_body=True)``
3. Handling Passport IDV ``error_code=2135`` (``IdentityVerificationRequired``):
   - ``idv_challenges()`` is **live-verified** (read-only factor probe).
   - ``idv_authenticate()`` + ``replay_login()`` are **covered by offline tests
     only** (run interactively only with a real account verification factor).

Examples
--------
Offline dry run (validates arguments, prints planned calls, zero network):

    python examples/ios_publish_and_idv.py --mode photo --photo slide1.jpg --dry-run
    python examples/ios_publish_and_idv.py --mode live-photo \\
        --photo slide1.jpg --live-still slide2.heic --live-motion slide2.mov --dry-run
    python examples/ios_publish_and_idv.py --mode video --video clip.mp4 --dry-run
    python examples/ios_publish_and_idv.py --mode idv-demo --email user@example.com --dry-run

Live publish using an imported iOS session:

    export TIKTOKFLOW_API_KEY=...
    export TIKTOKFLOW_SESSION=/path/to/ios_session.json
    python examples/ios_publish_and_idv.py \\
        --mode photo --photo slide1.jpg --network-region DE --title "Hello" --privacy 1
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from tiktokflow.api.passport import PassportAPI, idv_factor, idv_factors
from tiktokflow.api.upload import LivePhotoSlide
from tiktokflow.errors import IdentityVerificationRequired
from tiktokflow.ios import IOSClient


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="iOS 48.3.0 publish (photo / Live Photo / video) and IDV 2135 handling example.",
    )
    parser.add_argument(
        "--mode",
        choices=("photo", "live-photo", "video", "idv-demo"),
        required=True,
        help="Workflow to run or preview.",
    )
    parser.add_argument(
        "--session",
        default=os.environ.get("TIKTOKFLOW_SESSION", ""),
        help="Path to imported iOS session JSON (or set TIKTOKFLOW_SESSION).",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("TIKTOKFLOW_API_KEY", ""),
        help="Signing API key (or set TIKTOKFLOW_API_KEY).",
    )
    parser.add_argument(
        "--network-region",
        default="DE",
        help="Proxy egress ISO country code (keeps account store region unchanged).",
    )
    parser.add_argument("--proxy", default="", help="Optional HTTP/SOCKS5 proxy URL.")
    parser.add_argument("--title", default="Demo post", help="Caption for photo/video publish.")
    parser.add_argument("--privacy", default="1", help="Privacy mode: 0 public, 1 private, 2 friends, 4 subscribers.")
    parser.add_argument("--photo", action="append", default=[], help="Static image path (repeatable).")
    parser.add_argument("--live-still", default="", help="Still image path for LivePhotoSlide.")
    parser.add_argument("--live-motion", default="", help="Motion MOV/MP4 path for LivePhotoSlide.")
    parser.add_argument("--video", default="", help="Video MP4/MOV path for --mode video.")
    parser.add_argument("--email", default="", help="Account email for --mode idv-demo.")
    parser.add_argument("--password", default=os.environ.get("TIKTOK_LOGIN_PASSWORD", ""), help="Password for --mode idv-demo.")
    parser.add_argument("--idv-code", default="", help="Optional OTP code to submit via idv_authenticate().")
    parser.add_argument("--dry-run", action="store_true", help="Print the request plan without network calls.")
    return parser


def handle_login_with_idv(
    client: IOSClient,
    *,
    email: str,
    password: str,
    idv_code: str = "",
) -> dict[str, Any]:
    """Attempt iOS 48.3.0 login and handle IdentityVerificationRequired (2135)."""
    resp = client.passport.user_login(email=email, password=password)
    try:
        return PassportAPI.raise_if_idv(resp)
    except IdentityVerificationRequired as exc:
        # Read-only factor probe (live-verified on iOS 48.3.0).
        challenges = client.passport.idv_challenges(exc.passport_ticket)
        factors = idv_factors(challenges) or idv_factors(exc.decision_conf)
        chosen = idv_factor(challenges, factor="email") or idv_factor(exc.decision_conf, factor="email")

        result: dict[str, Any] = {
            "status": "idv_required",
            "code": exc.code,
            "need_replay": exc.need_replay,
            "factors": [f.get("factor") for f in factors],
            "verification_note": "idv_challenges live-verified; idv_authenticate+replay_login offline-tested",
        }
        if not chosen or not chosen.get("pseudo_id") or chosen.get("type") is None:
            return result

        if not idv_code:
            # Trigger send-code step only when explicitly requested by caller logic.
            result["next_step"] = (
                "Re-run with --idv-code after requesting/receiving the OTP via "
                "client.passport.idv_authenticate(..., action=3)"
            )
            return result

        # Verify email OTP (action=4) — covered by offline tests only.
        auth_resp = client.passport.idv_authenticate(
            exc.passport_ticket,
            chosen["pseudo_id"],
            int(chosen["type"]),
            action=4,
            code=idv_code,
        )
        result["authenticate_response"] = auth_resp

        if exc.need_replay:
            # Replay login with issued tickets — covered by offline tests only.
            result["replay_response"] = client.passport.replay_login(
                email=email,
                password=password,
                passport_ticket=exc.passport_ticket,
                verify_ticket=exc.verify_ticket,
            )
        return result


def _plan(args: argparse.Namespace) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "mode": args.mode,
        "build": "48.3.0",
        "network_region": args.network_region,
        "dry_run": True,
    }
    if args.mode == "photo":
        plan["call"] = "client.upload.upload_photo(paths, photo_payload_mode='v084', gzip_body=True)"
        plan["slides"] = args.photo
        plan["verification"] = "live-verified on imported iOS sessions through prod sign-service"
    elif args.mode == "live-photo":
        plan["call"] = (
            "client.upload.upload_photo([*static, LivePhotoSlide(still, motion)], "
            "photo_payload_mode='v084', gzip_body=True)"
        )
        plan["slides"] = [*args.photo, {"still": args.live_still, "motion": args.live_motion}]
        plan["verification"] = "live-verified on imported iOS sessions through prod sign-service"
    elif args.mode == "video":
        plan["call"] = "client.upload.upload_video(path, video_parity=True, gzip_body=True)"
        plan["video"] = args.video
        plan["verification"] = "live-verified on imported iOS sessions through prod sign-service"
    else:
        plan["call"] = "handle_login_with_idv(client, email=..., password=..., idv_code=...)"
        plan["verification"] = "idv_challenges live-verified; idv_authenticate + replay_login offline tests only"
    return plan


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.dry_run:
        print(json.dumps(_plan(args), indent=2))
        return 0

    if not args.api_key or not args.session:
        print("Set --api-key/TIKTOKFLOW_API_KEY and --session/TIKTOKFLOW_SESSION (or pass --dry-run).", file=sys.stderr)
        return 2

    session_data = json.loads(Path(args.session).read_text(encoding="utf-8"))
    client = IOSClient.from_session(
        session_data,
        api_key=args.api_key,
        build="48.3.0",
        network_region=args.network_region,
        proxy=args.proxy or None,
    )
    # Can also be updated dynamically if the proxy egress country changes:
    if args.network_region:
        client.device.set_network_region(args.network_region)

    if args.mode == "photo":
        if not args.photo:
            print("--photo is required for --mode photo", file=sys.stderr)
            return 2
        res = client.upload.upload_photo(
            args.photo,
            title=args.title,
            privacy=args.privacy,
            photo_payload_mode="v084",
            gzip_body=True,
        )
    elif args.mode == "live-photo":
        if not args.live_still or not args.live_motion:
            print("--live-still and --live-motion are required for --mode live-photo", file=sys.stderr)
            return 2
        slides: list[Any] = [
            *args.photo,
            LivePhotoSlide(still=args.live_still, motion=args.live_motion),
        ]
        res = client.upload.upload_photo(
            slides,
            title=args.title,
            privacy=args.privacy,
            photo_payload_mode="v084",
            gzip_body=True,
        )
    elif args.mode == "video":
        if not args.video:
            print("--video is required for --mode video", file=sys.stderr)
            return 2
        res = client.upload.upload_video(
            args.video,
            title=args.title,
            privacy=args.privacy,
            video_parity=True,
            gzip_body=True,
        )
    else:
        if not args.email or not args.password:
            print("--email and --password (or TIKTOK_LOGIN_PASSWORD) are required for --mode idv-demo", file=sys.stderr)
            return 2
        res = handle_login_with_idv(
            client,
            email=args.email,
            password=args.password,
            idv_code=args.idv_code,
        )

    print(json.dumps(res, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
