# Solana arbitrage simulation and read-only pool discovery

This repository branch contains an offline swap estimator and a separate read-only new-pool discovery script. It is not an executable trading bot.

## Safety
- The estimator uses synthetic sample data only.
- The pool scanner makes read-only HTTPS requests to GeckoTerminal's public API.
- The candidate-analysis module makes read-only Solana HTTPS RPC calls to fetch transaction metadata. No wallet, private key, transaction builder, signer, or sender is included.
- No swaps or withdrawals are sent.
- Price differences from the scanner are watchlist indicators, not executable arbitrage quotes or guaranteed profit.

## Requested filters
- Minimum pool TVL: $200
- Pool age: 0–15 minutes
- DEXs: Raydium, Orca, Meteora
- The offline estimator's sample route is USDC → SOL → USDC across two synthetic pools.
- The estimator subtracts estimated network and priority fee costs.

## Install / run in UserLAnd or Linux
From the repository root:
```sh
cd simulation
python3 -m unittest discover -s tests -v
python3 solana_arb_sim.py
```

## Read-only new-pool scanner
The scanner uses GeckoTerminal's public Solana `new_pools` endpoint. It filters indexed pools by DEX, reported USD reserve, and pool creation time:
```sh
cd ~/hapsarasolana-arbitrage-bot/simulation
python3 -m unittest discover -s tests -v
python3 new_pool_scanner.py --once
```

To keep scanning, run:
```sh
python3 new_pool_scanner.py
```
Stop it with `Ctrl+C`. The default polling interval is 65 seconds to respect public API caching/rate limits. Do not set it below 60 seconds.

### Scanner limitations
- GeckoTerminal is a third-party indexer; its public API is cached (documented as about one minute) and may not show every pool immediately or at all.
- The scanner now fetches up to five pages per refresh, deduplicates pool addresses, and merges included token/DEX metadata. This improves coverage but still cannot guarantee every pool is indexed.
- Reported reserve USD and pool age are indexer data, not independently verified on-chain balances.
- Cross-DEX price spread is only a watchlist signal. It does not account for route-specific swap fees, slippage, liquidity depth at the requested trade size, priority fees, or atomic execution risk.
- No trade, withdrawal, wallet connection, or Telegram notification is implemented.
- Do not use these signals to place trades. On-chain pool decoding and fresh executable quotes would need a separate audit and simulation.

## API reference
GeckoTerminal API v2 documentation: https://api.geckoterminal.com/docs/index.html


## Solana RPC WebSocket watcher (event-driven, read-only)

This is an additional early-stage watcher. Its default watchlist covers multiple Raydium pool types (AMM v4, CPMM/standard AMM, CLMM, Stable AMM and LaunchLab), Orca (Whirlpools and legacy Token Swap), Meteora (DLMM, DBC and DAMM v2), plus Pump.fun, PumpSwap, Phoenix, OpenBook v2 and Lifinity v1/v2. It reports log messages whose text resembles pool initialization:
```sh
cd ~/hapsarasolana-arbitrage-bot/simulation
python3 -m pip install -r requirements-websocket.txt
python3 -m unittest discover -s tests -v
```

Configure the WebSocket endpoint in your shell (use the WSS endpoint supplied by your Solana RPC provider; do not put credentials in source files):
```sh
export SOLANA_WS_URL='wss://YOUR_PROVIDER_ENDPOINT'
python3 solana_rpc_websocket.py
```

Stop with `Ctrl+C`. The watcher is event-driven: it prints when subscribed transactions arrive, rather than polling every 10 seconds. A public RPC endpoint may impose connection/subscription limits; a provider plan with WebSocket support is recommended.

Optional: print all transactions logged by the watched programs (can be very noisy):
```sh
python3 solana_rpc_websocket.py --all-events
```

Optional: override the program list using comma-separated `NAME=PROGRAM_ID` entries:
```sh
python3 solana_rpc_websocket.py --programs 'Raydium CPMM=PROGRAM_ID,Orca=PROGRAM_ID'
```

