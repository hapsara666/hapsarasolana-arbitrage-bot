"""Automatic read-only cross-DEX quote scan over multi-source eligible Solana pools.

Source DEX IDs/names must be explicitly mapped to exact current Jupiter labels.
Jupiter quotes are restricted by DEX label, not by the individual pool address.
No wallet, transaction builder, signer, or transaction submission is used.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from cross_dex_arb import (CostModel, fetch_dex_labels, scan_cross_dex_pair, _to_raw, WSOL_MINT, quote_multi_hop_cycle, enumerate_multi_hop_cycles)
from local_quote_engine import quote_exact_in
from raydium_cpmm_snapshot import fetch_raydium_cpmm_snapshot, to_raydium_cpmm_quote_snapshot
from raydium_amm_v4_snapshot import (
    fetch_raydium_amm_v4_snapshot,
    quote_raydium_amm_v4_exact_in,
)
from solana_account_snapshot import fetch_current_slot
from orca_live_snapshot import fetch_orca_whirlpool_snapshot
from orca_quote_adapter import run_orca_core_quote
from orca_whirlpool_snapshot import _address_from_key_b64
from new_pool_scanner import eligible_pools
from multi_source_pool_discovery import fetch_multi_source_pools
from priority_fee_estimator import fetch_recent_prioritization_fees, build_fee_estimate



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


def fetch_mint_decimals(mints, rpc_url: str | None = None, timeout: int = 15) -> dict[str, int]:
    """Read SPL Token / Token-2022 mint decimals through Solana JSON-RPC."""
    endpoint = (rpc_url or os.environ.get("SOLANA_RPC_URL") or
                "https://api.mainnet-beta.solana.com").strip()
    if not endpoint.startswith("https://"):
        raise RuntimeError("SOLANA_RPC_URL must be an HTTPS Solana RPC endpoint")
    unique = list(dict.fromkeys(str(mint) for mint in mints if mint))
    found: dict[str, int] = {}
    for offset in range(0, len(unique), 100):
        batch = unique[offset:offset + 100]
        body = json.dumps({
            "jsonrpc": "2.0", "id": offset // 100 + 1,
            "method": "getMultipleAccounts",
            "params": [batch, {"encoding": "jsonParsed", "commitment": "confirmed"}],
        }).encode("utf-8")
        request = Request(endpoint, data=body, headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "User-Agent": "solana-arbitrage-readonly-decimal-check/1.0",
        }, method="POST")
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Solana RPC mint-decimal lookup failed: {exc}") from exc
        if not isinstance(payload, dict) or payload.get("error"):
            raise RuntimeError("Solana RPC returned an invalid/error response for mint decimals")
        values = ((payload.get("result") or {}).get("value"))
        if not isinstance(values, list) or len(values) != len(batch):
            raise RuntimeError("Solana RPC returned an unexpected getMultipleAccounts response")
        for mint, account in zip(batch, values):
            if not isinstance(account, dict):
                continue
            parsed = (account.get("data") or {}).get("parsed") or {}
            info = parsed.get("info") or {}
            decimals = info.get("decimals")
            if parsed.get("type") == "mint" and isinstance(decimals, int) and not isinstance(decimals, bool):
                found[mint] = decimals
    return found


def build_candidate_pairs(pools, quote_mint: str, dex_map: dict[str, str]):
    """Build pairs by source DEX identity; Jupiter labels must also differ.

    Multiple source DEX IDs can share one Jupiter label. Such pools are not
    treated as separate quote venues because Jupiter's quote filter cannot
    distinguish their underlying pool addresses.
    """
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
        venue_id = (dex_id or dex_name or "unknown").casefold()
        key = (pool.base_mint, pool.quote_mint)
        groups[key].setdefault(venue_id, (dex_id or dex_name or "unknown", label, pool))

    candidates = []
    for (base_mint, pair_quote_mint), venues in groups.items():
        ordered = sorted(venues.values(), key=lambda item: (item[1].casefold(), item[0].casefold()))
        for (id_a, label_a, pool_a), (id_b, label_b, pool_b) in itertools.combinations(ordered, 2):
            if label_a.casefold() == label_b.casefold():
                continue
            candidates.append({
                "base_mint": base_mint,
                "quote_mint": pair_quote_mint,
                "dex_a": label_a,
                "dex_b": label_b,
                "dex_id_a": id_a,
                "dex_id_b": id_b,
                "pool_a": pool_a,
                "pool_b": pool_b,
            })
    candidates.sort(key=lambda item: (
        max(item["pool_a"].age_seconds, item["pool_b"].age_seconds),
        item["base_mint"], item["dex_a"].casefold(), item["dex_b"].casefold()
    ))
    return candidates, sorted(unmapped)



def build_multi_hop_candidates(pools, quote_mint: str, dex_map: dict[str, str],
                               decimals_by_mint: dict[str, int],
                               min_token_decimals: int = 6,
                               max_token_decimals: int = 9,
                               min_legs: int = 3, max_legs: int = 5,
                               max_cycles: int = 100):
    """Build bounded WSOL-closed cycles from discovered pool metadata.

    Each discovered pool contributes two directed quote candidates. Token
    decimals and exact Jupiter DEX labels are required before an edge is used.
    """
    edges = []
    unmapped = set()
    for pool in pools:
        mint_a = str(getattr(pool, "base_mint", "") or "")
        mint_b = str(getattr(pool, "quote_mint", "") or "")
        if not mint_a or not mint_b or mint_a == mint_b:
            continue
        dex_id = str(getattr(pool, "dex_id", "") or "").strip()
        dex_name = str(getattr(pool, "dex", "") or "").strip()
        label = dex_map.get(dex_id.casefold()) or dex_map.get(dex_name.casefold())
        if not label:
            unmapped.add(f"{dex_id} ({dex_name})" if dex_name else dex_id or "unknown")
            continue
        decimals_a = 9 if mint_a == quote_mint else decimals_by_mint.get(mint_a)
        decimals_b = 9 if mint_b == quote_mint else decimals_by_mint.get(mint_b)
        if not isinstance(decimals_a, int) or isinstance(decimals_a, bool):
            continue
        if not isinstance(decimals_b, int) or isinstance(decimals_b, bool):
            continue
        if not min_token_decimals <= decimals_a <= max_token_decimals:
            continue
        if not min_token_decimals <= decimals_b <= max_token_decimals:
            continue
        common = {
            "dex": label,
            "dex_id": dex_id or dex_name,
            "pool_address": str(getattr(pool, "address", "") or ""),
            "pair": str(getattr(pool, "pair", "") or ""),
        }
        edges.append({"input_mint": mint_a, "output_mint": mint_b, **common})
        edges.append({"input_mint": mint_b, "output_mint": mint_a, **common})
    cycles = enumerate_multi_hop_cycles(
        quote_mint, edges, min_legs=min_legs,
        max_legs=max_legs, max_cycles=max_cycles,
    )
    return cycles, sorted(unmapped)


def run_auto_scan(*, amount: Decimal, quote_mint: str, quote_decimals: int,
                  dex_map: dict[str, str], min_tvl_usd: float = 200,
                  max_age_seconds: float = 900, max_pairs: int = 5,
                  slippage_bps: int = 50, request_interval: float = 1.1,
                  quote_window_seconds: float = 20,
                  pool_fetcher=fetch_multi_source_pools, labels_fetcher=fetch_dex_labels,
                  quote_scanner=scan_cross_dex_pair, seed_mints=None,
                  min_token_decimals: int = 6, max_token_decimals: int = 9,
                  token_decimals_fetcher=fetch_mint_decimals,
                  raydium_snapshot_fetcher=None,
                  raydium_amm_v4_snapshot_fetcher=None,
                  orca_snapshot_fetcher=None,
                  orca_current_slot_fetcher=None,
                  orca_quote_runner=None,
                  estimate_priority_fees: bool = False,
                  priority_fee_fetcher=fetch_recent_prioritization_fees,
                  priority_fee_compute_units: int = 200_000,
                  priority_fee_percentile: int = 75,
                  max_multi_hop_cycles: int = 0,
                  multi_hop_max_legs: int = 5,
                  multi_hop_quote_scanner=quote_multi_hop_cycle):
    if max_pairs < 1:
        raise ValueError("max_pairs must be at least 1")
    if not isinstance(max_multi_hop_cycles, int) or isinstance(max_multi_hop_cycles, bool) or not 0 <= max_multi_hop_cycles <= 100:
        raise ValueError("max_multi_hop_cycles must be between 0 and 100")
    if not isinstance(multi_hop_max_legs, int) or isinstance(multi_hop_max_legs, bool) or not 3 <= multi_hop_max_legs <= 8:
        raise ValueError("multi_hop_max_legs must be between 3 and 8")
    if not (0 <= min_token_decimals <= max_token_decimals <= 18):
        raise ValueError("token decimal range must satisfy 0 <= min <= max <= 18")
    if request_interval < 1.0:
        raise ValueError("request_interval must be at least 1 second to avoid excessive quote requests")
    if quote_mint != WSOL_MINT:
        raise ValueError("SOL-only scanning requires the wrapped SOL (WSOL) quote mint")
    if quote_decimals != 9:
        raise ValueError("WSOL has 9 decimals; quote_decimals must be 9")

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
    token_mints = sorted({
        str(mint)
        for pool in pools
        for mint in (getattr(pool, "base_mint", ""), getattr(pool, "quote_mint", ""))
        if mint and str(mint) != quote_mint
    })
    decimals_by_mint = token_decimals_fetcher(token_mints) if token_mints else {}
    if quote_mint == WSOL_MINT:
        decimals_by_mint.setdefault(quote_mint, 9)
    if not isinstance(decimals_by_mint, dict):
        raise RuntimeError("Token-decimal lookup returned an unexpected response")
    decimal_counts: dict[int, int] = defaultdict(int)
    excluded_unknown_decimals = 0
    excluded_out_of_range_decimals = 0
    decimal_eligible_pools = []
    for pool in pools:
        decimals = decimals_by_mint.get(str(pool.base_mint))
        if not isinstance(decimals, int) or isinstance(decimals, bool):
            excluded_unknown_decimals += 1
            continue
        decimal_counts[decimals] += 1
        if not min_token_decimals <= decimals <= max_token_decimals:
            excluded_out_of_range_decimals += 1
            continue
        decimal_eligible_pools.append(pool)
    pools = decimal_eligible_pools
    candidates, unmapped = build_candidate_pairs(pools, quote_mint, dex_map)
    multi_hop_candidates, multi_hop_unmapped = build_multi_hop_candidates(
        pools, quote_mint, dex_map, decimals_by_mint,
        min_token_decimals=min_token_decimals,
        max_token_decimals=max_token_decimals,
        max_legs=multi_hop_max_legs,
        max_cycles=max(1, max_multi_hop_cycles) if max_multi_hop_cycles else 100,
    )

    dex_counts: dict[str, int] = {}
    quote_counts: dict[str, int] = {}
    mapped_venues_by_mint: dict[str, dict[str, str]] = defaultdict(dict)
    mapped_pool_counts_by_mint: dict[str, int] = defaultdict(int)
    mapped_quote_pool_count = 0
    for pool in pools:
        dex_key = str(getattr(pool, "dex_id", "") or getattr(pool, "dex", "") or "unknown")
        dex_counts[dex_key] = dex_counts.get(dex_key, 0) + 1
        pool_quote = str(getattr(pool, "quote_mint", "") or "unknown")
        quote_counts[pool_quote] = quote_counts.get(pool_quote, 0) + 1
        if pool_quote != quote_mint:
            continue
        dex_id = str(getattr(pool, "dex_id", "") or getattr(pool, "dex", "") or "unknown")
        dex_label = dex_map.get(dex_id.casefold()) or dex_map.get(str(getattr(pool, "dex", "") or "").casefold())
        if dex_label:
            mapped_quote_pool_count += 1
            mapped_venues_by_mint[pool.base_mint][dex_id] = dex_label
            mapped_pool_counts_by_mint[pool.base_mint] += 1
    shared_mints = [
        {
            "base_mint": mint,
            "dex_ids": sorted(venues),
            "venues": sorted({label for label in venues.values()}, key=str.casefold),
            "pool_count": mapped_pool_counts_by_mint[mint],
        }
        for mint, venues in sorted(mapped_venues_by_mint.items())
        if len({label.casefold() for label in venues.values()}) > 1
    ]
    same_label_shared_mints = [
        {
            "base_mint": mint,
            "dex_ids": sorted(venues),
            "jupiter_label": next(iter(venues.values())),
            "pool_count": mapped_pool_counts_by_mint[mint],
            "reason": "Distinct source DEX IDs resolve to the same Jupiter label; Jupiter cannot isolate these venues by pool address.",
        }
        for mint, venues in sorted(mapped_venues_by_mint.items())
        if len(venues) > 1 and len({label.casefold() for label in venues.values()}) == 1
    ]
    all_venues_by_mint: dict[str, set[str]] = defaultdict(set)
    all_pool_counts_by_mint: dict[str, int] = defaultdict(int)
    base_mints_by_dex: dict[str, set[str]] = defaultdict(set)
    base_pools_by_dex: dict[str, int] = defaultdict(int)
    for pool in pools:
        if str(getattr(pool, "quote_mint", "") or "") != quote_mint:
            continue
        dex_id = str(getattr(pool, "dex_id", "") or getattr(pool, "dex", "") or "unknown")
        base_mint = str(getattr(pool, "base_mint", "") or "")
        if not base_mint:
            continue
        base_mints_by_dex[dex_id].add(base_mint)
        base_pools_by_dex[dex_id] += 1
        all_venues_by_mint[base_mint].add(dex_id)
        all_pool_counts_by_mint[base_mint] += 1
    shared_all_dexes = [
        {"base_mint": mint, "dex_ids": sorted(venues), "pool_count": all_pool_counts_by_mint[mint]}
        for mint, venues in sorted(all_venues_by_mint.items()) if len(venues) > 1
    ]
    pool_diagnostics = {
        "pool_count_by_dex_id": dict(sorted(dex_counts.items(), key=lambda item: (-item[1], item[0].casefold()))),
        "pool_count_by_quote_mint": dict(sorted(quote_counts.items(), key=lambda item: (-item[1], item[0]))),
        "mapped_pools_with_requested_quote_mint": mapped_quote_pool_count,
        "shared_base_mints_across_mapped_dexes": shared_mints,
        "shared_base_mints_blocked_by_same_jupiter_label": same_label_shared_mints,
        "base_mint_coverage_by_dex_id": {
            dex_id: {"unique_base_mints": len(mints), "pool_count": base_pools_by_dex[dex_id]}
            for dex_id, mints in sorted(base_mints_by_dex.items())
        },
        "shared_base_mints_across_all_dex_ids": shared_all_dexes,
        "token_decimal_counts": dict(sorted(decimal_counts.items())),
        "excluded_unknown_token_decimals": excluded_unknown_decimals,
        "excluded_out_of_range_token_decimals": excluded_out_of_range_decimals,
    }
    amount_raw = _to_raw(amount, quote_decimals)
    model = CostModel(quote_decimals=9)
    reports = []
    multi_hop_reports = []
    selected_candidates = candidates[:max_pairs]
    priority_fee_estimates = {}
    if estimate_priority_fees:
        # Advisory only: the estimate is reported separately and is not silently
        # substituted into CostModel because actual CU use/signature count are unknown.
        for candidate in selected_candidates:
            addresses = [candidate["pool_a"].address, candidate["pool_b"].address]
            try:
                samples = priority_fee_fetcher(accounts=addresses)
                estimate = build_fee_estimate(
                    samples, compute_unit_limit=priority_fee_compute_units,
                    signature_count=1, percentile=priority_fee_percentile,
                )
                estimate["queried_writable_accounts"] = addresses
                estimate["cost_model_applied"] = False
            except Exception as exc:
                estimate = {
                    "status": "PRIORITY_FEE_LOOKUP_UNAVAILABLE",
                    "sample_count": 0,
                    "reason": str(exc),
                    "queried_writable_accounts": addresses,
                    "cost_model_applied": False,
                }
            priority_fee_estimates[tuple(addresses)] = estimate
    # If an RPC endpoint is configured, verify selected Raydium pools with
    # the protocol-aware CPMM adapter. Tests and callers may inject a fetcher.
    snapshot_fetcher = raydium_snapshot_fetcher
    amm_v4_snapshot_fetcher = raydium_amm_v4_snapshot_fetcher
    if os.environ.get("SOLANA_RPC_URL"):
        if snapshot_fetcher is None:
            snapshot_fetcher = fetch_raydium_cpmm_snapshot
        if amm_v4_snapshot_fetcher is None:
            amm_v4_snapshot_fetcher = fetch_raydium_amm_v4_snapshot
    raydium_local_quotes = {}
    if snapshot_fetcher is not None or amm_v4_snapshot_fetcher is not None:
        seen_raydium_pools = set()
        for candidate in selected_candidates:
            for pool in (candidate["pool_a"], candidate["pool_b"]):
                dex_id = str(getattr(pool, "dex_id", "") or "").casefold()
                dex_name = str(getattr(pool, "dex", "") or "").casefold()
                if dex_id != "raydium" and dex_name != "raydium":
                    continue
                if pool.address in seen_raydium_pools:
                    continue
                seen_raydium_pools.add(pool.address)
                expected_mints = (pool.base_mint, pool.quote_mint)
                current_slot = None
                cpmm_error = None
                if snapshot_fetcher is not None:
                    try:
                        verification = snapshot_fetcher(
                            pool.address, expected_mints=expected_mints,
                        )
                        quote_pool = to_raydium_cpmm_quote_snapshot(
                            verification, dex_id="raydium",
                        )
                        current_slot = verification.get("current_slot")
                        if not isinstance(current_slot, int) or isinstance(current_slot, bool):
                            raise ValueError("Raydium CPMM adapter did not return a validated current slot")
                        local_quote = quote_exact_in(
                            quote_pool, WSOL_MINT, pool.base_mint, amount_raw,
                            current_slot=current_slot,
                        )
                        raydium_local_quotes[pool.address] = {
                            "status": "RAYDIUM_CPMM_LOCAL_QUOTE_OK",
                            "protocol": "raydium-cpmm",
                            "verification_status": verification.get("status"),
                            "context_slot": verification.get("context_slot"),
                            "current_slot": current_slot,
                            "local_quote": local_quote,
                            "pool_address": pool.address,
                            "simulation_only": True,
                            "transactions_sent": False,
                        }
                        continue
                    except Exception as exc:
                        cpmm_error = str(exc)
                if amm_v4_snapshot_fetcher is not None:
                    try:
                        verification = amm_v4_snapshot_fetcher(
                            pool.address, expected_mints=expected_mints,
                        )
                        current_slot = verification.get("current_slot")
                        if not isinstance(current_slot, int) or isinstance(current_slot, bool):
                            raise ValueError("Raydium AMM v4 adapter did not return a validated current slot")
                        local_quote = quote_raydium_amm_v4_exact_in(
                            verification, WSOL_MINT, pool.base_mint, amount_raw,
                            current_slot=current_slot,
                        )
                        raydium_local_quotes[pool.address] = {
                            "status": "RAYDIUM_AMM_V4_LOCAL_QUOTE_OK",
                            "protocol": "raydium-amm-v4",
                            "verification_status": verification.get("status"),
                            "context_slot": verification.get("context_slot"),
                            "current_slot": current_slot,
                            "local_quote": local_quote,
                            "pool_address": pool.address,
                            "fallback_from_cpmm_error": cpmm_error,
                            "simulation_only": True,
                            "transactions_sent": False,
                        }
                        continue
                    except Exception as exc:
                        amm_v4_error = str(exc)
                else:
                    amm_v4_error = "Raydium AMM v4 adapter is not configured"
                raydium_local_quotes[pool.address] = {
                    "status": "RAYDIUM_LOCAL_QUOTE_UNAVAILABLE",
                    "pool_address": pool.address,
                    "cpmm_reason": cpmm_error or "Raydium CPMM adapter is not configured",
                    "amm_v4_reason": amm_v4_error,
                    "simulation_only": True,
                    "transactions_sent": False,
                }

    # Orca Whirlpool gets a separate official-core exact-in preview from
    # its exact pool address and a validated same-slot account snapshot.
    # This diagnostic is not substituted into Jupiter route profitability.
    if os.environ.get("SOLANA_RPC_URL"):
        if orca_snapshot_fetcher is None:
            orca_snapshot_fetcher = fetch_orca_whirlpool_snapshot
        if orca_current_slot_fetcher is None:
            orca_current_slot_fetcher = fetch_current_slot
        if orca_quote_runner is None:
            orca_quote_runner = run_orca_core_quote
    orca_local_quotes = {}
    if (orca_snapshot_fetcher is not None
            and orca_current_slot_fetcher is not None
            and orca_quote_runner is not None):
        seen_orca_pools = set()
        for candidate in selected_candidates:
            for pool in (candidate["pool_a"], candidate["pool_b"]):
                dex_id = str(getattr(pool, "dex_id", "") or "").casefold()
                dex_name = str(getattr(pool, "dex", "") or "").casefold()
                if dex_id != "orca" and dex_name != "orca":
                    continue
                if pool.address in seen_orca_pools:
                    continue
                seen_orca_pools.add(pool.address)
                try:
                    verification = orca_snapshot_fetcher(
                        pool.address,
                        expected_mints=(pool.base_mint, pool.quote_mint),
                    )
                    if (not isinstance(verification, dict)
                            or verification.get("status") != "ORCA_SAME_SLOT_SNAPSHOT_VALIDATED"
                            or verification.get("simulation_only") is not True
                            or verification.get("transactions_sent") is not False
                            or verification.get("quote_eligible") is not False):
                        raise ValueError("Orca snapshot is not a validated simulation-only snapshot")
                    context_slot = verification.get("context_slot")
                    if not isinstance(context_slot, int) or isinstance(context_slot, bool) or context_slot < 1:
                        raise ValueError("Orca snapshot context slot is invalid")
                    pool_state = verification.get("pool")
                    if not isinstance(pool_state, dict):
                        raise ValueError("Orca snapshot is missing decoded Whirlpool state")
                    mint_a_address = _address_from_key_b64(pool_state["token_mint_a_bytes_b64"])
                    mint_b_address = _address_from_key_b64(pool_state["token_mint_b_bytes_b64"])
                    if mint_a_address == WSOL_MINT:
                        specified_token_a = True
                    elif mint_b_address == WSOL_MINT:
                        specified_token_a = False
                    else:
                        raise ValueError("Orca pool does not contain the WSOL quote mint")
                    current_slot = orca_current_slot_fetcher()
                    if (not isinstance(current_slot, int) or isinstance(current_slot, bool)
                            or current_slot < context_slot):
                        raise ValueError("Current slot is invalid or behind the Orca snapshot")
                    quote = orca_quote_runner(
                        verification, amount_raw, specified_token_a, slippage_bps,
                        int(time.time()), current_slot,
                    )
                    if (not isinstance(quote, dict)
                            or quote.get("status") != "ORCA_CORE_EXACT_IN_QUOTE"
                            or quote.get("quote_eligible") is not False
                            or quote.get("simulation_only") is not True
                            or quote.get("transactions_sent") is not False):
                        raise ValueError("Orca core did not return a simulation-only exact-in quote")
                    orca_local_quotes[pool.address] = {
                        "status": "ORCA_CORE_LOCAL_QUOTE_PREVIEW",
                        "protocol": "orca-whirlpool",
                        "verification_status": verification.get("status"),
                        "context_slot": verification.get("context_slot"),
                        "current_slot": current_slot,
                        "pool_address": pool.address,
                        "local_quote": quote,
                        "quote_eligible": False,
                        "profitability_eligible": False,
                        "note": (
                            "Official-core exact-in preview only; not used as a cross-DEX "
                            "route quote or profitability signal."
                        ),
                        "simulation_only": True,
                        "transactions_sent": False,
                    }
                except Exception as exc:
                    orca_local_quotes[pool.address] = {
                        "status": "ORCA_LOCAL_QUOTE_UNAVAILABLE",
                        "pool_address": pool.address,
                        "reason": str(exc),
                        "quote_eligible": False,
                        "profitability_eligible": False,
                        "simulation_only": True,
                        "transactions_sent": False,
                    }

    for candidate in selected_candidates:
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
                "pool_pair": candidate["pool_a"].pair,
                "pool_age_seconds": max(candidate["pool_a"].age_seconds, candidate["pool_b"].age_seconds),
                "pool_a_sources": payload.get("source_provenance", {}).get(candidate["pool_a"].address, []),
                "pool_b_sources": payload.get("source_provenance", {}).get(candidate["pool_b"].address, []),
                "raydium_cpmm_local_quotes": {
                    address: raydium_local_quotes[address]
                    for address in (candidate["pool_a"].address, candidate["pool_b"].address)
                    if address in raydium_local_quotes
                },
                "raydium_local_quotes": {
                    address: raydium_local_quotes[address]
                    for address in (candidate["pool_a"].address, candidate["pool_b"].address)
                    if address in raydium_local_quotes
                },
                "orca_local_quotes": {
                    address: orca_local_quotes[address]
                    for address in (candidate["pool_a"].address, candidate["pool_b"].address)
                    if address in orca_local_quotes
                },
                "jupiter_quote_pool_specific": False,
                "priority_fee_estimate": priority_fee_estimates.get((
                    candidate["pool_a"].address, candidate["pool_b"].address,
                )),
            })
        if candidate is not candidates[min(len(candidates), max_pairs) - 1] and request_interval > 0:
            time.sleep(request_interval)
    if max_multi_hop_cycles:
        for cycle in multi_hop_candidates[:max_multi_hop_cycles]:
            result = multi_hop_quote_scanner(
                quote_mint, amount_raw, cycle,
                slippage_bps=slippage_bps, cost_model=model,
                request_interval=request_interval,
                quote_window_seconds=quote_window_seconds,
            )
            multi_hop_reports.append({
                **result,
                "pool_addresses": [leg.get("pool_address") for leg in cycle],
                "dex_ids": [leg.get("dex_id") for leg in cycle],
                "pair_labels": [leg.get("pair") for leg in cycle],
                "jupiter_quote_pool_specific": False,
                "quote_restriction_note": (
                    "Jupiter quotes are restricted by DEX label, not guaranteed to use "
                    "the discovered pool addresses listed in this report."
                ),
                "transactions_sent": False,
                "simulation_only": True,
            })
    reports.sort(key=lambda item: (
        item.get("status") != "NET_POSITIVE_AFTER_ESTIMATED_COSTS",
        -int(item.get("net_profit_quote_raw", 0)),
    ))
    multi_hop_reports.sort(key=lambda item: (
        item.get("status") != "NET_POSITIVE_AFTER_ESTIMATED_COSTS",
        -int(item.get("net_profit_quote_raw", 0)),
    ))
    return {
        "eligible_pool_count": len(pools),
        "indexed_pool_count_before_token_decimal_filter": len(payload["pools"]) if isinstance(payload.get("pools"), list) else len(eligible_pools(payload.get("data", []), payload.get("included", []), min_tvl_usd=min_tvl_usd, max_age_seconds=max_age_seconds)),
        "min_token_decimals": min_token_decimals,
        "max_token_decimals": max_token_decimals,
        "candidate_pair_count": len(candidates),
        "scanned_pair_count": min(len(candidates), max_pairs),
        "multi_hop_candidate_count": len(multi_hop_candidates),
        "multi_hop_scanned_count": len(multi_hop_reports),
        "multi_hop_reports": multi_hop_reports,
        "multi_hop_unmapped_dex_ids": multi_hop_unmapped,
        "unmapped_dex_ids": unmapped,
        "source_counts": payload.get("source_counts", {}),
        "source_errors": payload.get("source_errors", {}),
        "source_diagnostics": payload.get("source_diagnostics", {}),
        "filter_diagnostics": payload.get("filter_diagnostics", {}),
        "pool_diagnostics": pool_diagnostics,
        "quote_mint": quote_mint,
        "quote_decimals": quote_decimals,
        "priority_fee_estimation_enabled": estimate_priority_fees,
        "priority_fee_estimate_count": len(priority_fee_estimates),
        "priority_fee_cost_model_applied": False,
        "priority_fee_estimation_note": (
            "Advisory estimate from getRecentPrioritizationFees using both candidate pool addresses. "
            "It is not subtracted from reported net profit because actual transaction compute-unit use, "
            "writable account set, and signature count are not known. Configure/validate these before "
            "using any fee estimate for a profitability decision."
        ),
        "unique_pool_count": payload.get("unique_pool_count", len(pools)),
        "coverage_note": payload.get("coverage_note", "Custom pool source adapter."),
        "raydium_cpmm_local_quote_count": sum(
            item.get("status") == "RAYDIUM_CPMM_LOCAL_QUOTE_OK"
            for item in raydium_local_quotes.values()
        ),
        "raydium_amm_v4_local_quote_count": sum(
            item.get("status") == "RAYDIUM_AMM_V4_LOCAL_QUOTE_OK"
            for item in raydium_local_quotes.values()
        ),
        "raydium_local_quote_count": sum(
            item.get("status") in {
                "RAYDIUM_CPMM_LOCAL_QUOTE_OK",
                "RAYDIUM_AMM_V4_LOCAL_QUOTE_OK",
            }
            for item in raydium_local_quotes.values()
        ),
        "raydium_local_quotes": raydium_local_quotes,
        "orca_local_quote_count": sum(
            item.get("status") == "ORCA_CORE_LOCAL_QUOTE_PREVIEW"
            for item in orca_local_quotes.values()
        ),
        "orca_local_quote_unavailable_count": sum(
            item.get("status") == "ORCA_LOCAL_QUOTE_UNAVAILABLE"
            for item in orca_local_quotes.values()
        ),
        "orca_local_quotes": orca_local_quotes,
        "orca_local_quote_integration_note": (
            "Orca Whirlpool pools are optionally read from exact pool addresses, "
            "validated as coherent snapshots, and quoted with the official Orca core. "
            "These single-pool previews are diagnostics only: they are not used as "
            "cross-DEX route quotes or profitability signals."
        ),
        "raydium_local_quote_integration_note": (
            "Selected Raydium pools are tried with the protocol-aware CPMM adapter, then the AMM v4 adapter when configured. "
            "Each successful result is a single-pool exact-in preview tied to the exact pool address and verified snapshot. "
            "This is not a two-pool local arbitrage cycle; cross-DEX cycle simulation still requires a verified quote snapshot "
            "from the other venue. Jupiter routes remain DEX-label restricted, not exact-pool restricted."
        ),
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
    parser.add_argument("--quote-mint", default=WSOL_MINT,
                        help="Starting/ending token mint (fixed to wrapped SOL / WSOL)")
    parser.add_argument("--amount", type=_decimal_arg, default=Decimal("100"),
                        help="Starting amount in human quote-token units")
    parser.add_argument("--quote-decimals", type=int, default=9,
                        help="WSOL decimals (fixed at 9)")
    parser.add_argument("--min-token-decimals", type=int, default=6,
                        help="Minimum base-token mint decimals to include (default: 6)")
    parser.add_argument("--max-token-decimals", type=int, default=9,
                        help="Maximum base-token mint decimals to include (default: 9)")
    parser.add_argument("--dex-map", required=True,
                        help="Explicit DEX ID/name=exact Jupiter label pairs, separated by semicolons")
    parser.add_argument("--seed-mints", default="",
                        help="Optional comma-separated Solana token mints to expand via DEX Screener")
    parser.add_argument("--min-tvl", type=float, default=200)
    parser.add_argument("--max-age-minutes", type=float, default=15)
    parser.add_argument("--max-pairs", type=int, default=5)
    parser.add_argument("--max-multi-hop-cycles", type=int, default=0,
                        help="Opt in to quote up to this many WSOL-closed 3+ leg cycles (0 disables)")
    parser.add_argument("--multi-hop-max-legs", type=int, default=5,
                        help="Maximum swaps per multi-hop cycle (3-8)")
    parser.add_argument("--slippage-bps", type=int, default=50)
    parser.add_argument("--request-interval", type=float, default=1.1)
    parser.add_argument("--quote-window-seconds", type=float, default=20)
    parser.add_argument("--estimate-priority-fees", action="store_true",
                        help="Fetch advisory priority-fee samples for each candidate pair (not applied to net profit)")
    parser.add_argument("--priority-fee-compute-units", type=int, default=200_000,
                        help="Hypothetical CU limit used only for advisory fee estimates (default: 200000)")
    parser.add_argument("--priority-fee-percentile", type=int, default=75,
                        help="Nearest-rank percentile for advisory priority-fee samples (default: 75)")
    args = parser.parse_args()
    if args.min_tvl < 0 or args.max_age_minutes <= 0:
        parser.error("--min-tvl must be nonnegative and --max-age-minutes must be positive")
    if not 0 <= args.slippage_bps <= 5000:
        parser.error("--slippage-bps must be between 0 and 5000")
    if not 1 <= args.priority_fee_compute_units <= 1_400_000:
        parser.error("--priority-fee-compute-units must be between 1 and 1400000")
    if not 1 <= args.priority_fee_percentile <= 100:
        parser.error("--priority-fee-percentile must be between 1 and 100")
    try:
        mapping = parse_dex_map(args.dex_map)
        result = run_auto_scan(
            amount=args.amount, quote_mint=args.quote_mint,
            quote_decimals=args.quote_decimals, dex_map=mapping,
            min_token_decimals=args.min_token_decimals,
            max_token_decimals=args.max_token_decimals,
            min_tvl_usd=args.min_tvl, max_age_seconds=args.max_age_minutes * 60,
            max_pairs=args.max_pairs, slippage_bps=args.slippage_bps,
            request_interval=args.request_interval,
            quote_window_seconds=args.quote_window_seconds,
            seed_mints=[mint.strip() for mint in args.seed_mints.split(",") if mint.strip()],
            estimate_priority_fees=args.estimate_priority_fees,
            priority_fee_compute_units=args.priority_fee_compute_units,
            priority_fee_percentile=args.priority_fee_percentile,
            max_multi_hop_cycles=args.max_multi_hop_cycles,
            multi_hop_max_legs=args.multi_hop_max_legs,
        )
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))

    print("AUTOMATIC CROSS-DEX QUOTE SCANNER")
    print("READ_ONLY=True | SIMULATION_ONLY=True | TRANSACTIONS_SENT=False")
    print(f"Quote mint: {result['quote_mint']} | decimals: {result['quote_decimals']} | unit: SOL")
    print(f"Unique pools after deduplication: {result['unique_pool_count']}")
    print(f"Pools before token-decimal filter: {result['indexed_pool_count_before_token_decimal_filter']}")
    print(f"Eligible pools after token-decimal filter: {result['eligible_pool_count']}")
    print("Advisory priority-fee estimation enabled:", result["priority_fee_estimation_enabled"])
    print("Priority-fee estimate count:", result["priority_fee_estimate_count"])
    print("Priority-fee estimates applied to net profit:", result["priority_fee_cost_model_applied"])
    print(f"Base-token decimals accepted: {result['min_token_decimals']}-{result['max_token_decimals']}")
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
        filter_stats = dict(result["filter_diagnostics"])
        by_dex = filter_stats.pop("filter_diagnostics_by_dex", {})
        source_by_dex = filter_stats.pop("source_records_by_dex", {})
        print("POOL FILTER DIAGNOSTICS:", filter_stats)
        if source_by_dex:
            print("SOURCE RECORDS BY DEX ID:", source_by_dex)
        if by_dex:
            print("POOL FILTER DIAGNOSTICS BY DEX ID:")
            for dex_id, stats in by_dex.items():
                print(f"  {dex_id}: {stats}")
    diag = result["pool_diagnostics"]
    print("Token decimal diagnostics:", {
        "counts": diag["token_decimal_counts"],
        "excluded_unknown": diag["excluded_unknown_token_decimals"],
        "excluded_out_of_range": diag["excluded_out_of_range_token_decimals"],
    })
    print("Pools by DEX ID:", diag["pool_count_by_dex_id"])
    print("Pools by quote mint:", diag["pool_count_by_quote_mint"])
    discovery_mints = result.get("discovery_mint_diagnostics", {})
    if discovery_mints:
        print("DISCOVERY WSOL MINT COVERAGE (before TVL/age filters):", discovery_mints)
    print("WSOL BASE MINT COVERAGE BY DEX ID (after token-decimal filter):", diag["base_mint_coverage_by_dex_id"])
    if diag["shared_base_mints_across_all_dex_ids"]:
        print("Shared base mints across all DEX IDs:")
        for item in diag["shared_base_mints_across_all_dex_ids"][:20]:
            print(f"  {item['base_mint']}: dex_ids={item['dex_ids']} pools={item['pool_count']}")
    else:
        print("Shared base mints across all DEX IDs: none")
    print(f"Mapped pools with requested quote mint: {diag['mapped_pools_with_requested_quote_mint']}")
    if diag["shared_base_mints_across_mapped_dexes"]:
        print("Shared base mints across mapped DEXes with distinct Jupiter labels:")
        for item in diag["shared_base_mints_across_mapped_dexes"][:20]:
            print(f"  {item['base_mint']}: dex_ids={item['dex_ids']} labels={item['venues']} pools={item['pool_count']}")
    else:
        print("Shared base mints across mapped DEXes with distinct Jupiter labels: none")
    if diag["shared_base_mints_blocked_by_same_jupiter_label"]:
        print("Shared base mints blocked because source DEX IDs share one Jupiter label:")
        for item in diag["shared_base_mints_blocked_by_same_jupiter_label"][:20]:
            print(f"  {item['base_mint']}: dex_ids={item['dex_ids']} label={item['jupiter_label']} pools={item['pool_count']}")
            print("   ", item["reason"])
    else:
        print("Shared base mints blocked by same Jupiter label: none")
    print(f"Potential cross-DEX token/venue pairs: {result['candidate_pair_count']}")
    print(f"Pairs quoted: {result['scanned_pair_count']} (limit {args.max_pairs})")
    print(f"Potential multi-hop cycles: {result['multi_hop_candidate_count']}")
    print(f"Multi-hop cycles quoted: {result['multi_hop_scanned_count']} (limit {args.max_multi_hop_cycles})")
    for item in result["multi_hop_reports"]:
        print(f"  MULTI-HOP {item['status']} | {item.get('route', ' -> '.join(item.get('dex_sequence', [])))}")
        if item.get("message"):
            print("    Reason:", item["message"])
        elif item.get("net_profit_quote") is not None:
            print("    Conservative net estimate:", item["net_profit_quote"], "SOL")
    if result["unmapped_dex_ids"]:
        print("DEX IDs without explicit mapping:", ", ".join(result["unmapped_dex_ids"]))
    if result.get("raydium_cpmm_local_quotes"):
        print("RAYDIUM CPMM LOCAL SNAPSHOT QUOTES:")
        for address, item in result["raydium_cpmm_local_quotes"].items():
            print("  ", address, "|", item["status"])
            if item.get("local_quote"):
                quote = item["local_quote"]
                print("    SOL input raw:", quote["input_amount_raw"],
                      "| token output raw:", quote["output_amount_raw"],
                      "| pool fee raw:", quote["pool_fee_raw"],
                      "| slot:", item["context_slot"], "->", item["current_slot"])
            elif item.get("reason"):
                print("    Reason:", item["reason"])
    elif os.environ.get("SOLANA_RPC_URL"):
        print("Raydium CPMM local preview: no selected Raydium pool was verified.")
    else:
        print("Raydium CPMM local preview skipped: SOLANA_RPC_URL is not configured.")

    if not result["reports"]:
        print("No eligible same-mint, same-quote-token cross-DEX pairs found.")
    for item in result["reports"]:
        print(f"\n{item['status']} | {item['route']}")
        print(f"  Pool pair: {item['pool_pair']} | {item['pool_a_address']} / {item['pool_b_address']}")
        print(f"  Sources: {item['pool_a_sources']} / {item['pool_b_sources']}")
        if item["status"] == "QUOTE_UNAVAILABLE":
            print("  Reason:", item["message"])
        else:
            print(f"  Net profit estimate: {item['net_profit_quote']} SOL")
            print(f"  Net margin: {item['net_margin_bps']} bps | Quote window: {item['quote_window_seconds']}s")
    print("\nDiscovery coverage:", result["coverage_note"])
    print("\nIMPORTANT: Jupiter routes are restricted to DEX labels, NOT these exact pool addresses.")
    print("Quotes are non-atomic estimates. No wallet, signing, transaction building, or execution.")


if __name__ == "__main__":
    main()
