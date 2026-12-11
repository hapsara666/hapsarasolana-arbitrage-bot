"""Read-only live Orca Whirlpool snapshot acquisition.

The pool is read once to discover its current tick geometry. A second,
coherent getMultipleAccounts snapshot then fetches the pool, nearby fixed tick
arrays, optional adaptive-fee Oracle, classic SPL mints, and vaults together.
The decoder re-validates every cross-account relationship and rejects stale
or inconsistent layouts. No transaction APIs are imported or used.
"""
from __future__ import annotations

from typing import Any

from solana_account_snapshot import fetch_account_snapshot, account_from_snapshot
from orca_whirlpool_snapshot import (
    ORCA_WHIRLPOOL_PROGRAM_ID,
    _base58_decode_32,
    _address_from_key_b64,
    _decode_account_data,
    _create_program_address,
    decode_whirlpool_account,
    decode_orca_snapshot,
)

MIN_TICK_INDEX = -443_636
MAX_TICK_INDEX = 443_636
TICKS_PER_ARRAY = 88


def _base58_encode_32(raw: bytes) -> str:
    if not isinstance(raw, bytes) or len(raw) != 32:
        raise ValueError("PDA public key must contain exactly 32 bytes")
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = alphabet[remainder] + encoded
    leading = len(raw) - len(raw.lstrip(bytes((0,))))
    return "1" * leading + encoded


def _find_program_address(seeds: tuple[bytes, ...], program_id: bytes) -> str:
    for bump in range(255, -1, -1):
        try:
            address = _create_program_address(seeds + (bytes((bump,)),), program_id)
        except ValueError:
            continue
        return _base58_encode_32(address)
    raise ValueError("Unable to derive a canonical Orca PDA")


def derive_orca_oracle_address(pool_address: str) -> str:
    return _find_program_address(
        (b"oracle", _base58_decode_32(pool_address)),
        _base58_decode_32(ORCA_WHIRLPOOL_PROGRAM_ID),
    )


def _orca_tick_array_start_indexes(
    tick_current_index: int, tick_spacing: int, array_count: int,
) -> list[int]:
    if isinstance(tick_current_index, bool) or not isinstance(tick_current_index, int):
        raise ValueError("tick_current_index must be an integer")
    if isinstance(tick_spacing, bool) or not isinstance(tick_spacing, int) or not 1 <= tick_spacing <= 65535:
        raise ValueError("tick_spacing must be a positive u16")
    if isinstance(array_count, bool) or not isinstance(array_count, int) or not 1 <= array_count <= 6:
        raise ValueError("array_count must be between one and six")
    if not MIN_TICK_INDEX <= tick_current_index <= MAX_TICK_INDEX:
        raise ValueError("tick_current_index is outside Orca's supported tick range")
    width = TICKS_PER_ARRAY * tick_spacing
    current_start = (tick_current_index // width) * width
    # Rust's i32 remainder keeps the dividend sign; Python's % does not.
    # Match Orca's MIN_TICK_INDEX - (MIN_TICK_INDEX % width + width).
    min_start = MIN_TICK_INDEX + (abs(MIN_TICK_INDEX) % width) - width
    max_start = (MAX_TICK_INDEX // width) * width
    if array_count == 1:
        return [current_start]
    left_count = (array_count - 1) // 2
    first = current_start - left_count * width
    first = max(min_start, min(first, max_start - (array_count - 1) * width))
    return [first + i * width for i in range(array_count)]


def derive_orca_tick_array_addresses(
    pool_address: str,
    tick_current_index: int,
    tick_spacing: int,
    *,
    array_count: int = 6,
) -> list[str]:
    """Derive a contiguous window of fixed tick-array PDAs around current tick."""
    pool_key = _base58_decode_32(pool_address)
    program_id = _base58_decode_32(ORCA_WHIRLPOOL_PROGRAM_ID)
    starts = _orca_tick_array_start_indexes(tick_current_index, tick_spacing, array_count)
    addresses = [
        _find_program_address(
            (b"tick_array", pool_key, str(start).encode("utf-8")), program_id,
        )
        for start in starts
    ]
    if len(set(addresses)) != len(addresses):
        raise ValueError("Derived duplicate Orca tick-array addresses")
    return addresses


def fetch_orca_whirlpool_snapshot(
    pool_address: str,
    expected_mints: tuple[str, str] | None = None,
    *,
    rpc_url: str | None = None,
    commitment: str = "confirmed",
    timeout: float = 15.0,
    tick_array_count: int = 6,
) -> dict[str, Any]:
    """Fetch and validate one complete same-slot classic-SPL Whirlpool snapshot."""
    _base58_decode_32(pool_address)
    if expected_mints is not None:
        if (not isinstance(expected_mints, tuple) or len(expected_mints) != 2
                or any(not isinstance(mint, str) or not mint for mint in expected_mints)):
            raise ValueError("expected_mints must be a pair of exact mint addresses")
    initial = fetch_account_snapshot(
        [pool_address], rpc_url=rpc_url, commitment=commitment, timeout=timeout,
    )
    pool_account = account_from_snapshot(initial, pool_address)
    if pool_account.get("owner") != ORCA_WHIRLPOOL_PROGRAM_ID:
        raise ValueError("Pool account is not owned by the canonical Orca Whirlpool program")
    pool = decode_whirlpool_account(_decode_account_data(pool_account))
    mint_a = _address_from_key_b64(pool["token_mint_a_bytes_b64"])
    mint_b = _address_from_key_b64(pool["token_mint_b_bytes_b64"])
    if expected_mints is not None and set(expected_mints) != {mint_a, mint_b}:
        raise ValueError("Orca pool token mints do not match the discovered pool pair")
    tick_array_starts = _orca_tick_array_start_indexes(
        pool["tick_current_index"], pool["tick_spacing"], tick_array_count,
    )
    tick_arrays = derive_orca_tick_array_addresses(
        pool_address, pool["tick_current_index"], pool["tick_spacing"],
        array_count=tick_array_count,
    )
    oracle_address = (
        derive_orca_oracle_address(pool_address) if pool["adaptive_fee_enabled"] else None
    )
    vault_a = _address_from_key_b64(pool["token_vault_a_bytes_b64"])
    vault_b = _address_from_key_b64(pool["token_vault_b_bytes_b64"])
    addresses = [pool_address, *tick_arrays]
    if oracle_address:
        addresses.append(oracle_address)
    addresses.extend((mint_a, mint_b, vault_a, vault_b))
    if len(set(addresses)) != len(addresses):
        raise ValueError("Derived Orca snapshot contains duplicate account addresses")
    coherent = fetch_account_snapshot(
        addresses, rpc_url=rpc_url, commitment=commitment, timeout=timeout,
    )
    decoded = decode_orca_snapshot(
        coherent,
        pool_address=pool_address,
        tick_array_addresses=tick_arrays,
        oracle_address=oracle_address,
        mint_a_address=mint_a,
        mint_b_address=mint_b,
        validate_vaults=True,
        tick_array_start_indexes=tick_array_starts,
        validate_pdas=True,
    )
    decoded["status"] = "ORCA_SAME_SLOT_SNAPSHOT_VALIDATED"
    decoded["snapshot_account_count"] = len(addresses)
    decoded["snapshot_commitment"] = commitment
    decoded["snapshot_fetches"] = 2
    decoded["simulation_only"] = True
    decoded["transactions_sent"] = False
    return decoded
