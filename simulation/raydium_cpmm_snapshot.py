"""Read-only Raydium CPMM account fetching and same-slot reserve validation.

A first pool read discovers dependent addresses. A second getMultipleAccounts
request re-reads the pool, config, vaults, and mint accounts together so every
accepted field comes from one context slot. Vault-authority PDA derivation is
not implemented; this module therefore exposes verified raw reserves for
inspection but never returns a quote-ready pool snapshot.
"""
from __future__ import annotations

import base64
from typing import Any

from protocol_pool_decoder import (
    RAYDIUM_CPMM_PROGRAM_ID,
    decode_raydium_cpmm_config_account,
    decode_raydium_cpmm_pool_account,
    validate_raydium_cpmm_bundle,
    _base58_encode,
)
from solana_account_snapshot import account_from_snapshot, fetch_account_snapshot

SPL_TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
SUPPORTED_TOKEN_PROGRAMS = {SPL_TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID}


def _raw_data(account: dict[str, Any], expected_owner: str, label: str) -> bytes:
    if not isinstance(account, dict) or account.get("owner") != expected_owner:
        raise ValueError(f"{label} account owner does not match its expected token program")
    data = account.get("data")
    if not isinstance(data, list) or len(data) < 2 or data[1] != "base64":
        raise ValueError(f"{label} account must contain base64 data")
    try:
        return base64.b64decode(data[0], validate=True)
    except (ValueError, TypeError):
        raise ValueError(f"{label} account data is invalid base64") from None


def _decode_mint(account: dict[str, Any], mint: str, token_program: str) -> dict[str, Any]:
    raw = _raw_data(account, token_program, "Mint")
    if len(raw) < 82 or _base58_encode(raw[:32]) != mint:
        raise ValueError("Mint account address or base layout is invalid")
    if raw[45] != 1:
        raise ValueError("Mint account is not initialized")
    return {"mint": mint, "decimals": raw[44], "initialized": True}


def _decode_vault(
    account: dict[str, Any], address: str, expected_mint: str, token_program: str
) -> dict[str, Any]:
    raw = _raw_data(account, token_program, "Vault")
    if len(raw) < 165:
        raise ValueError("Vault account is shorter than the SPL token-account base layout")
    mint = _base58_encode(raw[:32])
    if mint != expected_mint:
        raise ValueError("Vault mint does not match its Raydium CPMM pool mint")
    authority = _base58_encode(raw[32:64])
    amount = int.from_bytes(raw[64:72], "little")
    if raw[108] != 1:
        raise ValueError("Vault token account is not initialized and unfrozen")
    if amount <= 0:
        raise ValueError("Raydium CPMM vault reserve must be positive")
    return {
        "address": address,
        "mint": mint,
        "authority": authority,
        "raw_amount": str(amount),
        "token_program": token_program,
        "account_data_size": len(raw),
    }


