"""Automatic read-only cross-DEX quote scan over multi-source eligible Solana pools.

Source DEX IDs/names must be explicitly mapped to exact current Jupiter labels.
Jupiter quotes are restricted by DEX label, not by the individual pool address.
No wallet, transaction builder, signer, or transaction submission is used.
"""
from __future__ import annotations

import argparse
import itertools
import time
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from cross_dex_arb import CostModel, fetch_dex_labels, scan_cross_dex_pair, _to_raw
from new_pool_scanner import eligible_pools
from multi_source_pool_discovery import fetch_multi_source_pools

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
WSOL_MINT = "So11111111111111111111111111111111111111112"


def parse_dex_map(value: str) -> dict[str, str]:
    """Parse explicit source DEX-ID/name=Jupiter-label pairs separated by semicolons."""
    result = {}
    for entry in value.split(";"):
        if not entry.strip():
            continue
        if "=" not in entry:
            raise ValueError("Each --dex-map entry must be source_dex_id_or_name=Exact Jupiter DEX label")
        source, label = (part.strip() for part in entry.split("=", 1))
        if not source or not label:
            raise ValueError("DEX map keys and labels cannot be empty")
        key = source.casefold()
        if key in result:
            raise ValueError(f"Duplicate source DEX mapping: {source}")
        result[key] = label
    if not result:
        raise ValueError("--dex-map must contain at least one explicit mapping")
    return result


def build_candidate_pairs(pools, quote_mint: str, dex_map: dict[str, str]):
    """Group eligible pools by identical base/quote mints and distinct mapped DEXs."""
    groups = defaultdict(dict)
    unmapped = set()
    for pool in pools:
        if (pool.quote_mint or "") != quote_mint:
            continue
        dex_id = str(getattr(pool, "dex_id", "") or "").strip()
        dex_name = str(getattr(pool, "dex", "") or "").strip()
        label = dex_map.get(dex_id.casefold()) or dex_map.get(dex_name.casefold())
        if not label:
            unmapped.add(f"{dex_id} ({dex_name})" if dex_name else dex_id or "unknown")
            continue
        key = (pool.base_mint, pool.quote_mint)
        groups[key].setdefault(label.casefold(), (label, pool))

    candidates = []
    for (base_mint, pair_quote_mint), venues in groups.items():
        ordered = sorted(venues.values(), key=lambda item: item[0].casefold())
        for (label_a, pool_a), (label_b, pool_b) in itertools.combinations(ordered, 2):
            candidates.append({
                "base_mint": base_mint,
                "quote_mint": pair_quote_mint,
                "dex_a": label_a,
                "dex_b": label_b,
                "pool_a": pool_a,
                "pool_b": pool_b,
            })
    candidates.sort(key=lambda item: (
        -(item["pool_a"].tvl_usd + item["pool_b"].tvl_usd),
        item["base_mint"], item["dex_a"].casefold(), item["dex_b"].casefold()
    ))
    return candidates, sorted(unmapped)


