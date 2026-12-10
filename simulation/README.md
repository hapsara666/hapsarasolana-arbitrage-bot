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

The automatic cross-DEX scanner also filters the **base token mint decimals** independently of WSOL. Defaults are 6–9 decimals and can be changed with `--min-token-decimals` / `--max-token-decimals`. WSOL remains fixed at 9 decimals. Mint decimals are read with read-only Solana RPC `getMultipleAccounts` (`jsonParsed`) and unknown/unreadable mints are excluded rather than assumed valid. Set `SOLANA_RPC_URL` to your HTTPS RPC provider endpoint; if unset, the scanner falls back to the public Solana mainnet RPC, which may be rate-limited. Keep provider credentials in environment variables and never paste them into chat or commit them.

The engine makes four sequential, quote-only requests: both legs for A-buy/B-sell and both legs for B-buy/A-sell. Each leg is restricted to one DEX label using Jupiter Swap API v1 `GET /quote`. It checks the returned route-plan labels and never supplies `taker` or calls transaction-building or execution endpoints.

Net estimate:
1. Use the buy leg's slippage-adjusted `otherAmountThreshold` as the sell leg's input amount.
2. Use the sell leg's `otherAmountThreshold` as conservative final output.
3. Subtract configured network fee, priority fee, and safety buffer directly in SOL.
4. Report both directions in SOL; positive paper results require conservative output to exceed starting capital plus estimated costs.

DEX fees are already reflected in Jupiter's quote output and must not be subtracted twice. Costs are user estimates, not measured transaction fees. Quotes are separate and non-atomic; a positive paper result is not guaranteed profit or permission to trade. No wallet, private key, signer, transaction builder, transaction sender, or withdrawal is used.


## Local constant-product quote engine (read-only foundation)

```sh
cd ~/hapsarasolana-arbitrage-bot/simulation
python -m unittest discover -s tests -v
```

The new `local_quote_engine.py` module provides integer-only exact-in quote
math for a supplied, verified constant-product pool snapshot. Each snapshot
must include the exact pool address, source DEX ID, two mint addresses, raw
vault reserves, token decimals, explicitly configured pool fee (basis points),
and Solana context slot.

The quote engine:
- Calculates both swap directions from the exact two vault reserves.
- Applies the configured pool fee to input and rounds output down in raw units.
- Rejects wrong mint pairs, invalid reserves/decimals/fees, future snapshots,
  and snapshots older than the configured slot-lag limit.
- Simulates both round-trip directions across two distinct pool addresses and
  distinct source DEX IDs, with WSOL as the starting/ending asset.
- Subtracts a caller-supplied estimated total network cost in raw SOL units.
- Never fetches wallet data, constructs instructions, signs, submits, or withdraws.

Important limitations:
- This engine supports **constant-product pools only**. The automatic scanner
  can verify selected Raydium CPMM pools and attach a local single-pool quote
  preview when `SOLANA_RPC_URL` is configured. Full local cross-DEX cycle
  simulation still requires a verified quote adapter for the other venue.
- The fee must be supplied from verified protocol/pool configuration; do not
  assume one fee applies to every pool on a DEX. Exact numerator/denominator
  fees are supported for Raydium CPMM.
- A pool snapshot must come from a protocol-aware decoder that verifies the
  pool account, vault addresses, mint ownership, token-program ownership, and
  both vault balances at a coherent slot.
- It does not yet support Raydium CLMM, Orca Whirlpool, Meteora DLMM, or other
  concentrated-liquidity/bin-based curves. Those must use dedicated
  tick/bin-aware math and are explicitly rejected by this engine.
- The output is a local mathematical estimate from the supplied snapshot,
  not a simulation of a complete Solana transaction. It does not include
  compute-budget behavior, account contention, transfer hooks, Token-2022
  extensions, dynamic fees, or execution-time state changes.

The `snapshot_from_verified_vaults()` helper accepts only successful
`ONCHAIN_VAULTS_VERIFIED` or `ONCHAIN_VAULTS_VERIFIED_PRICE_UNAVAILABLE`
results from `onchain_pool_verifier.py`. It maps vault balances by mint
address, so the caller does not need to rely on RPC response ordering. The
explicit pool fee and context slot must still come from trusted, protocol-aware
metadata; this helper does not infer them.

The new unit tests cover fee arithmetic and conservative rounding, both mint
directions, verified-vault snapshot construction, stale/future snapshot
rejection, unsupported curve rejection, exact two-pool routing, and the
read-only/simulation-only flags. The GitHub integration cannot execute the
test suite; run the command above locally and inspect the actual result.


## Protocol-aware pool state decoders (read-only)

The new `protocol_pool_decoder.py` module decodes account state returned by
Solana RPC with `encoding=base64`. It verifies the account owner program,
Anchor discriminator, and expected account size before reading positional
fields.

