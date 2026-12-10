"""Read-only Solana RPC WebSocket event watcher. Candidate logs are heuristic only."""
from __future__ import annotations
import argparse, asyncio, json, os
from typing import Any

DEFAULT_PROGRAMS = {
    "Raydium AMM v4":"675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
    "Raydium CPMM":"CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C",
    "Raydium CLMM":"CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK",
    "Raydium Stable AMM":"5quBtoiQqxF9Jv6KYKctB59NT3gtJD2Y65kdnB1Uev3h",
    "Raydium LaunchLab":"LanMV9sAd7wArD4vJFi2qDdfnVhFxYSUg6eADduJ3uj",
    "Orca Whirlpools":"whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc",
    "Orca legacy Token Swap":"9W959DqEETiGZocYWCQPaJ6sBmUzgfxXfqGeTEdp3aQP",
    "Meteora DLMM":"LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo",
    "Meteora DBC":"dbcij3LWUppWqq96dh6gJWwBifmcGfLSB5D4DuSMaqN",
    "Meteora DAMM v2":"Eo7WjKq67rjJQSZxS6z3YkapzY3eMj6Xy8X5EQVn5UaB",
    "Pump.fun bonding curve":"6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",
    "PumpSwap AMM":"pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA",
    "Phoenix":"PhoeNiXZ8ByJGLkxNfZRnkUfjvmuYqLR89jjFHGqdXY",
    "OpenBook v2":"opnb2LAfJYbRMAHHvqjCwQxanZn7ReEHp1k81EohpZb",
    "Lifinity v1":"EewxydAPCCVuNEyrVN68PuSYdQ7wKn27V9Gjeoi8dy3S",
    "Lifinity v2":"2wT8Yq49kHgDzXuPxZSaeLaH1qbmGXtEyPy64bL7aD3c",
}
POOL_EVENT_HINTS=("initialize_pool","initializepool","create_pool","createpool","initialize_lb_pair","initializelbpair","initialize whirlpool","initialize_virtual_pool_with_spl_token","initializevirtualpoolwithspltoken","initialize_virtual_pool_with_token2022","initializevirtualpoolwithtoken2022","initialize_virtual_pool_with_token2022_transfer_hook","initializevirtualpoolwithtoken2022transferhook")

def is_pool_creation_candidate(logs):
    combined=" ".join(str(x) for x in logs).lower().replace("-","_")
    return any(h in combined for h in POOL_EVENT_HINTS)

def selected_programs(raw=None):
    if not raw: return dict(DEFAULT_PROGRAMS)
    result={}
    for item in raw.split(","):
        item=item.strip()
        if not item: continue
        if "=" not in item: raise ValueError("Each --programs item must use NAME=PROGRAM_ID")
        name,pid=(x.strip() for x in item.split("=",1))
        if not name or not pid: raise ValueError("Program name and ID cannot be empty")
        result[name]=pid
    if not result: raise ValueError("At least one program must be configured")
    return result

def handle_notification(message, program_name, show_all=False):
    params=message.get("params") or {}; result=params.get("result") or {}; value=result.get("value") or {}
    signature=value.get("signature"); logs=value.get("logs") or []
    if not signature: return None
    candidate=is_pool_creation_candidate(logs)
    if not (show_all or candidate): return None
    return {"program":program_name,"signature":signature,"slot":result.get("context",{}).get("slot"),
            "candidate_pool_creation":candidate,"logs":logs}

async def _next_matching_ack(ws, request_id, timeout=20):
    """Wait for the matching JSON-RPC response; preserve log notifications received meanwhile."""
    queued=[]
    while True:
        message=json.loads(await asyncio.wait_for(ws.recv(),timeout=timeout))
        if message.get("id")==request_id: return message,queued
        if "method" in message and "params" in message: queued.append(message)

