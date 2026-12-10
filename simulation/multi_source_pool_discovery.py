"""Multi-source, read-only Solana pool discovery.

Sources are independent and best-effort:
- GeckoTerminal new-pools indexer
- Raydium API v3 pool list
- DEX Screener token-pairs endpoint for tokens already discovered by the
  other sources or explicitly supplied as seed mints.

DEX Screener does not expose a chain-wide new-pool feed through its documented
REST API; this adapter expands coverage around known token mints only.
All source data is discovery metadata, not proof of on-chain pool state.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from new_pool_scanner import DiscoveredPool, parse_pool, fetch_new_pools

RAYDIUM_POOL_LIST_URL = "https://api-v3.raydium.io/pools/info/list"
DEXSCREENER_TOKEN_PAIRS_URL = "https://api.dexscreener.com/token-pairs/v1/solana/"
DEFAULT_QUOTE_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_DEXSCREENER_REQUEST_INTERVAL = 0.25
MAX_TOKEN_MINTS_PER_SOURCE = 40


def _get_json(url: str, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> Any:
    request = Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "solana-arbitrage-readonly-discovery/1.0",
    })
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} from {url.split('/')[2]}") from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to retrieve valid JSON from {url.split('/')[2]}: {exc}") from exc


def _timestamp_seconds(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 10_000_000_000:
            number /= 1000.0
        return number if number > 0 else None
    if isinstance(value, str):
        try:
            number = float(value)
            if number > 10_000_000_000:
                number /= 1000.0
            return number if number > 0 else None
        except ValueError:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.timestamp()
            except ValueError:
                return None
    return None


def _pool_age(value: Any, now: datetime | None = None) -> float | None:
    timestamp = _timestamp_seconds(value)
    if timestamp is None:
        return None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.timestamp() - timestamp


def _token_field(token: Any, field: str) -> str:
    return str(token.get(field) or "") if isinstance(token, dict) else ""


def _orient_pair(
    mint_a: str, symbol_a: str, mint_b: str, symbol_b: str, quote_mint: str
) -> tuple[str, str, str, str] | None:
    if mint_a == quote_mint:
        return mint_b, symbol_b, mint_a, symbol_a
    if mint_b == quote_mint:
        return mint_a, symbol_a, mint_b, symbol_b
    return None


def _as_pool(
    *, dex: str, dex_id: str, address: str, pair: str,
    base_mint: str, base_symbol: str, quote_mint: str, quote_symbol: str,
    tvl: Any, created_at: Any, price: Any = None, now: datetime | None = None,
) -> DiscoveredPool | None:
    try:
        tvl_value = float(tvl)
    except (TypeError, ValueError):
        return None
    age = _pool_age(created_at, now)
    if not address or not base_mint or not quote_mint or age is None or tvl_value < 0:
        return None
    try:
        price_value = float(price) if price is not None else None
        if price_value is not None and price_value <= 0:
            price_value = None
    except (TypeError, ValueError):
        price_value = None
    return DiscoveredPool(
        dex=dex, dex_id=dex_id, address=address, pair=pair,
        base_mint=base_mint, base_symbol=base_symbol or "UNKNOWN",
        quote_symbol=quote_symbol or "UNKNOWN", tvl_usd=tvl_value,
        age_seconds=age, base_price_usd=price_value,
        quote_mint=quote_mint,
    )


def _extract_raydium_records(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise RuntimeError("Raydium API returned an unsuccessful or invalid response")
    data = payload.get("data")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("data", "list", "items", "pools"):
            records = data.get(key)
            if isinstance(records, list):
                return [item for item in records if isinstance(item, dict)]
    raise RuntimeError("Unexpected Raydium pool-list response shape")


def _select_diverse_seed_mints(
    pools: list[DiscoveredPool], explicit_seed_mints: list[str] | None = None,
    *, quote_mint: str = DEFAULT_QUOTE_MINT,
    limit: int = MAX_TOKEN_MINTS_PER_SOURCE,
) -> list[str]:
    """Keep explicit seeds first, then round-robin discovered mints by source DEX.

    The GeckoTerminal new-pools feed can be dominated by one venue. A simple
    first-N slice can therefore starve Raydium/Orca/Meteora token expansion.
    """
    if limit < 0:
        raise ValueError("seed limit cannot be negative")
    selected: list[str] = []
    seen: set[str] = set()

    def add(mint: str) -> None:
        mint = str(mint or "").strip()
        if mint and mint != quote_mint and mint not in seen and len(selected) < limit:
            seen.add(mint)
            selected.append(mint)

    for mint in explicit_seed_mints or []:
        add(mint)
    if len(selected) >= limit:
        return selected

    by_dex: dict[str, list[tuple[int, float, float, str]]] = {}
    for pool in pools:
        dex_id = str(pool.dex_id or pool.dex or "unknown").casefold()
        by_dex.setdefault(dex_id, [])
        if pool.base_mint and not any(item[3] == pool.base_mint for item in by_dex[dex_id]):
            # Prefer pools already quoted against WSOL, then newer and deeper
            # pools. Other quote mints remain useful as secondary seed sources.
            quote_priority = 0 if pool.quote_mint == quote_mint else 1
            by_dex[dex_id].append((
                quote_priority, float(pool.age_seconds),
                -float(pool.tvl_usd), pool.base_mint,
            ))
    by_dex = {
        dex_id: [item[3] for item in sorted(items)]
        for dex_id, items in by_dex.items()
    }

    ordered_dexes = sorted(by_dex)
    offset = 0
    while len(selected) < limit:
        added_this_round = False
        for dex_id in ordered_dexes:
            mints = by_dex[dex_id]
            if offset < len(mints):
                before = len(selected)
                add(mints[offset])
                added_this_round = added_this_round or len(selected) > before
                if len(selected) >= limit:
                    break
        if not added_this_round:
            break
        offset += 1
    return selected


def _seed_selection_diagnostics(
    pools: list[DiscoveredPool], selected: list[str],
) -> dict[str, Any]:
    """Summarize seed coverage and which discovered mints consume the seed budget."""
    available: dict[str, set[str]] = {}
    for pool in pools:
        dex_id = str(pool.dex_id or pool.dex or "unknown")
        if pool.base_mint:
            available.setdefault(dex_id, set()).add(pool.base_mint)
    selected_set = set(selected)
    selected_by_dex = {
        dex_id: sorted(mints & selected_set)
        for dex_id, mints in sorted(available.items())
        if mints & selected_set
    }
    return {
        "candidate_unique_mints_by_dex": {
            dex_id: len(mints) for dex_id, mints in sorted(available.items())
        },
        "selected_mint_count": len(selected),
        "selected_mints_by_dex": {
            dex_id: len(mints) for dex_id, mints in selected_by_dex.items()
        },
        "selected_mint_addresses_by_dex": selected_by_dex,
    }


def _base_mint_coverage(
    pools: list[DiscoveredPool], quote_mint: str,
) -> dict[str, Any]:
    """Report WSOL-quoted mint coverage before global TVL/age filtering."""
    mints_by_dex: dict[str, set[str]] = {}
    pool_counts: dict[str, int] = {}
    venues_by_mint: dict[str, set[str]] = {}
    pool_counts_by_mint: dict[str, int] = {}
    for pool in pools:
        if pool.quote_mint != quote_mint or not pool.base_mint:
            continue
        dex_id = str(pool.dex_id or pool.dex or "unknown")
        mints_by_dex.setdefault(dex_id, set()).add(pool.base_mint)
        pool_counts[dex_id] = pool_counts.get(dex_id, 0) + 1
        venues_by_mint.setdefault(pool.base_mint, set()).add(dex_id)
        pool_counts_by_mint[pool.base_mint] = pool_counts_by_mint.get(pool.base_mint, 0) + 1
    shared = [
        {"base_mint": mint, "dex_ids": sorted(venues), "pool_count": pool_counts_by_mint[mint]}
        for mint, venues in sorted(venues_by_mint.items()) if len(venues) > 1
    ]
    return {
        "by_dex_id": {
            dex_id: {
                "unique_base_mints": len(mints_by_dex[dex_id]),
                "pool_count": pool_counts[dex_id],
            }
            for dex_id in sorted(mints_by_dex)
        },
        "shared_base_mints_across_dex_ids": shared,
    }


def fetch_raydium_pools(
    *, quote_mint: str = DEFAULT_QUOTE_MINT, timeout: int = DEFAULT_TIMEOUT_SECONDS,
    now: datetime | None = None, page_size: int = 100,
    seed_mints: list[str] | None = None, request_interval: float = 0.2,
    diagnostics: dict[str, Any] | None = None,
) -> list[DiscoveredPool]:
    """Fetch the first liquidity-sorted Raydium API v3 pool page.

    The list is not a complete feed of every newly-created pool. A usable
    creation/open timestamp is required; unknown ages are deliberately skipped.
    """
    if request_interval < 0:
        raise ValueError("request_interval cannot be negative")
    query_args = {
        "poolType": "all", "poolSortField": "liquidity", "sortType": "desc",
        "pageSize": min(max(int(page_size), 1), 1000), "page": 1,
    }
    seeds = list(dict.fromkeys(m for m in (seed_mints or []) if m and m != quote_mint))
    stats = diagnostics if diagnostics is not None else {}
    stats.update({
        "query_mode": "seed_mint_pairs" if seeds else "liquidity_sorted_pool_list",
        "seed_mint_count": len(seeds),
        "queries_made": 0,
        "records_seen": 0,
        "quote_pair_matched": 0,
        "quote_pair_mismatch": 0,
        "missing_pool_address": 0,
        "missing_tvl": 0,
        "missing_open_time": 0,
        "accepted": 0,
        "rejected_other": 0,
    })
    urls = []
    if seeds:
        for mint in seeds:
            params = dict(query_args)
            # Raydium canonicalizes mint-pair queries; send the pair in
            # ascending lexical order as required by its API convention.
            mint1, mint2 = sorted((mint, quote_mint))
            params["mint1"] = mint1
            params["mint2"] = mint2
            urls.append(RAYDIUM_POOL_LIST_URL.replace("/pools/info/list", "/pools/info/mint") + "?" + urlencode(params))
    else:
        urls.append(RAYDIUM_POOL_LIST_URL + "?" + urlencode(query_args))
    pools = []

    def consume_records(records):
        for item in records:
            stats["records_seen"] += 1
            mint_a, mint_b = item.get("mintA"), item.get("mintB")
            oriented = _orient_pair(
                _token_field(mint_a, "address"), _token_field(mint_a, "symbol"),
                _token_field(mint_b, "address"), _token_field(mint_b, "symbol"),
                quote_mint,
            )
            if not oriented:
                stats["quote_pair_mismatch"] += 1
                continue
            stats["quote_pair_matched"] += 1
            base_mint, base_symbol, actual_quote_mint, quote_symbol = oriented
            address = str(item.get("id") or item.get("poolId") or "")
            if not address:
                stats["missing_pool_address"] += 1
                continue
            try:
                if item.get("tvl") is None or float(item.get("tvl")) < 0:
                    stats["missing_tvl"] += 1
                    continue
            except (TypeError, ValueError):
                stats["missing_tvl"] += 1
                continue
            if _timestamp_seconds(item.get("openTime")) is None:
                stats["missing_open_time"] += 1
                continue
            pool = _as_pool(
                dex="Raydium", dex_id="raydium",
                address=address, pair=f"{base_symbol}/{quote_symbol}",
                base_mint=base_mint, base_symbol=base_symbol,
                quote_mint=actual_quote_mint, quote_symbol=quote_symbol,
                tvl=item.get("tvl"), created_at=item.get("openTime"),
                price=None, now=now,
            )
            if pool:
                pools.append(pool)
                stats["accepted"] += 1
            else:
                stats["rejected_other"] += 1

    for url_index, url in enumerate(urls):
        if url_index and request_interval:
            time.sleep(request_interval)
        payload = _get_json(url, timeout)
        stats["queries_made"] += 1
        consume_records(_extract_raydium_records(payload))

    # The seeded endpoint can return no pools even when Raydium has eligible
    # WSOL pools. Fall back to the liquidity-sorted list rather than treating
    # an empty seeded response as proof that Raydium has no pools.
    if seeds and not pools:
        if request_interval:
            time.sleep(request_interval)
        fallback_url = RAYDIUM_POOL_LIST_URL + "?" + urlencode(query_args)
        fallback_payload = _get_json(fallback_url, timeout)
        stats["queries_made"] += 1
        stats["fallback_used"] = "liquidity_sorted_pool_list"
        consume_records(_extract_raydium_records(fallback_payload))
    else:
        stats["fallback_used"] = None

    if seeds and stats.get("fallback_used"):
        stats["query_mode"] = "seed_mint_pairs_then_liquidity_fallback"
    elif seeds:
        stats["query_mode"] = "seed_mint_pairs"
    return list({pool.address: pool for pool in pools}.values())


def fetch_dexscreener_token_pools(
    token_mints: list[str], *, quote_mint: str = DEFAULT_QUOTE_MINT,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    request_interval: float = DEFAULT_DEXSCREENER_REQUEST_INTERVAL,
    now: datetime | None = None, diagnostics: dict[str, Any] | None = None,
) -> list[DiscoveredPool]:
    """Expand known token mints to their indexed Solana pairs on all DEXes."""
    if request_interval < 0:
        raise ValueError("request_interval cannot be negative")
    unique_mints = list(dict.fromkeys(
        mint.strip() for mint in token_mints if isinstance(mint, str) and mint.strip()
        and mint.strip() != quote_mint
    ))
    stats = diagnostics if diagnostics is not None else {}
    stats.update({
        "seed_mint_count": len(unique_mints), "queries_made": 0,
        "records_seen": 0, "solana_records": 0,
        "quote_pair_matched": 0, "quote_pair_mismatch": 0,
        "missing_pair_address": 0, "missing_liquidity": 0,
        "missing_created_at": 0, "accepted": 0,
    })
    found: dict[str, DiscoveredPool] = {}
    for index, mint in enumerate(unique_mints):
        payload = _get_json(DEXSCREENER_TOKEN_PAIRS_URL + mint, timeout)
        stats["queries_made"] += 1
        if not isinstance(payload, list):
            raise RuntimeError("Unexpected DEX Screener token-pairs response shape")
        for item in payload:
            stats["records_seen"] += 1
            if not isinstance(item, dict) or str(item.get("chainId") or "").casefold() != "solana":
                continue
            stats["solana_records"] += 1
            base = item.get("baseToken") or {}
            quote = item.get("quoteToken") or {}
            oriented = _orient_pair(
                _token_field(base, "address"), _token_field(base, "symbol"),
                _token_field(quote, "address"), _token_field(quote, "symbol"),
                quote_mint,
            )
            if not oriented:
                stats["quote_pair_mismatch"] += 1
                continue
            stats["quote_pair_matched"] += 1
            base_mint, base_symbol, actual_quote_mint, quote_symbol = oriented
            pair_address = str(item.get("pairAddress") or "")
            if not pair_address:
                stats["missing_pair_address"] += 1
                continue
            liquidity = item.get("liquidity") or {}
            if liquidity.get("usd") is None:
                stats["missing_liquidity"] += 1
                continue
            if _timestamp_seconds(item.get("pairCreatedAt")) is None:
                stats["missing_created_at"] += 1
                continue
            pool = _as_pool(
                dex=str(item.get("dexId") or "unknown"),
                dex_id=str(item.get("dexId") or "unknown"),
                address=pair_address,
                pair=f"{base_symbol}/{quote_symbol}",
                base_mint=base_mint, base_symbol=base_symbol,
                quote_mint=actual_quote_mint, quote_symbol=quote_symbol,
                tvl=liquidity.get("usd"), created_at=item.get("pairCreatedAt"),
                price=(item.get("priceUsd") if _token_field(base, "address") == base_mint else None), now=now,
            )
            if pool:
                found.setdefault(pool.address, pool)
                stats["accepted"] += 1
        if index + 1 < len(unique_mints) and request_interval:
            time.sleep(request_interval)
    return list(found.values())


def fetch_multi_source_pools(
    *, quote_mint: str = DEFAULT_QUOTE_MINT, min_tvl_usd: float = 200,
    max_age_seconds: float = 900, timeout: int = DEFAULT_TIMEOUT_SECONDS,
    seed_mints: list[str] | None = None, raydium_page_size: int = 100,
    dexscreener_interval: float = DEFAULT_DEXSCREENER_REQUEST_INTERVAL,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fetch all configured sources independently, dedupe by pool address, and filter.

    A failed source is reported without discarding successful results from others.
    """
    source_pools: dict[str, list[DiscoveredPool]] = {}
    source_errors: dict[str, str] = {}
    source_diagnostics: dict[str, Any] = {}

    try:
        payload = fetch_new_pools(timeout=timeout)
        gecko_stats = {
            "records_seen": len(payload.get("data", [])), "parsed": 0,
            "pages_fetched": payload.get("pages_fetched", 1),
            "request_interval_seconds": payload.get("request_interval_seconds"),
            "pagination_warning": payload.get("pagination_warning"),
        }
        gecko_pools = []
        for resource in payload.get("data", []):
            pool = parse_pool(resource, payload.get("included", []), now)
            if pool is not None:
                gecko_pools.append(pool)
        gecko_stats["parsed"] = len(gecko_pools)
        gecko_stats["parse_rejected"] = gecko_stats["records_seen"] - gecko_stats["parsed"]
        source_diagnostics["GeckoTerminal"] = gecko_stats
        source_pools["GeckoTerminal"] = gecko_pools
    except Exception as exc:
        source_errors["GeckoTerminal"] = str(exc)
        source_diagnostics["GeckoTerminal"] = {"error": str(exc)}

    gecko_pools = source_pools.get("GeckoTerminal", [])
    # Preserve user-supplied seeds, then distribute discovered seeds across DEXes
    # so a high-volume venue does not consume the entire secondary-source budget.
    seeds = _select_diverse_seed_mints(
        gecko_pools, seed_mints, quote_mint=quote_mint,
        limit=MAX_TOKEN_MINTS_PER_SOURCE,
    )
    raydium_stats: dict[str, Any] = {
        "seed_selection": _seed_selection_diagnostics(gecko_pools, seeds),
    }
    try:
        source_pools["Raydium API"] = fetch_raydium_pools(
            quote_mint=quote_mint, timeout=timeout, now=now,
            page_size=raydium_page_size, seed_mints=seeds,
            diagnostics=raydium_stats,
        )
    except Exception as exc:
        source_errors["Raydium API"] = str(exc)
        raydium_stats["error"] = str(exc)
    source_diagnostics["Raydium API"] = raydium_stats

    all_discovered_pools = [
        pool for pool_list in source_pools.values() for pool in pool_list
    ]
    seeds = _select_diverse_seed_mints(
        all_discovered_pools, seed_mints, quote_mint=quote_mint,
        limit=MAX_TOKEN_MINTS_PER_SOURCE,
    )
    dexscreener_stats: dict[str, Any] = {
        "seed_selection": _seed_selection_diagnostics(all_discovered_pools, seeds),
    }
    try:
        source_pools["DEX Screener"] = fetch_dexscreener_token_pools(
            seeds, quote_mint=quote_mint, timeout=timeout,
            request_interval=dexscreener_interval, now=now,
            diagnostics=dexscreener_stats,
        )
    except Exception as exc:
        source_errors["DEX Screener"] = str(exc)
        dexscreener_stats["error"] = str(exc)
    source_diagnostics["DEX Screener"] = dexscreener_stats

    deduped: dict[str, DiscoveredPool] = {}
    provenance: dict[str, list[str]] = {}
    source_counts = {}
    for source, pools in source_pools.items():
        source_counts[source] = len(pools)
        for pool in pools:
            if pool.address not in deduped:
                deduped[pool.address] = pool
            provenance.setdefault(pool.address, []).append(source)

    discovery_mint_diagnostics = _base_mint_coverage(
        list(deduped.values()), quote_mint
    )
    filter_stats = {
        "deduplicated_pools": len(deduped), "below_min_tvl": 0,
        "too_old": 0, "future_or_negative_age": 0, "eligible": 0,
    }
    # Count unique pools by their normalized DEX ID after address deduplication.
    # This makes source-level "accepted" counts distinguishable from pools that
    # survive the shared TVL/age filters.
    source_record_counts_by_dex: dict[str, int] = {}
    for source_items in source_pools.values():
        for source_pool in source_items:
            dex_key = str(source_pool.dex_id or source_pool.dex or "unknown")
            source_record_counts_by_dex[dex_key] = source_record_counts_by_dex.get(dex_key, 0) + 1

    filter_by_dex: dict[str, dict[str, int]] = {}
    eligible = []
    for pool in deduped.values():
        dex_key = str(pool.dex_id or pool.dex or "unknown")
        dex_stats = filter_by_dex.setdefault(dex_key, {
            "unique_after_dedup": 0, "below_min_tvl": 0,
            "too_old": 0, "future_or_negative_age": 0, "eligible": 0,
        })
        dex_stats["unique_after_dedup"] += 1
        if pool.tvl_usd < min_tvl_usd:
            filter_stats["below_min_tvl"] += 1
            dex_stats["below_min_tvl"] += 1
        elif pool.age_seconds < 0:
            filter_stats["future_or_negative_age"] += 1
            dex_stats["future_or_negative_age"] += 1
        elif pool.age_seconds > max_age_seconds:
            filter_stats["too_old"] += 1
            dex_stats["too_old"] += 1
        else:
            eligible.append(pool)
            filter_stats["eligible"] += 1
            dex_stats["eligible"] += 1
    filter_stats["filter_diagnostics_by_dex"] = dict(sorted(filter_by_dex.items()))
    filter_stats["source_records_by_dex"] = dict(sorted(source_record_counts_by_dex.items()))
    eligible.sort(key=lambda pool: pool.age_seconds)

    def count_values(items, attr):
        counts: dict[str, int] = {}
        for item in items:
            key = str(getattr(item, attr, "") or "unknown")
            counts[key] = counts.get(key, 0) + 1
        return dict(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0].casefold())))

    for source, items in source_pools.items():
        stats = source_diagnostics.setdefault(source, {})
        stats["dex_id_counts"] = count_values(items, "dex_id")
        stats["quote_mint_counts"] = count_values(items, "quote_mint")
    return {
        "pools": eligible,
        "source_counts": source_counts,
        "source_errors": source_errors,
        "source_diagnostics": source_diagnostics,
        "filter_diagnostics": filter_stats,
        "discovery_mint_diagnostics": discovery_mint_diagnostics,
        "unique_pool_count": len(deduped),
        "eligible_pool_count": len(eligible),
        "source_provenance": provenance,
        "coverage_note": (
            "Expanded multi-source coverage, not every Solana pool. Raydium API is "
            "liquidity-sorted and paginated; DEX Screener REST expansion is limited "
            "to tokens discovered by other sources or supplied as seed mints."
        ),
    }
