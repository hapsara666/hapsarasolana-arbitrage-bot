"""Read-only Orca Whirlpool account decoder and coherent snapshot validator.

This module intentionally does not calculate swaps or construct instructions.
It decodes the fixed-layout Orca Whirlpool, FixedTickArray and Oracle accounts
from one getMultipleAccounts snapshot. Quote math must use Orca's official
orca_whirlpools_core implementation, not constant-product approximations.
"""
from __future__ import annotations

import base64
import struct
from typing import Any, Iterable

from solana_account_snapshot import account_from_snapshot

ORCA_WHIRLPOOL_PROGRAM_ID = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc"
SPL_TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
WHIRLPOOL_DISCRIMINATOR = bytes((63, 149, 209, 12, 225, 128, 99, 9))
FIXED_TICK_ARRAY_DISCRIMINATOR = bytes((69, 97, 189, 190, 110, 7, 66, 187))
ORACLE_DISCRIMINATOR = bytes((139, 194, 131, 179, 140, 179, 229, 244))
WHIRLPOOL_SIZE = 653
FIXED_TICK_ARRAY_SIZE = 9988
ORACLE_SIZE = 254
TICKS_PER_ARRAY = 88
TICK_SIZE = 113
SIMULATION_ONLY = True
TRANSACTIONS_SENT = False


def _need(data: bytes, size: int, label: str) -> None:
    if not isinstance(data, bytes) or len(data) != size:
        raise ValueError(f"{label} account must be exactly {size} bytes")


def _u(data: bytes, offset: int, fmt: str) -> int:
    return struct.unpack_from("<" + fmt, data, offset)[0]


def _key(data: bytes, offset: int) -> str:
    return base64.b64encode(data[offset:offset + 32]).decode("ascii")


def _u128(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 16], "little", signed=False)


def _i128(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 16], "little", signed=True)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def decode_whirlpool_account(data: bytes) -> dict[str, Any]:
    """Decode the official 653-byte Borsh Whirlpool layout."""
    _need(data, WHIRLPOOL_SIZE, "Whirlpool")
    if data[:8] != WHIRLPOOL_DISCRIMINATOR:
        raise ValueError("Whirlpool account discriminator mismatch")
    # Pubkeys are returned as raw 32-byte base64 strings to avoid adding a
    # nonstandard Solana key dependency to this read-only Python package.
    rewards = []
    offset = 269
    for _ in range(3):
        rewards.append({
            "mint_bytes_b64": _key(data, offset),
            "vault_bytes_b64": _key(data, offset + 32),
            "extension_bytes_b64": _key(data, offset + 64),
            "emissions_per_second_x64": _u128(data, offset + 96),
            "growth_global_x64": _u128(data, offset + 112),
        })
        offset += 128
    fee_tier_seed = data[43:45]
    tick_spacing = _u(data, 41, "H")
    fee_tier_index = int.from_bytes(fee_tier_seed, "little")
    return {
        "whirlpools_config_bytes_b64": _key(data, 8),
        "whirlpool_bump": data[40],
        "tick_spacing": tick_spacing,
        "fee_tier_index_seed": fee_tier_index,
        "fee_rate": _u(data, 45, "H"),
        "protocol_fee_rate": _u(data, 47, "H"),
        "liquidity": _u128(data, 49),
        "sqrt_price": _u128(data, 65),
        "tick_current_index": _u(data, 81, "i"),
        "protocol_fee_owed_a": _u(data, 85, "Q"),
        "protocol_fee_owed_b": _u(data, 93, "Q"),
        "token_mint_a_bytes_b64": _key(data, 101),
        "token_vault_a_bytes_b64": _key(data, 133),
        "fee_growth_global_a": _u128(data, 165),
        "token_mint_b_bytes_b64": _key(data, 181),
        "token_vault_b_bytes_b64": _key(data, 213),
        "fee_growth_global_b": _u128(data, 245),
        "reward_last_updated_timestamp": _u(data, 261, "Q"),
        "reward_infos": rewards,
        "adaptive_fee_enabled": fee_tier_index != tick_spacing,
        "quote_eligible": False,
    }


