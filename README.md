# Solana Arbitrage Bot — safe simulation branch

This branch is being prepared as a **read-only scanner and simulator**. It does not connect to a wallet, sign transactions, submit swaps, or withdraw funds.

## Current safety configuration

- `READ_ONLY=True`
- `SIMULATION_ONLY=True`
- `TRANSACTIONS_SENT=False`
- Never put RPC or API keys in source files or commit them to GitHub.

## New-pool scanner

`simulation/new_pool_scanner.py` uses GeckoTerminal's public Solana new-pools feed (up to five pages per refresh, deduplicated by pool address). Current filters:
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


## End-to-end read-only candidate analysis

The WebSocket watcher can optionally fetch each keyword-flagged transaction using Solana RPC, extract generic account keys/token mints/program IDs, and match an account address against GeckoTerminal's paginated currently indexed new-pools feed. It then applies the configured $200 / 15-minute indexer filters, followed by a stricter on-chain vault/mint and transaction blockTime check when the DEX decoder provides supported vault metadata.

Set BOTH endpoints in the shell (use the same provider key privately):
```bash
export SOLANA_WS_URL='wss://mainnet.helius-rpc.com/?api-key=YOUR_KEY'
export SOLANA_RPC_URL='https://mainnet.helius-rpc.com/?api-key=YOUR_KEY'
python -u solana_rpc_websocket.py --analyze-candidates --min-tvl 200 --max-age-minutes 15
```

This mode is still read-only. It calls `getTransaction`; it never requests a wallet, builds a transaction, signs, swaps, or withdraws.

### Decoder and verification limitations

- The decoder extracts generic transaction metadata and recognizes PumpSwap `create_pool` instructions. It does NOT decode other DEX-specific binary instruction/account layouts or independently verify pool state.
- Candidate verification requires an exact match between a transaction account key and a pool address in the current GeckoTerminal new-pools response. If no exact match is present, the candidate is reported as decoded but not matched. It deliberately does not guess a pool from token mint addresses.
- A matched pool's TVL and creation age are still third-party indexer values. This version does NOT independently calculate on-chain TVL from vault balances, token decimals, or oracle prices.
- Phoenix/OpenBook order-book markets may not appear as conventional pools in the GeckoTerminal new-pools feed. They need venue-specific market/orderbook decoders.
- Pump.fun bonding curves are not identical to conventional AMM pools.
- Jupiter is an aggregator. A Jupiter quote can help inspect a route, but is not proof of a direct cross-DEX arbitrage opportunity.
- No automated trading, wallet connection, signing, transaction submission, or withdrawal code exists in this branch.


## PumpSwap create_pool instruction recognition

`simulation/transaction_decoder.py` recognizes PumpSwap `create_pool` instructions in outer and inner transaction instructions. It checks the program ID, the public IDL discriminator, and the 18-account layout; it extracts pool (account 0), creator (2), base mint (3), and quote mint (4). It does not classify buy/sell instructions as pool creation.

The candidate pipeline report displays recognized PumpSwap `create_pool` details. This is instruction-level recognition only. Pool account state, vault balances, TVL, and age are not independently verified. See the Pump.fun public IDL: https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump_amm.json.


Raydium AMM v4 `initialize2` and Raydium CPMM `Initialize` instruction candidates are recognized by the read-only decoder. This does not independently verify pool account state, vault reserves, TVL, or age. See `simulation/README.md` for scope and references.


Orca Whirlpools `initialize_pool`, `initialize_pool_v2`, and adaptive-fee pool initialization instruction candidates are now recognized by the read-only decoder. This is not independent pool-state, TVL, or vault-reserve verification; see `simulation/README.md`.


Meteora DLMM `initialize_lb_pair`, `initialize_lb_pair2`, and both customizable permissionless pair initialization instructions are now recognized by the read-only decoder. Exact account counts are required to avoid positional misreads around optional IDL accounts. This is instruction-level recognition only, not independent pool-state or liquidity verification; see `simulation/README.md`.


Phoenix Legacy `InitializeMarket` and OpenBook v2 `createMarket` market-initialization instructions are now recognized by the read-only transaction decoder. They are orderbook markets, not conventional AMM pools; the indexer new-pools feed may not list them. This is instruction-level recognition only and does not verify market state, orderbook depth, or liquidity. See `simulation/README.md`.


