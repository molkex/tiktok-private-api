#!/usr/bin/env python3
"""Publish a mixed iOS carousel (2 static photos + 1 Live Photo) pure-HTTP.

Uses ``IOSClient.from_session(...)`` / ``AsyncIOSClient.from_session(...)`` directly
on an imported session — no physical iPhone, emulator, device-executor,
``enroll()``, or ``refresh_device_guard()`` is required. Publishes through
``/aweme/v1/create/photo/`` (the working iOS photo-mode endpoint) while
preserving ``music_id`` and verifying that the 3rd slide stays a Live Photo with
motion via ``verify_live_photo_slide(...)``.

Examples
--------
Offline dry run (validates files, parses ``.pvt`` bundle, prints endpoint & sample payload):

    python examples/ios_live_photo_carousel.py \\
        --static slide1.jpg --static slide2.jpg \\
        --live-pvt slide3.pvt \\
        --title "My Live Photo carousel" \\
        --music-id 7123456789 \\
        --dry-run

Live publish with a ``still + motion`` pair on an imported iOS session:

    export TIKTOKFLOW_API_KEY=...
    export TIKTOKFLOW_SESSION=/path/to/ios_session.json
    python examples/ios_live_photo_carousel.py \\
        --static slide1.jpg --static slide2.jpg \\
        --live-still slide3.heic --live-motion slide3.mov \\
        --title "Carousel with motion" \\
        --hashtags "fyp,livephoto" \\
        --music-id 7123456789 \\
        --privacy 1
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from tiktokflow.api.upload import (
    CREATE_PHOTO,
    LIVE_PHOTO_ORIGINAL_UPLOAD,
    LIVE_PHOTO_TYPE_LIVE,
    LIVE_PHOTO_TYPE_LOOP,
    LivePhotoSlide,
    inspect_live_photo_aweme,
    parse_pvt_bundle,
    verify_live_photo_slide,
)
from tiktokflow.ios import AsyncIOSClient, IOSClient


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Publish an iOS carousel (static photos + Live Photo) via pure-HTTP /aweme/v1/create/photo/.",
    )
    parser.add_argument(
        "--static",
        action="append",
        default=[],
        metavar="IMAGE",
        help="Static photo slide path (repeat twice for a 2+1 carousel).",
    )
    parser.add_argument(
        "--live-pvt",
        default="",
        metavar="BUNDLE.pvt",
        help="Apple .pvt Live Photo bundle directory for the Live Photo slide.",
    )
    parser.add_argument(
        "--live-still",
        default="",
        metavar="IMAGE",
        help="Still frame path (HEIC/JPEG/PNG) when passing a still+motion pair.",
    )
    parser.add_argument(
        "--live-motion",
        default="",
        metavar="VIDEO",
        help="Companion motion video path (MOV/MP4) when passing a still+motion pair.",
    )
    parser.add_argument(
        "--live-type",
        choices=("live", "loop"),
        default="live",
        help="Live Photo playback type: live=1 (default) or loop=2.",
    )
    parser.add_argument(
        "--title",
        required=True,
        help="Post caption text.",
    )
    parser.add_argument(
        "--hashtags",
        default="",
        help="Comma-separated hashtags (without or with leading #).",
    )
    parser.add_argument(
        "--music-id",
        default="",
        help="Optional TikTok music_id to attach to the carousel.",
    )
    parser.add_argument(
        "--privacy",
        default="1",
        help="Privacy mode: 0/public, 1/private (default), 2/friends, 4/only_subscriber.",
    )
    parser.add_argument(
        "--cover-index",
        type=int,
        default=0,
        help="0-based index of the cover slide (default: 0).",
    )
    parser.add_argument(
        "--session",
        default=os.environ.get("TIKTOKFLOW_SESSION", ""),
        help="Imported iOS session path, JSON string, cookie header, or sessionid (or TIKTOKFLOW_SESSION).",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("TIKTOKFLOW_API_KEY", ""),
        help="Signing server API key (or TIKTOKFLOW_API_KEY).",
    )
    parser.add_argument(
        "--signing-server",
        default=os.environ.get("TIKTOKFLOW_SIGNING_SERVER", ""),
        help="Optional signing server URL override (or TIKTOKFLOW_SIGNING_SERVER).",
    )
    parser.add_argument(
        "--proxy",
        default=os.environ.get("TIKTOKFLOW_PROXY", ""),
        help="Optional HTTP/SOCKS5 proxy URL (or TIKTOKFLOW_PROXY).",
    )
    parser.add_argument(
        "--region",
        default="",
        help="Optional ISO region override (e.g. DE, US, PL).",
    )
    parser.add_argument(
        "--build",
        default="",
        help="Optional iOS app build override (e.g. 48.2.0).",
    )
    parser.add_argument(
        "--verify-slide-index",
        type=int,
        default=-1,
        help="0-based slide index to verify as Live Photo with motion (default: last slide = Live Photo).",
    )
    parser.add_argument(
        "--async",
        dest="use_async",
        action="store_true",
        help="Use AsyncIOSClient.from_session(...) instead of sync IOSClient.from_session(...).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs and print the resolved endpoint and sample payload without making network calls.",
    )
    return parser


def _resolve_slides(args: argparse.Namespace) -> list[str | LivePhotoSlide]:
    lp_type = LIVE_PHOTO_TYPE_LOOP if args.live_type == "loop" else LIVE_PHOTO_TYPE_LIVE
    slides: list[str | LivePhotoSlide] = []

    for img in args.static:
        if not os.path.isfile(img):
            raise SystemExit(f"error: static photo not found: {img}")
        slides.append(img)

    has_pvt = bool(args.live_pvt)
    has_pair = bool(args.live_still or args.live_motion)
    if has_pvt and has_pair:
        raise SystemExit("error: pass either --live-pvt OR (--live-still + --live-motion), not both")
    if has_pvt:
        live_slide = parse_pvt_bundle(
            args.live_pvt,
            live_photo_type=lp_type,
            original=LIVE_PHOTO_ORIGINAL_UPLOAD,
        )
        slides.append(live_slide)
    elif has_pair:
        if not (args.live_still and args.live_motion):
            raise SystemExit("error: both --live-still and --live-motion are required together")
        if not os.path.isfile(args.live_still):
            raise SystemExit(f"error: live photo still image not found: {args.live_still}")
        if not os.path.isfile(args.live_motion):
            raise SystemExit(f"error: live photo motion video not found: {args.live_motion}")
        slides.append(
            LivePhotoSlide(
                still=args.live_still,
                motion=args.live_motion,
                live_photo_type=lp_type,
                original=LIVE_PHOTO_ORIGINAL_UPLOAD,
            )
        )
    else:
        raise SystemExit("error: provide a Live Photo via --live-pvt or --live-still + --live-motion")

    return slides


def _extract_aweme_id(resp: dict[str, Any]) -> str:
    if not isinstance(resp, dict):
        return ""
    aweme = resp.get("aweme") if isinstance(resp.get("aweme"), dict) else {}
    return str(resp.get("aweme_id") or aweme.get("aweme_id") or "")


def _parse_hashtags(raw: str) -> list[str]:
    return [part.strip().lstrip("#") for part in raw.split(",") if part.strip()]


def _dry_run_summary(
    slides: Sequence[str | LivePhotoSlide],
    *,
    args: argparse.Namespace,
    verify_idx: int,
) -> dict[str, Any]:
    sample_images: list[dict[str, Any]] = []
    for i, slide in enumerate(slides):
        if isinstance(slide, LivePhotoSlide):
            sample_images.append({
                "index": i,
                "kind": "live_photo",
                "still": Path(slide.still).name,
                "motion": Path(slide.motion).name,
                "payload_item": {
                    "uri": f"<imagex_uri_{i}>",
                    "width_px": 1080,
                    "height_px": 1920,
                    "alternate_text": slide.alt_text,
                    "subscription_info": {"is_preview": False},
                    "live_photo": {
                        "video_id": f"<vod_vid_{i}>",
                        "duration": 2.5,
                        "original": slide.original,
                        "live_photo_type": slide.live_photo_type,
                    },
                },
            })
        else:
            sample_images.append({
                "index": i,
                "kind": "static",
                "still": Path(slide).name,
                "payload_item": {
                    "uri": f"<imagex_uri_{i}>",
                    "width_px": 1080,
                    "height_px": 1920,
                    "alternate_text": "",
                    "subscription_info": {"is_preview": False},
                },
            })
    return {
        "dry_run": True,
        "endpoint": CREATE_PHOTO,
        "requires_device_guard": False,
        "requires_enroll": False,
        "slide_count": len(slides),
        "verify_slide_index": verify_idx,
        "title": args.title,
        "hashtags": _parse_hashtags(args.hashtags),
        "music_id": args.music_id,
        "privacy": args.privacy,
        "cover_index": args.cover_index,
        "slides": sample_images,
    }


def _client_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    kw: dict[str, Any] = {}
    if args.api_key:
        kw["api_key"] = args.api_key
    if args.signing_server:
        kw["signing_server"] = args.signing_server
    if args.proxy:
        kw["proxy"] = args.proxy
    if args.region:
        kw["region"] = args.region
    if args.build:
        kw["build"] = args.build
    return kw


def _publish_and_verify_sync(
    slides: Sequence[str | LivePhotoSlide],
    args: argparse.Namespace,
    verify_idx: int,
) -> tuple[bool, dict[str, Any]]:
    with IOSClient.from_session(args.session, **_client_kwargs(args)) as client:
        create_resp = client.upload.upload_photo(
            slides,
            title=args.title,
            hashtags=_parse_hashtags(args.hashtags),
            music_id=args.music_id,
            privacy=args.privacy,
            cover_index=args.cover_index,
        )
        aweme_id = _extract_aweme_id(create_resp)
        check_payload: dict[str, Any] = create_resp
        ok, slide_info = verify_live_photo_slide(check_payload, slide_index=verify_idx)
        if not ok and aweme_id:
            detail = client.video.detail(aweme_id)
            if isinstance(detail, dict):
                check_payload = detail
                ok, slide_info = verify_live_photo_slide(check_payload, slide_index=verify_idx)
        return ok, {
            "endpoint": CREATE_PHOTO,
            "aweme_id": aweme_id,
            "status_code": create_resp.get("status_code") if isinstance(create_resp, dict) else None,
            "verified_live_photo": ok,
            "slide": slide_info,
            "all_slides": inspect_live_photo_aweme(check_payload),
        }


async def _publish_and_verify_async(
    slides: Sequence[str | LivePhotoSlide],
    args: argparse.Namespace,
    verify_idx: int,
) -> tuple[bool, dict[str, Any]]:
    async with AsyncIOSClient.from_session(args.session, **_client_kwargs(args)) as client:
        create_resp = await client.upload.upload_photo(
            slides,
            title=args.title,
            hashtags=_parse_hashtags(args.hashtags),
            music_id=args.music_id,
            privacy=args.privacy,
            cover_index=args.cover_index,
        )
        aweme_id = _extract_aweme_id(create_resp)
        check_payload: dict[str, Any] = create_resp
        ok, slide_info = verify_live_photo_slide(check_payload, slide_index=verify_idx)
        if not ok and aweme_id:
            detail = await client.video.detail(aweme_id)
            if isinstance(detail, dict):
                check_payload = detail
                ok, slide_info = verify_live_photo_slide(check_payload, slide_index=verify_idx)
        return ok, {
            "endpoint": CREATE_PHOTO,
            "aweme_id": aweme_id,
            "status_code": create_resp.get("status_code") if isinstance(create_resp, dict) else None,
            "verified_live_photo": ok,
            "slide": slide_info,
            "all_slides": inspect_live_photo_aweme(check_payload),
        }


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    slides = _resolve_slides(args)
    verify_idx = args.verify_slide_index if args.verify_slide_index >= 0 else len(slides) - 1

    if args.dry_run:
        print(json.dumps(_dry_run_summary(slides, args=args, verify_idx=verify_idx), indent=2, ensure_ascii=False))
        return 0

    if not args.session:
        print("error: --session or TIKTOKFLOW_SESSION is required for live publishing", file=sys.stderr)
        return 2
    if not args.api_key:
        print("error: --api-key or TIKTOKFLOW_API_KEY is required for live publishing", file=sys.stderr)
        return 2

    if args.use_async:
        ok, report = asyncio.run(_publish_and_verify_async(slides, args, verify_idx))
    else:
        ok, report = _publish_and_verify_sync(slides, args, verify_idx)

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