### Raydium CPMM
- Decodes the current 637-byte `PoolState` account layout.
- Extracts the AMM config address, both vaults, both mints, token programs,
  mint decimals, swap-enabled status, accrued fee balances, and creator-fee mode.
- Decodes the 236-byte `AmmConfig` account and preserves the exact fee-rate
  integer and its 1,000,000 denominator; it does not round that rate to whole
  basis points.
- Cross-checks the pool's AMM config reference against the exact config
  account address.
- Creator-fee-enabled pools and pools with swaps disabled are not marked
  quote-eligible by the current basic fee model.

### PumpSwap
- Decodes the 287-byte `Pool` account and extracts current base/quote mints,
  vault addresses, LP supply, virtual quote reserves, and creator-fee state.
- Decodes the 949-byte `GlobalConfig` account's informational fee fields and
  buy/sell disable flags.
- Does **not** mark PumpSwap quote-eligible: current buy/sell instructions
  reference a separate `fee_config` account and protocol-specific fee-tier
  logic. Pool creator-fee fields and global-config values alone are not enough
  to safely calculate a complete swap quote.

These are account-state decoders, not live RPC fetchers. They do not yet
validate vault token-account mint/authority relationships as one atomic
snapshot, derive the PumpSwap fee-config PDA, or integrate the decoded state
into `local_quote_engine.py`. The next stage must fetch pool/config/vault
accounts at a coherent context slot, validate all relationships, and implement
the exact venue fee math before producing local swap quotes.

### Decoder tests

```sh
cd ~/hapsarasolana-arbitrage-bot/simulation
python -m unittest discover -s tests -v
```

References used for account layouts:
- Raydium CPMM PoolState and AmmConfig source:
  https://github.com/raydium-io/raydium-cp-swap/tree/master/programs/cp-swap/src/states
- PumpSwap public IDL:
  https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump_amm.json


## Coherent read-only Solana account snapshots

The new `solana_account_snapshot.py` module reads up to 100 account addresses
with one `getMultipleAccounts` RPC request using `encoding=base64`. The RPC
response's `context.slot` is retained and shared by every account in that
snapshot. Missing accounts remain explicitly marked as missing; the helper
`account_from_snapshot()` returns only an exact, existing address and rejects
missing or ambiguous matches.

Set the endpoint in the shell (never paste provider credentials into chat or
commit them), then use the module from Python:

```sh
export SOLANA_RPC_URL='https://YOUR_PROVIDER_ENDPOINT'
cd ~/hapsarasolana-arbitrage-bot/simulation
python -m unittest discover -s tests -v
```

Example call:

```python
from solana_account_snapshot import fetch_account_snapshot, account_from_snapshot

snapshot = fetch_account_snapshot(
    ["POOL_ACCOUNT", "AMM_CONFIG_ACCOUNT", "VAULT_A", "VAULT_B"],
    commitment="confirmed",
)
print("Snapshot slot:", snapshot["context_slot"])
pool_account = account_from_snapshot(snapshot, "POOL_ACCOUNT")
```

The module does not print or persist the endpoint, sign, build, or send
transactions. It validates response shape, account count, base64 encoding,
context slot, commitment, and duplicate addresses. Account owner, discriminator,
mint, vault authority, token-program, and protocol fee checks remain the
responsibility of the protocol-specific validation layer; fetching a coherent
snapshot alone does not make a pool quote-eligible. The GitHub integration
cannot execute tests, so run the test command locally and share its output.


## Raydium CPMM same-slot account verification

`raydium_cpmm_snapshot.py` adds a read-only Raydium CPMM adapter. It first
reads the pool account to discover its config, vault, and mint addresses. It
then fetches the pool again together with those dependent accounts in one
`getMultipleAccounts` response. The final pool state, config, both vaults,
and both mint accounts therefore share one RPC context slot.

The adapter checks the Raydium program owner, pool discriminator/layout,
config linkage and fee model, pool mint identities, supported token-program
IDs, mint-account owners/decimals, vault-account owners/mints, initialized
vault state, positive raw reserves, and matching vault authorities.

The adapter also derives the canonical vault/LP-mint authority PDA
from Raydium's documented seed `vault_and_lp_mint_auth_seed` and CPMM program
ID, then requires both vault token accounts to store that exact authority.
A mismatched authority is rejected. The canonical derivation is tested against
the published Raydium CPMM authority address.

The adapter subtracts the on-chain accrued protocol, fund, and creator fee
counters from each raw vault balance before deriving the invariant reserves.
It preserves Raydium's exact trade-fee numerator and 1,000,000 denominator;
the local quote engine uses ceiling division for the fee, matching the
protocol's conservative fee rounding. The helper
`to_raydium_cpmm_quote_snapshot()` converts an eligible result into a
`ConstantProductPoolSnapshot` for local exact-in simulation.