## Strict candidate status rules

- `DECODED_NOT_MATCHED`: no exact pool-address match. Never infer a pool from token mints alone.
- `INDEXER_MATCH_FILTER_FAIL`: exact pool address matched, but indexer TVL/age filters failed.
- `ONCHAIN_UNVERIFIED`: indexer filters passed, but vault/mint verification, indexed USD price, or transaction blockTime is missing.
- `ONCHAIN_FILTER_FAIL`: verified vault/mint data and transaction blockTime failed the on-chain estimated TVL/age filters.
- `ONCHAIN_FILTER_PASS`: exact match, verified vaults and mints, available indexed prices, and transaction blockTime all passed.

Only `ONCHAIN_FILTER_PASS` passes this verification stage. It is not a profitable arbitrage signal. The USD estimate still multiplies on-chain balances by external indexed prices; it is not a native oracle valuation.


## Two-sided cross-DEX arbitrage quote simulator (read-only)

\`simulation/cross_dex_arb.py\` compares both round-trip directions between two
Jupiter DEX labels:
- quote token -> base token, restricted to DEX A; then base -> quote token,
  restricted to DEX B;
- quote token -> base token, restricted to DEX B; then base -> quote token,
  restricted to DEX A.

It uses Jupiter Swap API v1 \`GET /quote\` with \`dexes=<one label>\`,
\`swapMode=ExactIn\`, and \`onlyDirectRoutes=true\`. The quote endpoint is read-only.
No \`taker\` is supplied, and the program never calls a transaction-building,
signing, swap, or execution endpoint. Jupiter's DEX label map can be inspected
with:

\`\`\`bash
cd simulation
python cross_dex_arb.py --list-dexes
\`\`\`

Example (replace the DEX label with an exact label from \`--list-dexes\`):

\`\`\`bash
python cross_dex_arb.py \\
  --base-mint So11111111111111111111111111111111111111112 \\
  --amount 100 \\
  --dex-a Raydium \\
  --dex-b "Orca V2" \\
  --slippage-bps 50 \\
  --network-fee-usd 0.01 \\
  --priority-fee-usd 0.02 \\
  --safety-buffer-usd 0.02
\`\`\`

The starting/ending token defaults to Solana USDC and the amount is entered in
human USDC units (not raw lamports). \`--quote-decimals\` defaults to 6 and
\`--quote-token-price-usd\` defaults to 1. Set both correctly if using another
quote token.

### How net profit is estimated

- The first leg's \`otherAmountThreshold\` (minimum output after slippage) is
  used as the exact input amount for the second quote. It does not use the
  optimistic first-leg \`outAmount\`.
- The second leg's \`otherAmountThreshold\` is treated as the conservative final
  quote-token output.
- Jupiter quote outputs already include route/DEX swap fees; do not subtract
  those fees a second time.
- Configured network fee, priority fee and safety buffer are converted from USD
  to quote-token raw units and deducted from the conservative round-trip result.
- Both directions are tested. A route is called net-positive only if its
  conservative minimum output exceeds the starting amount plus estimated costs.
- The program rejects routes whose reported route-plan DEX labels do not match
  the requested DEX label, rejects mismatched mint/amount fields, and expires
  quote pairs that take longer than the configured quote window.

### Important limitations

This is a quote-based paper signal, not an executable arbitrage guarantee.
The two quotes are requested separately and are not an atomic two-leg transaction;
prices can move between requests. Network/priority fees and the safety buffer
are estimates entered by the operator; account rent, failed-transaction costs,
MEV, market movement and actual landing risk may not be fully represented.
The simulator does not inspect a wallet, construct a transaction, sign, or send
anything. A positive result is not a promise of profit.


## Automatic cross-DEX candidate scan (read-only)

\`simulation/auto_cross_dex_scan.py\` combines eligible GeckoTerminal pools with Jupiter DEX-restricted quote checks. It groups only pools with the same base mint and quote mint, tests both round-trip directions, caps the number of candidate venue pairs, and sorts positive paper results first.

Each source DEX ID or display name must be explicitly mapped to an exact current Jupiter DEX label. Labels are validated against Jupiter's current label endpoint. Example (replace these mappings with the actual labels shown by your data):

\`\`\`bash
cd simulation
python auto_cross_dex_scan.py \\
  --amount 100 \\
  --min-tvl 200 \\
  --max-age-minutes 15 \\
  --max-pairs 5 \\
  --dex-map "raydium=Raydium;orca=Orca V2"
\`\`\`

Unmapped venues are skipped and reported. Pools not paired against the configured quote mint (USDC by default) are skipped. Quote requests are rate-spaced and capped by \`--max-pairs\`.

The quote asset is configurable. For wrapped SOL-quoted pools, use the WSOL mint,
\`--quote-decimals 9\`, and provide a current \`--quote-token-price-usd\` so the
simulator converts its USD-denominated fee estimates into SOL correctly. For
USDC, the defaults are 6 decimals and USD price 1.

**Important:** Jupiter restricts quotes by DEX label, not by the exact candidate pool address printed in the report. It may quote another pool on that DEX. Quotes are separate and non-atomic; indexed TVL does not guarantee quote depth or fillability. This remains a paper simulator with no wallet, signing, transaction building, or transaction sending.


## Multi-source pool discovery (read-only)

`simulation/multi_source_pool_discovery.py` is used by the automatic cross-DEX scanner. It merges independent discovery/indexing sources and deduplicates by pool address:

- **GeckoTerminal:** paginated Solana new-pools feed.
- **Raydium API v3:** queries pools for token mints discovered by GeckoTerminal or supplied with `--seed-mints`; if there are no seed mints, it falls back to the first liquidity-sorted pool-list page. A usable `openTime` is required for the age filter.
- **DEX Screener:** queries the documented Solana token-pairs endpoint for token mints discovered by GeckoTerminal/Raydium or supplied with `--seed-mints`. This expands coverage to other DEX venues for known tokens. Secondary token expansion is capped at 25 unique mints per scan to limit public API requests.

Example:
```bash
cd simulation
python auto_cross_dex_scan.py \
  --amount 100 \
  --min-tvl 200 \
  --max-age-minutes 15 \
  --max-pairs 5 \
  --dex-map "raydium=Raydium;orca=Orca V2;meteora=Meteora DLMM" \
  --seed-mints "TOKEN_MINT_1,TOKEN_MINT_2"