def decode_fixed_tick_array_account(data: bytes) -> dict[str, Any]:
    """Decode one official 88-tick FixedTickArray account."""
    _need(data, FIXED_TICK_ARRAY_SIZE, "FixedTickArray")
    if data[:8] != FIXED_TICK_ARRAY_DISCRIMINATOR:
        raise ValueError("FixedTickArray account discriminator mismatch")
    start_tick = _u(data, 8, "i")
    ticks = []
    offset = 12
    for index in range(TICKS_PER_ARRAY):
        initialized = data[offset] == 1
        if data[offset] not in (0, 1):
            raise ValueError("Tick initialized flag is not a Borsh boolean")
        ticks.append({
            "index": index,
            "initialized": initialized,
            "liquidity_net": _i128(data, offset + 1),
            "liquidity_gross": _u128(data, offset + 17),
            "fee_growth_outside_a": _u128(data, offset + 33),
            "fee_growth_outside_b": _u128(data, offset + 49),
            "reward_growths_outside": [
                _u128(data, offset + 65 + reward_index * 16)
                for reward_index in range(3)
            ],
        })
        offset += TICK_SIZE
    return {
        "start_tick_index": start_tick,
        "ticks": ticks,
        "whirlpool_bytes_b64": _key(data, 12 + TICKS_PER_ARRAY * TICK_SIZE),
    }


def decode_oracle_account(data: bytes) -> dict[str, Any]:
    """Decode the official Oracle identity and adaptive-fee state layout."""
    _need(data, ORACLE_SIZE, "Oracle")
    if data[:8] != ORACLE_DISCRIMINATOR:
        raise ValueError("Oracle account discriminator mismatch")
    constants = {
        "filter_period": _u(data, 48, "H"),
        "decay_period": _u(data, 50, "H"),
        "reduction_factor": _u(data, 52, "H"),
        "adaptive_fee_control_factor": _u(data, 54, "I"),
        "max_volatility_accumulator": _u(data, 58, "I"),
        "tick_group_size": _u(data, 62, "H"),
        "major_swap_threshold_ticks": _u(data, 64, "H"),
    }
    variables = {
        "last_reference_update_timestamp": _u(data, 82, "Q"),
        "last_major_swap_timestamp": _u(data, 90, "Q"),
        "volatility_reference": _u(data, 98, "I"),
        "tick_group_index_reference": _u(data, 102, "i"),
        "volatility_accumulator": _u(data, 106, "I"),
    }
    return {
        "whirlpool_bytes_b64": _key(data, 8),
        "trade_enable_timestamp": _u(data, 40, "Q"),
        "adaptive_fee_constants": constants,
        "adaptive_fee_variables": variables,
        # Preserve raw Borsh sections for independent cross-checking.
        "adaptive_fee_constants_bytes_b64": _b64(data[48:82]),
        "adaptive_fee_variables_bytes_b64": _b64(data[82:126]),
    }

def decode_classic_spl_mint_account(account: dict[str, Any]) -> dict[str, Any]:
    """Decode only the fixed 82-byte classic SPL Token mint layout.

    Token-2022 and extension-bearing accounts are rejected until all relevant
    extension semantics are modeled by the quote adapter.
    """
    if not isinstance(account, dict):
        raise ValueError("Mint account must be an object")
    owner = account.get("owner")
    if owner == TOKEN_2022_PROGRAM_ID:
        raise ValueError("Token-2022 mint is unsupported until extensions are validated")
    if owner != SPL_TOKEN_PROGRAM_ID:
        raise ValueError("Mint account is not owned by the classic SPL Token program")
    raw = _decode_account_data(account)
    _need(raw, 82, "Classic SPL Token mint")
    mint_authority_option = _u(raw, 0, "I")
    freeze_authority_option = _u(raw, 46, "I")
    if mint_authority_option not in (0, 1) or freeze_authority_option not in (0, 1):
        raise ValueError("Mint contains an invalid COption authority tag")
    if raw[45] != 1:
        raise ValueError("Mint is not initialized")
    return {
        "supply_raw": _u(raw, 36, "Q"),
        "decimals": raw[44],
        "is_initialized": True,
        "token_program": SPL_TOKEN_PROGRAM_ID,
        "token_2022_extensions_supported": False,
    }


