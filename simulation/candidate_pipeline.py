"""Read-only pipeline: decode candidate transactions, match indexed pools, and verify AMM vaults.

An exact pool-address match is required. Supported AMM vault balances and mint
identities are checked through Solana RPC. USD valuation uses external indexed
prices, and creation age uses transaction blockTime when available. This is not
an executable arbitrage signal.
"""
from __future__ import annotations
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from new_pool_scanner import eligible_pools, fetch_new_pools
from transaction_decoder import decode_transaction
from onchain_pool_verifier import verify_vault_response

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


def _matching_pool_instruction(decoded: dict, pool_address: str):
    groups = (
        "raydium_amm_v4_pool_creations",
        "raydium_cpmm_pool_creations",
        "orca_whirlpool_pool_creations",
        "meteora_dlmm_pool_creations",
        "meteora_dbc_pool_creations",
        "pump_swap_pool_creations",
    )
    for key in groups:
        for item in decoded.get(key, []):
            if item.get("pool_address") == pool_address:
                return item
    return None


def _verify_match_onchain(decoded: dict, pool, min_tvl_usd: float, max_age_minutes: float) -> dict:
    # Pump.fun bonding-curve accounts are not PumpSwap AMM pool layouts.
    # Do not try to verify them using PumpSwap vault positions.
    dex_name = str(getattr(pool, "dex", "") or "").lower()
    if "pump.fun" in dex_name or "pumpfun" in dex_name:
        return {
            "status": "UNSUPPORTED_POOL_LAYOUT",
            "venue": "Pump.fun bonding curve",
            "vaults": [],
            "message": (
                "Pump.fun bonding-curve account decoding and reserve verification "
                "are not implemented; indexed TVL/age must not be treated as on-chain verification."
            ),
        }

    instruction = _matching_pool_instruction(decoded, pool.address)
    if instruction is None:
        return {"status": "POOL_INSTRUCTION_LAYOUT_UNAVAILABLE", "vaults": []}
    if not instruction.get("account_count_valid"):
        return {"status": "INSTRUCTION_ACCOUNT_LAYOUT_INVALID", "vaults": []}
    vault_0, vault_1 = instruction.get("vault_0"), instruction.get("vault_1")
    quote_mint = getattr(pool, "quote_mint", None)
    if not vault_0 or not vault_1 or not pool.base_mint or not quote_mint:
        return {"status": "VAULT_OR_MINT_METADATA_UNAVAILABLE", "vaults": []}
    try:
        response = _rpc("getMultipleAccounts", [[vault_0, vault_1], {
            "encoding": "jsonParsed", "commitment": "confirmed"
        }])
        verified = verify_vault_response(
            response,
            (pool.base_mint, quote_mint),
            {
                pool.base_mint: pool.base_price_usd,
                quote_mint: getattr(pool, "quote_price_usd", None),
            },
        )
    except Exception as exc:
        return {"status": "ONCHAIN_RPC_ERROR", "vaults": [], "message": str(exc)}

    block_time = decoded.get("block_time")
    if isinstance(block_time, (int, float)) and block_time > 0:
        age_seconds = time.time() - block_time
        if age_seconds >= 0:
            verified["creation_age_minutes"] = round(age_seconds / 60, 3)
            verified["age_source"] = "Solana transaction blockTime"
        else:
            verified["creation_age_minutes"] = None
            verified["age_source"] = "invalid future blockTime"
    else:
        verified["creation_age_minutes"] = None
        verified["age_source"] = "unavailable; indexer age remains separate"

    estimated_tvl = verified.get("estimated_tvl_usd")
    chain_age = verified.get("creation_age_minutes")
    if estimated_tvl is not None and chain_age is not None:
        verified["combined_filter_pass"] = (
            float(estimated_tvl) >= min_tvl_usd
            and 0 <= chain_age <= max_age_minutes
        )
    else:
        verified["combined_filter_pass"] = None
    return verified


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
            "message": "Transaction decoded, but no exact pool-address match was found in the paginated GeckoTerminal new-pools feed. Do not infer a pool from token mints alone."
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
            "onchain_verification": _verify_match_onchain(decoded, pool, min_tvl_usd, max_age_minutes),
        })
    indexer_passed = [x for x in matches if x["indexer_filters_pass"]]
    verified = [
        x for x in indexer_passed
        if (x.get("onchain_verification") or {}).get("status") == "ONCHAIN_VAULTS_VERIFIED"
        and isinstance((x.get("onchain_verification") or {}).get("combined_filter_pass"), bool)
    ]
    onchain_filter_passed = [
        x for x in verified
        if (x.get("onchain_verification") or {}).get("combined_filter_pass") is True
    ]
    if not indexer_passed:
        status = "INDEXER_MATCH_FILTER_FAIL"
        message = "Exact pool address matched, but indexer TVL/age filters failed."
    elif onchain_filter_passed:
        status = "ONCHAIN_FILTER_PASS"
        message = (
            "Exact pool address matched; supported vault accounts and mint identities were verified. "
            "On-chain balances multiplied by external indexed token prices meet the configured TVL estimate, "
            "and transaction blockTime meets the age filter. This remains a simulation candidate, not a profit signal."
        )
    elif verified and len(verified) == len(indexer_passed):
        status = "ONCHAIN_FILTER_FAIL"
        message = (
            "All indexer-passing matches had verified vault/mint data and transaction blockTime, "
            "but their on-chain estimated TVL or age did not pass the configured filter."
        )
    else:
        status = "ONCHAIN_UNVERIFIED"
        message = (
            "At least one indexer-passing match lacks complete on-chain vault/mint verification, an external "
            "USD price, or a reliable transaction blockTime. Do not treat this as an eligible candidate."
        )
    return {
        "status": status,
        "signature": signature, "matches": matches, "decoded": decoded,
        "indexer_filter_pass_count": len(indexer_passed),
        "onchain_verified_count": len(verified),
        "onchain_filter_pass_count": len(onchain_filter_passed),
        "message": message,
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
        onchain = item.get("onchain_verification") or {}
        print("  ON-CHAIN:", onchain.get("status"),
              "| estimated_TVL_USD=", onchain.get("estimated_tvl_usd"),
              "| creation_age_minutes=", onchain.get("creation_age_minutes"),
              "| combined_filter_pass=", onchain.get("combined_filter_pass"))
        if onchain.get("age_source"):
            print("    Age source:", onchain["age_source"])
        if onchain.get("message"):
            print("    Verification note:", onchain["message"])
        if onchain.get("usd_estimate_source"):
            print("    USD source:", onchain["usd_estimate_source"])
        for vault in onchain.get("vaults", []):
            print("    VAULT:", vault["mint"], "| amount=", vault["ui_amount"],
                  "| estimated_USD=", vault.get("estimated_value_usd"))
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
            ("METEORA DBC VIRTUAL POOL INITIALIZE", "meteora_dbc_pool_creations"),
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
