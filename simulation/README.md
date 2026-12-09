# Offline Solana arbitrage simulation

This is a standalone offline estimator, not a live arbitrage bot.

## Safety
- SIMULATION_ONLY = true
- MAINNET_EXECUTION_ENABLED = false
- LIVE_RPC_ENABLED = false
- No Solana SDK, RPC client, wallet, private key, transaction builder, signer, or sender.
- Sample pool data is synthetic. Results are estimates, not executable quotes or guaranteed profit.

## Requested filters
- Minimum pool TVL: $250
- Pool age: 0–5 minutes
- Example DEX labels: Raydium, Orca, Meteora
- Sample route: USDC → SOL → USDC across two synthetic pools
- Net estimate subtracts network and priority fee estimates.

## Run in UserLAnd / Linux
From repository root:
```sh
cd simulation
python3 -m unittest discover -s tests -v
python3 solana_arb_sim.py
```

This version does not discover live pools or connect to Solana. DEX adapters, live pool discovery, and on-chain quote validation are separate future work and must be audited before any live use.