def build_raydium_cpmm_snapshot(
    snapshot: dict[str, Any],
    pool_address: str,
    current_slot: int | None = None,
    max_slot_lag: int = 150,
    expected_mints: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Validate pool/config/vault/mint data supplied by one getMultipleAccounts call."""
    if not isinstance(snapshot, dict):
        raise ValueError("A coherent RPC account snapshot is required")
    slot = snapshot.get("context_slot")
    if not isinstance(slot, int) or isinstance(slot, bool) or slot < 1:
        raise ValueError("Snapshot context slot is invalid")
    if snapshot.get("encoding") != "base64" or snapshot.get("transactions_sent") is not False:
        raise ValueError("Snapshot must be base64 and explicitly read-only")

    pool_state = decode_raydium_cpmm_pool_account(
        account_from_snapshot(snapshot, pool_address), pool_address
    )
    if not pool_state["swap_enabled"]:
        raise ValueError("Raydium CPMM pool has swaps disabled")
    config_address = pool_state["amm_config"]
    config_state = decode_raydium_cpmm_config_account(
        account_from_snapshot(snapshot, config_address), config_address
    )
    bundle = validate_raydium_cpmm_bundle(pool_state, config_state)
    if not bundle["fee_model_supported"]:
        raise ValueError("Raydium CPMM fee model is not supported for local quoting")

    mint_pair = (pool_state["mint_0"], pool_state["mint_1"])
    if expected_mints is not None and set(mint_pair) != set(expected_mints):
        raise ValueError("Raydium pool mints do not match expected indexed pool mints")

    token_programs = (pool_state["token_0_program"], pool_state["token_1_program"])
    if any(program not in SUPPORTED_TOKEN_PROGRAMS for program in token_programs):
        raise ValueError("Raydium CPMM pool uses an unsupported token program")

    mint0 = _decode_mint(
        account_from_snapshot(snapshot, mint_pair[0]), mint_pair[0], token_programs[0]
    )
    mint1 = _decode_mint(
        account_from_snapshot(snapshot, mint_pair[1]), mint_pair[1], token_programs[1]
    )
    if (mint0["decimals"] != pool_state["mint_0_decimals"]
            or mint1["decimals"] != pool_state["mint_1_decimals"]):
        raise ValueError("Pool-state decimals do not match the on-chain mint accounts")

    vault0 = _decode_vault(
        account_from_snapshot(snapshot, pool_state["vault_0"]),
        pool_state["vault_0"], mint_pair[0], token_programs[0],
    )
    vault1 = _decode_vault(
        account_from_snapshot(snapshot, pool_state["vault_1"]),
        pool_state["vault_1"], mint_pair[1], token_programs[1],
    )
    if vault0["authority"] != vault1["authority"]:
        raise ValueError("Raydium CPMM vault authorities do not match each other")

    fee_rate = config_state["trade_fee_rate"]
    scaled_fee = fee_rate * 10_000
    denominator = config_state["trade_fee_denominator"]
    fee_bps = scaled_fee // denominator if scaled_fee % denominator == 0 else None

    if current_slot is not None:
        if not isinstance(current_slot, int) or isinstance(current_slot, bool) or current_slot < slot:
            raise ValueError("current_slot must be an integer at or after the snapshot slot")
        if current_slot - slot > max_slot_lag:
            raise ValueError("Raydium CPMM account snapshot is stale")

    return {
        "status": "RAYDIUM_CPMM_ACCOUNTS_VERIFIED_AUTHORITY_PENDING",
        "pool_address": pool_address,
        "context_slot": slot,
        "commitment": snapshot.get("commitment"),
        "pool_state": pool_state,
        "config_state": config_state,
        "bundle_validation": bundle,
        "mints": [mint0, mint1],
        "vaults": [vault0, vault1],
        "reserves_verified": True,
        "fee_bps_exact": fee_bps,
        "quote_eligible": False,
        "quote_block_reason": (
            "Vault authority PDA derivation and comparison against the Raydium CPMM "
            "authority are not implemented; do not pass these reserves to the quote engine."
        ),
        "read_only": True,
        "simulation_only": True,
        "transactions_sent": False,
    }


def fetch_raydium_cpmm_snapshot(
    pool_address: str,
    expected_mints: tuple[str, str] | None = None,
    rpc_url: str | None = None,
    commitment: str = "confirmed",
    current_slot: int | None = None,
    max_slot_lag: int = 150,
) -> dict[str, Any]:
    """Discover addresses, then fetch every account together at one final context slot."""
    if not isinstance(pool_address, str) or not pool_address.strip():
        raise ValueError("pool_address is required")
    first = fetch_account_snapshot([pool_address], rpc_url, commitment)
    first_pool = decode_raydium_cpmm_pool_account(
        account_from_snapshot(first, pool_address), pool_address
    )
    addresses = [
        pool_address, first_pool["amm_config"], first_pool["vault_0"],
        first_pool["vault_1"], first_pool["mint_0"], first_pool["mint_1"],
    ]
    if len(set(addresses)) != len(addresses):
        raise ValueError("Raydium CPMM pool contains duplicate or aliased account addresses")
    final = fetch_account_snapshot(addresses, rpc_url, commitment)
    final_pool = decode_raydium_cpmm_pool_account(
        account_from_snapshot(final, pool_address), pool_address
    )
    reference_fields = ("amm_config", "vault_0", "vault_1", "mint_0", "mint_1")
    if any(first_pool[field] != final_pool[field] for field in reference_fields):
        raise ValueError("Raydium pool account references changed during snapshot discovery")
    result = build_raydium_cpmm_snapshot(
        final, pool_address, current_slot, max_slot_lag, expected_mints
    )
    result["discovery_context_slot"] = first.get("context_slot")
    result["final_context_slot"] = final.get("context_slot")
    return result