### Important WebSocket limitations
- The watcher flags likely pool-creation transactions using log-text hints. The transaction decoder now recognizes PumpSwap `create_pool` instructions and their account positions. Other DEX-specific instruction/account layouts are not decoded. The candidate pipeline still requires an exact pool-address match against the paginated indexer feed; it never infers a pool from token mints alone.
- A log notification alone does not provide trustworthy pool TVL or pool age. With candidate analysis enabled, the $200 / 0–15 minute filters are applied to matched GeckoTerminal indexer records, not independently verified on-chain vault balances.
- The watchlist includes pool programs and launch/bonding-curve programs; not every watched program represents a conventional AMM pool. Program IDs and log formats can evolve. Verify IDs against protocol documentation before changing them.
- WebSocket subscriptions are near-real-time event notifications, not a guarantee that every new pool is captured. Provider retention, commitment level, reconnect gaps, rate limits, and protocol coverage matter.
- This watcher never signs or sends a transaction, never accesses a wallet, and never performs withdrawals.


## End-to-end candidate analysis (read-only)

New modules:
- `transaction_decoder.py`: generic extraction of account keys, token mints, program IDs and transaction metadata from `getTransaction` JSON.
- `candidate_pipeline.py`: fetches candidate transactions, requires an exact account-key match to an indexed new pool, and applies the $200 / 15-minute indexer filters.
- `solana_rpc_websocket.py --analyze-candidates`: connects the event watcher to the candidate pipeline.

Configure both private endpoints in your shell:
```sh
export SOLANA_WS_URL='wss://YOUR_PROVIDER_ENDPOINT'
export SOLANA_RPC_URL='https://YOUR_PROVIDER_ENDPOINT'
python -u solana_rpc_websocket.py --analyze-candidates --min-tvl 200 --max-age-minutes 15
```

This pipeline is an intermediate verification layer, not a venue-complete on-chain pool decoder. The generic decoder does not infer pool addresses from mints. An exact transaction account-key / indexer pool-address match is required. TVL and age are still indexer-reported, not independently recomputed from on-chain vault balances. Phoenix/OpenBook require order-book-specific decoding. No wallet, signer, transaction builder, swap, or withdrawal is included.


## PumpSwap create_pool instruction decoder

The transaction decoder recognizes PumpSwap `create_pool` instructions in outer and inner instructions. It checks the PumpSwap program ID, the public IDL discriminator, and the 18-account layout, then reports pool (account 0), creator (2), base mint (3), and quote mint (4). Buy/sell instructions are not classified as pool creation.

Reference: Pump.fun public PumpSwap IDL: https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump_amm.json

The candidate pipeline report prints recognized PumpSwap `create_pool` instruction details. This is instruction-level recognition only. Output status `INSTRUCTION_CANDIDATE` does not prove the resulting pool account exists or verify vault balances, TVL, or age. The IDL/program can change; re-check it before relying on this decoder. Phoenix/OpenBook and other venue-specific decoders are not included.


## Raydium pool initialization instruction decoder

The read-only transaction decoder now recognizes:
- Raydium AMM v4 `initialize2` (legacy one-byte tag 1, 25-byte instruction data, 21 accounts).
- Raydium CPMM `Initialize` (Anchor discriminator `afaf6d1f0d989bed`, 32-byte instruction data, 20 accounts).

It reports the pool, creator, token mints, and vault accounts using the documented account positions. It does not decode Raydium CPMM `InitializeWithPermission` yet. A recognized instruction is only an instruction candidate; it does not verify that the resulting pool exists or independently verify TVL, reserves, or age.

References:
- Raydium AMM v4 source: https://github.com/raydium-io/raydium-amm/blob/master/program/src/instruction.rs
- Raydium CPMM official instruction reference: https://github.com/raydium-io/raydium-docs-v1/blob/main/products/cpmm/instructions.mdx


## Orca Whirlpools pool initialization decoder

The read-only transaction decoder recognizes three Orca Whirlpool pool initialization instructions:
- `initialize_pool`: discriminator `5fb40aac54aee828`, 11 required accounts.
- `initialize_pool_v2`: discriminator `cf2d57f21b3fcc43`, 14 required accounts.
- `initialize_pool_with_adaptive_fee`: discriminator `8f5e604cac7c77c7`, 16 required accounts.

