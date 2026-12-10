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

The bridge deliberately rejects non-null transfer-fee parameters. The current
Python snapshot decoder has not yet verified mint account ownership/extensions,
so it is not safe to assume Token-2022 transfer fees are absent. This bridge
also does not validate Solana account addresses or snapshot slots itself;
those remain the Python adapter's responsibility.

Example:

```sh
printf '%s' "$ORCA_QUOTE_INPUT_JSON" | ./target/release/orca_quote_bridge
```

A successful result contains raw integer amounts: estimated output, minimum
output after slippage, trade fee, and fee-rate bounds. No human-token decimal
conversion is performed here.

**Important:** this is a quote-math component only, not a transaction simulator
or proof of executable arbitrage. It must not be marked quote-eligible until
the caller verifies coherent account provenance, pool/tick-array sequence,
current timestamp, mint programs, and any transfer-fee extensions. The bridge
sets `simulation_only=true` and `transactions_sent=false` in all responses.

## Upstream

Pinned to Orca `orca_whirlpools_core = 2.1.1`, with source:
https://github.com/orca-so/whirlpools/tree/main/rust-sdk/core
