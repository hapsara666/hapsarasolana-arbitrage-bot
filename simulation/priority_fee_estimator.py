"""Read-only Solana fee estimator using getRecentPrioritizationFees.

The RPC returns prioritizationFee in micro-lamports per compute unit (CU).
This module estimates fees only; it never builds, signs, or submits transactions.
"""
from __future__ import annotations

import json
import math
import os
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


LAMPORTS_PER_SOL = 1_000_000_000
MICRO_LAMPORTS_PER_LAMPORT = 1_000_000
DEFAULT_BASE_FEE_LAMPORTS_PER_SIGNATURE = 5_000
MAX_WRITABLE_ACCOUNTS = 128
MAX_COMPUTE_UNIT_LIMIT = 1_400_000


def _validate_accounts(accounts: list[str] | tuple[str, ...] | None) -> list[str]:
    if accounts is None:
        return []
    if not isinstance(accounts, (list, tuple)):
        raise ValueError("accounts must be a list or tuple of public-key strings")
    unique = list(dict.fromkeys(str(account).strip() for account in accounts))
    if any(not account for account in unique):
        raise ValueError("writable account addresses cannot be empty")
    if len(unique) > MAX_WRITABLE_ACCOUNTS:
        raise ValueError(f"at most {MAX_WRITABLE_ACCOUNTS} writable accounts can be queried")
    return unique


def parse_prioritization_fee_samples(payload: dict) -> list[int]:
    """Extract valid micro-lamports/CU samples from a JSON-RPC response."""
    if not isinstance(payload, dict) or payload.get("error"):
        raise ValueError("Solana RPC returned an error or invalid fee response")
    result = payload.get("result")
    if not isinstance(result, list):
        raise ValueError("Solana RPC fee response is missing a result array")
    fees = []
    for sample in result:
        if not isinstance(sample, dict):
            continue
        fee = sample.get("prioritizationFee")
        if isinstance(fee, int) and not isinstance(fee, bool) and fee >= 0:
            fees.append(fee)
    return fees


def percentile_nearest_rank(values: list[int], percentile: int = 75) -> int:
    """Return a conservative nearest-rank percentile from integer samples."""
    if not values:
        raise ValueError("at least one fee sample is required")
    if not 1 <= percentile <= 100:
        raise ValueError("percentile must be between 1 and 100")
    ordered = sorted(values)
    index = math.ceil((percentile / 100) * len(ordered)) - 1
    return ordered[index]


def estimate_priority_fee_lamports(micro_lamports_per_cu: int,
                                    compute_unit_limit: int) -> int:
    """Convert micro-lamports/CU into lamports, rounding costs upward."""
    if (not isinstance(micro_lamports_per_cu, int)
            or isinstance(micro_lamports_per_cu, bool)
            or micro_lamports_per_cu < 0):
        raise ValueError("micro_lamports_per_cu must be a non-negative integer")
    if (not isinstance(compute_unit_limit, int)
            or isinstance(compute_unit_limit, bool)
            or not 1 <= compute_unit_limit <= MAX_COMPUTE_UNIT_LIMIT):
        raise ValueError(f"compute_unit_limit must be between 1 and {MAX_COMPUTE_UNIT_LIMIT}")
    numerator = micro_lamports_per_cu * compute_unit_limit
    return (numerator + MICRO_LAMPORTS_PER_LAMPORT - 1) // MICRO_LAMPORTS_PER_LAMPORT


def fetch_recent_prioritization_fees(accounts=None, rpc_url: str | None = None,
                                     timeout: int = 15) -> list[int]:
    """Fetch recent writable-account fee samples; no transaction is submitted."""
    endpoint = (rpc_url or os.environ.get("SOLANA_RPC_URL")
                or "https://api.mainnet-beta.solana.com").strip()
    if not endpoint.startswith("https://"):
        raise ValueError("SOLANA_RPC_URL must be an HTTPS Solana RPC endpoint")
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("timeout must be positive")
    writable_accounts = _validate_accounts(accounts)
    params = [writable_accounts] if writable_accounts else []
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getRecentPrioritizationFees",
        "params": params,
    }).encode("utf-8")
    request = Request(endpoint, data=body, headers={
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "hapsara-readonly-fee-estimator/1.0",
    }, method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(f"Solana RPC HTTP {exc.code} during fee lookup") from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Solana RPC prioritization-fee lookup failed: {exc}") from exc
    return parse_prioritization_fee_samples(payload)


def build_fee_estimate(samples: list[int], compute_unit_limit: int = 200_000,
                       signature_count: int = 1, percentile: int = 75) -> dict:
    """Build a transparent SOL-denominated estimate from recent RPC samples."""
    if not isinstance(signature_count, int) or isinstance(signature_count, bool) or signature_count < 1:
        raise ValueError("signature_count must be a positive integer")
    if not isinstance(samples, list):
        raise ValueError("samples must be a list of micro-lamports/CU integers")
    # Validate configuration even when the RPC has no samples.
    estimate_priority_fee_lamports(0, compute_unit_limit)
    if not isinstance(percentile, int) or isinstance(percentile, bool) or not 1 <= percentile <= 100:
        raise ValueError("percentile must be an integer between 1 and 100")
    base_fee_lamports = DEFAULT_BASE_FEE_LAMPORTS_PER_SIGNATURE * signature_count
    if not samples:
        return {
            "status": "UNAVAILABLE_NO_FEE_SAMPLES",
            "sample_count": 0,
            "percentile": percentile,
            "compute_unit_limit": compute_unit_limit,
            "base_fee_lamports": base_fee_lamports,
            "priority_fee_lamports": None,
            "estimated_total_fee_lamports": None,
            "estimated_total_fee_sol": None,
            "fee_source": "getRecentPrioritizationFees",
            "fee_is_estimate": True,
        }
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in samples):
        raise ValueError("samples must contain only non-negative integer micro-lamports/CU values")
    selected_rate = percentile_nearest_rank(samples, percentile)
    priority_fee_lamports = estimate_priority_fee_lamports(
        selected_rate, compute_unit_limit,
    )
    total_lamports = base_fee_lamports + priority_fee_lamports
    return {
        "status": "ESTIMATE_AVAILABLE",
        "sample_count": len(samples),
        "percentile": percentile,
        "selected_micro_lamports_per_cu": selected_rate,
        "compute_unit_limit": compute_unit_limit,
        "base_fee_lamports": base_fee_lamports,
        "priority_fee_lamports": priority_fee_lamports,
        "estimated_total_fee_lamports": total_lamports,
        "estimated_total_fee_sol": format(Decimal(total_lamports) / Decimal(LAMPORTS_PER_SOL), ".12f"),
        "fee_source": "getRecentPrioritizationFees",
        "fee_is_estimate": True,
    }
