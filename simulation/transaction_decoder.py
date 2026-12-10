"""Read-only Solana transaction decoder with PumpSwap create_pool recognition.

Recognition is based on the public pump-fun/pump-public-docs IDL. It identifies
an instruction candidate only; it does not verify resulting account state, TVL,
or pool age, and never builds, signs, sends, or withdraws transactions.
"""
from __future__ import annotations

from typing import Any

PUMPSWAP_PROGRAM_ID = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
PUMPSWAP_CREATE_POOL_DISCRIMINATOR = bytes([233, 146, 209, 142, 207, 104, 64, 188])
PUMPSWAP_CREATE_POOL_ACCOUNT_COUNT = 18

RAYDIUM_AMM_V4_PROGRAM_ID = "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"
RAYDIUM_AMM_V4_INITIALIZE2_TAG = 1
RAYDIUM_AMM_V4_INITIALIZE2_DATA_LENGTH = 25
RAYDIUM_AMM_V4_INITIALIZE2_ACCOUNT_COUNT = 21

RAYDIUM_CPMM_PROGRAM_ID = "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C"
RAYDIUM_CPMM_INITIALIZE_DISCRIMINATOR = bytes([175, 175, 109, 31, 13, 152, 155, 237])
RAYDIUM_CPMM_INITIALIZE_DATA_LENGTH = 32
RAYDIUM_CPMM_INITIALIZE_ACCOUNT_COUNT = 20

ORCA_WHIRLPOOLS_PROGRAM_ID = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc"
ORCA_INITIALIZE_POOL_DISCRIMINATOR = bytes([95, 180, 10, 172, 84, 174, 232, 40])
ORCA_INITIALIZE_POOL_ACCOUNT_COUNT = 11
ORCA_INITIALIZE_POOL_DATA_LENGTH = 27
ORCA_INITIALIZE_POOL_V2_DISCRIMINATOR = bytes([207, 45, 87, 242, 27, 63, 204, 67])
ORCA_INITIALIZE_POOL_V2_ACCOUNT_COUNT = 14
ORCA_INITIALIZE_POOL_V2_DATA_LENGTH = 26
ORCA_INITIALIZE_POOL_ADAPTIVE_FEE_DISCRIMINATOR = bytes([143, 94, 96, 76, 172, 124, 119, 199])
ORCA_INITIALIZE_POOL_ADAPTIVE_FEE_ACCOUNT_COUNT = 16
ORCA_INITIALIZE_POOL_ADAPTIVE_FEE_DATA_LENGTHS = (25, 33)

METEORA_DLMM_PROGRAM_ID = "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo"
METEORA_DLMM_INITIALIZE_CUSTOMIZABLE_DISCRIMINATOR = bytes([46, 39, 41, 135, 111, 183, 200, 64])
METEORA_DLMM_INITIALIZE_CUSTOMIZABLE2_DISCRIMINATOR = bytes([243, 73, 129, 126, 51, 19, 241, 107])
METEORA_DLMM_INITIALIZE_PAIR_DISCRIMINATOR = bytes([45, 154, 237, 210, 221, 15, 166, 92])
METEORA_DLMM_INITIALIZE_PAIR2_DISCRIMINATOR = bytes([73, 59, 36, 120, 237, 83, 108, 198])
METEORA_DBC_PROGRAM_ID = "dbcij3LWUppWqq96dh6gJWwBifmcGfLSB5D4DuSMaqN"
METEORA_DBC_INITIALIZE_SPL_DISCRIMINATOR = bytes([140, 85, 215, 176, 102, 54, 104, 79])
METEORA_DBC_INITIALIZE_TOKEN2022_DISCRIMINATOR = bytes([169, 118, 51, 78, 145, 110, 220, 155])
METEORA_DBC_INITIALIZE_TRANSFER_HOOK_DISCRIMINATOR = bytes([182, 13, 233, 177, 42, 145, 135, 2])


PHOENIX_PROGRAM_ID = "PhoeNiXZ8ByJGLkxNfZRnkUfjvmuYqLR89jjFHGqdXY"
PHOENIX_INITIALIZE_MARKET_TAG = 100
PHOENIX_INITIALIZE_MARKET_MIN_ACCOUNT_COUNT = 10