def run_auto_scan(*, amount: Decimal, quote_mint: str, quote_decimals: int,
                  dex_map: dict[str, str], min_tvl_usd: float = 200,
                  max_age_seconds: float = 900, max_pairs: int = 5,
                  slippage_bps: int = 50, request_interval: float = 1.1,
                  quote_window_seconds: float = 20,
                  quote_token_price_usd: Decimal | None = None,
                  pool_fetcher=fetch_multi_source_pools, labels_fetcher=fetch_dex_labels,
                  quote_scanner=scan_cross_dex_pair, seed_mints=None):
    if max_pairs < 1:
        raise ValueError("max_pairs must be at least 1")
    if request_interval < 1.0:
        raise ValueError("request_interval must be at least 1 second to avoid excessive quote requests")
    if quote_decimals < 0 or quote_decimals > 18:
        raise ValueError("quote_decimals must be between 0 and 18")
    if quote_token_price_usd is None:
        if quote_mint != USDC_MINT:
            raise ValueError("Set quote_token_price_usd for non-USDC quote tokens; fee estimates must use the quote token's USD price")
        quote_token_price_usd = Decimal("1")
    if not quote_token_price_usd.is_finite() or quote_token_price_usd <= 0:
        raise ValueError("quote_token_price_usd must be a finite positive value")

    labels_payload = labels_fetcher()
    if not isinstance(labels_payload, dict):
        raise ValueError("Jupiter DEX label endpoint returned an unexpected response")
    valid_labels = {str(label).casefold() for label in labels_payload.values() if isinstance(label, str)}
    invalid = [label for label in dex_map.values() if label.casefold() not in valid_labels]
    if invalid:
        raise ValueError("These mappings are not exact current Jupiter DEX labels: " + ", ".join(invalid))

    payload = pool_fetcher(
        quote_mint=quote_mint, min_tvl_usd=min_tvl_usd,
        max_age_seconds=max_age_seconds, seed_mints=seed_mints or [],
    )
    if isinstance(payload.get("pools"), list):
        pools = payload["pools"]
    else:
        # Backward-compatible custom adapter shape; production defaults to multi-source.
        pools = eligible_pools(
            payload.get("data", []), payload.get("included", []),
            min_tvl_usd=min_tvl_usd, max_age_seconds=max_age_seconds,
        )
    candidates, unmapped = build_candidate_pairs(pools, quote_mint, dex_map)

    dex_counts: dict[str, int] = {}
    quote_counts: dict[str, int] = {}
    base_venues: dict[str, set[str]] = defaultdict(set)
    base_pool_counts: dict[str, int] = defaultdict(int)
    mapped_quote_pool_count = 0
    for pool in pools:
        dex_key = str(getattr(pool, "dex_id", "") or getattr(pool, "dex", "") or "unknown")
        dex_counts[dex_key] = dex_counts.get(dex_key, 0) + 1
        pool_quote = str(getattr(pool, "quote_mint", "") or "unknown")
        quote_counts[pool_quote] = quote_counts.get(pool_quote, 0) + 1
        if pool_quote != quote_mint:
            continue
        dex_label = dex_map.get(str(getattr(pool, "dex_id", "") or "").casefold()) or dex_map.get(str(getattr(pool, "dex", "") or "").casefold())
        if dex_label:
            mapped_quote_pool_count += 1
            base_venues[pool.base_mint].add(dex_label)
            base_pool_counts[pool.base_mint] += 1
    shared_mints = [
        {"base_mint": mint, "venues": sorted(venues), "pool_count": base_pool_counts[mint]}
        for mint, venues in sorted(base_venues.items()) if len(venues) > 1
    ]
    pool_diagnostics = {
        "pool_count_by_dex_id": dict(sorted(dex_counts.items(), key=lambda item: (-item[1], item[0].casefold()))),
        "pool_count_by_quote_mint": dict(sorted(quote_counts.items(), key=lambda item: (-item[1], item[0]))),
        "mapped_pools_with_requested_quote_mint": mapped_quote_pool_count,
        "shared_base_mints_across_mapped_dexes": shared_mints,
    }
    amount_raw = _to_raw(amount, quote_decimals)
    model = CostModel(
        quote_decimals=quote_decimals,
        quote_token_price_usd=quote_token_price_usd,
    )
    reports = []
    for candidate in candidates[:max_pairs]:
        results = quote_scanner(
            quote_mint, candidate["base_mint"], amount_raw,
            candidate["dex_a"], candidate["dex_b"],
            slippage_bps=slippage_bps, cost_model=model,
            request_interval=request_interval,
            quote_window_seconds=quote_window_seconds,
        )
        for result in results:
            reports.append({
                **result,
                "base_mint": candidate["base_mint"],
                "pool_a_address": candidate["pool_a"].address,
                "pool_b_address": candidate["pool_b"].address,
                "pool_a_tvl_usd": candidate["pool_a"].tvl_usd,
                "pool_b_tvl_usd": candidate["pool_b"].tvl_usd,
                "pool_pair": candidate["pool_a"].pair,
                "pool_age_seconds": max(candidate["pool_a"].age_seconds, candidate["pool_b"].age_seconds),
                "pool_a_sources": payload.get("source_provenance", {}).get(candidate["pool_a"].address, []),
                "pool_b_sources": payload.get("source_provenance", {}).get(candidate["pool_b"].address, []),
            })
        if candidate is not candidates[min(len(candidates), max_pairs) - 1] and request_interval > 0:
            time.sleep(request_interval)
    reports.sort(key=lambda item: (
        item.get("status") != "NET_POSITIVE_AFTER_ESTIMATED_COSTS",
        -int(item.get("net_profit_quote_raw", 0)),
    ))
    return {
        "eligible_pool_count": len(pools),
        "candidate_pair_count": len(candidates),
        "scanned_pair_count": min(len(candidates), max_pairs),
        "unmapped_dex_ids": unmapped,
        "source_counts": payload.get("source_counts", {}),
        "source_errors": payload.get("source_errors", {}),
        "source_diagnostics": payload.get("source_diagnostics", {}),
        "filter_diagnostics": payload.get("filter_diagnostics", {}),
        "pool_diagnostics": pool_diagnostics,
        "quote_mint": quote_mint,
        "quote_decimals": quote_decimals,
        "quote_token_price_usd": str(quote_token_price_usd),
        "unique_pool_count": payload.get("unique_pool_count", len(pools)),
        "coverage_note": payload.get("coverage_note", "Custom pool source adapter."),
        "reports": reports,
        "transactions_sent": False,
        "simulation_only": True,
    }


