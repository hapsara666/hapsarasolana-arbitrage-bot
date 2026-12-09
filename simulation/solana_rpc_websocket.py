"""Read-only Solana RPC WebSocket event watcher.

This watches transaction logs mentioning selected DEX programs. It reports candidate
transactions only; it does NOT decode pool accounts, verify TVL/age, quote swaps,
connect a wallet, or send transactions.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from typing import Any

# Import the optional runtime dependency only when opening the live connection.
# Unit tests for parsing/filtering can run without installing websockets.


# Mainnet program IDs. These are watch targets, not proof that a log creates a pool.
DEFAULT_PROGRAMS = {
    # Raydium pool and launch protocols
    "Raydium AMM v4": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
    "Raydium CPMM (standard AMM)": "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C",
    "Raydium CLMM": "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK",
    "Raydium Stable AMM": "5quBtoiQqxF9Jv6KYKctB59NT3gtJD2Y65kdnB1Uev3h",
    "Raydium LaunchLab": "LanMV9sAd7wArD4vJFi2qDdfnVhFxYSUg6eADduJ3uj",
    # Orca
    "Orca Whirlpools": "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc",
    "Orca legacy Token Swap": "9W959DqEETiGZocYWCQPaJ6sBmUzgfxXfqGeTEdp3aQP",
    # Meteora pool and launch protocols
    "Meteora DLMM": "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo",
    "Meteora DBC": "dbcij3LWUppWqq96dh6gJWwBifmcGfLSB5D4DuSMaqN",
    "Meteora DAMM v2": "Eo7WjKq67rjJQSZxS6z3YkapzY3eMj6Xy8X5EQVn5UaB",
    # Other established Solana liquidity venues and launch pools
    "Pump.fun bonding curve": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",
    "PumpSwap AMM": "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA",
    "Phoenix": "PhoeNiXZ8ByJGLkxNfZRnkUfjvmuYqLR89jjFHGqdXY",
    "OpenBook v2": "opnb2LAfJYbRMAHHvqjCwQxanZn7ReEHp1k81EohpZb",
    "Lifinity v1": "EewxydAPCCVuNEyrVN68PuSYdQ7wKn27V9Gjeoi8dy3S",
    "Lifinity v2": "2wT8Yq49kHgDzXuPxZSaeLaH1qbmGXtEyPy64bL7aD3c",
}

POOL_EVENT_HINTS = (
    "initialize_pool",
    "initializepool",
    "create_pool",
    "createpool",
    "initialize_lb_pair",
    "initializelbpair",
    "initialize whirlpool",
)


def is_pool_creation_candidate(logs: list[str]) -> bool:
    """Heuristic only: program log text can change and may be ambiguous."""
    combined = " ".join(str(line) for line in logs).lower().replace("-", "_")
    return any(hint in combined for hint in POOL_EVENT_HINTS)


def selected_programs(raw: str | None = None) -> dict[str, str]:
    """Return defaults, or parse comma-separated NAME=PROGRAM_ID overrides."""
    if not raw:
        return dict(DEFAULT_PROGRAMS)
    selected: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError("Each --programs item must use NAME=PROGRAM_ID")
        name, program_id = item.split("=", 1)
        name, program_id = name.strip(), program_id.strip()
        if not name or not program_id:
            raise ValueError("Program name and ID cannot be empty")
        selected[name] = program_id
    if not selected:
        raise ValueError("At least one program must be configured")
    return selected


def handle_notification(message: dict[str, Any], program_name: str,
                        show_all: bool = False) -> dict[str, Any] | None:
    """Extract a transaction notice; return None for non-candidate logs."""
    params = message.get("params") or {}
    result = params.get("result") or {}
    value = result.get("value") or {}
    signature = value.get("signature")
    logs = value.get("logs") or []
    if not signature:
        return None
    candidate = is_pool_creation_candidate(logs)
    if not (show_all or candidate):
        return None
    return {
        "program": program_name,
        "signature": signature,
        "slot": result.get("context", {}).get("slot"),
        "candidate_pool_creation": candidate,
        "logs": logs,
    }


async def watch_programs(ws_url: str, programs: dict[str, str],
                         show_all: bool = False) -> None:
    """Subscribe to all selected programs over one WebSocket connection."""
    try:
        import websockets
    except ImportError as exc:
        raise SystemExit(
            "Missing dependency. Install with: "
            "python3 -m pip install -r requirements-websocket.txt"
        ) from exc

    while True:
        try:
            async with websockets.connect(
                ws_url, ping_interval=20, ping_timeout=20, close_timeout=10,
                max_size=2**20,
            ) as ws:
                subscription_names: dict[int, str] = {}
                for request_id, (program_name, program_id) in enumerate(programs.items(), start=1):
                    request = {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "logsSubscribe",
                        "params": [
                            {"mentions": [program_id]},
                            {"commitment": "processed"},
                        ],
                    }
                    await ws.send(json.dumps(request))
                    ack = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                    if "error" in ack:
                        print(f"SUBSCRIPTION ERROR {program_name}: {ack['error']}")
                        continue
                    subscription_id = ack.get("result")
                    if isinstance(subscription_id, int):
                        subscription_names[subscription_id] = program_name
                        print(f"SUBSCRIBED {program_name} | subscription={subscription_id}")
                if not subscription_names:
                    raise RuntimeError("No program subscriptions were accepted")
                print(
                    f"Active subscriptions: {len(subscription_names)}/{len(programs)} "
                    "| one WebSocket connection"
                )
                seen: set[str] = set()
                while True:
                    message = json.loads(await ws.recv())
                    params = message.get("params") or {}
                    subscription_id = params.get("subscription")
                    program_name = subscription_names.get(subscription_id)
                    if program_name is None:
                        continue
                    notice = handle_notification(message, program_name, show_all)
                    if notice is None:
                        continue
                    signature = notice["signature"]
                    if signature in seen:
                        continue
                    seen.add(signature)
                    # Bound memory for a long-running Android process.
                    if len(seen) > 5000:
                        seen.clear()
                    label = "POOL-CREATION CANDIDATE" if notice["candidate_pool_creation"] else "PROGRAM LOG"
                    print(
                        f"{label} | {program_name} | slot={notice['slot']} | "
                        f"signature={signature}"
                    )
                    if notice["candidate_pool_creation"]:
                        print("  Explorer: https://solscan.io/tx/" + signature)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"WS ERROR: {exc}; reconnecting all subscriptions in 5s")
            await asyncio.sleep(5)


async def run(programs: dict[str, str], show_all: bool) -> None:
    ws_url = os.environ.get("SOLANA_WS_URL", "").strip()
    if not ws_url.startswith("wss://"):
        raise SystemExit(
            "Set SOLANA_WS_URL to your provider's wss:// endpoint. "
            "Do not paste an API key into source code or commit it to GitHub."
        )
    print("SOLANA RPC WEBSOCKET WATCHER")
    print("READ_ONLY=True | SIMULATION_ONLY=True | TRANSACTIONS_SENT=False")
    print("Event-driven subscriptions; this is not a 10-second polling loop.")
    print("Candidate logs require later transaction decoding and TVL/age verification.")
    await watch_programs(ws_url, programs, show_all)


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Solana DEX log WebSocket watcher")
    parser.add_argument(
        "--programs",
        help="Optional comma-separated NAME=PROGRAM_ID overrides; defaults cover multiple Raydium, Orca, Meteora and other Solana DEX programs",
    )
    parser.add_argument(
        "--all-events",
        action="store_true",
        help="Print all logs from watched programs, not only pool-creation keyword candidates",
    )
    args = parser.parse_args()
    try:
        programs = selected_programs(args.programs)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        asyncio.run(run(programs, args.all_events))
    except KeyboardInterrupt:
        print("\nStopped. No transactions were sent.")


if __name__ == "__main__":
    main()
