"""Read-only decoders for Raydium CPMM and PumpSwap account state.

These decoders inspect account data returned by Solana getAccountInfo /
getMultipleAccounts with encoding=base64. They do not fetch accounts, build
instructions, sign, send, or withdraw. A decoded account is not by itself an
executable quote: fee models are reported explicitly and unsupported models
remain quote-ineligible.
"""
from __future__ import annotations

import base64
from typing import Any

RAYDIUM_CPMM_PROGRAM_ID = "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C"
RAYDIUM_CPMM_POOL_DISCRIMINATOR = bytes.fromhex("f7ede3f5d7c3de46")
RAYDIUM_CPMM_CONFIG_DISCRIMINATOR = bytes.fromhex("daf42168cbcb2b6f")
RAYDIUM_CPMM_POOL_SIZE = 637
RAYDIUM_CPMM_CONFIG_SIZE = 236
RAYDIUM_FEE_DENOMINATOR = 1_000_000

PUMPSWAP_PROGRAM_ID = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
PUMPSWAP_POOL_DISCRIMINATOR = bytes.fromhex("f19a6d0411b16dbc")
PUMPSWAP_GLOBAL_CONFIG_DISCRIMINATOR = bytes.fromhex("95089ccaa0fcb0d9")
PUMPSWAP_POOL_SIZE = 287
PUMPSWAP_GLOBAL_CONFIG_SIZE = 949


