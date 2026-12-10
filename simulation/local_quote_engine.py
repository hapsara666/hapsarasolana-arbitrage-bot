"""Local, read-only quote math for verified constant-product pool snapshots.

This module deliberately does not fetch accounts, build instructions, sign, or send
transactions. Callers must supply reserves read from verified on-chain vaults.
It supports constant-product pools only; CLMM and DLMM pools require dedicated
tick/bin-aware implementations and are rejected rather than approximated.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

BPS_DENOMINATOR = 10_000
WSOL_MINT = "So11111111111111111111111111111111111111112"
SIMULATION_ONLY = True
TRANSACTIONS_SENT = False


@dataclass(frozen=True)
class ConstantProductPoolSnapshot:
    pool_address: str
    dex_id: str
    mint_a: str
    mint_b: str
    reserve_a_raw: int
    reserve_b_raw: int
    decimals_a: int
    decimals_b: int
    fee_bps: int
    context_slot: int
    curve_type: str = "constant_product"
    fee_rate_numerator: int | None = None
    fee_rate_denominator: int | None = None


def _require_int(name: str, value: Any, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def validate_snapshot(pool: ConstantProductPoolSnapshot, current_slot: int,
                      max_slot_lag: int = 150) -> None:
    """Reject incomplete, unsupported, or stale pool snapshots."""
    if not isinstance(pool, ConstantProductPoolSnapshot):
        raise ValueError("pool must be a ConstantProductPoolSnapshot")
    if not pool.pool_address.strip() or not pool.dex_id.strip():
        raise ValueError("pool_address and dex_id are required")
    if not pool.mint_a or not pool.mint_b or pool.mint_a == pool.mint_b:
        raise ValueError("Pool must contain two distinct mint addresses")
    if pool.curve_type != "constant_product":
        raise ValueError(
            f"Unsupported curve_type {pool.curve_type!r}; CLMM/DLMM need dedicated quote engines"
        )
    _require_int("reserve_a_raw", pool.reserve_a_raw, 1)
    _require_int("reserve_b_raw", pool.reserve_b_raw, 1)
    _require_int("decimals_a", pool.decimals_a)
    _require_int("decimals_b", pool.decimals_b)
    if pool.decimals_a > 18 or pool.decimals_b > 18:
        raise ValueError("Token decimals must be between 0 and 18")
    _require_int("fee_bps", pool.fee_bps)
    if pool.fee_bps >= BPS_DENOMINATOR:
        raise ValueError("fee_bps must be below 10000")
    if (pool.fee_rate_numerator is None) != (pool.fee_rate_denominator is None):
        raise ValueError("Exact fee numerator and denominator must be supplied together")
    if pool.fee_rate_numerator is not None:
        _require_int("fee_rate_numerator", pool.fee_rate_numerator)
        _require_int("fee_rate_denominator", pool.fee_rate_denominator, 1)
        if pool.fee_rate_numerator >= pool.fee_rate_denominator:
            raise ValueError("Exact fee rate must be below 100 percent")
    _require_int("context_slot", pool.context_slot, 1)
    current = _require_int("current_slot", current_slot, 1)
    lag = _require_int("max_slot_lag", max_slot_lag)
    if pool.context_slot > current:
        raise ValueError("Pool snapshot context_slot is ahead of current_slot")
    if current - pool.context_slot > lag:
        raise ValueError(
            f"Stale pool snapshot: slot lag {current - pool.context_slot} exceeds {lag}"
        )



def snapshot_from_verified_vaults(
    pool_address: str,
    dex_id: str,
    verification: dict[str, Any],
    mint_a: str,
    mint_b: str,
    fee_bps: int,
    context_slot: int,
    curve_type: str = "constant_product",
) -> ConstantProductPoolSnapshot:
    """Build a snapshot only from the existing verifier's successful vault result.

    The verifier may return either ONCHAIN_VAULTS_VERIFIED or
    ONCHAIN_VAULTS_VERIFIED_PRICE_UNAVAILABLE. USD pricing is not needed for
    reserve-based quote math; both vault mint identities and raw balances are.
    """
    if not isinstance(verification, dict) or verification.get("status") not in {
        "ONCHAIN_VAULTS_VERIFIED",
        "ONCHAIN_VAULTS_VERIFIED_PRICE_UNAVAILABLE",
    }:
        raise ValueError("Only successfully verified on-chain vault results are accepted")
    if not mint_a or not mint_b or mint_a == mint_b:
        raise ValueError("Two distinct expected mint addresses are required")
    vaults = verification.get("vaults")
    if not isinstance(vaults, list) or len(vaults) != 2:
        raise ValueError("Verified result must contain exactly two vaults")
    by_mint = {}
    for vault in vaults:
        if not isinstance(vault, dict):
            raise ValueError("Verified vault entry is invalid")
        mint = vault.get("mint")
        if not isinstance(mint, str) or mint in by_mint:
            raise ValueError("Verified vault mints are missing or duplicated")
        raw = vault.get("raw_amount")
        decimals = vault.get("decimals")
        if not isinstance(raw, str) or not raw.isdigit():
            raise ValueError("Verified vault raw_amount must be a non-negative integer string")
        _require_int("verified vault decimals", decimals)
        by_mint[mint] = (int(raw), decimals)
    if set(by_mint) != {mint_a, mint_b}:
        raise ValueError("Verified vault mints do not match the requested pool mints")
    reserve_a, decimals_a = by_mint[mint_a]
    reserve_b, decimals_b = by_mint[mint_b]
    return ConstantProductPoolSnapshot(
        pool_address=pool_address,
        dex_id=dex_id,
        mint_a=mint_a,
        mint_b=mint_b,
        reserve_a_raw=reserve_a,
        reserve_b_raw=reserve_b,
        decimals_a=decimals_a,
        decimals_b=decimals_b,
        fee_bps=fee_bps,
        context_slot=context_slot,
        curve_type=curve_type,
    )

def quote_exact_in(pool: ConstantProductPoolSnapshot, input_mint: str,
                   output_mint: str, amount_in_raw: int, current_slot: int,
                   max_slot_lag: int = 150) -> dict[str, Any]:
    """Calculate an integer-only exact-in quote from verified vault reserves.

    Fee is charged on the input side using either basis points or an exact
    numerator/denominator rate. Fee rounds up and output rounds down.
    """
    validate_snapshot(pool, current_slot, max_slot_lag)
    amount = _require_int("amount_in_raw", amount_in_raw, 1)
    if input_mint == output_mint:
        raise ValueError("input_mint and output_mint must differ")
    if input_mint == pool.mint_a and output_mint == pool.mint_b:
        reserve_in, reserve_out = pool.reserve_a_raw, pool.reserve_b_raw
        input_decimals, output_decimals = pool.decimals_a, pool.decimals_b
    elif input_mint == pool.mint_b and output_mint == pool.mint_a:
        reserve_in, reserve_out = pool.reserve_b_raw, pool.reserve_a_raw
        input_decimals, output_decimals = pool.decimals_b, pool.decimals_a
    else:
        raise ValueError("Requested mint pair does not match this exact pool")

    # Raydium uses a 1,000,000 denominator and ceil-divides the fee.
    # The basis-point path preserves the same conservative integer behavior.
    if pool.fee_rate_numerator is not None:
        fee_raw = (
            amount * pool.fee_rate_numerator + pool.fee_rate_denominator - 1
        ) // pool.fee_rate_denominator
    else:
        fee_raw = (
            amount * pool.fee_bps + BPS_DENOMINATOR - 1
        ) // BPS_DENOMINATOR
    amount_after_fee = amount - fee_raw
    if amount_after_fee <= 0:
        raise ValueError("Input amount is too small after pool fee rounding")
    output_raw = (reserve_out * amount_after_fee) // (reserve_in + amount_after_fee)
    if output_raw <= 0 or output_raw >= reserve_out:
        raise ValueError("Pool reserves cannot produce a valid positive output")

    return {
        "status": "LOCAL_QUOTE_OK",
        "pool_address": pool.pool_address,
        "dex_id": pool.dex_id,
        "input_mint": input_mint,
        "output_mint": output_mint,
        "input_amount_raw": amount,
        "pool_fee_raw": fee_raw,
        "fee_rate_numerator": (
            pool.fee_rate_numerator if pool.fee_rate_numerator is not None
            else pool.fee_bps
        ),
        "fee_rate_denominator": (
            pool.fee_rate_denominator if pool.fee_rate_denominator is not None
            else BPS_DENOMINATOR
        ),
        "input_after_fee_raw": amount_after_fee,
        "output_amount_raw": output_raw,
        "input_decimals": input_decimals,
        "output_decimals": output_decimals,
        "context_slot": pool.context_slot,
        "curve_type": pool.curve_type,
        "quote_method": "constant_product_integer_math",
        "simulation_only": True,
        "transactions_sent": False,
    }


def _cycle(pool_in: ConstantProductPoolSnapshot,
           pool_out: ConstantProductPoolSnapshot, amount_in_raw: int,
           current_slot: int, max_slot_lag: int,
           network_cost_sol_raw: int) -> dict[str, Any]:
    first = quote_exact_in(
        pool_in, WSOL_MINT, _other_mint(pool_in, WSOL_MINT),
        amount_in_raw, current_slot, max_slot_lag,
    )
    base_mint = first["output_mint"]
    second = quote_exact_in(
        pool_out, base_mint, WSOL_MINT,
        first["output_amount_raw"], current_slot, max_slot_lag,
    )
    final_amount = second["output_amount_raw"]
    gross = final_amount - amount_in_raw
    net = gross - network_cost_sol_raw
    return {
        "status": "NET_POSITIVE_AFTER_ESTIMATED_NETWORK_COST" if net > 0 else "NO_NET_EDGE",
        "buy_pool": pool_in.pool_address,
        "buy_dex_id": pool_in.dex_id,
        "sell_pool": pool_out.pool_address,
        "sell_dex_id": pool_out.dex_id,
        "base_mint": base_mint,
        "input_sol_raw": amount_in_raw,
        "intermediate_token_raw": first["output_amount_raw"],
        "final_sol_raw": final_amount,
        "gross_profit_sol_raw": gross,
        "estimated_network_cost_sol_raw": network_cost_sol_raw,
        "net_profit_sol_raw": net,
        "buy_leg": first,
        "sell_leg": second,
        "quote_method": "local_constant_product_pool_snapshots",
        "simulation_only": True,
        "transactions_sent": False,
    }


def _other_mint(pool: ConstantProductPoolSnapshot, mint: str) -> str:
    if pool.mint_a == mint:
        return pool.mint_b
    if pool.mint_b == mint:
        return pool.mint_a
    raise ValueError("Pool does not contain the required WSOL mint")


def _decimals_for_mint(pool: ConstantProductPoolSnapshot, mint: str) -> int:
    if pool.mint_a == mint:
        return pool.decimals_a
    if pool.mint_b == mint:
        return pool.decimals_b
    raise ValueError("Pool does not contain the requested mint")


def simulate_two_pool_cycle(
    pool_a: ConstantProductPoolSnapshot,
    pool_b: ConstantProductPoolSnapshot,
    amount_in_sol_raw: int,
    current_slot: int,
    network_cost_sol_raw: int = 0,
    max_slot_lag: int = 150,
) -> list[dict[str, Any]]:
    """Simulate both directions using two exact pool addresses and WSOL as the numeraire."""
    amount = _require_int("amount_in_sol_raw", amount_in_sol_raw, 1)
    cost = _require_int("network_cost_sol_raw", network_cost_sol_raw)
    if pool_a.pool_address == pool_b.pool_address:
        raise ValueError("Two distinct pool addresses are required")
    if pool_a.dex_id.casefold() == pool_b.dex_id.casefold():
        raise ValueError("Two distinct source DEX IDs are required")
    base_a = _other_mint(pool_a, WSOL_MINT)
    base_b = _other_mint(pool_b, WSOL_MINT)
    if base_a != base_b:
        raise ValueError("Both pools must contain WSOL and the same non-WSOL mint")
    validate_snapshot(pool_a, current_slot, max_slot_lag)
    validate_snapshot(pool_b, current_slot, max_slot_lag)
    if _decimals_for_mint(pool_a, WSOL_MINT) != 9 or _decimals_for_mint(pool_b, WSOL_MINT) != 9:
        raise ValueError("WSOL must use 9 decimals because cycle amounts are expressed in lamports")
    if _decimals_for_mint(pool_a, base_a) != _decimals_for_mint(pool_b, base_b):
        raise ValueError("Both pool snapshots must agree on the shared token decimals")
    return [
        _cycle(pool_a, pool_b, amount, current_slot, max_slot_lag, cost),
        _cycle(pool_b, pool_a, amount, current_slot, max_slot_lag, cost),
    ]
