"""Strict validation for coherent read-only protocol account snapshots.

This is a transport/validation layer only. It does not decode Orca or Meteora
accounts and deliberately does not calculate quotes. Protocol adapters must
supply every required account from one getMultipleAccounts context response.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

SIMULATION_ONLY = True
TRANSACTIONS_SENT = False


@dataclass(frozen=True)
class ReadOnlyAccount:
    address: str
    owner: str
    context_slot: int
    data: bytes


@dataclass(frozen=True)
class ProtocolSnapshot:
    protocol: str
    pool_address: str
    context_slot: int
    accounts: tuple[ReadOnlyAccount, ...]


def validate_protocol_snapshot(
    snapshot: ProtocolSnapshot,
    *,
    expected_protocol: str,
    expected_pool_address: str,
    required_accounts: Sequence[str],
    expected_owners: Mapping[str, str],
    current_slot: int,
    max_slot_lag: int = 50,
) -> None:
    """Reject missing, duplicate, empty, wrong-owner, or incoherent account data.

    Every account must carry the exact same RPC context slot. The caller must
    obtain these account records from a single context-bearing RPC response;
    assigning a shared slot to independently fetched accounts is not valid.
    """
    if not isinstance(snapshot, ProtocolSnapshot):
        raise ValueError("snapshot must be a ProtocolSnapshot")
    if snapshot.protocol != expected_protocol or not snapshot.protocol:
        raise ValueError("Protocol identity mismatch")
    if snapshot.pool_address != expected_pool_address or not snapshot.pool_address:
        raise ValueError("Pool address mismatch")
    if not isinstance(snapshot.context_slot, int) or isinstance(snapshot.context_slot, bool) or snapshot.context_slot < 1:
        raise ValueError("Snapshot context slot must be a positive integer")
    if not isinstance(current_slot, int) or isinstance(current_slot, bool) or current_slot < 1:
        raise ValueError("current_slot must be a positive integer")
    if not isinstance(max_slot_lag, int) or isinstance(max_slot_lag, bool) or max_slot_lag < 0:
        raise ValueError("max_slot_lag must be a non-negative integer")
    if snapshot.context_slot > current_slot:
        raise ValueError("Snapshot context slot is ahead of current slot")
    if current_slot - snapshot.context_slot > max_slot_lag:
        raise ValueError("Protocol snapshot is stale")

    required = tuple(required_accounts)
    if not required or any(not isinstance(a, str) or not a for a in required):
        raise ValueError("Required account address list is empty or invalid")
    if len(set(required)) != len(required):
        raise ValueError("Required account address list contains duplicates")

    by_address: dict[str, ReadOnlyAccount] = {}
    for account in snapshot.accounts:
        if not isinstance(account, ReadOnlyAccount):
            raise ValueError("Snapshot contains an invalid account record")
        if not account.address or account.address in by_address:
            raise ValueError("Snapshot account addresses are missing or duplicated")
        if not account.owner or not isinstance(account.data, bytes) or not account.data:
            raise ValueError(f"Account {account.address} has missing owner or data")
        if account.context_slot != snapshot.context_slot:
            raise ValueError("Accounts do not share one RPC context slot")
        by_address[account.address] = account

    missing = set(required) - set(by_address)
    if missing:
        raise ValueError("Protocol snapshot is missing required accounts")
    for address in required:
        expected_owner = expected_owners.get(address)
        if not expected_owner:
            raise ValueError(f"Expected owner is not configured for {address}")
        if by_address[address].owner != expected_owner:
            raise ValueError(f"Unexpected account owner for {address}")

    if snapshot.pool_address not in by_address:
        raise ValueError("Pool state account is missing from protocol snapshot")
