# Solana Arbitrage Bot — safe simulation branch

This branch is being prepared as a **read-only scanner and simulator**. It does not connect to a wallet, sign transactions, submit swaps, or withdraw funds.

## Current safety configuration

- `READ_ONLY=True`
- `SIMULATION_ONLY=True`
- `TRANSACTIONS_SENT=False`
- Never put RPC or API keys in source files or commit them to GitHub.

## New-pool scanner

`simulation/new_pool_scanner.py` uses GeckoTerminal's public Solana new-pools feed. Current filters:
- Minimum indexed reserve/TVL: **$200**
- Pool age: **0–15 minutes**
- DEX name filters: Raydium, Orca, Meteora, Pump.fun, PumpSwap, Phoenix, OpenBook and Lifinity.

Important limitations:
- GeckoTerminal's feed is an indexer, not a complete direct subscription to every venue. Coverage and pool indexing latency vary.
- Order-book venues such as Phoenix/OpenBook are not necessarily represented as conventional pools in this feed.
- TVL/age values are indexer-provided and must be verified against on-chain accounts before treating a pool as eligible.
- Indicative indexed price spreads are not executable arbitrage quotes.

Run:
```bash
cd simulation
python new_pool_scanner.py --once
# continuous scan (public endpoint; minimum interval 60 seconds)
python new_pool_scanner.py --interval 65 --min-tvl 200 --max-age-minutes 15
```

## RPC WebSocket watcher

`simulation/solana_rpc_websocket.py` watches logs for multiple Raydium, Orca, Meteora, Pump.fun/PumpSwap, Phoenix, OpenBook and Lifinity program IDs. It matches JSON-RPC responses by request ID and preserves notifications that arrive while subscription acknowledgements are pending.

Set the Helius WebSocket endpoint in the shell environment (do not commit it):
```bash
export SOLANA_WS_URL='wss://mainnet.helius-rpc.com/?api-key=YOUR_KEY'
python -u solana_rpc_websocket.py
```

A `POOL-CREATION CANDIDATE` is only a keyword-based log hint. It is not proof of a new pool; decode the transaction and verify pool state, creation time and liquidity before accepting it.

## Jupiter route quote (read-only)

Jupiter is an aggregator, not a pool creator. `simulation/jupiter_quote.py` calls Swap API V2 `GET /swap/v2/order` **without a taker parameter**, so it requests a quote only and does not request a transaction. Current Jupiter docs state that omitting `taker` returns a quote without a transaction. See https://developers.jup.ag/docs/swap/index.md.

Example: quote 0.01 SOL to USDC (amount is raw lamports):
```bash
python jupiter_quote.py \
  --input-mint So11111111111111111111111111111111111111112 \
  --output-mint EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v \
  --amount 10000000
```

Keyless access is documented for prototyping at a low request rate. If you have a Jupiter API key, set `JUPITER_API_KEY` as an environment variable; do not commit it. A quote is not a guarantee of fill price or profit and does not by itself prove cross-DEX arbitrage.

## Tests

Run from `simulation`:
```bash
python -m unittest discover -s tests -v
```

Run tests locally in your UserLAnd environment and share the output before treating the changes as verified there.
