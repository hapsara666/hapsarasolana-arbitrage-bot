"""Guarded Raydium CPMM snapshot builder from one coherent RPC response.

Read-only only. Pool/config/vault/mint accounts must all be present in the same
getMultipleAccounts context slot. Vault authority PDA derivation is deliberately
not implemented; this adapter does not claim production quote readiness.
"""
from __future__ import annotations

import base64
from typing import Any

from local_quote_engine import ConstantProductPoolSnapshot, validate_snapshot
from protocol_pool_decoder import (
    decode_raydium_cpmm_config_account,
    decode_raydium_cpmm_pool_account,
    validate_raydium_cpmm_bundle,
)

SPL_TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
TOKEN_ACCOUNT_BASE_SIZE = 165
MINT_ACCOUNT_BASE_SIZE = 82


def _encode_pubkey(raw: bytes) -> str:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    zeroes = len(raw) - len(raw.lstrip(b"\x00"))
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, rem = divmod(number, 58)
        encoded = alphabet[rem] + encoded
    return "1" * zeroes + encoded


def _account_data(account: dict[str, Any], expected_program: str, kind: str) -> bytes:
    if not isinstance(account, dict) or account.get("owner") != expected_program:
        raise ValueError(f"{kind} account owner does not match the pool token-program field")
    data = account.get("data")
    if not isinstance(data, list) or len(data) < 2 or data[1] != "base64" or not isinstance(data[0], str):
        raise ValueError(f"{kind} account must contain base64 account data")
    try:
        return base64.b64decode(data[0], validate=True)
    except (ValueError, TypeError):
        raise ValueError(f"{kind} account data is invalid base64") from None


def _raw_token_account(account: dict[str, Any], expected_program: str) -> tuple[str, str, int, int]:
    raw = _account_data(account, expected_program, "Vault")
    if len(raw) < TOKEN_ACCOUNT_BASE_SIZE:
        raise ValueError("Vault account is shorter than the SPL token account base layout")
    mint = _encode_pubkey(raw[0:32])
    authority = _encode_pubkey(raw[32:64])
    amount = int.from_bytes(raw[64:72], "little")
    if raw[108] != 1:
        raise ValueError("Vault token account is not initialized and active")
    return mint, authority, amount, len(raw)


def _raw_mint_account(account: dict[str, Any], expected_program: str) -> tuple[int, int]:
    raw = _account_data(account, expected_program, "Mint")
    if len(raw) < MINT_ACCOUNT_BASE_SIZE:
        raise ValueError("Mint account is shorter than the SPL mint base layout")
    decimals = raw[44]
    if raw[45] != 1:
        raise ValueError("Token mint account is not initialized")
    return decimals, len(raw)


