"""Read-only Solana new-pool discovery via GeckoTerminal public API.

This module does not connect to a wallet, build transactions, or execute swaps.
Price differences are indicative watchlist signals only, not executable arbitrage quotes.
"""
from __future__ import annotations

import argparse
import json
import time
from urllib.parse import urlencode
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API_BASE_URL = "https://api.geckoterminal.com/api/v2/networks/solana/new_pools"
INCLUDE_RESOURCES = "base_token,quote_token,dex"
MAX_NEW_POOL_PAGES = 10
PAGE_REQUEST_INTERVAL_SECONDS = 6.1  # Keep the public endpoint near/below its ~10 calls/minute limit.
API_HEADERS = {
    "Accept": "application/json;version=20230302",
    "User-Agent": "solana-arbitrage-simulation-scanner/1.0",
}
SUPPORTED_DEXES = ("raydium", "orca", "meteora", "pump.fun", "pumpswap", "phoenix", "openbook", "lifinity")
MIN_TVL_USD = 200.0
MAX_AGE_SECONDS = 15 * 60
DEFAULT_INTERVAL_SECONDS = 65  # Public API data is cached and rate-limited.


@dataclass(frozen=True)
class DiscoveredPool:
    dex: str
    dex_id: str
    address: str
    pair: str
    base_mint: str
    base_symbol: str
    quote_symbol: str
    tvl_usd: float
    age_seconds: float
    base_price_usd: float | None
    quote_mint: str | None = None
    quote_price_usd: float | None = None


def _included_index(included: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (item.get("type", ""), item.get("id", "")): item.get("attributes", {})
        for item in included
        if isinstance(item, dict)
    }


def _relationship_id(resource: dict[str, Any], name: str) -> str:
    relationships = resource.get("relationships") or {}
    relation = relationships.get(name) or {}
    data = relation.get("data") or {}
    return str(data.get("id") or "")


def _token_details(index: dict[tuple[str, str], dict[str, Any]], token_id: str):
    attrs = index.get(("token", token_id), {})
    mint = str(attrs.get("address") or token_id.removeprefix("solana_"))
    symbol = str(attrs.get("symbol") or "UNKNOWN")
    return mint, symbol


def _dex_details(index: dict[tuple[str, str], dict[str, Any]], dex_id: str):
    attrs = index.get(("dex", dex_id), {})
    name = str(attrs.get("name") or dex_id or "unknown")
    normalized = name.lower() + " " + dex_id.lower()
    for supported in SUPPORTED_DEXES:
        if supported in normalized:
            return supported.capitalize(), dex_id
    return None, dex_id


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_pool(resource: dict[str, Any], included: list[dict[str, Any]],
               now: datetime | None = None) -> DiscoveredPool | None:
    """Convert one GeckoTerminal pool resource; return None if fields are incomplete."""
    attrs = resource.get("attributes") or {}
    index = _included_index(included)
    dex_id = _relationship_id(resource, "dex")
    dex_name, dex_id = _dex_details(index, dex_id)
    if dex_name is None:
        return None

    base_id = _relationship_id(resource, "base_token")
    quote_id = _relationship_id(resource, "quote_token")
    if not base_id or not quote_id:
        return None
    base_mint, base_symbol = _token_details(index, base_id)
    quote_mint, quote_symbol = _token_details(index, quote_id)

    try:
        tvl = float(attrs.get("reserve_in_usd"))
        created = _parse_timestamp(str(attrs.get("pool_created_at") or ""))
    except (TypeError, ValueError):
        return None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    age = (current.astimezone(timezone.utc) - created).total_seconds()
    if tvl < 0:
        return None

    price_value = attrs.get("base_token_price_usd")
    try:
        price = float(price_value) if price_value is not None else None
        if price is not None and price <= 0:
            price = None
    except (TypeError, ValueError):
        price = None

    quote_price_value = attrs.get("quote_token_price_usd")
    try:
        quote_price = float(quote_price_value) if quote_price_value is not None else None
        if quote_price is not None and quote_price <= 0:
            quote_price = None
    except (TypeError, ValueError):
        quote_price = None

    address = str(attrs.get("address") or resource.get("id", "").removeprefix("solana_"))
    if not address:
        return None
    return DiscoveredPool(
        dex=dex_name,
        dex_id=dex_id,
        address=address,
        pair=str(attrs.get("name") or f"{base_symbol}/{quote_symbol}"),
        base_mint=base_mint,
        base_symbol=base_symbol,
        quote_symbol=quote_symbol,
        tvl_usd=tvl,
        age_seconds=age,
        base_price_usd=price,
        quote_mint=quote_mint,
        quote_price_usd=quote_price,
    )


def eligible_pools(resources: list[dict[str, Any]], included: list[dict[str, Any]],
                   now: datetime | None = None, min_tvl_usd: float = MIN_TVL_USD,
                   max_age_seconds: float = MAX_AGE_SECONDS) -> list[DiscoveredPool]:
    found = []
    for resource in resources:
        pool = parse_pool(resource, included, now)
        if pool is None:
            continue
        if pool.tvl_usd < min_tvl_usd:
            continue
        if not 0 <= pool.age_seconds <= max_age_seconds:
            continue
        found.append(pool)
    return sorted(found, key=lambda item: item.age_seconds)


