"""Read-only Solana getMultipleAccounts snapshots.

All requested accounts are returned with one RPC context slot. The endpoint
must be supplied at runtime; it is never logged or persisted.
"""
from __future__ import annotations

import json
import math
import os
from urllib.request import Request, urlopen
from typing import Any

MAX_ACCOUNTS = 100
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


def fetch_current_slot(
    rpc_url: str | None = None,
    commitment: str = "confirmed",
    timeout: float = 15.0,
) -> int:
    """Read the current cluster slot without exposing the RPC endpoint."""
    endpoint = rpc_url or os.environ.get("SOLANA_RPC_URL")
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        raise ValueError("Set SOLANA_RPC_URL to an HTTPS Solana RPC endpoint")
    if commitment not in {"confirmed", "finalized"}:
        raise ValueError("commitment must be confirmed or finalized")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("timeout must be a finite positive number")
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "getSlot",
        "params": [{"commitment": commitment}],
    }
    request = Request(endpoint, data=json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(1024 * 1024 + 1)
    except Exception as exc:
        raise RuntimeError(f"Solana RPC getSlot failed ({type(exc).__name__})") from None
    if len(raw) > 1024 * 1024:
        raise ValueError("Solana RPC getSlot response exceeded the safety limit")
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("Solana RPC getSlot returned invalid JSON") from None
    if not isinstance(body, dict) or body.get("error") is not None:
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        raise RuntimeError(f"Solana RPC getSlot returned an error (code={code})")
    slot = body.get("result")
    if not isinstance(slot, int) or isinstance(slot, bool) or slot < 1:
        raise ValueError("Solana RPC getSlot returned an invalid slot")
    return slot


def fetch_account_snapshot(
    addresses: list[str],
    rpc_url: str | None = None,
    commitment: str = "confirmed",
    timeout: float = 15.0,
) -> dict[str, Any]:
    endpoint = rpc_url or os.environ.get("SOLANA_RPC_URL")
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        raise ValueError("Set SOLANA_RPC_URL to an HTTPS Solana RPC endpoint")
    if not isinstance(addresses, list) or not 1 <= len(addresses) <= MAX_ACCOUNTS:
        raise ValueError("addresses must contain between 1 and 100 account addresses")
    if any(not isinstance(a, str) or not a.strip() for a in addresses):
        raise ValueError("Every account address must be a non-empty string")
    if len(set(addresses)) != len(addresses):
        raise ValueError("Duplicate account addresses are not allowed")
    if commitment not in {"confirmed", "finalized"}:
        raise ValueError("commitment must be confirmed or finalized")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("timeout must be a finite positive number")

    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
        "params": [addresses, {"encoding": "base64", "commitment": commitment}],
    }
    request = Request(endpoint, data=json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except Exception as exc:
        raise RuntimeError(f"Solana RPC request failed ({type(exc).__name__})") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Solana RPC response exceeded the 8 MiB safety limit")
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("Solana RPC returned invalid JSON") from None
    if not isinstance(body, dict):
        raise ValueError("Solana RPC response must be an object")
    if body.get("error") is not None:
        error = body["error"]
        code = error.get("code") if isinstance(error, dict) else None
        raise RuntimeError(f"Solana RPC returned an error (code={code})")

    result = body.get("result")
    context = result.get("context") if isinstance(result, dict) else None
    slot = context.get("slot") if isinstance(context, dict) else None
    values = result.get("value") if isinstance(result, dict) else None
    if not isinstance(slot, int) or isinstance(slot, bool) or slot < 1:
        raise ValueError("Solana RPC response is missing a valid context slot")
    if not isinstance(values, list) or len(values) != len(addresses):
        raise ValueError("Solana RPC account count does not match the request")

    accounts = []
    for address, account in zip(addresses, values):
        if account is None:
            accounts.append({"address": address, "exists": False, "account": None})
            continue
        if not isinstance(account, dict):
            raise ValueError("Solana RPC returned an invalid account entry")
        data = account.get("data")
        if not isinstance(data, list) or len(data) < 2 or data[1] != "base64":
            raise ValueError("Account data is not returned in base64 encoding")
        if not isinstance(data[0], str) or not isinstance(account.get("owner"), str):
            raise ValueError("Account data or owner is missing")
        accounts.append({"address": address, "exists": True, "account": account})

    return {"context_slot": slot, "commitment": commitment, "encoding": "base64",
            "accounts": accounts, "read_only": True, "transactions_sent": False}


def account_from_snapshot(snapshot: dict[str, Any], address: str) -> dict[str, Any]:
    """Return one exact account from a snapshot; never substitute a missing account."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("context_slot"), int):
        raise ValueError("A valid account snapshot is required")
    entries = snapshot.get("accounts")
    if not isinstance(entries, list):
        raise ValueError("Snapshot accounts are missing")
    matches = [entry for entry in entries
               if isinstance(entry, dict) and entry.get("address") == address]
    if len(matches) != 1:
        raise ValueError("Account address is missing or ambiguous in this snapshot")
    entry = matches[0]
    if entry.get("exists") is not True or not isinstance(entry.get("account"), dict):
        raise ValueError("Requested account does not exist in this snapshot")
    return entry["account"]
