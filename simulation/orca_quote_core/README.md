# Orca Whirlpool quote bridge (read-only)

This isolated Rust binary calls only Orca's official `orca_whirlpools_core`
exact-input quote function. It does not depend on Solana RPC, wallet, signer,
instruction builders, transaction senders, or withdrawal code.

## Build

From the repository root:

```sh
cd simulation/orca_quote_core
cargo build --release
```

## Input contract

The binary reads one JSON object from stdin and writes one JSON result to
stdout. The input is a validated snapshot converted to the facade shape:

- `pool`: the decoded Whirlpool fields, including the three reward entries.
  `fee_tier_index_seed` is supplied as its little-endian integer value.
- `tick_arrays`: one to six contiguous arrays in ascending start-index order,
  each with exactly 88 decoded ticks and all three reward-growth values.
- `oracle`: required for adaptive-fee pools; null for fixed-fee pools.
- `quote`: `token_in_raw`, `specified_token_a`, `slippage_tolerance_bps`,
  and a caller-supplied `timestamp_unix`.

The bridge deliberately rejects non-null transfer-fee parameters. The Python
snapshot decoder now validates classic SPL Token mint ownership, initialization,
fixed 82-byte layout, and pool mint ordering. Token-2022 mints are rejected
until extension-aware fee handling is implemented. The Python adapter
(`simulation/orca_quote_adapter.py`) converts a decoded snapshot into the
strict bridge input and invokes the local binary without a shell.

Example:

```sh
printf '%s' "$ORCA_QUOTE_INPUT_JSON" | ./target/release/orca_quote_bridge
```

A successful result contains raw integer amounts: estimated output, minimum
output after slippage, trade fee, and fee-rate bounds. No human-token decimal
conversion is performed here.

**Important:** the adapter currently returns `quote_eligible=false` even when
the core produces a mathematical quote. Vault token-account mint/owner/balance
checks and live snapshot slot-age validation are not yet integrated. This is
not a transaction simulator or proof of executable arbitrage. Token-2022 and
transfer-fee extensions remain unsupported. The bridge sets
`simulation_only=true` and `transactions_sent=false` in all responses.

## Upstream

Pinned to Orca `orca_whirlpools_core = 2.1.1`, with source:
https://github.com/orca-so/whirlpools/tree/main/rust-sdk/core
