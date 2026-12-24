"""TikTok Shop read endpoints (product detail, reviews, seller catalog, search).

.. note::
   TikTok Shop endpoints are **region-dependent** (primarily available in
   US, GB/UK, and SEA markets such as ID, MY, PH, SG, TH, VN). Requests must
   be routed with a matching region/proxy/store-region cookie.

   **Contract status:** Endpoint paths are derived from static APK analysis
   (46.4.3). Request bodies, query parameters, and response parsers in this
   module use **offline-verified contract framing** and should be treated as
   provisional until live-captured against a Shop-enabled region.

Platform-agnostic: works identically with both Android and iOS transports
(sync :class:`MobileTransport` and async :class:`AsyncMobileTransport`).
"""
from __future__ import annotations

import json
from typing import Any

from ..core.constants import SEARCH_BASE, USDS_BASE
from ..errors import AuthError, ServerError
from ..transport.async_base import AsyncMobileTransport
from ..transport.base import MobileTransport

PRODUCT_DETAIL_PATH = "/api/v1/shop/product_info/get"
PRODUCT_REVIEWS_PATH = "/api/v1/shop_review/list"
SELLER_PRODUCTS_PATH = "/api/shop/v1/product/list"
SELLER_INFO_PATH = "/api/shop/v1/homepage/get"
SEARCH_PRODUCTS_PATH = "/aweme/v1/search/single/ecom/"

SHOP_ENABLED_REGIONS: tuple[str, ...] = (
    "US",
    "GB",
    "UK",
    "ID",
    "MY",
    "PH",
    "SG",
    "TH",
    "VN",
)


def _require_id(value: str | int, name: str) -> str:
    """Validate a required identifier (product_id / seller_id)."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{name} must be a non-empty string or integer")
    if isinstance(value, int):
        if value <= 0:
            raise ValueError(f"{name} must be > 0, got {value}")
        return str(value)
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a non-empty string or integer, got {type(value).__name__}")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{name} must not be empty")
    return cleaned


def _require_keyword(keyword: str) -> str:
    """Validate a non-empty search keyword."""
    if not isinstance(keyword, str):
        raise ValueError(f"keyword must be a non-empty string, got {type(keyword).__name__}")
    cleaned = keyword.strip()
    if not cleaned:
        raise ValueError("keyword must not be empty")
    return cleaned


def _validate_pagination(cursor: int, size: int) -> tuple[int, int]:
    """Validate pagination cursor (>= 0) and page size (1..100)."""
    if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
        raise ValueError(f"cursor must be a non-negative integer, got {cursor!r}")
    if isinstance(size, bool) or not isinstance(size, int) or not (1 <= size <= 100):
        raise ValueError(f"size must be an integer between 1 and 100, got {size!r}")
    return cursor, size


def _resolve_region(region: str | None, device: Any | None = None) -> tuple[str, bool]:
    """Return ``(normalized_region, was_explicit)`` for Shop region framing."""
    if region is not None:
        if not isinstance(region, str):
            raise ValueError(f"region must be a 2-letter ISO country code, got {region!r}")
        cleaned = region.strip().upper()
        if not cleaned or len(cleaned) != 2 or not cleaned.isascii() or not cleaned.isalpha():
            raise ValueError(f"region must be a 2-letter ISO country code, got {region!r}")
        return cleaned, True
    dev_region = str(getattr(device, "region", "") or "").strip().upper()
    if len(dev_region) == 2 and dev_region.isascii() and dev_region.isalpha():
        return dev_region, False
    return "", False


def _json_request_kwargs(
    payload: dict[str, Any],
    *,
    resolved_region: str,
    explicit_region: bool,
) -> tuple[bytes, dict[str, str]]:
    """Serialize JSON body deterministically so transport signs exact bytes."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if explicit_region and resolved_region:
        headers["x-tt-store-region"] = resolved_region.lower()
    return body, headers


def _region_headers(*, resolved_region: str, explicit_region: bool) -> dict[str, str] | None:
    if explicit_region and resolved_region:
        return {"x-tt-store-region": resolved_region.lower()}
    return None


def _ensure_dict(response: Any) -> dict[str, Any]:
    if isinstance(response, dict):
        return response
    return {"data": response}


