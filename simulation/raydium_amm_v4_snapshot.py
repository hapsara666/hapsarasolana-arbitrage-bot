"""Read-only Raydium AMM v4 verification and exact-in quote adapter.

Validates LiquidityStateV4, classic SPL mint/vault accounts, the shared AMM
authority PDA, on-chain fee parameters, and PnL-adjusted reserves from one
coherent getMultipleAccounts context. Eligible snapshots can be passed to the
integer-only SwapBaseIn quote adapter; no instructions are built or sent.
"""
from __future__ import annotations

import base64
import hashlib
import time
from typing import Any

from protocol_pool_decoder import (
    RAYDIUM_AMM_V4_AUTHORITY_SEED,
    RAYDIUM_AMM_V4_PROGRAM_ID,
    decode_raydium_amm_v4_pool_account,
    _base58_encode,
)
from solana_account_snapshot import (
    account_from_snapshot,
    fetch_account_snapshot,
    fetch_current_slot,
)
from local_quote_engine import (
    ConstantProductPoolSnapshot,
    quote_exact_in,
)

SPL_TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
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
    if len(compressed) != 32:
        return False
    encoded_y = int.from_bytes(compressed, "little")
    sign = encoded_y >> 255
    y = encoded_y & ((1 << 255) - 1)
    if y >= ED25519_FIELD_P:
        return False
    y_squared = y * y % ED25519_FIELD_P
    numerator = (y_squared - 1) % ED25519_FIELD_P
    denominator = (ED25519_D * y_squared + 1) % ED25519_FIELD_P
    x_squared = numerator * pow(denominator, ED25519_FIELD_P - 2, ED25519_FIELD_P)
    x_squared %= ED25519_FIELD_P
    x = pow(x_squared, (ED25519_FIELD_P + 3) // 8, ED25519_FIELD_P)
    if (x * x - x_squared) % ED25519_FIELD_P:
        sqrt_minus_one = pow(2, (ED25519_FIELD_P - 1) // 4, ED25519_FIELD_P)
        x = x * sqrt_minus_one % ED25519_FIELD_P
    if (x * x - x_squared) % ED25519_FIELD_P:
        return False
    return not (x == 0 and sign == 1)


def derive_raydium_amm_v4_authority_pda() -> tuple[str, int]:
    """Derive the single AMM v4 authority PDA and its canonical bump."""
    program_id = _base58_decode(RAYDIUM_AMM_V4_PROGRAM_ID)
    for bump in range(255, -1, -1):
        digest = hashlib.sha256(
            RAYDIUM_AMM_V4_AUTHORITY_SEED + bytes([bump]) + program_id + PDA_MARKER
        ).digest()
        if not _is_ed25519_curve_point(digest):
            return _base58_encode(digest), bump
    raise ValueError("Unable to derive Raydium AMM v4 authority PDA")


def _raw_data(account: dict[str, Any], expected_owner: str, label: str) -> bytes:
    if not isinstance(account, dict) or account.get("owner") != expected_owner:
        raise ValueError(f"{label} account owner does not match its expected program")
    data = account.get("data")
    if not isinstance(data, list) or len(data) < 2 or data[1] != "base64":
        raise ValueError(f"{label} account must contain base64 data")
    if not isinstance(data[0], str):
        raise ValueError(f"{label} account base64 payload is missing")
    try:
        return base64.b64decode(data[0], validate=True)
    except (ValueError, TypeError):
        raise ValueError(f"{label} account data is invalid base64") from None


def _decode_mint(account: dict[str, Any], address: str) -> dict[str, Any]:
    raw = _raw_data(account, SPL_TOKEN_PROGRAM_ID, "Mint")
    if len(raw) != 82 or raw[45] != 1:
        raise ValueError("AMM v4 mint must be an initialized classic SPL Token mint")
    return {"mint": address, "decimals": raw[44], "initialized": True}


def _decode_vault(
    account: dict[str, Any], address: str, expected_mint: str, authority: str
) -> dict[str, Any]:
    raw = _raw_data(account, SPL_TOKEN_PROGRAM_ID, "Vault")
    if len(raw) < 165:
        raise ValueError("AMM v4 vault is shorter than the classic SPL token-account layout")
    mint = _base58_encode(raw[:32])
    stored_authority = _base58_encode(raw[32:64])
    amount = int.from_bytes(raw[64:72], "little")
    if mint != expected_mint:
        raise ValueError("AMM v4 vault mint does not match the pool state")
    if stored_authority != authority:
        raise ValueError("AMM v4 vault authority does not match the canonical PDA")
    if raw[108] != 1:
        raise ValueError("AMM v4 vault is not initialized and unfrozen")
    if amount <= 0:
        raise ValueError("AMM v4 vault reserve must be positive")
    return {
        "address": address,
        "mint": mint,
        "authority": stored_authority,
        "raw_amount": str(amount),
        "token_program": SPL_TOKEN_PROGRAM_ID,
    }


def build_raydium_amm_v4_snapshot(
    snapshot: dict[str, Any],
    pool_address: str,
    current_slot: int | None = None,
    max_slot_lag: int = 150,
    expected_mints: tuple[str, str] | None = None,
    current_unix_timestamp: int | None = None,
) -> dict[str, Any]:
    """Validate AMM v4 pool, mint and vault accounts from one RPC context."""
    if not isinstance(snapshot, dict):
        raise ValueError("A coherent RPC account snapshot is required")
    slot = snapshot.get("context_slot")
    if not isinstance(slot, int) or isinstance(slot, bool) or slot < 1:
        raise ValueError("Snapshot context slot is invalid")
    if snapshot.get("encoding") != "base64" or snapshot.get("transactions_sent") is not False:
        raise ValueError("Snapshot must be base64 and explicitly read-only")

    pool = decode_raydium_amm_v4_pool_account(
        account_from_snapshot(snapshot, pool_address), pool_address
    )
    mint_pair = (pool["base_mint"], pool["quote_mint"])
    if expected_mints is not None and set(mint_pair) != set(expected_mints):
        raise ValueError("Raydium AMM v4 mints do not match expected indexed pool mints")
    if pool["coin_decimals"] > 18 or pool["pc_decimals"] > 18:
        raise ValueError("Raydium AMM v4 mint decimals are outside the supported range")

    authority, bump = derive_raydium_amm_v4_authority_pda()
    if pool["nonce"] != bump:
        raise ValueError("AMM v4 pool nonce does not match the canonical authority PDA bump")

    mint0 = _decode_mint(account_from_snapshot(snapshot, mint_pair[0]), mint_pair[0])
    mint1 = _decode_mint(account_from_snapshot(snapshot, mint_pair[1]), mint_pair[1])
    if (mint0["decimals"] != pool["coin_decimals"]
            or mint1["decimals"] != pool["pc_decimals"]):
        raise ValueError("AMM v4 state decimals do not match the classic SPL mint accounts")

    vault0 = _decode_vault(
        account_from_snapshot(snapshot, pool["base_vault"]),
        pool["base_vault"], mint_pair[0], authority,
    )
    vault1 = _decode_vault(
        account_from_snapshot(snapshot, pool["quote_vault"]),
        pool["quote_vault"], mint_pair[1], authority,
    )

    reserves = (
        int(vault0["raw_amount"]) - pool["coin_need_take_pnl_raw"],
        int(vault1["raw_amount"]) - pool["pc_need_take_pnl_raw"],
    )
    if min(reserves) <= 0:
        raise ValueError("AMM v4 PnL-adjusted reserves must both be positive")

    now = int(time.time()) if current_unix_timestamp is None else current_unix_timestamp
    if not isinstance(now, int) or isinstance(now, bool) or now < 0:
        raise ValueError("current_unix_timestamp must be a non-negative integer")
    if current_slot is not None:
        if not isinstance(current_slot, int) or isinstance(current_slot, bool) or current_slot < slot:
            raise ValueError("current_slot must be an integer at or after the snapshot slot")
        if current_slot - slot > max_slot_lag:
            raise ValueError("Raydium AMM v4 account snapshot is stale")

    if pool["status"] not in (1, 6, 7):
        status_reason = f"AMM v4 status {pool['status']} does not permit swaps"
    elif pool["status"] == 7 and now < pool["pool_open_time"]:
        status_reason = "AMM v4 pool is waiting for its on-chain pool_open_time"
    elif current_slot is None:
        status_reason = "current_slot is required to validate snapshot freshness"
    else:
        status_reason = None

    # SwapBaseIn charges ceil(amount_in * fee_num / fee_den), then applies
    # constant-product output rounding down to reserves that already exclude
    # need_take_pnl. The PnL-share fraction is not a second input fee here.
    quote_reason = status_reason
    return {
        "status": "RAYDIUM_AMM_V4_ACCOUNTS_VERIFIED",
        "pool_address": pool_address,
        "context_slot": slot,
        "current_slot": current_slot,
        "commitment": snapshot.get("commitment"),
        "pool_state": pool,
        "mints": [mint0, mint1],
        "vaults": [vault0, vault1],
        "authority_pda": {"address": authority, "bump": bump, "verified": True},
        "reserves_verified": True,
        "pnl_adjusted_reserves_raw": {
            "base": str(reserves[0]),
            "quote": str(reserves[1]),
        },
        "fee_model": {
            "swap_fee_numerator": pool["swap_fee_numerator"],
            "swap_fee_denominator": pool["swap_fee_denominator"],
            "pnl_numerator": pool["pnl_numerator"],
            "pnl_denominator": pool["pnl_denominator"],
        },
        "quote_eligible": quote_reason is None,
        "quote_block_reason": quote_reason,
        "read_only": True,
        "simulation_only": True,
        "transactions_sent": False,
    }


def to_raydium_amm_v4_quote_snapshot(
    verification: dict[str, Any],
) -> ConstantProductPoolSnapshot:
    """Convert a fully verified, quote-eligible AMM v4 result to local quote input."""
    if not isinstance(verification, dict) or verification.get("status") != "RAYDIUM_AMM_V4_ACCOUNTS_VERIFIED":
        raise ValueError("A verified Raydium AMM v4 account snapshot is required")
    if verification.get("quote_eligible") is not True:
        raise ValueError(
            verification.get("quote_block_reason")
            or "Raydium AMM v4 snapshot is not quote-eligible"
        )
    if verification.get("read_only") is not True or verification.get("transactions_sent") is not False:
        raise ValueError("Raydium AMM v4 quote input must be explicitly read-only")
    if verification.get("reserves_verified") is not True:
        raise ValueError("Raydium AMM v4 vault reserves are not verified")
    authority = verification.get("authority_pda")
    if not isinstance(authority, dict) or authority.get("verified") is not True:
        raise ValueError("Raydium AMM v4 authority PDA is not verified")

    pool = verification.get("pool_state")
    mints = verification.get("mints")
    reserves = verification.get("pnl_adjusted_reserves_raw")
    fee = verification.get("fee_model")
    if not all(isinstance(value, dict) for value in (pool, reserves, fee)):
        raise ValueError("Raydium AMM v4 quote snapshot fields are incomplete")
    if not isinstance(mints, list) or len(mints) != 2 or not all(isinstance(item, dict) for item in mints):
        raise ValueError("Raydium AMM v4 quote snapshot must contain two verified mints")
    base_mint, quote_mint = mints[0].get("mint"), mints[1].get("mint")
    if not isinstance(base_mint, str) or not isinstance(quote_mint, str) or base_mint == quote_mint:
        raise ValueError("Raydium AMM v4 verified mint identities are invalid")
    if mints[0].get("initialized") is not True or mints[1].get("initialized") is not True:
        raise ValueError("Raydium AMM v4 mint accounts are not verified initialized")
    if (
        mints[0].get("decimals") != pool.get("coin_decimals")
        or mints[1].get("decimals") != pool.get("pc_decimals")
    ):
        raise ValueError("Raydium AMM v4 verified mint decimals do not match pool state")
    if pool.get("swap_enabled_by_status") is not True:
        raise ValueError("Raydium AMM v4 pool status does not permit swaps")

    base_raw, quote_raw = reserves.get("base"), reserves.get("quote")
    if not all(isinstance(value, str) and value.isdigit() for value in (base_raw, quote_raw)):
        raise ValueError("Raydium AMM v4 PnL-adjusted reserves must be integer strings")
    if any(int(value) > 2**64 - 1 for value in (base_raw, quote_raw)):
        raise ValueError("Raydium AMM v4 reserves must fit u64")
    fee_num = fee.get("swap_fee_numerator")
    fee_den = fee.get("swap_fee_denominator")
    if (
        not isinstance(fee_num, int) or isinstance(fee_num, bool) or fee_num < 0
        or not isinstance(fee_den, int) or isinstance(fee_den, bool) or fee_den <= 0
        or fee_num >= fee_den or fee_num > 2**64 - 1 or fee_den > 2**64 - 1
    ):
        raise ValueError("Raydium AMM v4 exact swap fee fraction is invalid")

    context_slot = verification.get("context_slot")
    pool_address = verification.get("pool_address")
    if not isinstance(context_slot, int) or isinstance(context_slot, bool) or context_slot < 1:
        raise ValueError("Raydium AMM v4 context slot is invalid")
    if not isinstance(pool_address, str) or not pool_address.strip():
        raise ValueError("Raydium AMM v4 pool address is required")

    return ConstantProductPoolSnapshot(
        pool_address=pool_address,
        dex_id="raydium-amm-v4",
        mint_a=base_mint,
        mint_b=quote_mint,
        reserve_a_raw=int(base_raw),
        reserve_b_raw=int(quote_raw),
        decimals_a=pool.get("coin_decimals"),
        decimals_b=pool.get("pc_decimals"),
        fee_bps=0,
        context_slot=context_slot,
        fee_rate_numerator=fee_num,
        fee_rate_denominator=fee_den,
    )


def quote_raydium_amm_v4_exact_in(
    verification: dict[str, Any],
    input_mint: str,
    output_mint: str,
    amount_in_raw: int,
    current_slot: int,
    max_slot_lag: int = 150,
) -> dict[str, Any]:
    """Quote one exact-in AMM v4 swap using the on-chain fee and reserve rules."""
    if not isinstance(amount_in_raw, int) or isinstance(amount_in_raw, bool) or not 1 <= amount_in_raw <= 2**64 - 1:
        raise ValueError("AMM v4 amount_in_raw must fit a positive u64")
    snapshot = to_raydium_amm_v4_quote_snapshot(verification)
    quote = quote_exact_in(
        snapshot, input_mint, output_mint, amount_in_raw, current_slot, max_slot_lag,
    )
    quote["quote_method"] = "raydium_amm_v4_swap_base_in_integer_math"
    quote["reserve_basis"] = "vault_balance_minus_need_take_pnl"
    quote["fee_rounding"] = "ceiling"
    quote["output_rounding"] = "floor"
    quote["simulation_only"] = True
    quote["transactions_sent"] = False
    return quote


def fetch_raydium_amm_v4_snapshot(
    pool_address: str,
    expected_mints: tuple[str, str] | None = None,
    rpc_url: str | None = None,
    commitment: str = "confirmed",
    current_slot: int | None = None,
    max_slot_lag: int = 150,
    current_unix_timestamp: int | None = None,
) -> dict[str, Any]:
    """Read the pool, then all dependent accounts together at one final context slot."""
    if not isinstance(pool_address, str) or not pool_address.strip():
        raise ValueError("pool_address is required")
    first = fetch_account_snapshot([pool_address], rpc_url, commitment)
    first_pool = decode_raydium_amm_v4_pool_account(
        account_from_snapshot(first, pool_address), pool_address
    )
    addresses = [
        pool_address, first_pool["base_vault"], first_pool["quote_vault"],
        first_pool["base_mint"], first_pool["quote_mint"],
    ]
    if len(set(addresses)) != len(addresses):
        raise ValueError("AMM v4 pool contains duplicate or aliased account addresses")
    final = fetch_account_snapshot(addresses, rpc_url, commitment)
    final_pool = decode_raydium_amm_v4_pool_account(
        account_from_snapshot(final, pool_address), pool_address
    )
    reference_fields = ("base_vault", "quote_vault", "base_mint", "quote_mint", "nonce")
    if any(first_pool[field] != final_pool[field] for field in reference_fields):
        raise ValueError("AMM v4 pool references changed during snapshot discovery")
    if current_slot is None:
        current_slot = fetch_current_slot(rpc_url=rpc_url, commitment=commitment)
    result = build_raydium_amm_v4_snapshot(
        final, pool_address, current_slot, max_slot_lag,
        expected_mints, current_unix_timestamp,
    )
    result["discovery_context_slot"] = first.get("context_slot")
    result["final_context_slot"] = final.get("context_slot")
    return result
