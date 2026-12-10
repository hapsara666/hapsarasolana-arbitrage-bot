"""Read-only Raydium CPMM account fetching and same-slot reserve validation.

A first pool read discovers dependent addresses. A second getMultipleAccounts
request re-reads the pool, config, vaults, and mint accounts together so every
accepted field comes from one context slot. The canonical vault-authority PDA
is derived and checked; quote eligibility remains blocked pending complete
reserve/fee accounting and quote-engine integration.
"""
from __future__ import annotations

import base64
import hashlib
import time
from typing import Any

from protocol_pool_decoder import (
    RAYDIUM_CPMM_PROGRAM_ID,
    decode_raydium_cpmm_config_account,
    decode_raydium_cpmm_pool_account,
    validate_raydium_cpmm_bundle,
    _base58_encode,
)
from solana_account_snapshot import account_from_snapshot, fetch_account_snapshot, fetch_current_slot
from local_quote_engine import ConstantProductPoolSnapshot, WSOL_MINT

SPL_TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
SUPPORTED_TOKEN_PROGRAMS = {SPL_TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID}

RAYDIUM_CPMM_AUTHORITY_SEED = b"vault_and_lp_mint_auth_seed"
PDA_MARKER = b"ProgramDerivedAddress"
ED25519_FIELD_P = 2**255 - 19
ED25519_D = (-121665 * pow(121666, ED25519_FIELD_P - 2, ED25519_FIELD_P)) % ED25519_FIELD_P


def _base58_decode(value: str) -> bytes:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    if not isinstance(value, str) or not value:
        raise ValueError("A non-empty base58 public key is required")
    number = 0
    try:
        for char in value:
            number = number * 58 + alphabet.index(char)
    except ValueError:
        raise ValueError("Public key contains an invalid base58 character") from None
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    decoded = b"\x00" * (len(value) - len(value.lstrip("1"))) + raw
    if len(decoded) != 32:
        raise ValueError("Public key must decode to exactly 32 bytes")
    return decoded


