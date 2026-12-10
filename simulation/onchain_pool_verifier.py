"""Read-only verification of SPL token vault balances returned by Solana getMultipleAccounts.

USD values are estimates using externally indexed token prices; raw token balances
and mint identities are read from on-chain account data.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any


def _decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() else None


def verify_vault_response(
    response: dict[str, Any],
    expected_mints: tuple[str, str],
    prices_usd: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate two parsed token accounts and calculate an optional indexed-price estimate."""
    if len(expected_mints) != 2 or not all(expected_mints) or expected_mints[0] == expected_mints[1]:
        return {"status": "INVALID_EXPECTED_MINTS", "vaults": []}

    result = response.get("result") if isinstance(response, dict) else None
    values = result.get("value") if isinstance(result, dict) else None
    if not isinstance(values, list) or len(values) != 2:
        return {"status": "INVALID_RPC_RESPONSE", "vaults": []}
    if any(account is None for account in values):
        return {"status": "VAULT_ACCOUNT_MISSING", "vaults": []}

    parsed_vaults = []
    for account in values:
        data = account.get("data") if isinstance(account, dict) else None
        if not isinstance(data, dict):
            return {"status": "VAULT_NOT_PARSED_TOKEN_ACCOUNT", "vaults": []}
        program = data.get("program")
        parsed = data.get("parsed")
        if program not in ("spl-token", "spl-token-2022"):
            return {"status": "VAULT_NOT_SPL_TOKEN_ACCOUNT", "vaults": []}
        if not isinstance(parsed, dict) or parsed.get("type") != "account":
            return {"status": "VAULT_NOT_PARSED_TOKEN_ACCOUNT", "vaults": []}
        info = parsed.get("info") if isinstance(parsed, dict) else None
        token_amount = info.get("tokenAmount") if isinstance(info, dict) else None
        if not isinstance(info, dict) or not isinstance(token_amount, dict):
            return {"status": "VAULT_NOT_PARSED_TOKEN_ACCOUNT", "vaults": []}
        mint = str(info.get("mint") or "")
        if mint not in expected_mints:
            return {"status": "VAULT_MINT_MISMATCH", "vaults": [], "unexpected_mint": mint}
        raw_amount = token_amount.get("amount")
        decimals = token_amount.get("decimals")
        if not isinstance(raw_amount, str) or not raw_amount.isdigit():
            return {"status": "INVALID_TOKEN_AMOUNT", "vaults": []}
        if not isinstance(decimals, int) or decimals < 0 or decimals > 30:
            return {"status": "INVALID_TOKEN_DECIMALS", "vaults": []}
        ui_amount = Decimal(raw_amount) / (Decimal(10) ** decimals)
        parsed_vaults.append({
            "mint": mint,
            "raw_amount": raw_amount,
            "decimals": decimals,
            "ui_amount": format(ui_amount, "f"),
        })

    if {item["mint"] for item in parsed_vaults} != set(expected_mints):
        return {"status": "VAULT_MINT_MISMATCH", "vaults": []}

    price_map = prices_usd or {}
    total_usd = Decimal("0")
    values_complete = True
    for item in parsed_vaults:
        price = _decimal(price_map.get(item["mint"]))
        if price is None or price <= 0:
            item["price_usd_source"] = "unavailable"
            item["estimated_value_usd"] = None
            values_complete = False
            continue
        value = Decimal(item["ui_amount"]) * price
        item["price_usd_source"] = "external_indexer"
        item["estimated_value_usd"] = format(value, "f")
        total_usd += value

    if values_complete:
        return {
            "status": "ONCHAIN_VAULTS_VERIFIED",
            "vaults": parsed_vaults,
            "estimated_tvl_usd": format(total_usd.normalize(), "f"),
            "usd_estimate_source": "on-chain token balances multiplied by external indexed token prices",
        }
    return {
        "status": "ONCHAIN_VAULTS_VERIFIED_PRICE_UNAVAILABLE",
        "vaults": parsed_vaults,
        "estimated_tvl_usd": None,
        "usd_estimate_source": "unavailable; token balances are verified but one or more USD prices are missing",
    }