**Safety limits:** quote conversion is blocked for Token-2022 pools because
transfer-fee and extension behavior is not modeled. Pools whose `open_time`
has not arrived are also blocked. When no current slot is supplied, the
adapter obtains it using read-only `getSlot` and enforces the snapshot
freshness limit. Creator-fee-enabled pools remain unsupported.
The adapter does not build or send transactions, and the local quote is not a
complete transaction simulation or a guarantee of executable output.

Example (run from `simulation/` after setting `SOLANA_RPC_URL` privately):

```python
from raydium_cpmm_snapshot import fetch_raydium_cpmm_snapshot

result = fetch_raydium_cpmm_snapshot(
    pool_address="RAYDIUM_CPMM_POOL_ADDRESS",
    expected_mints=("TOKEN_MINT_A", "TOKEN_MINT_B"),
    commitment="confirmed",
)
print(result["status"], result["context_slot"], result["current_slot"])
print("Quote eligible:", result["quote_eligible"])
print("Reserves:", [vault["raw_amount"] for vault in result["vaults"]])
```

The initial discovery read and final coherent read are separate RPC requests;
the final read is the only source of accepted pool/config/vault/mint values.
No transaction is built, signed, or sent. The automatic cross-DEX scanner tries the CPMM adapter first and
then the AMM v4 adapter for selected Raydium candidates when
`SOLANA_RPC_URL` is configured. Each protocol adapter independently verifies
the exact pool account and its dependent accounts before a local WSOL-to-token
exact-in preview is reported. A fallback attempt can make an additional
read-only RPC request when the pool is not CPMM. These previews are not a
two-pool arbitrage cycle; Jupiter quotes remain restricted by DEX label and
are not guaranteed to use the indexed pool addresses.


## Raydium AMM v4 account verification (read-only foundation)

The protocol_pool_decoder.py module now decodes the 752-byte Raydium AMM v4
LiquidityStateV4/AmmInfo state using the public SDK layout.
raydium_amm_v4_snapshot.py performs a first pool read to discover
vault/mint addresses, then reads the pool and all four dependent token accounts
together at one final RPC context slot. It verifies:
- The AMM v4 program owner and exact 752-byte state size.
- The canonical shared "amm authority" PDA and the pool's stored bump.
- Classic SPL Token mint and vault account ownership, mint identities,
  initialized state, decimals, and vault authority.
- The pool's on-chain swap fee and PnL-share fractions, without substituting
  the usual 0.25% default.
- Positive reserves after subtracting the on-chain need_take_pnl counters.
- The enum-based AMM status and pool_open_time gate.

The adapter now enables a read-only local exact-in quote after all account,
status, open-time, and freshness checks pass. The quote follows the on-chain
SwapBaseIn path: calculate the gross swap fee with ceiling division using the
pool's exact swap_fee_numerator / swap_fee_denominator, subtract it from input,
then calculate constant-product output with integer division rounded down.
Both reserve sides first subtract their on-chain need_take_pnl counters. The
PnL-share fraction is retained as verified pool metadata; it is not charged as
a second input fee by the SwapBaseIn path. No OpenBook reserve contribution is
assumed. Token-2022 remains unsupported.

Example (after obtaining a verified result from fetch_raydium_amm_v4_snapshot):

```python
from raydium_amm_v4_snapshot import (
    fetch_raydium_amm_v4_snapshot,
    quote_raydium_amm_v4_exact_in,
)

verified = fetch_raydium_amm_v4_snapshot(
    pool_address="RAYDIUM_AMM_V4_POOL_ADDRESS",
    commitment="confirmed",
)
quote = quote_raydium_amm_v4_exact_in(
    verified,
    input_mint=verified["pool_state"]["base_mint"],
    output_mint=verified["pool_state"]["quote_mint"],
    amount_in_raw=100_000_000,
    current_slot=verified["current_slot"],
)
print(quote["output_amount_raw"], quote["pool_fee_raw"])
```

This is a single-pool mathematical quote, not a complete transaction or a
two-pool arbitrage cycle. It does not account for transaction contention,
compute limits, transfer hooks, Token-2022 extensions, or state changes after
the snapshot. No wallet, instruction builder, signer, transaction sender, or
withdrawal is used.

The new tests cover state decoding, fee fields, PDA derivation, mint/vault
validation, PnL-adjusted reserves, status gating, stale snapshots, and the
two-read/one-final-context fetch pattern.

References:
- Raydium AMM v4 account layout and status: https://github.com/raydium-io/raydium-docs-v1/blob/main/products/amm-v4/accounts.mdx
- Raydium AMM v4 fee fields and PnL accounting: https://github.com/raydium-io/raydium-docs-v1/blob/main/products/amm-v4/fees.mdx
- Raydium SDK v2 LiquidityStateV4 layout: https://github.com/raydium-io/raydium-sdk-V2/blob/master/src/raydium/liquidity/layout.ts