def _build_product_detail_request(
    product_id: str | int,
    *,
    region: str | None = None,
    source_type: int = 0,
    device: Any | None = None,
) -> tuple[dict[str, str], bytes, dict[str, str]]:
    pid = _require_id(product_id, "product_id")
    reg, explicit = _resolve_region(region, device)
    params: dict[str, str] = {"region": reg} if reg else {}
    payload: dict[str, Any] = {
        "product_id": [pid],
        "source_type": source_type,
    }
    if reg:
        payload["region"] = reg
    body, headers = _json_request_kwargs(
        payload,
        resolved_region=reg,
        explicit_region=explicit,
    )
    return params, body, headers


def _build_product_reviews_request(
    product_id: str | int,
    *,
    cursor: int = 0,
    size: int = 20,
    sort_type: int = 1,
    filter_type: int = 0,
    region: str | None = None,
    device: Any | None = None,
) -> tuple[dict[str, str], bytes, dict[str, str]]:
    pid = _require_id(product_id, "product_id")
    cur, sz = _validate_pagination(cursor, size)
    reg, explicit = _resolve_region(region, device)
    params: dict[str, str] = {"region": reg} if reg else {}
    payload: dict[str, Any] = {
        "product_id": pid,
        "cursor": cur,
        "size": sz,
        "sort_type": sort_type,
        "filter_type": filter_type,
    }
    if reg:
        payload["region"] = reg
    body, headers = _json_request_kwargs(
        payload,
        resolved_region=reg,
        explicit_region=explicit,
    )
    return params, body, headers


def _build_seller_products_request(
    seller_id: str | int,
    *,
    cursor: int = 0,
    size: int = 20,
    sort_field: int = 0,
    region: str | None = None,
    device: Any | None = None,
) -> tuple[dict[str, str], bytes, dict[str, str]]:
    sid = _require_id(seller_id, "seller_id")
    cur, sz = _validate_pagination(cursor, size)
    reg, explicit = _resolve_region(region, device)
    params: dict[str, str] = {"region": reg} if reg else {}
    payload: dict[str, Any] = {
        "seller_id": sid,
        "cursor": cur,
        "size": sz,
        "sort_field": sort_field,
    }
    if reg:
        payload["region"] = reg
    body, headers = _json_request_kwargs(
        payload,
        resolved_region=reg,
        explicit_region=explicit,
    )
    return params, body, headers


def _build_seller_info_request(
    seller_id: str | int,
    *,
    region: str | None = None,
    device: Any | None = None,
) -> tuple[dict[str, str], dict[str, str] | None]:
    sid = _require_id(seller_id, "seller_id")
    reg, explicit = _resolve_region(region, device)
    params: dict[str, str] = {"seller_id": sid}
    if reg:
        params["region"] = reg
    headers = _region_headers(resolved_region=reg, explicit_region=explicit)
    return params, headers


def _build_search_products_request(
    keyword: str,
    *,
    cursor: int = 0,
    size: int = 20,
    sort_type: int = 0,
    region: str | None = None,
    device: Any | None = None,
) -> tuple[dict[str, Any], dict[str, str] | None]:
    kw = _require_keyword(keyword)
    cur, sz = _validate_pagination(cursor, size)
    reg, explicit = _resolve_region(region, device)
    params: dict[str, Any] = {
        "keyword": kw,
        "offset": cur,
        "count": sz,
        "sort_type": sort_type,
        "search_source": "ecom_search",
    }
    if reg:
        params["region"] = reg
    headers = _region_headers(resolved_region=reg, explicit_region=explicit)
    return params, headers


def _unwrap_data(response: dict[str, Any]) -> dict[str, Any]:
    data = response.get("data")
    if isinstance(data, dict):
        return data
    return response