def decode_classic_spl_token_account(account: dict[str, Any]) -> dict[str, Any]:
    """Decode an initialized 165-byte classic SPL Token account.

    Token-2022 accounts, frozen accounts, malformed COptions and extended
    account layouts are rejected. This does not validate the vault authority PDA.
    """
    if not isinstance(account, dict):
        raise ValueError("Vault token account must be an object")
    owner = account.get("owner")
    if owner == TOKEN_2022_PROGRAM_ID:
        raise ValueError("Token-2022 vault is unsupported until extensions are validated")
    if owner != SPL_TOKEN_PROGRAM_ID:
        raise ValueError("Vault account is not owned by the classic SPL Token program")
    raw = _decode_account_data(account)
    _need(raw, 165, "Classic SPL Token account")
    for offset, label in ((72, "delegate"), (109, "native reserve"), (129, "close authority")):
        option = _u(raw, offset, "I")
        if option not in (0, 1):
            raise ValueError(f"Vault account has invalid {label} COption tag")
    if raw[108] != 1:
        raise ValueError("Vault token account is not initialized or is frozen")
    return {
        "mint_bytes_b64": _b64(raw[0:32]),
        "token_owner_bytes_b64": _b64(raw[32:64]),
        "amount_raw": _u(raw, 64, "Q"),
        "state": raw[108],
        "token_program": SPL_TOKEN_PROGRAM_ID,
        "is_native": _u(raw, 109, "I") == 1,
    }


def _decode_account_data(account: dict[str, Any]) -> bytes:
    data = account.get("data")
    if not isinstance(data, list) or len(data) < 2 or data[1] != "base64":
        raise ValueError("Orca account data must be base64 encoded")
    try:
        return base64.b64decode(data[0], validate=True)
    except Exception:
        raise ValueError("Orca account contains invalid base64 data") from None


