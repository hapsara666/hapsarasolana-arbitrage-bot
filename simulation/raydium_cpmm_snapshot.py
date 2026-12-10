"""Build a guarded Raydium CPMM reserve snapshot from one coherent RPC response.

This adapter is read-only. It validates pool/config ownership and linkage,
vault account ownership, token-program IDs, vault mints, initialized state,
and raw balances before creating a local constant-product snapshot. It does
not derive/verify the pool PDA's vault-authority relationship, and therefore
labels that check as pending rather than claiming full protocol verification.
"""
from __future__ import annotations

import base64
from typing import Any

from local_quote_engine import ConstantProductPoolSnapshot, validate_snapshot
from protocol_pool_decoder import (
    RAYDIUM_CPMM_PROGRAM_ID,
    decode_raydium_cpmm_config_account,
    decode_raydium_cpmm_pool_account,
    validate_raydium_cpmm_bundle,
)

SPL_TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
TOKEN_ACCOUNT_BASE_SIZE = 165


def _raw_token_account(account: dict[str, Any], expected_program: str) -> tuple[str, str, int, int]:
    if not isinstance(account, dict) or account.get("owner") != expected_program:
        raise ValueError("Vault account owner does not match its pool token-program field")
    data = account.get("data")
    if not isinstance(data, list) or len(data) < 2 or data[1] != "base64" or not isinstance(data[0], str):
        raise ValueError("Vault account must contain base64 account data")
    try:
        raw = base64.b64decode(data[0], validate=True)
    except (ValueError, TypeError):
        raise ValueError("Vault account data is invalid base64") from None
    if len(raw) < TOKEN_ACCOUNT_BASE_SIZE:
        raise ValueError("Vault account is shorter than the SPL token account base layout")
    mint = _encode_pubkey(raw[0:32])
    authority = _encode_pubkey(raw[32:64])
    amount = int.from_bytes(raw[64:72], "little")
    state = raw[108]
    if state != 1:
        raise ValueError("Vault token account is not initialized and active")
    return mint, authority, amount, len(raw)


def _encode_pubkey(raw: bytes) -> str:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    zeroes = len(raw) - len(raw.lstrip(b"\\x00"))
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, rem = divmod(number, 58)
        encoded = alphabet[rem] + encoded
    return "1" * zeroes + encoded



def _raw_mint_account(account: dict[str, Any], expected_program: str) -> tuple[int, int]:
    if not isinstance(account, dict) or account.get("owner") != expected_program:
        raise ValueError("Mint account owner does not match the pool token-program field")
    data = account.get("data")
    if not isinstance(data, list) or len(data) < 2 or data[1] != "base64" or not isinstance(data[0], str):
        raise ValueError("Mint account must contain base64 account data")
    try:
        raw = base64.b64decode(data[0], validate=True)
    except (ValueError, TypeError):
        raise ValueError("Mint account data is invalid base64") from None
    if len(raw) < 82:
        raise ValueError("Mint account is shorter than the SPL mint base layout")
    decimals = raw[44]
    initialized = raw[45]
    if initialized != 1:
        raise ValueError("Token mint account is not initialized")
    return decimals, len(raw)

def build_raydium_cpmm_snapshot(
    snapshot: dict[str, Any],
    pool_address: str,
    current_slot: int,
    max_slot_lag: int = 150,
) -> dict[str, Any]:
    """Return a local quote snapshot only after exact same-slot account checks.

    Required snapshot order is address-driven, not positional:
    pool account, AMM config account, then the two vault accounts.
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
    token_program0, token_program1 = pool_state["token_0_program"], pool_state["token_1_program"]
    supported_programs = {SPL_TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID}
    if token_program0 not in supported_programs or token_program1 not in supported_programs:
        raise ValueError("Raydium CPMM vault uses an unsupported token program")

    mint0, authority0, reserve0, size0 = _raw_token_account(vault0, token_program0)
    mint1, authority1, reserve1, size1 = _raw_token_account(vault1, token_program1)
    if mint0 != pool_state["mint_0"] or mint1 != pool_state["mint_1"]:
        raise ValueError("Vault mint does not match the Raydium CPMM pool state")
    if reserve0 <= 0 or reserve1 <= 0:
        raise ValueError("Raydium CPMM vault reserves must both be positive")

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
        decimals_a=pool_state["mint_0_decimals"],
        decimals_b=pool_state["mint_1_decimals"],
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
             "raw_amount": str(reserve0), "decimals": pool_state["mint_0_decimals"],
             "token_program": token_program0, "account_data_size": size0, "mint_account_data_size": mint0_size},
            {"address": vault1_address, "mint": mint1, "authority": authority1,
             "raw_amount": str(reserve1), "decimals": pool_state["mint_1_decimals"],
             "token_program": token_program1, "account_data_size": size1, "mint_account_data_size": mint1_size},
        ],
        "fee_bps": fee_bps,
        "vault_authority_pda_check": "NOT_IMPLEMENTED_BLOCKING_FOR_PRODUCTION_USE",
        "pool_snapshot": pool_snapshot,
        "simulation_only": True,
        "transactions_sent": False,
    }