def indicative_spreads(pools: list[DiscoveredPool]) -> list[dict[str, Any]]:
    """Compare indexed USD prices for the same base mint across different DEXs.

    This is not an executable quote: it omits route-specific fees, slippage, depth,
    priority fees, and atomic execution risk.
    """
    by_mint: dict[str, list[DiscoveredPool]] = {}
    for pool in pools:
        if pool.base_price_usd is not None and pool.base_mint:
            by_mint.setdefault(pool.base_mint, []).append(pool)

    signals = []
    for mint, group in by_mint.items():
        for i, left in enumerate(group):
            for right in group[i + 1:]:
                if left.dex == right.dex:
                    continue
                low, high = sorted((left, right), key=lambda p: p.base_price_usd or 0)
                low_price = low.base_price_usd
                high_price = high.base_price_usd
                if low_price and high_price and high_price > low_price:
                    spread = (high_price - low_price) / low_price * 100
                    signals.append({
                        "mint": mint,
                        "token": left.base_symbol,
                        "buy_watch_dex": low.dex,
                        "sell_watch_dex": high.dex,
                        "indicative_spread_pct": spread,
                        "warning": "WATCHLIST ONLY: not an executable quote or profit estimate",
                    })
    return sorted(signals, key=lambda item: item["indicative_spread_pct"], reverse=True)


def fetch_new_pools(timeout: int = 20, max_pages: int = MAX_NEW_POOL_PAGES,
                    request_interval: float = PAGE_REQUEST_INTERVAL_SECONDS) -> dict[str, Any]:
    """Fetch several pages, deduplicate pool resources, and merge included token/DEX records.

    The public feed is still an indexer, not a complete chain-wide discovery source.
    Pagination improves coverage but cannot guarantee that every newly-created pool is indexed.
    """
    if not isinstance(max_pages, int) or not 1 <= max_pages <= 20:
        raise ValueError("max_pages must be between 1 and 20")
    if request_interval < 6.0:
        raise ValueError("request_interval must be at least 6 seconds for the public GeckoTerminal rate limit")
    resources_by_id: dict[str, dict[str, Any]] = {}
    included_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    meta = {}
    pages_fetched = 0
    pagination_warning = None
    for page in range(1, max_pages + 1):
        if page > 1 and request_interval:
            time.sleep(request_interval)
        url = API_BASE_URL + "?" + urlencode({
            "include": INCLUDE_RESOURCES,
            "page": page,
        })
        request = Request(url, headers=API_HEADERS)
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code == 429 and resources_by_id:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                pagination_warning = (
                    f"HTTP 429 on page {page}; stopped pagination and retained "
                    f"{pages_fetched} completed page(s). Retry-After={retry_after or 'not provided'}"
                )
                break
            raise RuntimeError(f"GeckoTerminal HTTP {exc.code} on page {page}; wait before retrying") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Cannot retrieve valid pool data on page {page}: {exc}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise RuntimeError(f"Unexpected API response on page {page}: missing data[]")
        pages_fetched += 1
        page_data = payload["data"]
        if page == 1:
            meta = payload.get("meta") or {}
        if not page_data:
            break
        for resource in page_data:
            if not isinstance(resource, dict):
                continue
            attrs = resource.get("attributes") or {}
            address = str(attrs.get("address") or resource.get("id") or "")
            if address:
                resources_by_id[address] = resource
        for item in payload.get("included") or []:
            if isinstance(item, dict) and item.get("id") and item.get("type"):
                included_by_key[(str(item["type"]), str(item["id"]))] = item
    return {
        "data": list(resources_by_id.values()),
        "included": list(included_by_key.values()),
        "meta": meta,
        "pages_fetched": pages_fetched,
        "request_interval_seconds": request_interval,
        "pagination_warning": pagination_warning,
        "source": "GeckoTerminal paginated new_pools feed",
    }


def scan_once(min_tvl_usd: float = MIN_TVL_USD, max_age_seconds: float = MAX_AGE_SECONDS) -> None:
    payload = fetch_new_pools()
    pools = eligible_pools(payload.get("data", []), payload.get("included", []),
                           min_tvl_usd=min_tvl_usd, max_age_seconds=max_age_seconds)
    print(f"Eligible new pools (TVL >= ${min_tvl_usd:,.0f}, age 0-{max_age_seconds / 60:g}m): {len(pools)}")
    for pool in pools:
        print(
            f"- {pool.dex}: {pool.pair} | TVL ${pool.tvl_usd:,.2f} | "
            f"age {pool.age_seconds / 60:.2f}m | pool {pool.address}"
        )
    signals = indicative_spreads(pools)
    if signals:
        print("\nIndicative cross-DEX price-spread watchlist (NOT executable arbitrage):")
        for signal in signals:
            print(
                f"- {signal['token']}: {signal['buy_watch_dex']} -> "
                f"{signal['sell_watch_dex']} | indicative spread "
                f"{ signal['indicative_spread_pct']:.3f}%"
            )
    else:
        print("No cross-DEX price-spread watchlist signals in the eligible new pools.")
    print("READ_ONLY=True | SIMULATION_ONLY=True | TRANSACTIONS_SENT=False")


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Solana new-pool scanner")
    parser.add_argument("--once", action="store_true", help="scan once and exit")
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_SECONDS,
                        help="seconds between scans (minimum 60)")
    parser.add_argument("--min-tvl", type=float, default=MIN_TVL_USD, help="minimum indexed TVL in USD")
    parser.add_argument("--max-age-minutes", type=float, default=15, help="maximum pool age in minutes")
    args = parser.parse_args()
    if args.min_tvl < 0 or args.max_age_minutes <= 0:
        parser.error("--min-tvl must be nonnegative and --max-age-minutes must be positive")
    if args.interval < 60:
        parser.error("--interval must be at least 60 seconds for public API rate limits")
    if args.once:
        scan_once(args.min_tvl, args.max_age_minutes * 60)
        return
    print(f"Read-only scanner started; polling every {args.interval}s. Press Ctrl+C to stop.")
    while True:
        try:
            scan_once(args.min_tvl, args.max_age_minutes * 60)
        except RuntimeError as exc:
            print(f"SCAN ERROR: {exc}")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