It extracts the Whirlpool address, funder, ordered token mints, and token vaults from the documented account positions. Remaining accounts are permitted, so the decoder checks a minimum account count rather than requiring an exact count. These are instruction candidates only; pool state, successful account creation, TVL, vault balances, and age are not independently verified.

References:
- Orca Whirlpools client SDK: https://orca-so.github.io/whirlpools/ts/modules/_orca-so_whirlpools-client.html
- Orca generated InitializePool V2 account layout and discriminator: https://docs.rs/orca_whirlpools_client/latest/src/orca_whirlpools_client/generated/instructions/initialize_pool_v2.rs.html
- Orca generated adaptive-fee account layout and discriminator: https://docs.rs/orca_whirlpools_client/latest/src/orca_whirlpools_client/generated/instructions/initialize_pool_with_adaptive_fee.rs.html
- Orca InitializePool account layout: https://docs.rs/orca_whirlpools_client/latest/orca_whirlpools_client/struct.InitializePool.html


## Meteora DLMM pool initialization decoder

The read-only transaction decoder recognizes the four permissionless Meteora DLMM pair initialization instructions in the current public SDK IDL: `initialize_lb_pair`, `initialize_lb_pair2`, `initialize_customizable_permissionless_lb_pair`, and `initialize_customizable_permissionless_lb_pair2`. It extracts the LB pair, token mints, reserve accounts, and funder using the IDL account positions.

The decoder requires the exact account count for each instruction because the IDL includes optional accounts. If the count differs, it reports `ACCOUNT_COUNT_MISMATCH` and suppresses positional account fields rather than guessing shifted positions. This is instruction recognition only; it does not verify resulting account state, successful pool creation, vault balances, TVL, or age. Permissioned pair initialization is not included.

Reference: Meteora DLMM SDK public IDL: https://github.com/MeteoraAg/dlmm-sdk/blob/main/idls/dlmm.json


## Phoenix and OpenBook v2 market initialization decoders

The read-only decoder recognizes Phoenix Legacy `InitializeMarket` (native one-byte tag 100; 10 required accounts) and OpenBook v2 Anchor `createMarket` (discriminator `67e261ebc8bcfbfe`; 21 IDL account slots). It extracts the market address, creator/payer, token mints, and the relevant vault/orderbook accounts. Both outer and inner transaction instructions are inspected.

Phoenix is a CLOB/orderbook venue, not an AMM pool. OpenBook v2 optional IDL accounts occupy fixed positions, so the decoder requires the complete 21-slot account layout and suppresses positional fields on a count mismatch. Phoenix requires at least its 10 documented accounts. These outputs are market-initialization instruction candidates only; they do not verify market account state, market activation, orderbook depth, token balances, TVL, or age. The GeckoTerminal new-pools feed is not a complete source for orderbook markets.

References:
- Phoenix Legacy source and program ID: https://github.com/Ellipsis-Labs/phoenix-v1
- Phoenix InitializeMarket account layout and tag: https://docs.rs/phoenix-v1/latest/phoenix_v1/program/instruction/enum.PhoenixInstruction.html
- OpenBook v2 public IDL: https://github.com/openbook-dex/openbook-v2/blob/master/idl/openbook_v2.json
- OpenBook v2 program ID and deployment information: https://github.com/openbook-dex/openbook-v2


## Read-only on-chain AMM vault verification

The candidate pipeline now performs an additional read-only check when a decoded
pool-initialization instruction provides a supported pair of vault accounts:
- Raydium AMM v4 and CPMM
- Orca Whirlpools
- Meteora DLMM
- PumpSwap AMM `create_pool` (base and quote vault accounts from instruction positions 9 and 10)

It requests both vaults with Solana RPC `getMultipleAccounts` using
`encoding=jsonParsed` and `commitment=confirmed`. The verifier requires two
parsed SPL Token or Token-2022 accounts, checks that their mint addresses match
the pool's two expected mints, and reads raw token amounts and decimals.

The optional USD estimate multiplies those on-chain token balances by
GeckoTerminal's indexed base/quote token prices. Therefore:
- Token balances and mint identities are read from on-chain account data.
- USD prices are external/indexer-provided; the resulting USD value is an estimate,
  not an independently sourced oracle valuation.