def _is_ed25519_curve_point(compressed: bytes) -> bool:
    """Return whether bytes canonically decompress to an Edwards25519 point."""
    if len(compressed) != 32:
        return False
    encoded_y = int.from_bytes(compressed, "little")
    sign = encoded_y >> 255
    y = encoded_y & ((1 << 255) - 1)
    if y >= ED25519_FIELD_P:
        return False
    y_squared = (y * y) % ED25519_FIELD_P
    numerator = (y_squared - 1) % ED25519_FIELD_P
    denominator = (ED25519_D * y_squared + 1) % ED25519_FIELD_P
    x_squared = numerator * pow(denominator, ED25519_FIELD_P - 2, ED25519_FIELD_P)
    x_squared %= ED25519_FIELD_P
    x = pow(x_squared, (ED25519_FIELD_P + 3) // 8, ED25519_FIELD_P)
    if (x * x - x_squared) % ED25519_FIELD_P:
        sqrt_minus_one = pow(2, (ED25519_FIELD_P - 1) // 4, ED25519_FIELD_P)
        x = (x * sqrt_minus_one) % ED25519_FIELD_P
    if (x * x - x_squared) % ED25519_FIELD_P:
        return False
    return not (x == 0 and sign == 1)


def derive_raydium_cpmm_authority_pda() -> str:
    """Derive the canonical Raydium CPMM vault/LP-mint authority PDA."""
    program_id = _base58_decode(RAYDIUM_CPMM_PROGRAM_ID)
    for bump in range(255, -1, -1):
        digest = hashlib.sha256(
            RAYDIUM_CPMM_AUTHORITY_SEED + bytes([bump]) + program_id + PDA_MARKER
        ).digest()
        if not _is_ed25519_curve_point(digest):
            return _base58_encode(digest)
    raise ValueError("Unable to derive the canonical Raydium CPMM authority PDA")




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
    if len(raw) < 82:
        raise ValueError("Mint account is shorter than the SPL mint base layout")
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
    current_unix_timestamp: int | None = None,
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
    expected_authority = derive_raydium_cpmm_authority_pda()
    if vault0["authority"] != expected_authority:
        raise ValueError("Raydium CPMM vault authority does not match the canonical authority PDA")

    fee_rate = config_state["trade_fee_rate"]
    denominator = config_state["trade_fee_denominator"]
    if denominator != 1_000_000 or fee_rate >= denominator:
        raise ValueError("Raydium CPMM trade fee rate or denominator is unsupported")
    scaled_fee = fee_rate * 10_000
    fee_bps = scaled_fee // denominator if scaled_fee % denominator == 0 else None

    # Raydium excludes accrued protocol, fund, and creator fees from its
    # constant-product invariant reserves.
    reserves = (
        int(vault0["raw_amount"])
        - pool_state["protocol_fees_0_raw"]
        - pool_state["fund_fees_0_raw"]
        - pool_state["creator_fees_0_raw"],
        int(vault1["raw_amount"])
        - pool_state["protocol_fees_1_raw"]
        - pool_state["fund_fees_1_raw"]
        - pool_state["creator_fees_1_raw"],
    )
    if min(reserves) <= 0:
        raise ValueError("Raydium CPMM fee-adjusted reserves must both be positive")

    now = int(time.time()) if current_unix_timestamp is None else current_unix_timestamp
    if not isinstance(now, int) or isinstance(now, bool) or now < 0:
        raise ValueError("current_unix_timestamp must be a non-negative integer")
    classic_token_programs = token_programs == (SPL_TOKEN_PROGRAM_ID, SPL_TOKEN_PROGRAM_ID)
    quote_block_reason = None
    if not classic_token_programs:
        quote_block_reason = "Token-2022 transfer-fee and extension behavior is not modeled"
    elif now < pool_state["open_time"]:
        quote_block_reason = "Raydium CPMM pool has not reached its on-chain open_time"
    elif current_slot is None:
        quote_block_reason = "current_slot is required to validate snapshot freshness"

    if current_slot is not None:
        if not isinstance(current_slot, int) or isinstance(current_slot, bool) or current_slot < slot:
            raise ValueError("current_slot must be an integer at or after the snapshot slot")
        if current_slot - slot > max_slot_lag:
            raise ValueError("Raydium CPMM account snapshot is stale")

    return {
        "status": "RAYDIUM_CPMM_ACCOUNTS_VERIFIED_AUTHORITY",
        "pool_address": pool_address,
        "context_slot": slot,
        "current_slot": current_slot,
        "commitment": snapshot.get("commitment"),
        "pool_state": pool_state,
        "config_state": config_state,
        "bundle_validation": bundle,
        "mints": [mint0, mint1],
        "vaults": [vault0, vault1],
        "authority_pda": {
            "address": expected_authority,
            "seed": RAYDIUM_CPMM_AUTHORITY_SEED.decode("ascii"),
            "verified": True,
        },
        "reserves_verified": True,
        "fee_adjusted_reserves_raw": {
            "mint_0": str(reserves[0]),
            "mint_1": str(reserves[1]),
        },
        "fee_bps_exact": fee_bps,
        "trade_fee_rate_numerator": fee_rate,
        "trade_fee_rate_denominator": denominator,
        "snapshot_unix_timestamp": now,
        "quote_eligible": quote_block_reason is None,
        "quote_block_reason": quote_block_reason,
        "read_only": True,
        "simulation_only": True,
        "transactions_sent": False,
    }


def to_raydium_cpmm_quote_snapshot(
    verification: dict[str, Any], dex_id: str = "raydium"
) -> ConstantProductPoolSnapshot:
    """Convert a fully eligible same-slot Raydium CPMM result to local CPMM math."""
    if (not isinstance(verification, dict)
            or verification.get("status") != "RAYDIUM_CPMM_ACCOUNTS_VERIFIED_AUTHORITY"
            or verification.get("quote_eligible") is not True):
        reason = verification.get("quote_block_reason") if isinstance(verification, dict) else None
        raise ValueError(reason or "A quote-eligible Raydium CPMM verification result is required")
    pool = verification.get("pool_state")
    reserves = verification.get("fee_adjusted_reserves_raw")
    mints = verification.get("mints")
    if not isinstance(pool, dict) or not isinstance(reserves, dict) or not isinstance(mints, list) or len(mints) != 2:
        raise ValueError("Raydium CPMM verification result is incomplete")
    mint_0, mint_1 = pool["mint_0"], pool["mint_1"]
    if WSOL_MINT not in (mint_0, mint_1):
        raise ValueError("SOL-only local quote snapshots must contain WSOL")
    return ConstantProductPoolSnapshot(
        pool_address=verification["pool_address"],
        dex_id=dex_id,
        mint_a=mint_0,
        mint_b=mint_1,
        reserve_a_raw=int(reserves["mint_0"]),
        reserve_b_raw=int(reserves["mint_1"]),
        decimals_a=mints[0]["decimals"],
        decimals_b=mints[1]["decimals"],
        fee_bps=0,
        context_slot=verification["context_slot"],
        curve_type="constant_product",
        fee_rate_numerator=verification["trade_fee_rate_numerator"],
        fee_rate_denominator=verification["trade_fee_rate_denominator"],
    )


def fetch_raydium_cpmm_snapshot(
    pool_address: str,
    expected_mints: tuple[str, str] | None = None,
    rpc_url: str | None = None,
    commitment: str = "confirmed",
    current_slot: int | None = None,
    max_slot_lag: int = 150,
    current_unix_timestamp: int | None = None,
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
    if current_slot is None:
        current_slot = fetch_current_slot(rpc_url=rpc_url, commitment=commitment)
    result = build_raydium_cpmm_snapshot(
        final, pool_address, current_slot, max_slot_lag, expected_mints,
        current_unix_timestamp,
    )
    result["discovery_context_slot"] = first.get("context_slot")
    result["final_context_slot"] = final.get("context_slot")
    return result