async def watch_programs(ws_url, programs, show_all=False, analyze_candidates=False, min_tvl=200.0, max_age_minutes=15.0):
    try: import websockets
    except ImportError as exc:
        raise SystemExit("Missing dependency. Install with: python3 -m pip install -r requirements-websocket.txt") from exc
    while True:
        try:
            async with websockets.connect(ws_url,ping_interval=20,ping_timeout=20,close_timeout=10,max_size=2**20) as ws:
                names={}; early=[]
                for request_id,(name,pid) in enumerate(programs.items(),start=1):
                    await ws.send(json.dumps({"jsonrpc":"2.0","id":request_id,"method":"logsSubscribe",
                        "params":[{"mentions":[pid]},{"commitment":"processed"}]}))
                    try: ack,queued=await _next_matching_ack(ws,request_id,20); early.extend(queued)
                    except asyncio.TimeoutError:
                        print(f"SUBSCRIPTION TIMEOUT {name} | request_id={request_id}"); continue
                    if "error" in ack: print(f"SUBSCRIPTION ERROR {name}: {ack['error']}"); continue
                    sid=ack.get("result")
                    if isinstance(sid,int):
                        names[sid]=name; print(f"SUBSCRIBED {name} | subscription={sid}")
                    else: print(f"SUBSCRIPTION INVALID ACK {name}: {ack}")
                if not names: raise RuntimeError("No program subscriptions were accepted")
                print(f"Active subscriptions: {len(names)}/{len(programs)} | one WebSocket connection")
                seen=set()
                async def process(message):
                    params=message.get("params") or {}; name=names.get(params.get("subscription"))
                    if name is None: return
                    notice=handle_notification(message,name,show_all)
                    if notice is None or notice["signature"] in seen: return
                    sig=notice["signature"]; seen.add(sig)
                    if len(seen)>5000: seen.clear()
                    label="POOL-CREATION CANDIDATE" if notice["candidate_pool_creation"] else "PROGRAM LOG"
                    print(f"{label} | {name} | slot={notice['slot']} | signature={sig}")
                    if notice["candidate_pool_creation"]:
                        print("  Explorer: https://solscan.io/tx/"+sig)
                        if analyze_candidates:
                            try:
                                from candidate_pipeline import process_candidate, print_report
                                report = await asyncio.to_thread(process_candidate, sig, min_tvl, max_age_minutes)
                                print_report(report)
                            except Exception as exc:
                                print(f"  PIPELINE ERROR: {exc}")
                for message in early: await process(message)
                while True: await process(json.loads(await ws.recv()))
        except asyncio.CancelledError: raise
        except Exception as exc:
            print(f"WS ERROR: {exc}; reconnecting all subscriptions in 5s")
            await asyncio.sleep(5)

async def run(programs,show_all,analyze_candidates=False,min_tvl=200.0,max_age_minutes=15.0):
    url=os.environ.get("SOLANA_WS_URL","").strip()
    if not url.startswith("wss://"): raise SystemExit("Set SOLANA_WS_URL to your provider's wss:// endpoint. Never commit API keys.")
    print("SOLANA RPC WEBSOCKET WATCHER")
    print("READ_ONLY=True | SIMULATION_ONLY=True | TRANSACTIONS_SENT=False")
    print("Event-driven subscriptions; not a polling loop.")
    print("Candidate logs require later transaction decoding and TVL/age verification.")
    print(f"CANDIDATE_ANALYSIS={analyze_candidates} | MIN_TVL_USD={min_tvl} | MAX_AGE_MINUTES={max_age_minutes}")
    await watch_programs(url,programs,show_all,analyze_candidates,min_tvl,max_age_minutes)

def main():
    parser=argparse.ArgumentParser(description="Read-only Solana DEX log WebSocket watcher")
    parser.add_argument("--programs",help="Optional comma-separated NAME=PROGRAM_ID overrides")
    parser.add_argument("--all-events",action="store_true")
    parser.add_argument("--analyze-candidates",action="store_true",
                        help="Fetch and decode candidate transactions; requires SOLANA_RPC_URL (HTTPS)")
    parser.add_argument("--min-tvl",type=float,default=200.0)
    parser.add_argument("--max-age-minutes",type=float,default=15.0)
    args=parser.parse_args()
    try: programs=selected_programs(args.programs)
    except ValueError as exc: parser.error(str(exc))
    if args.min_tvl < 0 or args.max_age_minutes <= 0:
        parser.error("--min-tvl must be nonnegative and --max-age-minutes must be positive")
    if args.analyze_candidates and not os.environ.get("SOLANA_RPC_URL","").startswith("https://"):
        parser.error("--analyze-candidates requires SOLANA_RPC_URL=https://...")
    try: asyncio.run(run(programs,args.all_events,args.analyze_candidates,args.min_tvl,args.max_age_minutes))
    except KeyboardInterrupt: print("\nStopped. No transactions were sent.")
if __name__=="__main__": main()