def _account_bytes(account: Any, expected_owner: str) -> bytes:
    if not isinstance(account, dict):
        raise ValueError("RPC account must be an object")
    if account.get("owner") != expected_owner:
        raise ValueError("Account owner does not match the expected protocol program")
    data = account.get("data")
    if not isinstance(data, list) or len(data) < 2 or data[1] != "base64":
        raise ValueError("Account data must use Solana base64 encoding")
    if not isinstance(data[0], str):
        raise ValueError("Account base64 payload is missing")
    try:
        raw = base64.b64decode(data[0], validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Account data is not valid base64") from exc
    return raw


def _slice(raw: bytes, offset: int, size: int, field: str) -> bytes:
    end = offset + size
    if offset < 0 or end > len(raw):
        raise ValueError(f"Account data is too short for {field}")
    return raw[offset:end]


def _u8(raw: bytes, offset: int, field: str) -> int:
    return _slice(raw, offset, 1, field)[0]


def _u16(raw: bytes, offset: int, field: str) -> int:
    return int.from_bytes(_slice(raw, offset, 2, field), "little")


def _u64(raw: bytes, offset: int, field: str) -> int:
    return int.from_bytes(_slice(raw, offset, 8, field), "little")


def _i128(raw: bytes, offset: int, field: str) -> int:
    return int.from_bytes(_slice(raw, offset, 16, field), "little", signed=True)


def _base58_encode(raw: bytes) -> str:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    zeroes = len(raw) - len(raw.lstrip(b"\x00"))
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = alphabet[remainder] + encoded
    return "1" * zeroes + (encoded or ("" if zeroes else "1"))


def _pubkey(raw: bytes, offset: int, field: str) -> str:
    return _base58_encode(_slice(raw, offset, 32, field))


def decode_raydium_cpmm_pool_account(
    account: dict[str, Any], pool_address: str = ""
) -> dict[str, Any]:
    """Decode the current Raydium CPMM PoolState zero-copy layout (637 bytes)."""
    raw = _account_bytes(account, RAYDIUM_CPMM_PROGRAM_ID)
    if len(raw) != RAYDIUM_CPMM_POOL_SIZE:
        raise ValueError(
            f"Raydium CPMM PoolState must be {RAYDIUM_CPMM_POOL_SIZE} bytes; got {len(raw)}"
        )
    if raw[:8] != RAYDIUM_CPMM_POOL_DISCRIMINATOR:
        raise ValueError("Raydium CPMM PoolState discriminator mismatch")

    status = _u8(raw, 329, "pool status")
    creator_fee_on = _u8(raw, 389, "creator fee mode")
    if creator_fee_on not in (0, 1, 2):
        raise ValueError("Raydium CPMM creator fee mode is invalid")

    pool = {
        "venue": "Raydium CPMM",
        "pool_address": pool_address or None,
        "amm_config": _pubkey(raw, 8, "AMM config"),
        "pool_creator": _pubkey(raw, 40, "pool creator"),
        "vault_0": _pubkey(raw, 72, "token 0 vault"),
        "vault_1": _pubkey(raw, 104, "token 1 vault"),
        "mint_0": _pubkey(raw, 168, "token 0 mint"),
        "mint_1": _pubkey(raw, 200, "token 1 mint"),
        "token_0_program": _pubkey(raw, 232, "token 0 program"),
        "token_1_program": _pubkey(raw, 264, "token 1 program"),
        "observation": _pubkey(raw, 296, "observation account"),
        "status": status,
        "swap_enabled": (status & 4) == 0,
        "mint_0_decimals": _u8(raw, 331, "mint 0 decimals"),
        "mint_1_decimals": _u8(raw, 332, "mint 1 decimals"),
        "protocol_fees_0_raw": _u64(raw, 341, "protocol fees token 0"),
        "protocol_fees_1_raw": _u64(raw, 349, "protocol fees token 1"),
        "fund_fees_0_raw": _u64(raw, 357, "fund fees token 0"),
        "fund_fees_1_raw": _u64(raw, 365, "fund fees token 1"),
        "open_time": _u64(raw, 373, "open time"),
        "creator_fee_on": creator_fee_on,
        "creator_fee_enabled": bool(_u8(raw, 390, "creator fee enabled")),
        "creator_fees_0_raw": _u64(raw, 397, "creator fees token 0"),
        "creator_fees_1_raw": _u64(raw, 405, "creator fees token 1"),
        "state_layout": "raydium_cpmm_pool_state_v1",
        "state_verified": True,
    }
    pool["quote_eligible_from_state_alone"] = False
    pool["quote_block_reason"] = (
        "AMM config fee account and vault snapshot must also be fetched and validated"
    )
    return pool


def decode_raydium_cpmm_config_account(
    account: dict[str, Any], config_address: str = ""
) -> dict[str, Any]:
    """Decode Raydium CPMM AmmConfig; fee rates use a 1,000,000 denominator."""
    raw = _account_bytes(account, RAYDIUM_CPMM_PROGRAM_ID)
    if len(raw) != RAYDIUM_CPMM_CONFIG_SIZE:
        raise ValueError(
            f"Raydium CPMM AmmConfig must be {RAYDIUM_CPMM_CONFIG_SIZE} bytes; got {len(raw)}"
        )
    if raw[:8] != RAYDIUM_CPMM_CONFIG_DISCRIMINATOR:
        raise ValueError("Raydium CPMM AmmConfig discriminator mismatch")
    trade_fee_rate = _u64(raw, 12, "trade fee rate")
    protocol_fee_rate = _u64(raw, 20, "protocol fee rate")
    fund_fee_rate = _u64(raw, 28, "fund fee rate")
    creator_fee_rate = _u64(raw, 108, "creator fee rate")
    if any(x > RAYDIUM_FEE_DENOMINATOR for x in (
        trade_fee_rate, protocol_fee_rate, fund_fee_rate, creator_fee_rate
    )):
        raise ValueError("Raydium CPMM fee rate exceeds its 1,000,000 denominator")
    return {
        "venue": "Raydium CPMM",
        "account_address": config_address or None,
        "trade_fee_rate": trade_fee_rate,
        "trade_fee_denominator": RAYDIUM_FEE_DENOMINATOR,
        "protocol_fee_rate": protocol_fee_rate,
        "fund_fee_rate": fund_fee_rate,
        "creator_fee_rate": creator_fee_rate,
        "protocol_owner": _pubkey(raw, 44, "protocol fee owner"),
        "fund_owner": _pubkey(raw, 76, "fund fee owner"),
        "state_layout": "raydium_cpmm_amm_config_v1",
        "state_verified": True,
    }


def validate_raydium_cpmm_bundle(
    pool_state: dict[str, Any], config_state: dict[str, Any]
) -> dict[str, Any]:
    """Cross-check the pool's config reference and explicitly gate creator-fee pools."""
    if not isinstance(pool_state, dict) or not isinstance(config_state, dict):
        raise ValueError("Decoded pool and config states are required")
    if pool_state.get("amm_config") != config_state.get("account_address"):
        raise ValueError("Pool AMM config address does not match decoded config account")
    creator_enabled = pool_state.get("creator_fee_enabled")
    return {
        "status": "RAYDIUM_CPMM_STATE_AND_CONFIG_VERIFIED",
        "pool_address": pool_state.get("pool_address"),
        "amm_config": pool_state.get("amm_config"),
        "swap_enabled": pool_state.get("swap_enabled"),
        "fee_model_supported": not creator_enabled and pool_state.get("swap_enabled") is True,
        "fee_model": {
            "trade_fee_rate": config_state["trade_fee_rate"],
            "fee_denominator": config_state["trade_fee_denominator"],
            "protocol_fee_rate": config_state["protocol_fee_rate"],
            "fund_fee_rate": config_state["fund_fee_rate"],
            "creator_fee_enabled": creator_enabled,
            "creator_fee_on": pool_state.get("creator_fee_on"),
        },
        "quote_block_reason": (
            None if not creator_enabled and pool_state.get("swap_enabled") is True
            else "Pool swap is disabled or creator-fee accounting needs dedicated quote math"
        ),
    }


def decode_pumpswap_pool_account(
    account: dict[str, Any], pool_address: str = ""
) -> dict[str, Any]:
    """Decode PumpSwap Pool account using the current public Pump AMM IDL layout."""
    raw = _account_bytes(account, PUMPSWAP_PROGRAM_ID)
    if len(raw) != PUMPSWAP_POOL_SIZE:
        raise ValueError(
            f"PumpSwap Pool account must be {PUMPSWAP_POOL_SIZE} bytes; got {len(raw)}"
        )
    if raw[:8] != PUMPSWAP_POOL_DISCRIMINATOR:
        raise ValueError("PumpSwap Pool discriminator mismatch")
    pool = {
        "venue": "PumpSwap",
        "pool_address": pool_address or None,
        "pool_bump": _u8(raw, 8, "pool bump"),
        "index": _u16(raw, 9, "pool index"),
        "creator": _pubkey(raw, 11, "pool creator"),
        "base_mint": _pubkey(raw, 43, "base mint"),
        "quote_mint": _pubkey(raw, 75, "quote mint"),
        "lp_mint": _pubkey(raw, 107, "LP mint"),
        "vault_0": _pubkey(raw, 139, "base token account"),
        "vault_1": _pubkey(raw, 171, "quote token account"),
        "lp_supply_raw": _u64(raw, 203, "LP supply"),
        "coin_creator": _pubkey(raw, 211, "coin creator"),
        "is_mayhem_mode": bool(_u8(raw, 243, "mayhem mode")),
        "is_cashback_coin": bool(_u8(raw, 244, "cashback coin")),
        "virtual_quote_reserves_raw": _i128(raw, 245, "virtual quote reserves"),
        "creator_fee_bps": _u64(raw, 261, "creator fee bps"),
        "can_edit_creator_fee": bool(_u8(raw, 269, "creator fee editable")),
        "is_holder_reward": bool(_u8(raw, 270, "holder reward")),
        "protocol_fees_raw": _u64(raw, 271, "protocol fees"),
        "creator_fees_raw": _u64(raw, 279, "creator fees"),
        "state_layout": "pumpswap_pool_idl_v1",
        "state_verified": True,
        "fee_model_supported": False,
        "quote_block_reason": (
            "PumpSwap buy/sell fee calculation requires the current fee_config account "
            "and protocol-specific fee-tier logic; pool creator_fee_bps alone is insufficient"
        ),
    }
    if pool["base_mint"] == pool["quote_mint"]:
        raise ValueError("PumpSwap pool has identical base and quote mints")
    return pool


def decode_pumpswap_global_config_account(
    account: dict[str, Any], config_address: str = ""
) -> dict[str, Any]:
    """Decode PumpSwap GlobalConfig informational fee fields from the public IDL."""
    raw = _account_bytes(account, PUMPSWAP_PROGRAM_ID)
    if len(raw) != PUMPSWAP_GLOBAL_CONFIG_SIZE:
        raise ValueError(
            f"PumpSwap GlobalConfig must be {PUMPSWAP_GLOBAL_CONFIG_SIZE} bytes; got {len(raw)}"
        )
    if raw[:8] != PUMPSWAP_GLOBAL_CONFIG_DISCRIMINATOR:
        raise ValueError("PumpSwap GlobalConfig discriminator mismatch")
    return {
        "venue": "PumpSwap",
        "account_address": config_address or None,
        "lp_fee_basis_points": _u64(raw, 40, "LP fee basis points"),
        "protocol_fee_basis_points": _u64(raw, 48, "protocol fee basis points"),
        "coin_creator_fee_basis_points": _u64(raw, 313, "coin creator fee basis points"),
        "disable_flags": _u8(raw, 56, "disable flags"),
        "buy_disabled": bool(_u8(raw, 56, "disable flags") & (1 << 3)),
        "sell_disabled": bool(_u8(raw, 56, "disable flags") & (1 << 4)),
        "fee_config_required": True,
        "state_layout": "pumpswap_global_config_idl_v1",
        "state_verified": True,
        "note": (
            "Informational global-config rates do not replace the fee_config account "
            "used by current buy/sell instructions."
        ),
    }


# Raydium AMM v4 (legacy LiquidityStateV4 / AmmInfo)
RAYDIUM_AMM_V4_PROGRAM_ID = "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"
RAYDIUM_AMM_V4_POOL_SIZE = 752
RAYDIUM_AMM_V4_AUTHORITY_SEED = b"amm authority"
RAYDIUM_AMM_V4_FEE_DENOMINATOR = 10_000


def decode_raydium_amm_v4_pool_account(
    account: dict[str, Any], pool_address: str = ""
) -> dict[str, Any]:
    """Decode the 752-byte Raydium AMM v4 LiquidityStateV4/AmmInfo layout."""
    raw = _account_bytes(account, RAYDIUM_AMM_V4_PROGRAM_ID)
    if len(raw) != RAYDIUM_AMM_V4_POOL_SIZE:
        raise ValueError(
            f"Raydium AMM v4 state must be {RAYDIUM_AMM_V4_POOL_SIZE} bytes; got {len(raw)}"
        )

    status = _u64(raw, 0, "AMM status")
    if status > 7:
        raise ValueError("Raydium AMM v4 status is outside the documented 0..7 range")
    nonce = _u64(raw, 8, "AMM authority nonce")
    if nonce > 255:
        raise ValueError("Raydium AMM v4 authority nonce does not fit a PDA bump")

    swap_fee_numerator = _u64(raw, 176, "swap fee numerator")
    swap_fee_denominator = _u64(raw, 184, "swap fee denominator")
    pnl_numerator = _u64(raw, 160, "PnL share numerator")
    pnl_denominator = _u64(raw, 168, "PnL share denominator")
    if swap_fee_denominator == 0 or swap_fee_numerator >= swap_fee_denominator:
        raise ValueError("Raydium AMM v4 swap fee fraction is invalid")
    if pnl_denominator == 0 or pnl_numerator > pnl_denominator:
        raise ValueError("Raydium AMM v4 PnL share fraction is invalid")

    state = {
        "venue": "Raydium AMM v4",
        "pool_address": pool_address or None,
        "status": status,
        "nonce": nonce,
        "coin_decimals": _u64(raw, 32, "coin decimals"),
        "pc_decimals": _u64(raw, 40, "quote decimals"),
        "min_separate_numerator": _u64(raw, 128, "minimum separate numerator"),
        "min_separate_denominator": _u64(raw, 136, "minimum separate denominator"),
        "trade_fee_numerator": _u64(raw, 144, "legacy trade fee numerator"),
        "trade_fee_denominator": _u64(raw, 152, "legacy trade fee denominator"),
        "pnl_numerator": pnl_numerator,
        "pnl_denominator": pnl_denominator,
        "swap_fee_numerator": swap_fee_numerator,
        "swap_fee_denominator": swap_fee_denominator,
        "coin_need_take_pnl_raw": _u64(raw, 192, "coin need-take-PnL"),
        "pc_need_take_pnl_raw": _u64(raw, 200, "quote need-take-PnL"),
        "pool_open_time": _u64(raw, 224, "pool open time"),
        "base_vault": _pubkey(raw, 336, "base vault"),
        "quote_vault": _pubkey(raw, 368, "quote vault"),
        "base_mint": _pubkey(raw, 400, "base mint"),
        "quote_mint": _pubkey(raw, 432, "quote mint"),
        "lp_mint": _pubkey(raw, 464, "LP mint"),
        "open_orders": _pubkey(raw, 496, "legacy open-orders reference"),
        "market_id": _pubkey(raw, 528, "legacy market reference"),
        "market_program_id": _pubkey(raw, 560, "legacy market program reference"),
        "target_orders": _pubkey(raw, 592, "legacy target-orders reference"),
        "withdraw_queue": _pubkey(raw, 624, "withdraw queue"),
        "lp_vault": _pubkey(raw, 656, "LP vault"),
        "pool_owner": _pubkey(raw, 688, "pool owner"),
        "lp_reserve_raw": _u64(raw, 720, "LP reserve"),
        "swap_enabled_by_status": status in (1, 6, 7),
        "state_layout": "raydium_amm_v4_liquidity_state_v4",
        "state_verified": True,
        "quote_eligible_from_state_alone": False,
        "quote_block_reason": (
            "Same-slot vault/mint/authority verification and AMM v4 fee accounting are required"
        ),
    }
    if state["base_mint"] == state["quote_mint"]:
        raise ValueError("Raydium AMM v4 pool has identical base and quote mints")
    return state
