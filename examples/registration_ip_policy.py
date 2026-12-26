#!/usr/bin/env python3
"""W105-A example: pre-flight IP/geo validation for a zero-device registration.

Usage:
    TIKTOKFLOW_PROXY="http://user:pass@host:port" python examples/registration_ip_policy.py --platform ios --region PL
    python examples/registration_ip_policy.py --platform android --region PL --proxy-file /path/proxies.txt --account acc-1

The script never prints proxy URLs or raw IPs: only scheme://***@host:port,
masked IPs, egress-IP hashes and policy issue codes.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tiktokflow.android.device import Device  # noqa: E402
from tiktokflow.core.network_policy import (  # noqa: E402
    ProxyPool,
    align_device_to_egress,
    mask_proxy_url,
    probe_egress,
    validate_registration_profile,
)
from tiktokflow.ios.device import IOSDevice  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--platform", choices=["ios", "android"], default="ios")
    ap.add_argument("--region", default="PL")
    ap.add_argument("--app-version", default="")
    ap.add_argument("--proxy", default=os.environ.get("TIKTOKFLOW_PROXY", ""))
    ap.add_argument("--proxy-file", default="", help="file with one proxy URL per line; uses --account with ProxyPool")
    ap.add_argument("--account", default="", help="account key for ProxyPool lease (requires --proxy-file)")
    ap.add_argument("--ledger", default="", help="optional JSON ledger path for ProxyPool (no credentials stored)")
    ap.add_argument("--country", default="", help="required egress country for ProxyPool lease")
    ap.add_argument("--require-mobile", action="store_true")
    ap.add_argument("--max-latency-ms", type=int, default=1500)
    args = ap.parse_args()

    proxy = args.proxy
    if args.proxy_file:
        if not args.account:
            ap.error("--proxy-file requires --account")
        with open(args.proxy_file, encoding="utf-8") as fh:
            proxies = [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
        pool = ProxyPool(proxies, ledger_path=args.ledger or None, max_accounts_per_proxy=1, cooldown_s=86400.0)
        lease = pool.lease(args.account, country=args.country or args.region,
                           allow_datacenter=False, require_mobile=args.require_mobile)
        proxy = lease.proxy
        print("lease:", json.dumps(lease.safe_dict(), ensure_ascii=False))

    if not proxy:
        print("error: pass --proxy / TIKTOKFLOW_PROXY or --proxy-file", file=sys.stderr)
        return 2

    region = args.region.upper()
    if args.platform == "ios":
        device = IOSDevice(region=region, store_country_code=region, app_version=args.app_version or "48.3.0")
    else:
        device = Device(region=region, app_version=args.app_version or "48.2.4")

    egress = probe_egress(proxy, use_cache=False)
    print("proxy:", mask_proxy_url(proxy))
    print("egress:", json.dumps(egress.safe_dict() if egress else None, ensure_ascii=False))
    if egress is not None and egress.country == region:
        align_device_to_egress(device, egress, sync_carrier=True)
    report = validate_registration_profile(
        device, egress=egress, expected_country=region,
        require_mobile=args.require_mobile, max_latency_ms=args.max_latency_ms,
    )
    print("report:", json.dumps(report.safe_dict(), ensure_ascii=False, indent=1))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