- Pool creation age uses the candidate transaction's Solana `blockTime` when
  available. If it is unavailable, the report leaves the combined filter result
  unset and retains the separate indexer age.
- `combined_filter_pass` is only calculated when both the USD estimate and
  transaction block time are available. It applies the configured minimum USD
  threshold and maximum age.
- RPC failures, missing vaults, unexpected token mints, or unsupported layouts
  are reported as unverified; they are never treated as passing.

PumpSwap's current decoder does not yet expose a verified vault pair, and Phoenix
and OpenBook are order-book markets rather than AMM pools. Those venues are not
included in this vault-balance verification stage. A recognized initialization
instruction alone is not proof of a live pool or market.

No wallet is connected and no transaction is built, signed, submitted, or withdrawn.


## Strict candidate eligibility statuses (updated)

The candidate pipeline distinguishes indexer filtering from actual on-chain verification:
- `DECODED_NOT_MATCHED`: transaction decoded, but no exact pool-address match was found. Token mints are never used as a substitute.
- `INDEXER_MATCH_FILTER_FAIL`: exact address matched, but indexed TVL or age did not pass.
- `ONCHAIN_UNVERIFIED`: indexer filters passed, but supported vault/mint verification, an external USD price, or a valid transaction blockTime is missing.
- `ONCHAIN_FILTER_FAIL`: vaults and mints were verified and the on-chain balance estimate plus transaction blockTime failed the configured thresholds.
- `ONCHAIN_FILTER_PASS`: exact pool match, supported vault/mint verification, external indexed prices, and transaction blockTime all passed the configured thresholds.

Only `ONCHAIN_FILTER_PASS` is considered to have passed this verification stage. It is still a paper/simulation candidate, not an executable arbitrage opportunity or profit guarantee. The USD estimate is based on on-chain balances multiplied by third-party indexed prices, not a native price oracle. The age is the transaction blockTime and is not an independent read of the pool's creation slot.

Discovery pagination is capped at five GeckoTerminal pages per refresh to balance broader coverage against public API rate limits. It remains an indexer-based discovery layer; WebSocket event hints and protocol-specific decoders are separate sources and must not be treated as complete coverage.


## Two-sided cross-DEX quote engine (SOL-only)

Run a read-only, DEX-restricted round-trip quote simulation using wrapped SOL (WSOL) as the starting and ending asset:

