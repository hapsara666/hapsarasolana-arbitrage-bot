"""Generic, read-only decoder for Solana getTransaction JSON responses.

This extracts transaction metadata and account/mint candidates. It does NOT
interpret venue-specific instruction layouts or prove which account is a pool.
"""
from __future__ import annotations
from typing import Any


def _pubkey(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return str(value.get("pubkey") or value.get("address") or "")
    return ""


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
    keys = message.get("accountKeys") or []
    account_keys = list(dict.fromkeys(k for k in (_pubkey(x) for x in keys) if k))
    # Versioned transactions may expose loaded addresses separately.
    loaded = meta.get("loadedAddresses") or {}
    for group in ("writable", "readonly"):
        for key in loaded.get(group) or []:
            if key and key not in account_keys:
                account_keys.append(key)
    instructions = message.get("instructions") or []
    inner = meta.get("innerInstructions") or []
    program_ids = set()
    for ix in instructions:
        pid = ix.get("programId")
        if pid:
            program_ids.add(pid)
        elif isinstance(ix.get("programIdIndex"), int):
            idx = ix["programIdIndex"]
            if 0 <= idx < len(account_keys):
                program_ids.add(account_keys[idx])
    token_mints = set()
    for group in ("preTokenBalances", "postTokenBalances"):
        for item in meta.get(group) or []:
            mint = item.get("mint")
            if mint:
                token_mints.add(mint)
    logs = meta.get("logMessages") or []
    return {
        "signature": tx.get("transaction", {}).get("signatures", [None])[0],
        "slot": tx.get("slot"),
        "block_time": tx.get("blockTime"),
        "account_keys": account_keys,
        "program_ids": sorted(program_ids),
        "token_mints": sorted(token_mints),
        "instruction_count": len(instructions),
        "inner_instruction_count": sum(len(x.get("instructions") or []) for x in inner),
        "logs": logs,
        "meta_err": meta.get("err"),
        "decoder_scope": "generic account/mint extraction; venue-specific pool layout not decoded",
    }