OPENBOOK_V2_PROGRAM_ID = "opnb2LAfJYbRMAHHvqjCwQxanZn7ReEHp1k81EohpZb"
# Anchor discriminator: first 8 bytes of sha256("global:create_market").
OPENBOOK_V2_CREATE_MARKET_DISCRIMINATOR = bytes([103, 226, 97, 235, 200, 188, 251, 254])
OPENBOOK_V2_CREATE_MARKET_ACCOUNT_COUNT = 21


def _pubkey(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return str(value.get("pubkey") or value.get("address") or "")
    return ""


def _decode_base58(value: Any) -> bytes | None:
    """Decode base58 instruction data returned by Solana JSON RPC."""
    if not isinstance(value, str) or not value:
        return None
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    indexes = {char: index for index, char in enumerate(alphabet)}
    number = 0
    try:
        for char in value:
            number = number * 58 + indexes[char]
    except KeyError:
        return None
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    leading_zeroes = len(value) - len(value.lstrip("1"))
    return bytes([0]) * leading_zeroes + body


def _instruction_program_id(instruction: dict[str, Any], account_keys: list[str]) -> str:
    direct = _pubkey(instruction.get("programId"))
    if direct:
        return direct
    index = instruction.get("programIdIndex")
    if isinstance(index, int) and 0 <= index < len(account_keys):
        return account_keys[index]
    return ""


def _instruction_accounts(instruction: dict[str, Any], account_keys: list[str]) -> list[str]:
    resolved = []
    for item in instruction.get("accounts") or []:
        if isinstance(item, int):
            resolved.append(account_keys[item] if 0 <= item < len(account_keys) else "")
        else:
            resolved.append(_pubkey(item))
    return resolved


def _iter_instructions(message: dict[str, Any], meta: dict[str, Any]):
    for index, instruction in enumerate(message.get("instructions") or []):
        yield "outer", index, None, instruction
    for group in meta.get("innerInstructions") or []:
        parent_index = group.get("index")
        for index, instruction in enumerate(group.get("instructions") or []):
            yield "inner", index, parent_index, instruction


def _decode_pumpswap_pool_creations(
    message: dict[str, Any], meta: dict[str, Any], account_keys: list[str]
) -> list[dict[str, Any]]:
    candidates = []
    for scope, instruction_index, parent_index, instruction in _iter_instructions(message, meta):
        if _instruction_program_id(instruction, account_keys) != PUMPSWAP_PROGRAM_ID:
            continue
        data = _decode_base58(instruction.get("data"))
        if data is None or data[:8] != PUMPSWAP_CREATE_POOL_DISCRIMINATOR:
            continue
        accounts = _instruction_accounts(instruction, account_keys)
        count_valid = len(accounts) == PUMPSWAP_CREATE_POOL_ACCOUNT_COUNT
        candidates.append({
            "venue": "PumpSwap",
            "instruction": "create_pool",
            "instruction_scope": scope,
            "instruction_index": instruction_index,
            "parent_instruction_index": parent_index,
            "pool_address": accounts[0] if len(accounts) > 0 else None,
            "creator": accounts[2] if len(accounts) > 2 else None,
            "base_mint": accounts[3] if len(accounts) > 3 else None,
            "quote_mint": accounts[4] if len(accounts) > 4 else None,
            # PumpSwap create_pool IDL: pool_base_token_account=9,
            # pool_quote_token_account=10. Only expose positions for valid layouts.
            "vault_0": accounts[9] if count_valid else None,
            "vault_1": accounts[10] if count_valid else None,
            "account_count": len(accounts),
            "expected_account_count": PUMPSWAP_CREATE_POOL_ACCOUNT_COUNT,
            "account_count_valid": count_valid,
            "status": "INSTRUCTION_CANDIDATE" if count_valid else "ACCOUNT_COUNT_MISMATCH",
            "pool_state_verified": False,
        })
    return candidates


def _decode_raydium_amm_v4_pool_creations(
    message: dict[str, Any], meta: dict[str, Any], account_keys: list[str]
) -> list[dict[str, Any]]:
    candidates = []
    for scope, instruction_index, parent_index, instruction in _iter_instructions(message, meta):
        if _instruction_program_id(instruction, account_keys) != RAYDIUM_AMM_V4_PROGRAM_ID:
            continue
        data = _decode_base58(instruction.get("data"))
        if data is None or len(data) != RAYDIUM_AMM_V4_INITIALIZE2_DATA_LENGTH:
            continue
        if data[0] != RAYDIUM_AMM_V4_INITIALIZE2_TAG:
            continue
        accounts = _instruction_accounts(instruction, account_keys)
        count_valid = len(accounts) == RAYDIUM_AMM_V4_INITIALIZE2_ACCOUNT_COUNT
        candidates.append({
            "venue": "Raydium AMM v4", "instruction": "initialize2",
            "instruction_scope": scope, "instruction_index": instruction_index,
            "parent_instruction_index": parent_index,
            "pool_address": accounts[4] if len(accounts) > 4 else None,
            "creator": accounts[17] if len(accounts) > 17 else None,
            "base_mint": accounts[8] if len(accounts) > 8 else None,
            "quote_mint": accounts[9] if len(accounts) > 9 else None,
            "vault_0": accounts[10] if len(accounts) > 10 else None,
            "vault_1": accounts[11] if len(accounts) > 11 else None,
            "account_count": len(accounts),
            "expected_account_count": RAYDIUM_AMM_V4_INITIALIZE2_ACCOUNT_COUNT,
            "account_count_valid": count_valid,
            "status": "INSTRUCTION_CANDIDATE" if count_valid else "ACCOUNT_COUNT_MISMATCH",
            "pool_state_verified": False,
        })
    return candidates


def _decode_raydium_cpmm_pool_creations(
    message: dict[str, Any], meta: dict[str, Any], account_keys: list[str]
) -> list[dict[str, Any]]:
    candidates = []
    for scope, instruction_index, parent_index, instruction in _iter_instructions(message, meta):
        if _instruction_program_id(instruction, account_keys) != RAYDIUM_CPMM_PROGRAM_ID:
            continue
        data = _decode_base58(instruction.get("data"))
        if data is None or len(data) != RAYDIUM_CPMM_INITIALIZE_DATA_LENGTH:
            continue
        if data[:8] != RAYDIUM_CPMM_INITIALIZE_DISCRIMINATOR:
            continue
        accounts = _instruction_accounts(instruction, account_keys)
        count_valid = len(accounts) == RAYDIUM_CPMM_INITIALIZE_ACCOUNT_COUNT
        candidates.append({
            "venue": "Raydium CPMM", "instruction": "initialize",
            "instruction_scope": scope, "instruction_index": instruction_index,
            "parent_instruction_index": parent_index,
            "pool_address": accounts[3] if len(accounts) > 3 else None,
            "creator": accounts[0] if len(accounts) > 0 else None,
            "base_mint": accounts[4] if len(accounts) > 4 else None,
            "quote_mint": accounts[5] if len(accounts) > 5 else None,
            "vault_0": accounts[10] if len(accounts) > 10 else None,
            "vault_1": accounts[11] if len(accounts) > 11 else None,
            "account_count": len(accounts),
            "expected_account_count": RAYDIUM_CPMM_INITIALIZE_ACCOUNT_COUNT,
            "account_count_valid": count_valid,
            "status": "INSTRUCTION_CANDIDATE" if count_valid else "ACCOUNT_COUNT_MISMATCH",
            "pool_state_verified": False,
        })
    return candidates


def _decode_orca_whirlpool_pool_creations(
    message: dict[str, Any], meta: dict[str, Any], account_keys: list[str]
) -> list[dict[str, Any]]:
    candidates = []
    layouts = (
        {
            "instruction": "initialize_pool",
            "discriminator": ORCA_INITIALIZE_POOL_DISCRIMINATOR,
            "min_accounts": ORCA_INITIALIZE_POOL_ACCOUNT_COUNT,
            "data_lengths": (ORCA_INITIALIZE_POOL_DATA_LENGTH,),
            "pool_index": 4, "mint_a_index": 1, "mint_b_index": 2,
            "vault_a_index": 5, "vault_b_index": 6, "funder_index": 3,
        },
        {
            "instruction": "initialize_pool_v2",
            "discriminator": ORCA_INITIALIZE_POOL_V2_DISCRIMINATOR,
            "min_accounts": ORCA_INITIALIZE_POOL_V2_ACCOUNT_COUNT,
            "data_lengths": (ORCA_INITIALIZE_POOL_V2_DATA_LENGTH,),
            "pool_index": 6, "mint_a_index": 1, "mint_b_index": 2,
            "vault_a_index": 7, "vault_b_index": 8, "funder_index": 5,
        },
        {
            "instruction": "initialize_pool_with_adaptive_fee",
            "discriminator": ORCA_INITIALIZE_POOL_ADAPTIVE_FEE_DISCRIMINATOR,
            "min_accounts": ORCA_INITIALIZE_POOL_ADAPTIVE_FEE_ACCOUNT_COUNT,
            "data_lengths": ORCA_INITIALIZE_POOL_ADAPTIVE_FEE_DATA_LENGTHS,
            "pool_index": 7, "mint_a_index": 1, "mint_b_index": 2,
            "vault_a_index": 9, "vault_b_index": 10, "funder_index": 5,
        },
    )
    for scope, instruction_index, parent_index, instruction in _iter_instructions(message, meta):
        if _instruction_program_id(instruction, account_keys) != ORCA_WHIRLPOOLS_PROGRAM_ID:
            continue
        data = _decode_base58(instruction.get("data"))
        if data is None or len(data) < 8:
            continue
        layout = next((item for item in layouts
                       if data[:8] == item["discriminator"]
                       and len(data) in item["data_lengths"]), None)
        if layout is None:
            continue
        accounts = _instruction_accounts(instruction, account_keys)
        count_valid = len(accounts) >= layout["min_accounts"]
        def account_at(index):
            # Never expose positional account fields from an invalid short layout.
            return accounts[index] if count_valid and len(accounts) > index else None
        candidates.append({
            "venue": "Orca Whirlpools",
            "instruction": layout["instruction"],
            "instruction_scope": scope,
            "instruction_index": instruction_index,
            "parent_instruction_index": parent_index,
            "pool_address": account_at(layout["pool_index"]),
            "creator": account_at(layout["funder_index"]),
            "base_mint": account_at(layout["mint_a_index"]),
            "quote_mint": account_at(layout["mint_b_index"]),
            "vault_0": account_at(layout["vault_a_index"]),
            "vault_1": account_at(layout["vault_b_index"]),
            "account_count": len(accounts),
            "minimum_account_count": layout["min_accounts"],
            "account_count_valid": count_valid,
            "status": "INSTRUCTION_CANDIDATE" if count_valid else "ACCOUNT_COUNT_MISMATCH",
            "pool_state_verified": False,
        })
    return candidates


def _decode_meteora_dlmm_pool_creations(
    message: dict[str, Any], meta: dict[str, Any], account_keys: list[str]
) -> list[dict[str, Any]]:
    """Recognize the four permissionless Meteora DLMM pair initialization instructions.

    Exact account counts are required because the IDL contains optional accounts;
    this avoids shifting positional fields when an optional account is omitted.
    """
    layouts = (
        ("initialize_lb_pair", METEORA_DLMM_INITIALIZE_PAIR_DISCRIMINATOR, 14),
        ("initialize_lb_pair2", METEORA_DLMM_INITIALIZE_PAIR2_DISCRIMINATOR, 16),
        ("initialize_customizable_permissionless_lb_pair",
         METEORA_DLMM_INITIALIZE_CUSTOMIZABLE_DISCRIMINATOR, 14),
        ("initialize_customizable_permissionless_lb_pair2",
         METEORA_DLMM_INITIALIZE_CUSTOMIZABLE2_DISCRIMINATOR, 17),
    )
    candidates = []
    for scope, instruction_index, parent_index, instruction in _iter_instructions(message, meta):
        if _instruction_program_id(instruction, account_keys) != METEORA_DLMM_PROGRAM_ID:
            continue
        data = _decode_base58(instruction.get("data"))
        if data is None or len(data) < 8:
            continue
        layout = next((item for item in layouts if data[:8] == item[1]), None)
        if layout is None:
            continue
        name, _, expected_count = layout
        accounts = _instruction_accounts(instruction, account_keys)
        count_valid = len(accounts) == expected_count
        def account_at(index):
            return accounts[index] if count_valid and len(accounts) > index else None
        candidates.append({
            "venue": "Meteora DLMM",
            "instruction": name,
            "instruction_scope": scope,
            "instruction_index": instruction_index,
            "parent_instruction_index": parent_index,
            "pool_address": account_at(0),
            "creator": account_at(8),
            "base_mint": account_at(2),
            "quote_mint": account_at(3),
            "vault_0": account_at(4),
            "vault_1": account_at(5),
            "account_count": len(accounts),
            "expected_account_count": expected_count,
            "account_count_valid": count_valid,
            "status": "INSTRUCTION_CANDIDATE" if count_valid else "ACCOUNT_COUNT_MISMATCH",
            "pool_state_verified": False,
        })
    return candidates


def _decode_meteora_dbc_pool_creations(
    message: dict[str, Any], meta: dict[str, Any], account_keys: list[str]
) -> list[dict[str, Any]]:
    """Recognize Meteora DBC virtual-pool initializers from the published IDL.

    Account positions and discriminators are pinned to the Meteora DBC SDK IDL.
    These are instruction candidates only; state and reserves are verified later.
    """
    layouts = (
        ("initialize_virtual_pool_with_spl_token",
         METEORA_DBC_INITIALIZE_SPL_DISCRIMINATOR, 16),
        ("initialize_virtual_pool_with_token2022",
         METEORA_DBC_INITIALIZE_TOKEN2022_DISCRIMINATOR, 14),
        ("initialize_virtual_pool_with_token2022_transfer_hook",
         METEORA_DBC_INITIALIZE_TRANSFER_HOOK_DISCRIMINATOR, 15),
    )
    candidates = []
    for scope, instruction_index, parent_index, instruction in _iter_instructions(message, meta):
        if _instruction_program_id(instruction, account_keys) != METEORA_DBC_PROGRAM_ID:
            continue
        data = _decode_base58(instruction.get("data"))
        if data is None or len(data) < 8:
            continue
        layout = next((item for item in layouts if data[:8] == item[1]), None)
        if layout is None:
            continue
        name, _, expected_count = layout
        accounts = _instruction_accounts(instruction, account_keys)
        count_valid = len(accounts) == expected_count
        def account_at(index):
            return accounts[index] if count_valid and len(accounts) > index else None
        candidates.append({
            "venue": "Meteora DBC",
            "instruction": name,
            "instruction_scope": scope,
            "instruction_index": instruction_index,
            "parent_instruction_index": parent_index,
            "pool_address": account_at(5),
            "creator": account_at(2),
            "base_mint": account_at(3),
            "quote_mint": account_at(4),
            "vault_0": account_at(6),
            "vault_1": account_at(7),
            "account_count": len(accounts),
            "expected_account_count": expected_count,
            "account_count_valid": count_valid,
            "status": "INSTRUCTION_CANDIDATE" if count_valid else "ACCOUNT_COUNT_MISMATCH",
            "pool_state_verified": False,
        })
    return candidates


def _decode_phoenix_market_creations(
    message: dict[str, Any], meta: dict[str, Any], account_keys: list[str]
) -> list[dict[str, Any]]:
    """Recognize Phoenix Legacy InitializeMarket (native u8 tag 100)."""
    candidates = []
    for scope, instruction_index, parent_index, instruction in _iter_instructions(message, meta):
        if _instruction_program_id(instruction, account_keys) != PHOENIX_PROGRAM_ID:
            continue
        data = _decode_base58(instruction.get("data"))
        if data is None or not data or data[0] != PHOENIX_INITIALIZE_MARKET_TAG:
            continue
        accounts = _instruction_accounts(instruction, account_keys)
        count_valid = len(accounts) >= PHOENIX_INITIALIZE_MARKET_MIN_ACCOUNT_COUNT
        def account_at(index):
            return accounts[index] if count_valid and len(accounts) > index else None
        candidates.append({
            "venue": "Phoenix",
            "instruction": "InitializeMarket",
            "instruction_scope": scope,
            "instruction_index": instruction_index,
            "parent_instruction_index": parent_index,
            "market_address": account_at(2),
            "creator": account_at(3),
            "base_mint": account_at(4),
            "quote_mint": account_at(5),
            "vault_0": account_at(6),
            "vault_1": account_at(7),
            "account_count": len(accounts),
            "minimum_account_count": PHOENIX_INITIALIZE_MARKET_MIN_ACCOUNT_COUNT,
            "account_count_valid": count_valid,
            "status": "INSTRUCTION_CANDIDATE" if count_valid else "ACCOUNT_COUNT_MISMATCH",
            "market_state_verified": False,
        })
    return candidates


def _decode_openbook_v2_market_creations(
    message: dict[str, Any], meta: dict[str, Any], account_keys: list[str]
) -> list[dict[str, Any]]:
    """Recognize OpenBook v2 Anchor createMarket using the public legacy IDL layout."""
    candidates = []
    for scope, instruction_index, parent_index, instruction in _iter_instructions(message, meta):
        if _instruction_program_id(instruction, account_keys) != OPENBOOK_V2_PROGRAM_ID:
            continue
        data = _decode_base58(instruction.get("data"))
        if data is None or len(data) < 8 or data[:8] != OPENBOOK_V2_CREATE_MARKET_DISCRIMINATOR:
            continue
        accounts = _instruction_accounts(instruction, account_keys)
        # Optional IDL accounts occupy fixed positions; require the full 21-slot layout.
        count_valid = len(accounts) == OPENBOOK_V2_CREATE_MARKET_ACCOUNT_COUNT
        def account_at(index):
            return accounts[index] if count_valid and len(accounts) > index else None
        candidates.append({
            "venue": "OpenBook v2",
            "instruction": "createMarket",
            "instruction_scope": scope,
            "instruction_index": instruction_index,
            "parent_instruction_index": parent_index,
            "market_address": account_at(0),
            "creator": account_at(5),
            "base_mint": account_at(8),
            "quote_mint": account_at(9),
            "bids": account_at(2),
            "asks": account_at(3),
            "event_heap": account_at(4),
            "vault_0": account_at(6),
            "vault_1": account_at(7),
            "account_count": len(accounts),
            "expected_account_count": OPENBOOK_V2_CREATE_MARKET_ACCOUNT_COUNT,
            "account_count_valid": count_valid,
            "status": "INSTRUCTION_CANDIDATE" if count_valid else "ACCOUNT_COUNT_MISMATCH",
            "market_state_verified": False,
        })
    return candidates


def decode_transaction(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("RPC transaction response must be an object")
    if payload.get("result") is None:
        raise ValueError("Transaction is not available yet; retry after confirmation")
    tx = payload["result"]
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        raise ValueError("Transaction failed on-chain; not a valid pool creation")
    message = ((tx.get("transaction") or {}).get("message") or {})
    # Keep positional indexes intact: compiled instruction account indexes must
    # be resolved against the original ordered key list, never a deduplicated list.
    raw_account_keys = [_pubkey(item) for item in (message.get("accountKeys") or [])]
    loaded = meta.get("loadedAddresses") or {}
    for group in ("writable", "readonly"):
        raw_account_keys.extend(_pubkey(item) for item in (loaded.get(group) or []))
    account_keys = list(dict.fromkeys(key for key in raw_account_keys if key))

    program_ids = set()
    outer_instructions = message.get("instructions") or []
    inner_groups = meta.get("innerInstructions") or []
    for _, _, _, instruction in _iter_instructions(message, meta):
        program_id = _instruction_program_id(instruction, raw_account_keys)
        if program_id:
            program_ids.add(program_id)

    token_mints = set()
    for group in ("preTokenBalances", "postTokenBalances"):
        for item in meta.get(group) or []:
            mint = item.get("mint")
            if mint:
                token_mints.add(mint)
    return {
        "signature": tx.get("transaction", {}).get("signatures", [None])[0],
        "slot": tx.get("slot"),
        "block_time": tx.get("blockTime"),
        "account_keys": account_keys,
        "program_ids": sorted(program_ids),
        "token_mints": sorted(token_mints),
        "instruction_count": len(outer_instructions),
        "inner_instruction_count": sum(len(group.get("instructions") or []) for group in inner_groups),
        "logs": meta.get("logMessages") or [],
        "meta_err": meta.get("err"),
        "pump_swap_pool_creations": _decode_pumpswap_pool_creations(message, meta, raw_account_keys),
        "raydium_amm_v4_pool_creations": _decode_raydium_amm_v4_pool_creations(message, meta, raw_account_keys),
        "raydium_cpmm_pool_creations": _decode_raydium_cpmm_pool_creations(message, meta, raw_account_keys),
        "orca_whirlpool_pool_creations": _decode_orca_whirlpool_pool_creations(message, meta, raw_account_keys),
        "meteora_dlmm_pool_creations": _decode_meteora_dlmm_pool_creations(message, meta, raw_account_keys),
        "meteora_dbc_pool_creations": _decode_meteora_dbc_pool_creations(message, meta, raw_account_keys),
        "phoenix_market_creations": _decode_phoenix_market_creations(message, meta, raw_account_keys),
        "openbook_v2_market_creations": _decode_openbook_v2_market_creations(message, meta, raw_account_keys),
        "decoder_scope": "generic metadata plus PumpSwap, Raydium AMM v4/CPMM, Orca Whirlpools, Meteora DLMM and DBC pool initialization plus Phoenix and OpenBook v2 market initialization instruction recognition; market/pool state, TVL, and age not verified",
    }