def build_raydium_cpmm_snapshot(
    snapshot: dict[str, Any],
    pool_address: str,
    current_slot: int,
    max_slot_lag: int = 150,
) -> dict[str, Any]:
    """Build a local CPMM snapshot after validating all six exact account keys.

    The snapshot must contain pool, AMM config, both vaults, and both mint
    accounts. Their account data all come from one RPC context slot.
    """
    if not isinstance(snapshot, dict):
        raise ValueError("A coherent RPC account snapshot is required")
    slot = snapshot.get("context_slot")
    if not isinstance(slot, int) or isinstance(slot, bool) or slot < 1:
        raise ValueError("Snapshot context slot is invalid")
    if snapshot.get("encoding") != "base64":
        raise ValueError("Snapshot must use base64 account encoding")
    if snapshot.get("transactions_sent") is not False:
        raise ValueError("Snapshot is not marked read-only")

    from solana_account_snapshot import account_from_snapshot

    pool_account = account_from_snapshot(snapshot, pool_address)
    pool_state = decode_raydium_cpmm_pool_account(pool_account, pool_address)
    if not pool_state.get("swap_enabled"):
        raise ValueError("Raydium CPMM pool has swaps disabled")

    config_address = pool_state["amm_config"]
    config_account = account_from_snapshot(snapshot, config_address)
    config_state = decode_raydium_cpmm_config_account(config_account, config_address)
    bundle = validate_raydium_cpmm_bundle(pool_state, config_state)
    if not bundle.get("fee_model_supported"):
        raise ValueError("Raydium CPMM fee model is not supported for local quoting")

    vault0_address, vault1_address = pool_state["vault_0"], pool_state["vault_1"]
    vault0 = account_from_snapshot(snapshot, vault0_address)
    vault1 = account_from_snapshot(snapshot, vault1_address)
    mint0_account = account_from_snapshot(snapshot, pool_state["mint_0"])
    mint1_account = account_from_snapshot(snapshot, pool_state["mint_1"])

    token_program0 = pool_state["token_0_program"]
    token_program1 = pool_state["token_1_program"]
    supported_programs = {SPL_TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID}
    if token_program0 not in supported_programs or token_program1 not in supported_programs:
        raise ValueError("Raydium CPMM vault uses an unsupported token program")

    mint0, authority0, reserve0, vault_size0 = _raw_token_account(vault0, token_program0)
    mint1, authority1, reserve1, vault_size1 = _raw_token_account(vault1, token_program1)
    if mint0 != pool_state["mint_0"] or mint1 != pool_state["mint_1"]:
        raise ValueError("Vault mint does not match the Raydium CPMM pool state")
    if reserve0 <= 0 or reserve1 <= 0:
        raise ValueError("Raydium CPMM vault reserves must both be positive")

    mint0_decimals, mint0_size = _raw_mint_account(mint0_account, token_program0)
    mint1_decimals, mint1_size = _raw_mint_account(mint1_account, token_program1)
    if mint0_decimals != pool_state["mint_0_decimals"] or mint1_decimals != pool_state["mint_1_decimals"]:
        raise ValueError("Mint account decimals do not match Raydium CPMM pool state")

    fee_numerator = bundle["fee_model"]["trade_fee_rate"]
    fee_denominator = bundle["fee_model"]["fee_denominator"]
    scaled = fee_numerator * 10_000
    if scaled % fee_denominator:
        raise ValueError("Raydium trade fee cannot be represented exactly in integer BPS")
    fee_bps = scaled // fee_denominator

    pool_snapshot = ConstantProductPoolSnapshot(
        pool_address=pool_address,
        dex_id="raydium-cpmm",
        mint_a=mint0,
        mint_b=mint1,
        reserve_a_raw=reserve0,
        reserve_b_raw=reserve1,
        decimals_a=mint0_decimals,
        decimals_b=mint1_decimals,
        fee_bps=fee_bps,
        context_slot=slot,
    )
    validate_snapshot(pool_snapshot, current_slot, max_slot_lag)
    return {
        "status": "RAYDIUM_CPMM_SNAPSHOT_READY_FOR_LOCAL_SIMULATION",
        "pool_address": pool_address,
        "context_slot": slot,
        "commitment": snapshot.get("commitment"),
        "pool_state": pool_state,
        "config_state": config_state,
        "vaults": [
            {"address": vault0_address, "mint": mint0, "authority": authority0,
             "raw_amount": str(reserve0), "decimals": mint0_decimals,
             "token_program": token_program0, "account_data_size": vault_size0,
             "mint_account_data_size": mint0_size},
            {"address": vault1_address, "mint": mint1, "authority": authority1,
             "raw_amount": str(reserve1), "decimals": mint1_decimals,
             "token_program": token_program1, "account_data_size": vault_size1,
             "mint_account_data_size": mint1_size},
        ],
        "fee_bps": fee_bps,
        "vault_authority_pda_check": "NOT_IMPLEMENTED_BLOCKING_FOR_PRODUCTION_USE",
        "pool_snapshot": pool_snapshot,
        "simulation_only": True,
        "transactions_sent": False,
    }