\`\`\`sh
cd ~/hapsarasolana-arbitrage-bot/simulation
python cross_dex_arb.py --list-dexes
python cross_dex_arb.py \\\
  --base-mint TOKEN_MINT \\\
  --amount 0.1 \\\
  --dex-a Raydium \\\
  --dex-b "Orca V2" \\\
  --network-fee-sol 0.00001 \\\
  --priority-fee-sol 0.00002 \\\
  --safety-buffer-sol 0.00002
\`\`\`

The quote mint is fixed to WSOL (`So11111111111111111111111111111111111111112`) and 9 decimals. The amount is human SOL, not lamports. Network fee, priority fee, and safety buffer are entered directly in SOL. No SOL/USD price is requested or used. The Jupiter API key remains optional and must be supplied only through the `JUPITER_API_KEY` environment variable.

The engine makes four sequential, quote-only requests: both legs for A-buy/B-sell and both legs for B-buy/A-sell. Each leg is restricted to one DEX label using Jupiter Swap API v1 `GET /quote`. It checks the returned route-plan labels and never supplies `taker` or calls transaction-building or execution endpoints.

Net estimate:
1. Use the buy leg's slippage-adjusted `otherAmountThreshold` as the sell leg's input amount.
2. Use the sell leg's `otherAmountThreshold` as conservative final output.
3. Subtract configured network fee, priority fee, and safety buffer directly in SOL.
4. Report both directions in SOL; positive paper results require conservative output to exceed starting capital plus estimated costs.

DEX fees are already reflected in Jupiter's quote output and must not be subtracted twice. Costs are user estimates, not measured transaction fees. Quotes are separate and non-atomic; a positive paper result is not guaranteed profit or permission to trade. No wallet, private key, signer, transaction builder, transaction sender, or withdrawal is used.

This repository branch contains an offline swap estimator and a separate read-only new-pool discovery script. It is not an executable trading bot.

## Safety
- The estimator uses synthetic sample data only.
- The pool scanner makes read-only HTTPS requests to GeckoTerminal's public API.
- The candidate-analysis module makes read-only Solana HTTPS RPC calls to fetch transaction metadata. No wallet, private key, transaction builder, signer, or sender is included.
- No swaps or withdrawals are sent.
- Price differences from the scanner are watchlist indicators, not executable arbitrage quotes or guaranteed profit.

## Requested filters
- Minimum pool TVL: $200
- Pool age: 0–15 minutes
- DEXs: Raydium, Orca, Meteora
- The offline estimator's sample route is USDC → SOL → USDC across two synthetic pools.
- The estimator subtracts estimated network and priority fee costs.

## Install / run in UserLAnd or Linux
From the repository root:
```sh
cd simulation
python3 -m unittest discover -s tests -v
python3 solana_arb_sim.py
```

## Read-only new-pool scanner
The scanner uses GeckoTerminal's public Solana `new_pools` endpoint. It filters indexed pools by DEX, reported USD reserve, and pool creation time:
```sh
cd ~/hapsarasolana-arbitrage-bot/simulation
python3 -m unittest discover -s tests -v
python3 new_pool_scanner.py --once
```

To keep scanning, run:
```sh
python3 new_pool_scanner.py
```
Stop it with `Ctrl+C`. The default polling interval is 65 seconds to respect public API caching/rate limits. Do not set it below 60 seconds.

### Scanner limitations
- GeckoTerminal is a third-party indexer; its public API is cached (documented as about one minute) and may not show every pool immediately or at all.
- The scanner now fetches up to five pages per refresh, deduplicates pool addresses, and merges included token/DEX metadata. This improves coverage but still cannot guarantee every pool is indexed.
- Reported reserve USD and pool age are indexer data, not independently verified on-chain balances.
- Cross-DEX price spread is only a watchlist signal. It does not account for route-specific swap fees, slippage, liquidity depth at the requested trade size, priority fees, or atomic execution risk.
- No trade, withdrawal, wallet connection, or Telegram notification is implemented.
- Do not use these signals to place trades. On-chain pool decoding and fresh executable quotes would need a separate audit and simulation.

## API reference
GeckoTerminal API v2 documentation: https://api.geckoterminal.com/docs/index.html


## Solana RPC WebSocket watcher (event-driven, read-only)

This is an additional early-stage watcher. Its default watchlist covers multiple Raydium pool types (AMM v4, CPMM/standard AMM, CLMM, Stable AMM and LaunchLab), Orca (Whirlpools and legacy Token Swap), Meteora (DLMM, DBC and DAMM v2), plus Pump.fun, PumpSwap, Phoenix, OpenBook v2 and Lifinity v1/v2. It reports log messages whose text resembles pool initialization:
```sh
cd ~/hapsarasolana-arbitrage-bot/simulation
python3 -m pip install -r requirements-websocket.txt
python3 -m unittest discover -s tests -v
```

Configure the WebSocket endpoint in your shell (use the WSS endpoint supplied by your Solana RPC provider; do not put credentials in source files):
```sh
export SOLANA_WS_URL='wss://YOUR_PROVIDER_ENDPOINT'
python3 solana_rpc_websocket.py
```

Stop with `Ctrl+C`. The watcher is event-driven: it prints when subscribed transactions arrive, rather than polling every 10 seconds. A public RPC endpoint may impose connection/subscription limits; a provider plan with WebSocket support is recommended.

Optional: print all transactions logged by the watched programs (can be very noisy):
```sh
python3 solana_rpc_websocket.py --all-events
```

Optional: override the program list using comma-separated `NAME=PROGRAM_ID` entries:
```sh
python3 solana_rpc_websocket.py --programs 'Raydium CPMM=PROGRAM_ID,Orca=PROGRAM_ID'
```

### Important WebSocket limitations
- The watcher flags likely pool-creation transactions using log-text hints. The transaction decoder now recognizes PumpSwap `create_pool` instructions and their account positions. Other DEX-specific instruction/account layouts are not decoded. The candidate pipeline still requires an exact pool-address match against the paginated indexer feed; it never infers a pool from token mints alone.
- A log notification alone does not provide trustworthy pool TVL or pool age. With candidate analysis enabled, the $200 / 0–15 minute filters are applied to matched GeckoTerminal indexer records, not independently verified on-chain vault balances.
- The watchlist includes pool programs and launch/bonding-curve programs; not every watched program represents a conventional AMM pool. Program IDs and log formats can evolve. Verify IDs against protocol documentation before changing them.
- WebSocket subscriptions are near-real-time event notifications, not a guarantee that every new pool is captured. Provider retention, commitment level, reconnect gaps, rate limits, and protocol coverage matter.
- This watcher never signs or sends a transaction, never accesses a wallet, and never performs withdrawals.


## End-to-end candidate analysis (read-only)

New modules:
- `transaction_decoder.py`: generic extraction of account keys, token mints, program IDs and transaction metadata from `getTransaction` JSON.
- `candidate_pipeline.py`: fetches candidate transactions, requires an exact account-key match to an indexed new pool, and applies the $200 / 15-minute indexer filters.
- `solana_rpc_websocket.py --analyze-candidates`: connects the event watcher to the candidate pipeline.

Configure both private endpoints in your shell:
```sh
export SOLANA_WS_URL='wss://YOUR_PROVIDER_ENDPOINT'
export SOLANA_RPC_URL='https://YOUR_PROVIDER_ENDPOINT'
python -u solana_rpc_websocket.py --analyze-candidates --min-tvl 200 --max-age-minutes 15
```

This pipeline is an intermediate verification layer, not a venue-complete on-chain pool decoder. The generic decoder does not infer pool addresses from mints. An exact transaction account-key / indexer pool-address match is required. TVL and age are still indexer-reported, not independently recomputed from on-chain vault balances. Phoenix/OpenBook require order-book-specific decoding. No wallet, signer, transaction builder, swap, or withdrawal is included.


## PumpSwap create_pool instruction decoder

The transaction decoder recognizes PumpSwap `create_pool` instructions in outer and inner instructions. It checks the PumpSwap program ID, the public IDL discriminator, and the 18-account layout, then reports pool (account 0), creator (2), base mint (3), and quote mint (4). Buy/sell instructions are not classified as pool creation.

Reference: Pump.fun public PumpSwap IDL: https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump_amm.json

The candidate pipeline report prints recognized PumpSwap `create_pool` instruction details. This is instruction-level recognition only. Output status `INSTRUCTION_CANDIDATE` does not prove the resulting pool account exists or verify vault balances, TVL, or age. The IDL/program can change; re-check it before relying on this decoder. Phoenix/OpenBook and other venue-specific decoders are not included.


## Raydium pool initialization instruction decoder

The read-only transaction decoder now recognizes:
- Raydium AMM v4 `initialize2` (legacy one-byte tag 1, 25-byte instruction data, 21 accounts).
- Raydium CPMM `Initialize` (Anchor discriminator `afaf6d1f0d989bed`, 32-byte instruction data, 20 accounts).

It reports the pool, creator, token mints, and vault accounts using the documented account positions. It does not decode Raydium CPMM `InitializeWithPermission` yet. A recognized instruction is only an instruction candidate; it does not verify that the resulting pool exists or independently verify TVL, reserves, or age.

References:
- Raydium AMM v4 source: https://github.com/raydium-io/raydium-amm/blob/master/program/src/instruction.rs
- Raydium CPMM official instruction reference: https://github.com/raydium-io/raydium-docs-v1/blob/main/products/cpmm/instructions.mdx


## Orca Whirlpools pool initialization decoder

The read-only transaction decoder recognizes three Orca Whirlpool pool initialization instructions:
- `initialize_pool`: discriminator `5fb40aac54aee828`, 11 required accounts.
- `initialize_pool_v2`: discriminator `cf2d57f21b3fcc43`, 14 required accounts.
- `initialize_pool_with_adaptive_fee`: discriminator `8f5e604cac7c77c7`, 16 required accounts.

It extracts the Whirlpool address, funder, ordered token mints, and token vaults from the documented account positions. Remaining accounts are permitted, so the decoder checks a minimum account count rather than requiring an exact count. These are instruction candidates only; pool state, successful account creation, TVL, vault balances, and age are not independently verified.

References:
- Orca Whirlpools client SDK: https://orca-so.github.io/whirlpools/ts/modules/_orca-so_whirlpools-client.html
- Orca generated InitializePool V2 account layout and discriminator: https://docs.rs/orca_whirlpools_client/latest/src/orca_whirlpools_client/generated/instructions/initialize_pool_v2.rs.html
- Orca generated adaptive-fee account layout and discriminator: https://docs.rs/orca_whirlpools_client/latest/src/orca_whirlpools_client/generated/instructions/initialize_pool_with_adaptive_fee.rs.html
- Orca InitializePool account layout: https://docs.rs/orca_whirlpools_client/latest/orca_whirlpools_client/struct.InitializePool.html


## Meteora DLMM pool initialization decoder

The read-only transaction decoder recognizes the four permissionless Meteora DLMM pair initialization instructions in the current public SDK IDL: `initialize_lb_pair`, `initialize_lb_pair2`, `initialize_customizable_permissionless_lb_pair`, and `initialize_customizable_permissionless_lb_pair2`. It extracts the LB pair, token mints, reserve accounts, and funder using the IDL account positions.

The decoder requires the exact account count for each instruction because the IDL includes optional accounts. If the count differs, it reports `ACCOUNT_COUNT_MISMATCH` and suppresses positional account fields rather than guessing shifted positions. This is instruction recognition only; it does not verify resulting account state, successful pool creation, vault balances, TVL, or age. Permissioned pair initialization is not included.

Reference: Meteora DLMM SDK public IDL: https://github.com/MeteoraAg/dlmm-sdk/blob/main/idls/dlmm.json


## Phoenix and OpenBook v2 market initialization decoders

The read-only decoder recognizes Phoenix Legacy `InitializeMarket` (native one-byte tag 100; 10 required accounts) and OpenBook v2 Anchor `createMarket` (discriminator `67e261ebc8bcfbfe`; 21 IDL account slots). It extracts the market address, creator/payer, token mints, and the relevant vault/orderbook accounts. Both outer and inner transaction instructions are inspected.

Phoenix is a CLOB/orderbook venue, not an AMM pool. OpenBook v2 optional IDL accounts occupy fixed positions, so the decoder requires the complete 21-slot account layout and suppresses positional fields on a count mismatch. Phoenix requires at least its 10 documented accounts. These outputs are market-initialization instruction candidates only; they do not verify market account state, market activation, orderbook depth, token balances, TVL, or age. The GeckoTerminal new-pools feed is not a complete source for orderbook markets.

References:
- Phoenix Legacy source and program ID: https://github.com/Ellipsis-Labs/phoenix-v1
- Phoenix InitializeMarket account layout and tag: https://docs.rs/phoenix-v1/latest/phoenix_v1/program/instruction/enum.PhoenixInstruction.html
- OpenBook v2 public IDL: https://github.com/openbook-dex/openbook-v2/blob/master/idl/openbook_v2.json
- OpenBook v2 program ID and deployment information: https://github.com/openbook-dex/openbook-v2


## Read-only on-chain AMM vault verification

The candidate pipeline now performs an additional read-only check when a decoded
pool-initialization instruction provides a supported pair of vault accounts:
- Raydium AMM v4 and CPMM
- Orca Whirlpools
- Meteora DLMM
- PumpSwap AMM `create_pool` (base and quote vault accounts from instruction positions 9 and 10)

It requests both vaults with Solana RPC `getMultipleAccounts` using
`encoding=jsonParsed` and `commitment=confirmed`. The verifier requires two
parsed SPL Token or Token-2022 accounts, checks that their mint addresses match
the pool's two expected mints, and reads raw token amounts and decimals.

The optional USD estimate multiplies those on-chain token balances by
GeckoTerminal's indexed base/quote token prices. Therefore:
- Token balances and mint identities are read from on-chain account data.
- USD prices are external/indexer-provided; the resulting USD value is an estimate,
  not an independently sourced oracle valuation.
- Pool creation age uses the candidate transaction's Solana `blockTime` when
  available. If it is unavailable, the report leaves the combined filter result
  unset and retains the separate indexer age.
- `combined_filter_pass` is only calculated when both the USD estimate and
  transaction block time are available. It applies the configured minimum USD
  threshold and maximum age.
- RPC failures, missing vaults, unexpected token mints, or unsupported layouts
  are reported as unverified; they are never treated as passing.

PumpSwap's current decoder does not yet expose a verified vault pair, and Phoenix
and OpenBook are order-book markets rather than AMM pools. Those venues are not
included in this vault-balance verification stage. A recognized initialization
instruction alone is not proof of a live pool or market.

No wallet is connected and no transaction is built, signed, submitted, or withdrawn.


## Strict candidate eligibility statuses (updated)

The candidate pipeline distinguishes indexer filtering from actual on-chain verification:
- `DECODED_NOT_MATCHED`: transaction decoded, but no exact pool-address match was found. Token mints are never used as a substitute.
- `INDEXER_MATCH_FILTER_FAIL`: exact address matched, but indexed TVL or age did not pass.
- `ONCHAIN_UNVERIFIED`: indexer filters passed, but supported vault/mint verification, an external USD price, or a valid transaction blockTime is missing.
- `ONCHAIN_FILTER_FAIL`: vaults and mints were verified and the on-chain balance estimate plus transaction blockTime failed the configured thresholds.
- `ONCHAIN_FILTER_PASS`: exact pool match, supported vault/mint verification, external indexed prices, and transaction blockTime all passed the configured thresholds.

Only `ONCHAIN_FILTER_PASS` is considered to have passed this verification stage. It is still a paper/simulation candidate, not an executable arbitrage opportunity or profit guarantee. The USD estimate is based on on-chain balances multiplied by third-party indexed prices, not a native price oracle. The age is the transaction blockTime and is not an independent read of the pool's creation slot.

Discovery pagination is capped at five GeckoTerminal pages per refresh to balance broader coverage against public API rate limits. It remains an indexer-based discovery layer; WebSocket event hints and protocol-specific decoders are separate sources and must not be treated as complete coverage.


## Two-sided cross-DEX quote engine

Run a read-only, DEX-restricted round-trip quote simulation:

\`\`\`sh
cd ~/hapsarasolana-arbitrage-bot/simulation
python cross_dex_arb.py --list-dexes
python cross_dex_arb.py \\
  --base-mint So11111111111111111111111111111111111111112 \\
  --amount 100 \\
  --dex-a Raydium \\
  --dex-b "Orca V2"
\`\`\`

The quote token defaults to Solana USDC. The input amount is a human token
amount; the program converts it to raw units using \`--quote-decimals\` (default
6 for USDC). DEX labels must match Jupiter's current label map. The optional
\`JUPITER_API_KEY\` environment variable is read privately; do not commit it.
Without a key, keep the default request interval to respect the low keyless rate
limit.

The engine makes four sequential, quote-only requests: both legs for A-buy/B-sell
and both legs for B-buy/A-sell. Each leg is restricted to one DEX using Jupiter
Swap API v1 \`GET /quote\` and \`dexes=<label>\`. It requires a direct route and
checks the returned route-plan labels. It never supplies \`taker\` and never
calls \`/swap\`, \`/build\`, \`/order\`, \`/execute\`, or transaction submission.

Net estimate:
1. Use the buy leg's slippage-adjusted \`otherAmountThreshold\` as the sell leg's
   input amount.
2. Use the sell leg's \`otherAmountThreshold\` as conservative final output.
3. Subtract configured network fee, priority fee, and safety buffer converted
   into quote-token raw units.
4. Report both directions, with a positive result only when conservative output
   exceeds starting capital plus estimated costs.

DEX fees are already reflected in Jupiter's quote output and must not be
subtracted twice. Costs are user estimates, not measured transaction fees.
Quotes are separate and non-atomic; this cannot guarantee both legs could fill
at the quoted prices. A positive paper result is not a guaranteed profit or
permission to trade. No wallet, private key, signer, transaction builder, or
transaction sender is used.
