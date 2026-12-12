"""Live zero-device smoke test: read -> enroll -> write -> register.

Needs a signing API key and (strongly recommended) a residential proxy:

    export TIKTOKFLOW_API_KEY=...
    python examples/zero_device_smoke.py --proxy http://user:pass@host:port --platform android

What it does, in order:
  1. reads one video + one profile (proves transport, signing, TLS)
  2. runs the MSSDK cold start (proves the enrollment chain answers)
  3. optionally attempts a sticky write you name on the command line
  4. optionally registers an email account through mail.tm

Nothing here is asserted as 'works': every step prints its raw outcome so a
failure is visible instead of being swallowed.
"""
from __future__ import annotations

import argparse
import json
import os

from tiktokflow import TikTokAPI


def _show(label, value):
    text = json.dumps(value, ensure_ascii=False)[:400] if isinstance(value, (dict, list)) else str(value)
    print(f"[{label}] {text}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", default="android", choices=["android", "ios"])
    ap.add_argument("--proxy", default=os.environ.get("TIKTOKFLOW_PROXY", ""))
    ap.add_argument("--region", default="US")
    ap.add_argument("--api-key", default=os.environ.get("TIKTOKFLOW_API_KEY", ""))
    ap.add_argument("--register", action="store_true", help="also try email registration")
    ap.add_argument("--write", default="", help="follow|like + target id")
    args = ap.parse_args()

    tt = TikTokAPI(
        api_key=args.api_key,
        platform=args.platform,
        region=args.region,
        proxy=args.proxy or None,
    )
    try:
        _show("feed", tt.feed.for_you(count=1))
        _show("enroll", tt.enroll(include_dc=True).to_dict())

        if args.register:
            from tiktokflow.api.registration import register_email_account
            from tiktokflow.core.mailbox import MailTm

            mailbox = MailTm()
            result = register_email_account(tt, mailbox=mailbox, password="Smoke-" + os.urandom(6).hex())
            _show("register", result.to_dict())

        if args.write:
            kind, _, target = args.write.partition(":")
            if kind == "like":
                action = lambda: tt.social.like(aweme_id=target)
                verify = lambda: any(str(v.get("aweme_id")) == target for v in tt.video.liked())
            else:
                action = lambda: tt.social.follow(user_id=target)
                verify = lambda: any(str(v.get("user_id")) == target for v in tt.user.following_list())
            _show("write", tt.write_sticky(action, verify).to_dict())
    finally:
        tt.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
