import unittest
from solana_arb_sim import Pool, eligible_pools, simulate_two_pool_route

class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.a = Pool("Raydium", "SOL", "USDC", 100, 15000, 25, 2)
        self.b = Pool("Orca", "SOL", "USDC", 100, 15200, 30, 3)

    def test_tvl_uses_both_reserves(self):
        self.assertEqual(self.a.tvl_usd(150), 30000)

    def test_minimum_liquidity_and_age(self):
        low = Pool("Meteora", "SOL", "USDC", .5, 75, 30, 1)
        old = Pool("Orca", "SOL", "USDC", 100, 15000, 30, 16)
        self.assertEqual(eligible_pools([self.a, low, old]), [self.a])

    def test_costs_subtracted(self):
        result = simulate_two_pool_route(self.a, self.b, 100)
        self.assertAlmostEqual(result["net_profit_usd"], result["gross_profit_usd"] - .03)
        self.assertFalse(result["transactions_sent"])

    def test_invalid_reserve_rejected(self):
        bad = Pool("Orca", "SOL", "USDC", 0, 1, 30, 1)
        with self.assertRaises(ValueError):
            bad.validate()

    def test_invalid_fee_rejected(self):
        bad = Pool("Orca", "SOL", "USDC", 1, 1, 10000, 1)
        with self.assertRaises(ValueError):
            bad.validate()

if __name__ == "__main__":
    unittest.main()