def decode_orca_snapshot(
    snapshot: dict[str, Any],
    pool_address: str,
    tick_array_addresses: Iterable[str],
    oracle_address: str | None = None,
    mint_a_address: str | None = None,
    mint_b_address: str | None = None,
    validate_vaults: bool = False,
    tick_array_start_indexes: Iterable[int] | None = None,
    validate_pdas: bool = False,
) -> dict[str, Any]:
    """Decode and cross-link Orca accounts from one coherent RPC snapshot.

    The caller supplies tick-array addresses derived with Orca's canonical PDA
    rules. When exact start indexes are supplied, a missing non-current PDA is
    represented as an uninitialized array, matching Orca's official SDK behavior.
    Missing current arrays and malformed existing accounts are always rejected.
    """
    if (not isinstance(snapshot, dict)
            or not isinstance(snapshot.get("context_slot"), int)
            or isinstance(snapshot.get("context_slot"), bool)
            or snapshot["context_slot"] < 1):
        raise ValueError("A valid context-bearing Solana account snapshot is required")
    if not isinstance(pool_address, str) or not pool_address:
        raise ValueError("An exact Whirlpool pool address is required")
    tick_addresses = tuple(tick_array_addresses)
    if not 1 <= len(tick_addresses) <= 6 or any(
        not isinstance(x, str) or not x for x in tick_addresses
    ):
        raise ValueError("Between one and six exact tick-array addresses are required")
    if (mint_a_address is None) != (mint_b_address is None):
        raise ValueError("Both Whirlpool token mint addresses must be supplied together")
    mint_addresses = (mint_a_address, mint_b_address) if mint_a_address else ()
    if any(not isinstance(x, str) or not x for x in mint_addresses):
        raise ValueError("Exact Whirlpool token mint addresses are required")
    addresses = ((pool_address,) + tick_addresses
                 + ((oracle_address,) if oracle_address else ())
                 + mint_addresses)
    if len(set(addresses)) != len(addresses):
        raise ValueError("Orca snapshot account addresses must be unique")

    def snapshot_entry(address: str) -> dict[str, Any]:
        entries = snapshot.get("accounts")
        if not isinstance(entries, list):
            raise ValueError("Snapshot accounts are missing")
        matches = [entry for entry in entries
                   if isinstance(entry, dict) and entry.get("address") == address]
        if len(matches) != 1:
            raise ValueError("Account address is missing or ambiguous in this snapshot")
        return matches[0]

    pool_account = account_from_snapshot(snapshot, pool_address)
    if pool_account.get("owner") != ORCA_WHIRLPOOL_PROGRAM_ID:
        raise ValueError("Orca account owner program mismatch")
    oracle_account = None
    if oracle_address is not None:
        oracle_account = account_from_snapshot(snapshot, oracle_address)
        if oracle_account.get("owner") != ORCA_WHIRLPOOL_PROGRAM_ID:
            raise ValueError("Orca account owner program mismatch")
    tick_entries = [snapshot_entry(address) for address in tick_addresses]
    if tick_array_start_indexes is not None:
        starts_hint = tuple(tick_array_start_indexes)
        if len(starts_hint) != len(tick_addresses) or any(
            isinstance(x, bool) or not isinstance(x, int) for x in starts_hint
        ):
            raise ValueError("Tick-array start indexes must match the supplied PDA list")
    else:
        starts_hint = None

    mint_accounts = []
    for address in mint_addresses:
        mint_account = account_from_snapshot(snapshot, address)
        mint_accounts.append(decode_classic_spl_mint_account(mint_account))

    pool = decode_whirlpool_account(_decode_account_data(pool_account))
    if validate_pdas or validate_vaults:
        _validate_whirlpool_pda(pool_address, pool)
    if validate_pdas and oracle_address is not None:
        _validate_orca_oracle_pda(oracle_address, pool_address)
    vault_a_address = _address_from_key_b64(pool["token_vault_a_bytes_b64"])
    vault_b_address = _address_from_key_b64(pool["token_vault_b_bytes_b64"])
    if vault_a_address == vault_b_address or vault_a_address in addresses or vault_b_address in addresses:
        raise ValueError("Whirlpool vault addresses must be distinct from other snapshot accounts")
    vault_a = vault_b = None
    if validate_vaults:
        raw_vault_a = account_from_snapshot(snapshot, vault_a_address)
        raw_vault_b = account_from_snapshot(snapshot, vault_b_address)
        vault_a = decode_classic_spl_token_account(raw_vault_a)
        vault_b = decode_classic_spl_token_account(raw_vault_b)
        if vault_a["mint_bytes_b64"] != pool["token_mint_a_bytes_b64"]:
            raise ValueError("Vault A mint does not match Whirlpool token mint A")
        if vault_b["mint_bytes_b64"] != pool["token_mint_b_bytes_b64"]:
            raise ValueError("Vault B mint does not match Whirlpool token mint B")
        expected_authority = _key_from_address_bytes(pool_address)
        if vault_a["token_owner_bytes_b64"] != expected_authority:
            raise ValueError("Vault A token authority does not match Whirlpool PDA")
        if vault_b["token_owner_bytes_b64"] != expected_authority:
            raise ValueError("Vault B token authority does not match Whirlpool PDA")
    if mint_addresses:
        expected_mints = (
            pool["token_mint_a_bytes_b64"],
            pool["token_mint_b_bytes_b64"],
        )
        supplied_mints = tuple(_key_from_address_bytes(x) for x in mint_addresses)
        if supplied_mints != expected_mints:
            raise ValueError("Supplied mint addresses do not match Whirlpool token mint order")
    tick_arrays = []
    tick_spacing = pool["tick_spacing"]
    if tick_spacing < 1:
        raise ValueError("Whirlpool tick spacing is invalid")
    ticks_per_array = TICKS_PER_ARRAY * tick_spacing
    current_start = (pool["tick_current_index"] // ticks_per_array) * ticks_per_array
    if starts_hint is not None:
        if len(set(starts_hint)) != len(starts_hint) or any(
            start % ticks_per_array != 0 for start in starts_hint
        ):
            raise ValueError("Tick-array start indexes are duplicated or misaligned")
        if current_start not in starts_hint:
            raise ValueError("Supplied tick arrays do not include the current tick array")
    for index, (address, entry) in enumerate(zip(tick_addresses, tick_entries)):
        if entry.get("exists") is False and entry.get("account") is None:
            if starts_hint is None:
                raise ValueError("Missing tick arrays require their exact derived start indexes")
            start_tick_index = starts_hint[index]
            if validate_pdas:
                _validate_orca_tick_array_pda(
                    address, pool_address, start_tick_index,
                )
            if start_tick_index == current_start:
                raise ValueError("Current Whirlpool tick array does not exist")
            ticks = [{
                "index": tick_index, "initialized": False, "liquidity_net": 0,
                "liquidity_gross": 0, "fee_growth_outside_a": 0,
                "fee_growth_outside_b": 0, "reward_growths_outside": [0, 0, 0],
            } for tick_index in range(TICKS_PER_ARRAY)]
            tick_arrays.append({
                "start_tick_index": start_tick_index, "ticks": ticks,
                "whirlpool_bytes_b64": _key_from_address_bytes(pool_address),
                "account_exists": False,
            })
            continue
        if entry.get("exists") is not True or not isinstance(entry.get("account"), dict):
            raise ValueError("Tick-array snapshot entry is malformed")
        account = entry["account"]
        if account.get("owner") != ORCA_WHIRLPOOL_PROGRAM_ID:
            raise ValueError("Orca account owner program mismatch")
        decoded = decode_fixed_tick_array_account(_decode_account_data(account))
        if decoded["whirlpool_bytes_b64"] != _key_from_address_bytes(pool_address):
            raise ValueError("Tick array references a different Whirlpool pool")
        if starts_hint is not None and decoded["start_tick_index"] != starts_hint[index]:
            raise ValueError("Tick-array PDA account has an unexpected start index")
        if validate_pdas:
            _validate_orca_tick_array_pda(
                address, pool_address, decoded["start_tick_index"],
            )
        decoded["account_exists"] = True
        tick_arrays.append(decoded)

    if len({x["start_tick_index"] for x in tick_arrays}) != len(tick_arrays):
        raise ValueError("Duplicate Orca tick-array start indexes")
    if any(x["start_tick_index"] % ticks_per_array != 0 for x in tick_arrays):
        raise ValueError("Tick-array start index is not aligned to pool tick spacing")
    if not any(
        x["start_tick_index"] == current_start and x["account_exists"]
        for x in tick_arrays
    ):
        raise ValueError("Supplied tick arrays do not include an initialized current tick array")
    # The official core sorts the sequence and treats absent adjacent arrays as empty.
    tick_arrays.sort(key=lambda item: item["start_tick_index"])
    for previous, following in zip(tick_arrays, tick_arrays[1:]):
        if following["start_tick_index"] - previous["start_tick_index"] != ticks_per_array:
            raise ValueError("Supplied Orca tick arrays are not contiguous")

    oracle = None
    if oracle_account is not None:
        oracle = decode_oracle_account(_decode_account_data(oracle_account))
        if oracle["whirlpool_bytes_b64"] != _key_from_address_bytes(pool_address):
            raise ValueError("Oracle references a different Whirlpool pool")
    if pool["adaptive_fee_enabled"] and oracle is None:
        raise ValueError("Adaptive-fee Whirlpool requires its Oracle account")

    return {
        "status": "ORCA_ACCOUNTS_DECODED_NOT_QUOTED",
        "protocol": "orca_whirlpool",
        "pool_address": pool_address,
        "context_slot": snapshot["context_slot"],
        "pool": pool,
        "tick_arrays": tick_arrays,
        "oracle": oracle,
        "mint_a": mint_accounts[0] if mint_accounts else None,
        "mint_b": mint_accounts[1] if mint_accounts else None,
        "vault_a": vault_a,
        "vault_b": vault_b,
        "quote_eligible": False,
        "quote_block_reason": "Official Orca core quote bridge is not integrated",
        "simulation_only": True,
        "transactions_sent": False,
    }


def _is_ed25519_curve_point(compressed: bytes) -> bool:
    """Match Solana's compressed-Edwards-Y on-curve check."""
    if len(compressed) != 32:
        return False
    p = (1 << 255) - 19
    encoded = int.from_bytes(compressed, "little")
    sign = encoded >> 255
    y = encoded & ((1 << 255) - 1)
    if y >= p:
        return False
    d = (-121665 * pow(121666, p - 2, p)) % p
    y2 = (y * y) % p
    u = (y2 - 1) % p
    v = (d * y2 + 1) % p
    x2 = (u * pow(v, p - 2, p)) % p
    x = pow(x2, (p + 3) // 8, p)
    if (x * x) % p != x2:
        sqrt_m1 = pow(2, (p - 1) // 4, p)
        x = (x * sqrt_m1) % p
    if (x * x) % p != x2:
        return False
    if x == 0 and sign:
        return False
    return True


def _create_program_address(seeds: tuple[bytes, ...], program_id: bytes) -> bytes:
    if len(seeds) > 16 or any(len(seed) > 32 for seed in seeds):
        raise ValueError("PDA seeds exceed Solana limits")
    digest = __import__("hashlib").sha256(
        b"".join(seeds) + program_id + b"ProgramDerivedAddress"
    ).digest()
    if _is_ed25519_curve_point(digest):
        raise ValueError("Derived PDA candidate lies on the ed25519 curve")
    return digest



def _find_orca_pda(seeds: tuple[bytes, ...]) -> bytes:
    """Derive the canonical Orca PDA using Solana's descending bump search."""
    program_id = _base58_decode_32(ORCA_WHIRLPOOL_PROGRAM_ID)
    for bump in range(255, -1, -1):
        try:
            return _create_program_address(seeds + (bytes((bump,)),), program_id)
        except ValueError:
            continue
    raise ValueError("Unable to derive canonical Orca PDA")


def _validate_orca_tick_array_pda(
    address: str, pool_address: str, start_tick_index: int,
) -> None:
    expected = _find_orca_pda((
        b"tick_array",
        _base58_decode_32(pool_address),
        str(start_tick_index).encode("utf-8"),
    ))
    if _base58_decode_32(address) != expected:
        raise ValueError("Tick-array address does not match its canonical PDA")


def _validate_orca_oracle_pda(address: str, pool_address: str) -> None:
    expected = _find_orca_pda((
        b"oracle",
        _base58_decode_32(pool_address),
    ))
    if _base58_decode_32(address) != expected:
        raise ValueError("Oracle address does not match its canonical PDA")

def _validate_whirlpool_pda(pool_address: str, pool: dict[str, Any]) -> None:
    """Verify the pool address from Orca's documented Whirlpool seeds and bump."""
    config = base64.b64decode(pool["whirlpools_config_bytes_b64"], validate=True)
    mint_a = base64.b64decode(pool["token_mint_a_bytes_b64"], validate=True)
    mint_b = base64.b64decode(pool["token_mint_b_bytes_b64"], validate=True)
    fee_tier_seed = int(pool["fee_tier_index_seed"]).to_bytes(2, "little")
    if any(len(key) != 32 for key in (config, mint_a, mint_b)):
        raise ValueError("Whirlpool PDA seed contains an invalid public key")
    program_id = _base58_decode_32(ORCA_WHIRLPOOL_PROGRAM_ID)
    expected = _create_program_address(
        (b"whirlpool", config, mint_a, mint_b, fee_tier_seed,
         bytes((pool["whirlpool_bump"],))),
        program_id,
    )
    actual = _base58_decode_32(pool_address)
    if actual != expected:
        raise ValueError("Whirlpool address does not match its canonical PDA seeds and bump")


def _address_from_key_b64(value: str) -> str:
    """Convert a base64-encoded 32-byte public key to a base58 address."""
    try:
        raw = base64.b64decode(value, validate=True)
    except Exception:
        raise ValueError("Invalid base64 public key in Whirlpool account") from None
    if len(raw) != 32:
        raise ValueError("Whirlpool public key must contain exactly 32 bytes")
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = alphabet[remainder] + encoded
    leading_zeroes = len(raw) - len(raw.lstrip(b"\x00"))
    return "1" * leading_zeroes + (encoded or ("" if leading_zeroes else "1"))


def _base58_decode_32(address: str) -> bytes:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    if not isinstance(address, str) or not address:
        raise ValueError("Solana address is required")
    number = 0
    for char in address:
        try:
            digit = alphabet.index(char)
        except ValueError:
            raise ValueError("Invalid base58 Solana address") from None
        number = number * 58 + digit
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    leading = len(address) - len(address.lstrip("1"))
    raw = b"\x00" * leading + raw
    if len(raw) != 32:
        raise ValueError("Solana address must decode to exactly 32 bytes")
    return raw


def _key_from_address_bytes(address: str) -> str:
    """Convert a base58 Solana address to canonical base64 without dependencies."""
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = 0
    if not isinstance(address, str) or not address:
        raise ValueError("Solana address is required")
    for char in address:
        try:
            digit = alphabet.index(char)
        except ValueError:
            raise ValueError("Invalid base58 Solana address") from None
        number = number * 58 + digit
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    leading = len(address) - len(address.lstrip("1"))
    raw = b"\x00" * leading + raw
    if len(raw) != 32:
        raise ValueError("Solana address must decode to exactly 32 bytes")
    return base64.b64encode(raw).decode("ascii")