def _decimal_arg(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("must be a valid decimal number") from exc
    if not result.is_finite() or result <= 0:
        raise argparse.ArgumentTypeError("must be a finite positive number")
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Automatically scan eligible pools and compare cross-DEX quotes (read-only)"
    )
    parser.add_argument("--quote-mint", default=USDC_MINT,
                        help="Starting/ending token mint (default: Solana USDC; use WSOL mint for SOL-quoted pools)")
    parser.add_argument("--amount", type=_decimal_arg, default=Decimal("100"),
                        help="Starting amount in human quote-token units")
    parser.add_argument("--quote-decimals", type=int, default=6,
                        help="Quote-token decimals (USDC=6, wrapped SOL=9)")
    parser.add_argument("--quote-token-price-usd", type=_decimal_arg, default=None,
                        help="Required for non-USDC quote tokens; used to convert USD cost estimates")
    parser.add_argument("--dex-map", required=True,
                        help="Explicit DEX ID/name=exact Jupiter label pairs, separated by semicolons")
    parser.add_argument("--seed-mints", default="",
                        help="Optional comma-separated Solana token mints to expand via DEX Screener")
    parser.add_argument("--min-tvl", type=float, default=200)
    parser.add_argument("--max-age-minutes", type=float, default=15)
    parser.add_argument("--max-pairs", type=int, default=5)
    parser.add_argument("--slippage-bps", type=int, default=50)
    parser.add_argument("--request-interval", type=float, default=1.1)
    parser.add_argument("--quote-window-seconds", type=float, default=20)
    args = parser.parse_args()
    if args.min_tvl < 0 or args.max_age_minutes <= 0:
        parser.error("--min-tvl must be nonnegative and --max-age-minutes must be positive")
    if not 0 <= args.slippage_bps <= 5000:
        parser.error("--slippage-bps must be between 0 and 5000")
    try:
        mapping = parse_dex_map(args.dex_map)
        result = run_auto_scan(
            amount=args.amount, quote_mint=args.quote_mint,
            quote_decimals=args.quote_decimals, dex_map=mapping,
            quote_token_price_usd=args.quote_token_price_usd,
            min_tvl_usd=args.min_tvl, max_age_seconds=args.max_age_minutes * 60,
            max_pairs=args.max_pairs, slippage_bps=args.slippage_bps,
            request_interval=args.request_interval,
            quote_window_seconds=args.quote_window_seconds,
            seed_mints=[mint.strip() for mint in args.seed_mints.split(",") if mint.strip()],
        )
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))

    print("AUTOMATIC CROSS-DEX QUOTE SCANNER")
    print("READ_ONLY=True | SIMULATION_ONLY=True | TRANSACTIONS_SENT=False")
    print(f"Quote mint: {result['quote_mint']} | decimals: {result['quote_decimals']} | price estimate: $"+result["quote_token_price_usd"])
    print(f"Unique pools after deduplication: {result['unique_pool_count']}")
    print(f"Eligible pools: {result['eligible_pool_count']}")
    if result["source_counts"]:
        print("Pools received by source:", ", ".join(f"{name}={count}" for name, count in result["source_counts"].items()))
    if result["source_errors"]:
        print("SOURCE WARNINGS (other sources continue):")
        for name, error in result["source_errors"].items():
            print(f"  {name}: {error}")
    if result["source_diagnostics"]:
        print("SOURCE DIAGNOSTICS:")
        for name, stats in result["source_diagnostics"].items():
            print(f"  {name}: {stats}")
    if result["filter_diagnostics"]:
        print("POOL FILTER DIAGNOSTICS:", result["filter_diagnostics"])
    diag = result["pool_diagnostics"]
    print("Pools by DEX ID:", diag["pool_count_by_dex_id"])
    print("Pools by quote mint:", diag["pool_count_by_quote_mint"])
    print(f"Mapped pools with requested quote mint: {diag['mapped_pools_with_requested_quote_mint']}")
    if diag["shared_base_mints_across_mapped_dexes"]:
        print("Shared base mints across mapped DEXes:")
        for item in diag["shared_base_mints_across_mapped_dexes"][:20]:
            print(f"  {item['base_mint']}: venues={item['venues']} pools={item['pool_count']}")
    else:
        print("Shared base mints across mapped DEXes: none")
    print(f"Potential cross-DEX token/venue pairs: {result['candidate_pair_count']}")
    print(f"Pairs quoted: {result['scanned_pair_count']} (limit {args.max_pairs})")
    if result["unmapped_dex_ids"]:
        print("DEX IDs without explicit mapping:", ", ".join(result["unmapped_dex_ids"]))
    if not result["reports"]:
        print("No eligible same-mint, same-quote-token cross-DEX pairs found.")
    for item in result["reports"]:
        print(f"\n{item['status']} | {item['route']}")
        print(f"  Pool pair: {item['pool_pair']} | {item['pool_a_address']} / {item['pool_b_address']}")
        print(f"  Sources: {item['pool_a_sources']} / {item['pool_b_sources']}")
        print(f"  Indexed TVL: ${item['pool_a_tvl_usd']:,.2f} / ${item['pool_b_tvl_usd']:,.2f}")
        if item["status"] == "QUOTE_UNAVAILABLE":
            print("  Reason:", item["message"])
        else:
            print(f"  Net profit estimate: {item['net_profit_quote']} quote tokens "
                  f"(${item['net_profit_usd_estimate']} USD)")
            print(f"  Net margin: {item['net_margin_bps']} bps | Quote window: {item['quote_window_seconds']}s")
    print("\nDiscovery coverage:", result["coverage_note"])
    print("\nIMPORTANT: Jupiter routes are restricted to DEX labels, NOT these exact pool addresses.")
    print("Quotes are non-atomic estimates. No wallet, signing, transaction building, or execution.")


if __name__ == "__main__":
    main()