def _first_non_empty(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def parse_product_detail(response: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized product fields from a ``product_detail`` envelope.

    Supports common TikTok Shop response shapes (``data.product_info``,
    ``data.products[0]``, ``product_info``, or flat ``data``). Returns ``{}``
    when no product payload is present.
    """
    if not isinstance(response, dict):
        return {}
    body = _unwrap_data(response)
    product: dict[str, Any] | None = None
    if isinstance(body.get("product_info"), dict):
        product = body["product_info"]
    elif isinstance(body.get("products"), list) and body["products"] and isinstance(body["products"][0], dict):
        product = body["products"][0]
    elif isinstance(response.get("product_info"), dict):
        product = response["product_info"]
    elif _first_non_empty(body, "product_id", "title") is not None:
        product = body

    if not product:
        return {}

    price_obj = product.get("price") if isinstance(product.get("price"), dict) else {}
    seller_obj = product.get("seller") if isinstance(product.get("seller"), dict) else {}
    return {
        "product_id": str(_first_non_empty(product, "product_id", "id") or ""),
        "title": str(_first_non_empty(product, "title", "name") or ""),
        "seller_id": str(_first_non_empty(product, "seller_id") or _first_non_empty(seller_obj, "seller_id", "id") or ""),
        "price": _first_non_empty(price_obj, "real_price", "min_sku_price", "format_price") or _first_non_empty(product, "price"),
        "currency": str(_first_non_empty(price_obj, "currency") or _first_non_empty(product, "currency") or ""),
        "sold_count": _first_non_empty(product, "sold_count", "sales"),
        "rating": _first_non_empty(product, "rate", "rating", "review_rating"),
        "raw": product,
    }


def parse_product_list(response: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized product list + pagination from seller/search envelopes."""
    if not isinstance(response, dict):
        return {"products": [], "cursor": None, "has_more": False, "total": None}
    body = _unwrap_data(response)
    items: list[Any] = []
    for key in ("products", "product_list", "items", "search_result"):
        candidate = body.get(key)
        if isinstance(candidate, list):
            items = candidate
            break
    cursor = _first_non_empty(body, "next_cursor", "cursor", "offset")
    has_more = bool(body.get("has_more", False))
    total = _first_non_empty(body, "total", "total_count")
    return {
        "products": items,
        "cursor": cursor,
        "has_more": has_more,
        "total": total,
    }


def parse_review_list(response: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized product reviews + pagination from a ``product_reviews`` envelope."""
    if not isinstance(response, dict):
        return {"reviews": [], "cursor": None, "has_more": False, "total": None}
    body = _unwrap_data(response)
    items: list[Any] = []
    for key in ("reviews", "review_items", "review_list"):
        candidate = body.get(key)
        if isinstance(candidate, list):
            items = candidate
            break
    cursor = _first_non_empty(body, "next_cursor", "cursor")
    has_more = bool(body.get("has_more", False))
    total = _first_non_empty(body, "total", "total_count", "review_count")
    return {
        "reviews": items,
        "cursor": cursor,
        "has_more": has_more,
        "total": total,
    }


def parse_seller_info(response: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized seller/shop profile fields from a ``seller_info`` envelope."""
    if not isinstance(response, dict):
        return {}
    body = _unwrap_data(response)
    seller: dict[str, Any] | None = None
    for key in ("seller_info", "shop_info", "seller"):
        if isinstance(body.get(key), dict):
            seller = body[key]
            break
    if seller is None and _first_non_empty(body, "seller_id", "shop_name", "name") is not None:
        seller = body
    if not seller:
        return {}

    return {
        "seller_id": str(_first_non_empty(seller, "seller_id", "id") or ""),
        "name": str(_first_non_empty(seller, "shop_name", "name", "seller_name") or ""),
        "rating": _first_non_empty(seller, "shop_rating", "rating", "score"),
        "product_count": _first_non_empty(seller, "product_count", "on_sale_product_count"),
        "sold_count": _first_non_empty(seller, "sold_count", "total_sold"),
        "follower_count": _first_non_empty(seller, "follower_count", "followers"),
        "raw": seller,
    }


class ShopAPI:
    """Synchronous TikTok Shop read API client.

    .. note::
       TikTok Shop endpoints are region-dependent (US, UK/GB, SEA) and currently
       use offline-verified contract framing derived from static APK analysis
       until live-captured against a Shop-enabled region.
    """

    def __init__(self, transport: MobileTransport):
        self._t = transport

    def _search_get(
        self,
        path: str,
        *,
        params: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            resp = self._t.get(
                f"{SEARCH_BASE}{path}",
                params=params,
                headers=headers,
                full_sign=True,
            )
        except (AuthError, ServerError):
            resp = self._t.get(
                f"{USDS_BASE}{path}",
                params=params,
                headers=headers,
                full_sign=True,
            )
        return _ensure_dict(resp)

    def product_detail(
        self,
        product_id: str | int,
        *,
        region: str | None = None,
        source_type: int = 0,
    ) -> dict[str, Any]:
        """``POST /api/v1/shop/product_info/get`` — fetch product detail (PDP).

        Region-dependent (US/UK/SEA). Offline-verified contract framing until
        live-captured against a Shop-enabled region.
        """
        params, body, headers = _build_product_detail_request(
            product_id,
            region=region,
            source_type=source_type,
            device=getattr(self._t, "device", None),
        )
        return _ensure_dict(
            self._t.post(
                PRODUCT_DETAIL_PATH,
                params=params or None,
                content=body,
                headers=headers,
                full_sign=True,
            )
        )

    def product_reviews(
        self,
        product_id: str | int,
        *,
        cursor: int = 0,
        size: int = 20,
        sort_type: int = 1,
        filter_type: int = 0,
        region: str | None = None,
    ) -> dict[str, Any]:
        """``POST /api/v1/shop_review/list`` — fetch paginated product reviews.

        Region-dependent (US/UK/SEA). Offline-verified contract framing until
        live-captured against a Shop-enabled region.
        """
        params, body, headers = _build_product_reviews_request(
            product_id,
            cursor=cursor,
            size=size,
            sort_type=sort_type,
            filter_type=filter_type,
            region=region,
            device=getattr(self._t, "device", None),
        )
        return _ensure_dict(
            self._t.post(
                PRODUCT_REVIEWS_PATH,
                params=params or None,
                content=body,
                headers=headers,
                full_sign=True,
            )
        )

    def seller_products(
        self,
        seller_id: str | int,
        *,
        cursor: int = 0,
        size: int = 20,
        sort_field: int = 0,
        region: str | None = None,
    ) -> dict[str, Any]:
        """``POST /api/shop/v1/product/list`` — list paginated products for a seller.

        Region-dependent (US/UK/SEA). Offline-verified contract framing until
        live-captured against a Shop-enabled region.
        """
        params, body, headers = _build_seller_products_request(
            seller_id,
            cursor=cursor,
            size=size,
            sort_field=sort_field,
            region=region,
            device=getattr(self._t, "device", None),
        )
        return _ensure_dict(
            self._t.post(
                SELLER_PRODUCTS_PATH,
                params=params or None,
                content=body,
                headers=headers,
                full_sign=True,
            )
        )

    def seller_info(
        self,
        seller_id: str | int,
        *,
        region: str | None = None,
    ) -> dict[str, Any]:
        """``GET /api/shop/v1/homepage/get`` — fetch seller/storefront metadata.

        Region-dependent (US/UK/SEA). Offline-verified contract framing until
        live-captured against a Shop-enabled region.
        """
        params, headers = _build_seller_info_request(
            seller_id,
            region=region,
            device=getattr(self._t, "device", None),
        )
        return _ensure_dict(
            self._t.get(
                SELLER_INFO_PATH,
                params=params,
                headers=headers,
                full_sign=True,
            )
        )

    def search_products(
        self,
        keyword: str,
        *,
        cursor: int = 0,
        size: int = 20,
        sort_type: int = 0,
        region: str | None = None,
    ) -> dict[str, Any]:
        """``GET /aweme/v1/search/single/ecom/`` — search TikTok Shop products.

        Routes through :data:`SEARCH_BASE` with fallback to :data:`USDS_BASE`
        on auth/server errors (matching :class:`SearchAPI`). Maps ``cursor`` to
        ``offset`` and ``size`` to ``count``. Region-dependent (US/UK/SEA);
        offline-verified contract framing until live-captured against a
        Shop-enabled region.
        """
        params, headers = _build_search_products_request(
            keyword,
            cursor=cursor,
            size=size,
            sort_type=sort_type,
            region=region,
            device=getattr(self._t, "device", None),
        )
        return self._search_get(SEARCH_PRODUCTS_PATH, params=params, headers=headers)


class AsyncShopAPI:
    """Asynchronous counterpart to :class:`ShopAPI`.

    .. note::
       TikTok Shop endpoints are region-dependent (US, UK/GB, SEA) and currently
       use offline-verified contract framing derived from static APK analysis
       until live-captured against a Shop-enabled region.
    """

    def __init__(self, transport: AsyncMobileTransport):
        self._t = transport

    async def _search_get(
        self,
        path: str,
        *,
        params: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            resp = await self._t.get(
                f"{SEARCH_BASE}{path}",
                params=params,
                headers=headers,
                full_sign=True,
            )
        except (AuthError, ServerError):
            resp = await self._t.get(
                f"{USDS_BASE}{path}",
                params=params,
                headers=headers,
                full_sign=True,
            )
        return _ensure_dict(resp)

    async def product_detail(
        self,
        product_id: str | int,
        *,
        region: str | None = None,
        source_type: int = 0,
    ) -> dict[str, Any]:
        """``POST /api/v1/shop/product_info/get`` — fetch product detail (PDP).

        Region-dependent (US/UK/SEA). Offline-verified contract framing until
        live-captured against a Shop-enabled region.
        """
        params, body, headers = _build_product_detail_request(
            product_id,
            region=region,
            source_type=source_type,
            device=getattr(self._t, "device", None),
        )
        return _ensure_dict(
            await self._t.post(
                PRODUCT_DETAIL_PATH,
                params=params or None,
                content=body,
                headers=headers,
                full_sign=True,
            )
        )

    async def product_reviews(
        self,
        product_id: str | int,
        *,
        cursor: int = 0,
        size: int = 20,
        sort_type: int = 1,
        filter_type: int = 0,
        region: str | None = None,
    ) -> dict[str, Any]:
        """``POST /api/v1/shop_review/list`` — fetch paginated product reviews.

        Region-dependent (US/UK/SEA). Offline-verified contract framing until
        live-captured against a Shop-enabled region.
        """
        params, body, headers = _build_product_reviews_request(
            product_id,
            cursor=cursor,
            size=size,
            sort_type=sort_type,
            filter_type=filter_type,
            region=region,
            device=getattr(self._t, "device", None),
        )
        return _ensure_dict(
            await self._t.post(
                PRODUCT_REVIEWS_PATH,
                params=params or None,
                content=body,
                headers=headers,
                full_sign=True,
            )
        )

    async def seller_products(
        self,
        seller_id: str | int,
        *,
        cursor: int = 0,
        size: int = 20,
        sort_field: int = 0,
        region: str | None = None,
    ) -> dict[str, Any]:
        """``POST /api/shop/v1/product/list`` — list paginated products for a seller.

        Region-dependent (US/UK/SEA). Offline-verified contract framing until
        live-captured against a Shop-enabled region.
        """
        params, body, headers = _build_seller_products_request(
            seller_id,
            cursor=cursor,
            size=size,
            sort_field=sort_field,
            region=region,
            device=getattr(self._t, "device", None),
        )
        return _ensure_dict(
            await self._t.post(
                SELLER_PRODUCTS_PATH,
                params=params or None,
                content=body,
                headers=headers,
                full_sign=True,
            )
        )

    async def seller_info(
        self,
        seller_id: str | int,
        *,
        region: str | None = None,
    ) -> dict[str, Any]:
        """``GET /api/shop/v1/homepage/get`` — fetch seller/storefront metadata.

        Region-dependent (US/UK/SEA). Offline-verified contract framing until
        live-captured against a Shop-enabled region.
        """
        params, headers = _build_seller_info_request(
            seller_id,
            region=region,
            device=getattr(self._t, "device", None),
        )
        return _ensure_dict(
            await self._t.get(
                SELLER_INFO_PATH,
                params=params,
                headers=headers,
                full_sign=True,
            )
        )

    async def search_products(
        self,
        keyword: str,
        *,
        cursor: int = 0,
        size: int = 20,
        sort_type: int = 0,
        region: str | None = None,
    ) -> dict[str, Any]:
        """``GET /aweme/v1/search/single/ecom/`` — search TikTok Shop products.

        Routes through :data:`SEARCH_BASE` with fallback to :data:`USDS_BASE`
        on auth/server errors (matching :class:`SearchAPI`). Maps ``cursor`` to
        ``offset`` and ``size`` to ``count``. Region-dependent (US/UK/SEA);
        offline-verified contract framing until live-captured against a
        Shop-enabled region.
        """
        params, headers = _build_search_products_request(
            keyword,
            cursor=cursor,
            size=size,
            sort_type=sort_type,
            region=region,
            device=getattr(self._t, "device", None),
        )
        return await self._search_get(SEARCH_PRODUCTS_PATH, params=params, headers=headers)


__all__ = [
    "PRODUCT_DETAIL_PATH",
    "PRODUCT_REVIEWS_PATH",
    "SELLER_PRODUCTS_PATH",
    "SELLER_INFO_PATH",
    "SEARCH_PRODUCTS_PATH",
    "SHOP_ENABLED_REGIONS",
    "ShopAPI",
    "AsyncShopAPI",
    "parse_product_detail",
    "parse_product_list",
    "parse_review_list",
    "parse_seller_info",
]
