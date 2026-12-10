"""Safe local adapter from validated Orca snapshots to the official Rust quote core.

This module invokes only the isolated quote binary. It does not build or send
transactions, access wallets, or perform RPC requests.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
from typing import Any

CLASSIC_SPL_TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
MAX_U64 = (1 << 64) - 1


def _uint(value: Any, label: str, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        raise ValueError(f"{label} must be an integer from 0 to {maximum}")
    return value


def build_orca_core_quote_input(
    decoded_snapshot: dict[str, Any],
    token_in_raw: int,
    specified_token_a: bool,
    slippage_tolerance_bps: int,
    timestamp_unix: int,
    *,
    current_slot: int,
    max_slot_age: int = 3,
) -> dict[str, Any]:
    """Build the strict JSON contract expected by orca_quote_bridge."""

    if not isinstance(decoded_snapshot, dict):
        raise ValueError("A decoded Orca snapshot is required")
    if decoded_snapshot.get("protocol") != "orca_whirlpool":
        raise ValueError("Snapshot is not an Orca Whirlpool snapshot")
    if decoded_snapshot.get("quote_eligible") is not False:
        raise ValueError("Snapshot eligibility state is invalid")
    if not isinstance(decoded_snapshot.get("context_slot"), int) or isinstance(
        decoded_snapshot.get("context_slot"), bool
    ):
        raise ValueError("Snapshot context slot is invalid")
    snapshot_slot = _uint(decoded_snapshot["context_slot"], "context_slot", MAX_U64)
    observed_slot = _uint(current_slot, "current_slot", MAX_U64)
    allowed_age = _uint(max_slot_age, "max_slot_age", 100)
    if observed_slot < snapshot_slot:
        raise ValueError("Current slot is behind the snapshot context slot")
    slot_age = observed_slot - snapshot_slot
    if slot_age > allowed_age:
        raise ValueError("Orca snapshot is stale for quote evaluation")
    pool = decoded_snapshot.get("pool")
    arrays = decoded_snapshot.get("tick_arrays")
    if not isinstance(pool, dict) or not isinstance(arrays, list) or not 1 <= len(arrays) <= 6:
        raise ValueError("Decoded pool and one to six tick arrays are required")
    if not isinstance(decoded_snapshot.get("vault_a"), dict) or not isinstance(
        decoded_snapshot.get("vault_b"), dict
    ):
        raise ValueError("Both vault token accounts must be validated in the same snapshot")
    for vault_name in ("vault_a", "vault_b"):
        vault_amount = _uint(
            decoded_snapshot[vault_name].get("amount_raw"),
            f"{vault_name}.amount_raw",
            MAX_U64,
        )
        if vault_amount == 0:
            raise ValueError("Both Orca vaults must have positive token balances")
    for mint_name in ("mint_a", "mint_b"):
        mint = decoded_snapshot.get(mint_name)
        if not isinstance(mint, dict) or mint.get("token_program") != CLASSIC_SPL_TOKEN_PROGRAM_ID:
            raise ValueError("Both mint accounts must be validated classic SPL Token mints")
        if mint.get("is_initialized") is not True:
            raise ValueError("Both mint accounts must be initialized")
    if type(specified_token_a) is not bool:
        raise ValueError("specified_token_a must be a boolean")
    amount = _uint(token_in_raw, "token_in_raw", MAX_U64)
    if amount == 0:
        raise ValueError("token_in_raw must be positive")
    slippage = _uint(slippage_tolerance_bps, "slippage_tolerance_bps", 10_000)
    timestamp = _uint(timestamp_unix, "timestamp_unix", MAX_U64)
    if timestamp == 0:
        raise ValueError("timestamp_unix must be positive")

    reward_infos = pool.get("reward_infos")
    if not isinstance(reward_infos, list) or len(reward_infos) != 3:
        raise ValueError("Whirlpool snapshot must contain exactly three reward entries")
    tick_inputs = []
    for array in arrays:
        if not isinstance(array, dict) or not isinstance(array.get("ticks"), list):
            raise ValueError("Malformed decoded tick array")
        if len(array["ticks"]) != 88:
            raise ValueError("Every decoded tick array must contain exactly 88 ticks")
        ticks = []
        for tick in array["ticks"]:
            growths = tick.get("reward_growths_outside")
            if not isinstance(growths, list) or len(growths) != 3:
                raise ValueError("Every tick must contain three reward-growth values")
            ticks.append({
                "initialized": tick["initialized"],
                "liquidity_net": tick["liquidity_net"],
                "liquidity_gross": tick["liquidity_gross"],
                "fee_growth_outside_a": tick["fee_growth_outside_a"],
                "fee_growth_outside_b": tick["fee_growth_outside_b"],
                "reward_growths_outside": growths,
            })
        tick_inputs.append({
            "start_tick_index": array["start_tick_index"],
            "ticks": ticks,
        })

    oracle = decoded_snapshot.get("oracle")
    if pool.get("fee_tier_index_seed") != pool.get("tick_spacing") and oracle is None:
        raise ValueError("Adaptive-fee snapshot requires its validated Oracle account")
    oracle_input = None
    if oracle is not None:
        oracle_input = {
            "trade_enable_timestamp": oracle["trade_enable_timestamp"],
            "adaptive_fee_constants": oracle["adaptive_fee_constants"],
            "adaptive_fee_variables": oracle["adaptive_fee_variables"],
        }

    return {
        "simulation_only": True,
        "snapshot_freshness": {
            "snapshot_slot": snapshot_slot,
            "current_slot": observed_slot,
            "slot_age": slot_age,
            "max_slot_age": allowed_age,
        },
        "pool": {
            "fee_tier_index_seed": pool["fee_tier_index_seed"],
            "tick_spacing": pool["tick_spacing"],
            "fee_rate": pool["fee_rate"],
            "protocol_fee_rate": pool["protocol_fee_rate"],
            "liquidity": pool["liquidity"],
            "sqrt_price": pool["sqrt_price"],
            "tick_current_index": pool["tick_current_index"],
            "fee_growth_global_a": pool["fee_growth_global_a"],
            "fee_growth_global_b": pool["fee_growth_global_b"],
            "reward_last_updated_timestamp": pool["reward_last_updated_timestamp"],
            "reward_infos": reward_infos,
        },
        "tick_arrays": tick_inputs,
        "oracle": oracle_input,
        "quote": {
            "token_in_raw": amount,
            "specified_token_a": specified_token_a,
            "slippage_tolerance_bps": slippage,
            "timestamp_unix": timestamp,
        },
        "transfer_fee_a": None,
        "transfer_fee_b": None,
    }


def run_orca_core_quote(
    decoded_snapshot: dict[str, Any],
    token_in_raw: int,
    specified_token_a: bool,
    slippage_tolerance_bps: int,
    timestamp_unix: int,
    current_slot: int,
    binary_path: str | Path | None = None,
    max_slot_age: int = 3,
    timeout_seconds: float = 10.0,
) -> dict[str, Any]:
    """Run the local official-core quote binary with bounded, shell-free IO."""
    payload = build_orca_core_quote_input(
        decoded_snapshot, token_in_raw, specified_token_a,
        slippage_tolerance_bps, timestamp_unix,
        current_slot=current_slot, max_slot_age=max_slot_age,
    )
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be a finite positive number")
    executable = Path(binary_path) if binary_path is not None else (
        Path(__file__).resolve().parent / "orca_quote_core" / "target" / "release" / "orca_quote_bridge"
    )
    if not executable.is_file():
        raise FileNotFoundError(
            "Orca quote bridge binary is missing; build it with cargo build --release"
        )
    try:
        completed = subprocess.run(
            [str(executable)], input=json.dumps(payload, separators=(",", ":")),
            text=True, capture_output=True, timeout=timeout_seconds, check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("Orca core quote timed out; no quote was accepted") from None
    if len(completed.stdout) > 1_000_000 or len(completed.stderr) > 16_384:
        raise RuntimeError("Orca core quote output exceeded safety limits")
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("Orca core quote returned invalid JSON") from None
    if completed.returncode != 0 or not isinstance(result, dict) or result.get("status") != "ORCA_CORE_EXACT_IN_QUOTE":
        error = result.get("error", "quote rejected") if isinstance(result, dict) else "quote rejected"
        raise ValueError(f"Orca core rejected quote: {error}")
    # A core math result is not an executable or fully account-validated quote.
    return {
        **result,
        "context_slot": decoded_snapshot["context_slot"],
        "snapshot_freshness": payload["snapshot_freshness"],
        "quote_eligible": False,
        "quote_block_reason": (
            "Simulation-only: quote validation is not yet connected to the live scan "
            "and route-level profitability gates"
        ),
        "simulation_only": True,
        "transactions_sent": False,
    }
