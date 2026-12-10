"""Offline-only Solana arbitrage estimator. No RPC, wallet, signing, or transaction code."""
from dataclasses import dataclass
from typing import Iterable

SIMULATION_ONLY = True
MAINNET_EXECUTION_ENABLED = False
LIVE_RPC_ENABLED = False

@dataclass(frozen=True)
class Pool:
    dex: str
    base_mint: str
    quote_mint: str
    base_reserve: float
    quote_reserve: float
    fee_bps: float
    age_minutes: float

    def validate(self) -> None:
        if not self.dex or not self.base_mint or not self.quote_mint:
            raise ValueError("DEX and mint identifiers are required")
        if self.base_reserve <= 0 or self.quote_reserve <= 0:
            raise ValueError("reserves must be positive")
        if not 0 <= self.fee_bps < 10_000:
            raise ValueError("fee_bps must be in [0, 10000)")
        if self.age_minutes < 0:
            raise ValueError("pool age cannot be negative")

    def tvl_usd(self, base_price_usd: float) -> float:
        if base_price_usd <= 0:
            raise ValueError("base price must be positive")
        return self.base_reserve * base_price_usd + self.quote_reserve

    def swap(self, amount_in: float, input_is_base: bool) -> float:
        self.validate()
        if amount_in <= 0:
            raise ValueError("amount_in must be positive")
        reserve_in, reserve_out = ((self.base_reserve, self.quote_reserve)
                                   if input_is_base else (self.quote_reserve, self.base_reserve))
        amount_after_fee = amount_in * (1 - self.fee_bps / 10_000)
        return reserve_out * amount_after_fee / (reserve_in + amount_after_fee)


def eligible_pools(pools: Iterable[Pool], base_price_usd: float = 150.0,
                   min_tvl_usd: float = 200.0, max_age_minutes: float = 15.0):
    eligible = []
    for pool in pools:
        pool.validate()
        if min_tvl_usd <= pool.tvl_usd(base_price_usd) and 0 <= pool.age_minutes <= max_age_minutes:
            eligible.append(pool)
    return eligible


def simulate_two_pool_route(first: Pool, second: Pool, amount_usdc: float,
                            network_fee_usd: float = 0.01,
                            priority_fee_usd: float = 0.02):
    if first.quote_mint != "USDC" or second.quote_mint != "USDC":
        raise ValueError("both pools must use USDC as quote mint for this route")
    if first.base_mint != second.base_mint:
        raise ValueError("pools must share the same base mint")
    base_out = first.swap(amount_usdc, input_is_base=False)
    usdc_out = second.swap(base_out, input_is_base=True)
    gross = usdc_out - amount_usdc
    costs = network_fee_usd + priority_fee_usd
    return {
        "route": f"USDC -> {first.base_mint} on {first.dex} -> USDC on {second.dex}",
        "input_usdc": amount_usdc,
        "output_usdc": usdc_out,
        "gross_profit_usd": gross,
        "estimated_costs_usd": costs,
        "net_profit_usd": gross - costs,
        "simulation_only": True,
        "transactions_sent": False,
    }


def demo():
    pools = [
        Pool("Raydium", "SOL", "USDC", 100, 15_000, 25, 2),
        Pool("Orca", "SOL", "USDC", 100, 15_200, 30, 3),
        Pool("Meteora", "SOL", "USDC", 0.5, 75, 30, 1),
        Pool("Raydium", "SOL", "USDC", 100, 15_000, 25, 8),
    ]
    found = eligible_pools(pools)
    print(f"Eligible pools: {len(found)}/{len(pools)}")
    for pool in found:
        print(f"- {pool.dex}: TVL=${pool.tvl_usd(150):,.2f}, age={pool.age_minutes:.1f}m")
    if len(found) >= 2:
        result = simulate_two_pool_route(found[0], found[1], 100)
        for key, value in result.items():
            print(f"{key}: {value}")

if __name__ == "__main__":
    demo()