```

Replace the DEX mappings with exact current Jupiter labels from `python cross_dex_arb.py --list-dexes`. DEX IDs/names from the source must be explicitly mapped to the exact Jupiter label; unmapped venues are reported and skipped.

**Coverage limitations:** this is multi-source coverage, not every Solana pool. The documented DEX Screener REST API does not provide a chain-wide new-pool feed; its token-pairs endpoint only expands tokens already discovered or supplied as seeds. Raydium's public API is an indexer and its broad list fallback is liquidity-sorted/paginated, not a complete real-time creation stream. The existing Solana RPC WebSocket watcher remains the event-driven discovery path; log keywords are hints, not proof of pool creation. API outages are isolated and reported per source.

The automatic scanner also prints diagnostic counters for each source (queries,
records returned, quote-mint matches, missing timestamps/liquidity/addresses,
and accepted pools), the TVL/age filter rejection totals, pool counts by DEX ID
and quote mint, and base mints shared across mapped venues. These diagnostics
help distinguish API coverage problems from quote-mint, timestamp, mapping, or
cross-DEX matching problems; they do not imply complete market coverage.

All source liquidity and timestamps remain discovery metadata. The multi-source quote scanner currently applies indexer TVL/age filters; it does not automatically run the separate transaction-decoder/on-chain-verifier pipeline for every discovered pool. The existing WebSocket candidate pipeline performs exact-address matching and limited vault/mint checks only for supported decoder cases, with documented scope limits. Jupiter remains a quote aggregator and is used only for read-only quote comparisons. Jupiter DEX-label restrictions do not guarantee that the quote uses the exact candidate pool address shown in the report.

No wallet, signer, transaction builder, transaction submission, trading, or withdrawal functionality is added. `READ_ONLY=True`, `SIMULATION_ONLY=True`, and `TRANSACTIONS_SENT=False` remain mandatory.
