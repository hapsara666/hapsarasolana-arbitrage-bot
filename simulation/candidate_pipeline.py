"""Read-only pipeline: fetch candidate transaction, decode generic accounts, match indexer pools.

An exact account-address match is required before applying the indexer's TVL/age
filters. This is still indexer verification, NOT independent on-chain reserve
verification and NOT an executable arbitrage signal.
"""
from __future__ import annotations
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from new_pool_scanner import eligible_pools, fetch_new_pools
from transaction_decoder import decode_transaction

_pool_cache = {"at": 0.0, "payload": None}


def _rpc(method: str, params: list, timeout: int = 20):
    url = os.environ.get("SOLANA_RPC_URL", "").strip()
    if not url.startswith("https://"):
        raise RuntimeError("Set SOLANA_RPC_URL to your provider HTTPS RPC endpoint; keep its key private.")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = Request(url, data=body, headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as response:
            result = json.loads(response.read().decode())
    except HTTPError as exc:
        raise RuntimeError(f"Solana RPC HTTP {exc.code}") from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Solana RPC request failed: {exc}") from exc
    if result.get("error"):
        raise RuntimeError(f"Solana RPC error: {result['error']}")
    return result


def get_decoded_transaction(signature: str, attempts: int = 3):
    params = [signature, {
        "encoding": "jsonParsed", "commitment": "confirmed",
        "maxSupportedTransactionVersion": 1
    }]
    last_error = None
    for attempt in range(attempts):
        response = _rpc("getTransaction", params)
        if response.get("result") is not None:
            return decode_transaction(response)
        last_error = "Transaction not available at confirmed commitment yet"
        if attempt + 1 < attempts:
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(last_error or "Transaction unavailable")


def _recent_pool_payload():
    now = time.monotonic()
    if _pool_cache["payload"] is None or now - _pool_cache["at"] >= 60:
        _pool_cache["payload"] = fetch_new_pools()
        _pool_cache["at"] = now
    return _pool_cache["payload"]


def analyze_candidate(signature: str, min_tvl_usd: float = 200.0,
                      max_age_minutes: float = 15.0) -> dict:
    decoded = get_decoded_transaction(signature)
    payload = _recent_pool_payload()
    candidates = eligible_pools(payload.get("data", []), payload.get("included", []),
                                min_tvl_usd=0, max_age_seconds=24 * 60 * 60)
    keys = set(decoded["account_keys"])
    exact = [pool for pool in candidates if pool.address in keys]
    if not exact:
        return {
            "status": "DECODED_NOT_MATCHED",
            "signature": signature,
            "decoded": decoded,
            "message": "Transaction decoded, but no exact pool-address match was found in the current GeckoTerminal new-pools page. Do not infer a pool from token mints alone."
        }
    matches = []
    for pool in exact:
        age_min = pool.age_seconds / 60
        passed = pool.tvl_usd >= min_tvl_usd and 0 <= age_min <= max_age_minutes
        matches.append({
            "pool": pool.address, "dex": pool.dex, "pair": pool.pair,
            "base_mint": pool.base_mint, "tvl_indexed_usd": pool.tvl_usd,
            "age_indexed_minutes": round(age_min, 3),
            "indexer_filters_pass": passed,
        })
    passed = [x for x in matches if x["indexer_filters_pass"]]
    return {
        "status": "INDEXER_FILTER_PASS" if passed else "INDEXER_MATCH_FILTER_FAIL",
        "signature": signature, "matches": matches, "decoded": decoded,
        "message": "Exact address matched; TVL and age are third-party indexer values, not independently verified on-chain reserves."
    }


def process_candidate(signature: str, min_tvl_usd: float = 200.0,
                      max_age_minutes: float = 15.0) -> dict:
    try:
        return analyze_candidate(signature, min_tvl_usd, max_age_minutes)
    except Exception as exc:
        return {"status": "PIPELINE_ERROR", "signature": signature, "message": str(exc)}


def print_report(report: dict) -> None:
    print("  PIPELINE:", report["status"], "|", report.get("message", ""))
    for item in report.get("matches", []):
        print("  MATCH:", item["dex"], item["pair"], "| TVL(indexer)=$%.2f" % item["tvl_indexed_usd"],
              "| age(indexer)=%.2fm" % item["age_indexed_minutes"],
              "| filters=%s" % item["indexer_filters_pass"])
    decoded = report.get("decoded") or {}
    if decoded:
        print("  DECODED:", len(decoded.get("account_keys", [])), "accounts |",
              len(decoded.get("token_mints", [])), "token mints |",
              len(decoded.get("program_ids", [])), "instruction programs")
        candidate_groups = (
            ("PUMPSWAP CREATE_POOL", "pump_swap_pool_creations"),
            ("RAYDIUM AMM V4 INITIALIZE2", "raydium_amm_v4_pool_creations"),
            ("RAYDIUM CPMM INITIALIZE", "raydium_cpmm_pool_creations"),
            ("ORCA WHIRLPOOLS INITIALIZE", "orca_whirlpool_pool_creations"),
            ("METEORA DLMM INITIALIZE", "meteora_dlmm_pool_creations"),
            ("PHOENIX INITIALIZE MARKET", "phoenix_market_creations"),
            ("OPENBOOK V2 CREATE MARKET", "openbook_v2_market_creations"),
        )
        for label, key in candidate_groups:
            for item in decoded.get(key, []):
                address_label = "pool=" if item.get("pool_address") else "market="
                address = item.get("pool_address") or item.get("market_address")
                print("  " + label + ":", item.get("status"),
                      "| " + address_label, address,
                      "| creator=", item.get("creator"),
                      "| mint_0=", item.get("base_mint"),
                      "| mint_1=", item.get("quote_mint"),
                      "| accounts=", item.get("account_count"), "/", item.get("expected_account_count"))
