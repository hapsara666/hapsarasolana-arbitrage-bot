"""Read-only Jupiter Swap API v2 quote. No taker, transaction, signing or execution."""
import argparse, json, os
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

ENDPOINT="https://api.jup.ag/swap/v2/order"
def fetch_quote(input_mint,output_mint,amount,timeout=20):
    if amount<=0: raise ValueError("amount must be positive raw token units")
    headers={"Accept":"application/json","User-Agent":"solana-arbitrage-simulation/1.0"}
    key=os.getenv("JUPITER_API_KEY","").strip()
    if key: headers["x-api-key"]=key
    # Intentionally no taker parameter: quote-only response, no transaction.
    url=ENDPOINT+"?"+urlencode({"inputMint":input_mint,"outputMint":output_mint,"amount":str(amount)})
    try:
        with urlopen(Request(url,headers=headers),timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc: raise RuntimeError(f"Jupiter HTTP {exc.code}; check API access/rate limits") from exc
    except (URLError,TimeoutError,json.JSONDecodeError) as exc: raise RuntimeError(f"Jupiter quote failed: {exc}") from exc
def main():
    p=argparse.ArgumentParser(description="Read-only Jupiter quote; never builds or executes swaps")
    p.add_argument("--input-mint",required=True); p.add_argument("--output-mint",required=True)
    p.add_argument("--amount",required=True,type=int,help="Raw input amount in smallest token units")
    a=p.parse_args()
    try: q=fetch_quote(a.input_mint,a.output_mint,a.amount)
    except (RuntimeError,ValueError) as exc: p.error(str(exc))
    print("JUPITER QUOTE ONLY | READ_ONLY=True | SIMULATION_ONLY=True | TRANSACTIONS_SENT=False")
    for key in ("inputMint","outputMint","inAmount","outAmount","otherAmountThreshold","priceImpact","priceImpactPct","router","feeBps"):
        if key in q: print(f"{key}: {q[key]}")
    for step in q.get("routePlan",[]) or []:
        info=step.get("swapInfo") or {}; print("Route venue:",info.get("label","Unknown"))
    print("No taker supplied; no transaction was requested or sent.")
if __name__=="__main__": main()
