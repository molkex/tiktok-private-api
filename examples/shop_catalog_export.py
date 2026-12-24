#!/usr/bin/env python3
"""Search TikTok Shop products, optionally enrich them, and export to JSONL or CSV.

Built on :class:`tiktokflow.api.shop.ShopAPI` (via ``client.shop``). Works with
both Android and iOS clients (``--platform android|ios``).

.. note::
   TikTok Shop endpoints are **region-dependent** (US, GB/UK, and SEA markets
   such as ID, MY, PH, SG, TH, VN) and currently use offline-verified contract
   framing derived from static APK analysis until live-captured against a
   Shop-enabled region.

What it does
  * Searches products via ``client.shop.search_products(keyword, ...)``,
    paginating up to ``--limit`` unique items (stopping early if pagination
    exhausts or stalls).
  * Optionally enriches each product with:
      - ``--include-detail``  -> ``client.shop.product_detail``
      - ``--include-reviews`` -> ``client.shop.product_reviews``
      - ``--include-seller``  -> ``client.shop.seller_info`` (cached per seller_id)
  * Exports normalized records as JSONL (default) or CSV (``--format csv``) to
    ``--output PATH`` (written atomically) or stdout (omitted / ``-``).
  * Per-item enrichment errors are logged and captured in ``detail_error``,
    ``reviews_error``, or ``seller_error`` fields without aborting the export.
    ``AuthError`` and ``QuotaExceededError`` abort immediately.

Safe offline dry run
  ``--dry-run`` validates all CLI arguments, region framing, and proxy syntax
  without requiring an API key, making network calls, or writing output files.
  It prints a JSON execution plan to stdout and logs a summary to stderr.

Examples
  Dry run (completely offline, no API key required)::

      python examples/shop_catalog_export.py "wireless earbuds" \
          --region US --limit 25 --include-detail --include-seller \
          --format csv --output earbuds.csv --dry-run

  Live export to JSONL with seller enrichment::

      export TIKTOKFLOW_API_KEY=sk_live_...
      export TIKTOKFLOW_PROXY="http://user:pass@us-proxy.example:8080"
      python examples/shop_catalog_export.py "matcha whisk" \
          --region US --platform android --limit 40 \
          --include-detail --include-reviews --include-seller \
          --format jsonl --output out/matcha.jsonl

Exit codes: 0 success (including dry-run), 1 runtime/API/output error,
2 usage/config error, 3 auth error, 4 signing quota exhausted, 130 interrupted.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from tiktokflow import (
    DEFAULT_SIGNING_SERVER,
    SIGNING_SERVER_ENV,
    AuthError,
    QuotaExceededError,
    TikTokAPI,
    TikTokError,
)
from tiktokflow.api.shop import (
    PRODUCT_DETAIL_PATH,
    PRODUCT_REVIEWS_PATH,
    SEARCH_PRODUCTS_PATH,
    SELLER_INFO_PATH,
    SHOP_ENABLED_REGIONS,
    parse_product_detail,
    parse_product_list,
    parse_review_list,
    parse_seller_info,
)

LOG = logging.getLogger("shop_catalog_export")

API_KEY_ENV = "TIKTOKFLOW_API_KEY"
PROXY_ENV = "TIKTOKFLOW_PROXY"
SESSION_ENV = "TIKTOKFLOW_SESSION"

DEFAULT_REGION = "US"
DEFAULT_LIMIT = 20
DEFAULT_PAGE_SIZE = 20
DEFAULT_REVIEWS_LIMIT = 5
DEFAULT_TIMEOUT = 30.0

_BASE_CSV_COLUMNS: tuple[str, ...] = (
    "product_id",
    "title",
    "seller_id",
    "price",
    "currency",
    "sold_count",
    "rating",
    "region",
    "keyword",
    "source",
)
_DETAIL_CSV_COLUMNS: tuple[str, ...] = ("detail_error",)
_SELLER_CSV_COLUMNS: tuple[str, ...] = (
    "seller_name",
    "seller_rating",
    "seller_product_count",
    "seller_sold_count",
    "seller_follower_count",
    "seller_error",
)
_REVIEW_CSV_COLUMNS: tuple[str, ...] = (
    "review_count",
    "reviews_total",
    "reviews",
    "reviews_error",
)


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def redact_proxy(proxy: str) -> str:
    """Return a credential-free description of a proxy URL (scheme://host:port)."""
    raw = str(proxy or "").strip()
    if not raw:
        return "(none)"
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return "<invalid-proxy>"
    if not parsed.scheme or not parsed.hostname:
        return "<proxy>"
    host = parsed.hostname
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is not None:
        host = f"{host}:{port}"
    return f"{parsed.scheme}://{host}"


def normalize_region(region: str) -> str:
    """Validate and uppercase a 2-letter ISO country code."""
    cleaned = str(region or "").strip().upper()
    if len(cleaned) != 2 or not cleaned.isascii() or not cleaned.isalpha():
        raise ValueError(f"--region must be a 2-letter ISO country code, got {region!r}")
    return cleaned


def _safe_error_text(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:240]


def _normalize_search_item(item: Any, *, keyword: str, region: str, include_raw: bool) -> dict[str, Any] | None:
    """Convert one item from ``search_products`` into a normalized product record."""
    if not isinstance(item, dict):
        return None
    parsed = parse_product_detail(item)
    if not parsed:
        # Fallback for minimal search items containing only an id or title.
        product_id = item.get("product_id", item.get("id", ""))
        title = item.get("title", item.get("name", ""))
        if product_id in (None, "") and title in (None, ""):
            return None
        parsed = {
            "product_id": str(product_id or ""),
            "title": str(title or ""),
            "seller_id": str(item.get("seller_id", "") or ""),
            "price": item.get("price"),
            "currency": str(item.get("currency", "") or ""),
            "sold_count": item.get("sold_count", item.get("sales")),
            "rating": item.get("rating", item.get("rate")),
            "raw": item,
        }
    record: dict[str, Any] = {
        "product_id": parsed.get("product_id", ""),
        "title": parsed.get("title", ""),
        "seller_id": parsed.get("seller_id", ""),
        "price": parsed.get("price"),
        "currency": parsed.get("currency", ""),
        "sold_count": parsed.get("sold_count"),
        "rating": parsed.get("rating"),
        "region": region,
        "keyword": keyword,
        "source": "search",
    }
    if include_raw:
        record["raw"] = parsed.get("raw", item)
    return record


def _enrich_product(
    shop: Any,
    record: dict[str, Any],
    *,
    region: str,
    include_detail: bool,
    include_reviews: bool,
    reviews_limit: int,
    include_seller: bool,
    include_raw: bool,
    seller_cache: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Optionally enrich a product record with detail, reviews, and seller info."""
    product_id = str(record.get("product_id") or "").strip()

    if include_detail:
        if not product_id:
            record["detail_error"] = "missing product_id"
        else:
            try:
                detail_resp = shop.product_detail(product_id, region=region)
                detail = parse_product_detail(detail_resp)
                if detail:
                    for key in ("title", "seller_id", "price", "currency", "sold_count", "rating"):
                        val = detail.get(key)
                        if val not in (None, ""):
                            record[key] = val
                    record["source"] = "detail"
                    if include_raw:
                        record["detail_raw"] = detail.get("raw", detail_resp)
            except (AuthError, QuotaExceededError):
                raise
            except (TikTokError, ValueError, RuntimeError, OSError) as exc:
                msg = _safe_error_text(exc)
                record["detail_error"] = msg
                LOG.warning("product_detail failed for %s: %s", product_id, msg)

    if include_reviews:
        if not product_id:
            record["reviews_error"] = "missing product_id"
            record["review_count"] = 0
            record["reviews_total"] = None
            record["reviews"] = []
        else:
            try:
                reviews_resp = shop.product_reviews(
                    product_id,
                    cursor=0,
                    size=reviews_limit,
                    region=region,
                )
                parsed_reviews = parse_review_list(reviews_resp)
                items = parsed_reviews.get("reviews", [])
                record["review_count"] = len(items)
                record["reviews_total"] = parsed_reviews.get("total")
                record["reviews"] = items
            except (AuthError, QuotaExceededError):
                raise
            except (TikTokError, ValueError, RuntimeError, OSError) as exc:
                msg = _safe_error_text(exc)
                record["reviews_error"] = msg
                record["review_count"] = 0
                record["reviews_total"] = None
                record["reviews"] = []
                LOG.warning("product_reviews failed for %s: %s", product_id, msg)

    if include_seller:
        seller_id = str(record.get("seller_id") or "").strip()
        if not seller_id:
            record["seller_error"] = "missing seller_id"
        elif seller_id in seller_cache:
            record.update(seller_cache[seller_id])
        else:
            seller_fields: dict[str, Any] = {}
            try:
                seller_resp = shop.seller_info(seller_id, region=region)
                seller = parse_seller_info(seller_resp)
                if seller:
                    seller_fields = {
                        "seller_name": seller.get("name", ""),
                        "seller_rating": seller.get("rating"),
                        "seller_product_count": seller.get("product_count"),
                        "seller_sold_count": seller.get("sold_count"),
                        "seller_follower_count": seller.get("follower_count"),
                    }
                    if include_raw:
                        seller_fields["seller_raw"] = seller.get("raw", seller_resp)
            except (AuthError, QuotaExceededError):
                raise
            except (TikTokError, ValueError, RuntimeError, OSError) as exc:
                msg = _safe_error_text(exc)
                seller_fields = {"seller_error": msg}
                LOG.warning("seller_info failed for %s: %s", seller_id, msg)
            seller_cache[seller_id] = seller_fields
            record.update(seller_fields)

    return record


def collect_products(
    client: Any,
    keyword: str,
    *,
    region: str = DEFAULT_REGION,
    limit: int = DEFAULT_LIMIT,
    page_size: int = DEFAULT_PAGE_SIZE,
    sort_type: int = 0,
    include_detail: bool = False,
    include_reviews: bool = False,
    reviews_limit: int = DEFAULT_REVIEWS_LIMIT,
    include_seller: bool = False,
    include_raw: bool = True,
) -> list[dict[str, Any]]:
    """Search TikTok Shop products up to ``limit`` and optionally enrich them."""
    shop = client.shop
    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    cursor = 0

    while len(records) < limit:
        batch_size = min(page_size, limit - len(records))
        resp = shop.search_products(
            keyword,
            cursor=cursor,
            size=batch_size,
            sort_type=sort_type,
            region=region,
        )
        page = parse_product_list(resp)
        items = page.get("products", [])
        if not items:
            break

        for item in items:
            rec = _normalize_search_item(
                item,
                keyword=keyword,
                region=region,
                include_raw=include_raw,
            )
            if rec is None:
                continue
            pid = rec.get("product_id", "")
            if pid and pid in seen_ids:
                continue
            if pid:
                seen_ids.add(pid)
            records.append(rec)
            if len(records) >= limit:
                break

        if len(records) >= limit or not page.get("has_more"):
            break
        raw_next = page.get("cursor")
        if raw_next is None:
            break
        try:
            next_cursor = int(raw_next)
        except (TypeError, ValueError):
            break
        if next_cursor < 0 or next_cursor == cursor:
            LOG.warning("Pagination stalled at cursor %s; stopping search", cursor)
            break
        cursor = next_cursor

    if include_detail or include_reviews or include_seller:
        seller_cache: dict[str, dict[str, Any]] = {}
        for rec in records:
            _enrich_product(
                shop,
                rec,
                region=region,
                include_detail=include_detail,
                include_reviews=include_reviews,
                reviews_limit=reviews_limit,
                include_seller=include_seller,
                include_raw=include_raw,
                seller_cache=seller_cache,
            )

    return records


def _csv_columns(
    *,
    include_detail: bool,
    include_reviews: bool,
    include_seller: bool,
) -> list[str]:
    cols = list(_BASE_CSV_COLUMNS)
    if include_detail:
        cols.extend(_DETAIL_CSV_COLUMNS)
    if include_seller:
        cols.extend(_SELLER_CSV_COLUMNS)
    if include_reviews:
        cols.extend(_REVIEW_CSV_COLUMNS)
    return cols


def render_export(
    records: Sequence[dict[str, Any]],
    *,
    fmt: str,
    include_detail: bool = False,
    include_reviews: bool = False,
    include_seller: bool = False,
) -> str:
    """Serialize normalized product records as JSONL or CSV text."""
    if fmt == "jsonl":
        lines = [json.dumps(rec, ensure_ascii=False, separators=(",", ":")) for rec in records]
        return ("\n".join(lines) + "\n") if lines else ""
    if fmt == "csv":
        columns = _csv_columns(
            include_detail=include_detail,
            include_reviews=include_reviews,
            include_seller=include_seller,
        )
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for rec in records:
            row: dict[str, Any] = {}
            for col in columns:
                val = rec.get(col)
                if isinstance(val, (dict, list)):
                    row[col] = json.dumps(val, ensure_ascii=False, separators=(",", ":"))
                elif val is None:
                    row[col] = ""
                else:
                    row[col] = val
            writer.writerow(row)
        return buf.getvalue()
    raise ValueError(f"Unsupported output format: {fmt!r}")


def write_output(text: str, output_path: str) -> None:
    """Write export text to stdout (``""`` / ``"-"``) or atomically to a file."""
    target = str(output_path or "").strip()
    if not target or target == "-":
        sys.stdout.write(text)
        sys.stdout.flush()
        return

    path = Path(target).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def build_dry_run_plan(
    *,
    keyword: str,
    region: str,
    platform: str,
    limit: int,
    page_size: int,
    sort_type: int,
    include_detail: bool,
    include_reviews: bool,
    reviews_limit: int,
    include_seller: bool,
    fmt: str,
    output: str,
    proxy: str,
    include_raw: bool,
) -> dict[str, Any]:
    """Build an offline preview of the Shop search/export execution plan."""
    endpoints = [f"GET {SEARCH_PRODUCTS_PATH}"]
    if include_detail:
        endpoints.append(f"POST {PRODUCT_DETAIL_PATH} (per product)")
    if include_reviews:
        endpoints.append(f"POST {PRODUCT_REVIEWS_PATH} (per product, size={reviews_limit})")
    if include_seller:
        endpoints.append(f"GET {SELLER_INFO_PATH} (per unique seller_id)")
    return {
        "dry_run": True,
        "keyword": keyword,
        "region": region,
        "region_shop_enabled": region in SHOP_ENABLED_REGIONS,
        "platform": platform,
        "limit": limit,
        "page_size": page_size,
        "sort_type": sort_type,
        "enrichments": {
            "detail": include_detail,
            "reviews": include_reviews,
            "reviews_limit": reviews_limit if include_reviews else 0,
            "seller": include_seller,
        },
        "format": fmt,
        "output": output or "stdout",
        "include_raw": include_raw,
        "proxy": redact_proxy(proxy),
        "planned_endpoints": endpoints,
        "contract_note": (
            "TikTok Shop endpoints are region-dependent and use offline-verified "
            "contract framing until live-captured against a Shop-enabled region."
        ),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shop_catalog_export.py",
        description="Search TikTok Shop products, optionally enrich them, and export JSONL or CSV.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Shop-enabled regions: " + ", ".join(SHOP_ENABLED_REGIONS) + "\n"
            "Exit codes: 0 ok/dry-run, 1 runtime error, 2 usage/config, 3 auth, 4 quota, 130 interrupt."
        ),
    )
    parser.add_argument("keyword", nargs="?", default="", help="search keyword for TikTok Shop products")
    parser.add_argument("--keyword", dest="keyword_flag", default="", metavar="TEXT", help="search keyword (alternative to positional argument)")
    parser.add_argument("--region", default=DEFAULT_REGION, metavar="CC", help=f"2-letter ISO store region code (default: {DEFAULT_REGION})")
    parser.add_argument("--platform", choices=("android", "ios"), default="android", help="mobile client platform (default: android)")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, metavar="N", help=f"maximum number of products to export (default: {DEFAULT_LIMIT})")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE, metavar="N", help=f"results requested per search page, 1..100 (default: {DEFAULT_PAGE_SIZE})")
    parser.add_argument("--sort-type", type=int, default=0, metavar="N", help="Shop search sort_type parameter (default: 0)")
    parser.add_argument("--include-detail", action="store_true", help="enrich each product via shop.product_detail")
    parser.add_argument("--include-reviews", action="store_true", help="enrich each product via shop.product_reviews")
    parser.add_argument("--reviews-limit", type=int, default=DEFAULT_REVIEWS_LIMIT, metavar="N", help=f"reviews requested per product, 1..100 (default: {DEFAULT_REVIEWS_LIMIT})")
    parser.add_argument("--include-seller", action="store_true", help="enrich unique sellers via shop.seller_info")
    parser.add_argument("--format", choices=("jsonl", "csv"), default="jsonl", help="output serialization format (default: jsonl)")
    parser.add_argument("--output", default="", metavar="PATH", help="output file path, or '-' / omit for stdout")
    parser.add_argument("--no-raw", action="store_true", help="omit raw API payloads from JSONL records")
    parser.add_argument("--proxy", default="", metavar="URL", help=f"proxy URL (fallback: {PROXY_ENV})")
    parser.add_argument("--session", default="", metavar="SPEC", help=f"optional session file/cookie/sessionid (fallback: {SESSION_ENV})")
    parser.add_argument("--api-key", default="", help=f"signing API key (fallback: {API_KEY_ENV})")
    parser.add_argument("--signing-server", default="", help=f"signing server URL (fallback: {SIGNING_SERVER_ENV} or SDK default)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, metavar="SECONDS", help=f"HTTP timeout in seconds (default: {DEFAULT_TIMEOUT:g})")
    parser.add_argument("--dry-run", action="store_true", help="validate options and print the execution plan without API key, network, or file writes")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO", help="stderr log level (default: INFO)")
    return parser


def _resolve_keyword(args: argparse.Namespace) -> str:
    pos = str(args.keyword or "").strip()
    flag = str(args.keyword_flag or "").strip()
    if pos and flag:
        raise ValueError("Provide keyword either positionally or via --keyword, not both")
    kw = pos or flag
    if not kw:
        raise ValueError("Search keyword is required (positional argument or --keyword)")
    return kw


def _validate_args(args: argparse.Namespace) -> tuple[str, str]:
    keyword = _resolve_keyword(args)
    region = normalize_region(args.region)
    if args.limit < 1:
        raise ValueError("--limit must be >= 1")
    if not (1 <= args.page_size <= 100):
        raise ValueError("--page-size must be between 1 and 100")
    if not (1 <= args.reviews_limit <= 100):
        raise ValueError("--reviews-limit must be between 1 and 100")
    if args.timeout <= 0:
        raise ValueError("--timeout must be > 0")
    return keyword, region


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)

    try:
        keyword, region = _validate_args(args)
    except ValueError as exc:
        LOG.error("%s", exc)
        return 2

    if region not in SHOP_ENABLED_REGIONS:
        LOG.warning(
            "Region %s is not in known Shop-enabled regions (%s)",
            region,
            ", ".join(SHOP_ENABLED_REGIONS),
        )

    proxy = (args.proxy or os.environ.get(PROXY_ENV, "")).strip()
    include_raw = not args.no_raw

    if args.dry_run:
        plan = build_dry_run_plan(
            keyword=keyword,
            region=region,
            platform=args.platform,
            limit=args.limit,
            page_size=args.page_size,
            sort_type=args.sort_type,
            include_detail=args.include_detail,
            include_reviews=args.include_reviews,
            reviews_limit=args.reviews_limit,
            include_seller=args.include_seller,
            fmt=args.format,
            output=args.output,
            proxy=proxy,
            include_raw=include_raw,
        )
        LOG.info(
            "Dry run: no network requests and no files written "
            "(keyword=%r region=%s platform=%s limit=%d format=%s output=%s proxy=%s)",
            keyword,
            region,
            args.platform,
            args.limit,
            args.format,
            plan["output"],
            plan["proxy"],
        )
        sys.stdout.write(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
        sys.stdout.flush()
        return 0

    api_key = (args.api_key or os.environ.get(API_KEY_ENV, "")).strip()
    if not api_key:
        LOG.error("Missing API key: pass --api-key or set %s", API_KEY_ENV)
        return 2

    signing_server = (
        args.signing_server
        or os.environ.get(SIGNING_SERVER_ENV, "")
        or DEFAULT_SIGNING_SERVER
    ).strip()
    session = (args.session or os.environ.get(SESSION_ENV, "")).strip() or None

    client: Any | None = None
    try:
        client = TikTokAPI(
            api_key,
            signing_server=signing_server,
            platform=args.platform,
            proxy=proxy or None,
            session=session,
            region=region,
            timeout=args.timeout,
        )
        records = collect_products(
            client,
            keyword,
            region=region,
            limit=args.limit,
            page_size=args.page_size,
            sort_type=args.sort_type,
            include_detail=args.include_detail,
            include_reviews=args.include_reviews,
            reviews_limit=args.reviews_limit,
            include_seller=args.include_seller,
            include_raw=include_raw,
        )
        payload = render_export(
            records,
            fmt=args.format,
            include_detail=args.include_detail,
            include_reviews=args.include_reviews,
            include_seller=args.include_seller,
        )
        write_output(payload, args.output)
        LOG.info(
            "Exported %d product(s) as %s to %s",
            len(records),
            args.format,
            args.output or "stdout",
        )
        return 0
    except QuotaExceededError as exc:
        LOG.error(
            "Signing quota exhausted: plan=%s limit=%s remaining=%s reset_at=%s",
            exc.plan or "unknown",
            exc.limit,
            exc.remaining,
            exc.reset_at or "unknown",
        )
        return 4
    except AuthError as exc:
        LOG.error("Authentication failed: %s", exc)
        return 3
    except KeyboardInterrupt:
        LOG.error("Interrupted")
        return 130
    except (TikTokError, ValueError, OSError, RuntimeError) as exc:
        LOG.error("Export failed: %s", _safe_error_text(exc))
        return 1
    finally:
        if client is not None and hasattr(client, "close"):
            try:
                client.close()
            except Exception:  # pragma: no cover - best-effort cleanup
                LOG.debug("client.close() failed", exc_info=True)


if __name__ == "__main__":
    raise SystemExit(main())
