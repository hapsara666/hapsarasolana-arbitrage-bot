import unittest
from datetime import datetime, timezone

from new_pool_scanner import eligible_pools, indicative_spreads, parse_pool


NOW = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
INCLUDED = [
    {"id": "raydium", "type": "dex", "attributes": {"name": "Raydium"}},
    {"id": "orca", "type": "dex", "attributes": {"name": "Orca"}},
    {"id": "meteora", "type": "dex", "attributes": {"name": "Meteora"}},
    {"id": "solana_MINT_A", "type": "token", "attributes": {"address": "MINT_A", "symbol": "ABC"}},
    {"id": "solana_USDC", "type": "token", "attributes": {"address": "USDC", "symbol": "USDC"}},
]


def pool(pool_id, dex_id, tvl, created_at, price):
    return {
        "id": f"solana_{pool_id}",
        "type": "pool",
        "attributes": {
            "address": pool_id,
            "name": "ABC / USDC",
            "reserve_in_usd": str(tvl),
            "pool_created_at": created_at,
            "base_token_price_usd": str(price),
        },
        "relationships": {
            "dex": {"data": {"id": dex_id, "type": "dex"}},
            "base_token": {"data": {"id": "solana_MINT_A", "type": "token"}},
            "quote_token": {"data": {"id": "solana_USDC", "type": "token"}},
        },
    }


class NewPoolScannerTests(unittest.TestCase):
    def setUp(self):
        self.raydium = pool("POOL_R", "raydium", 500, "2026-12-10T00:00:00Z", 1.00)
        self.orca = pool("POOL_O", "orca", 750, "2026-12-09T23:58:00Z", 1.05)

    def test_parses_supported_pool(self):
        result = parse_pool(self.raydium, INCLUDED, NOW)
        self.assertIsNotNone(result)
        self.assertEqual(result.dex, "Raydium")
        self.assertEqual(result.base_mint, "MINT_A")

    def test_filters_tvl_and_age(self):
        low_tvl = pool("POOL_LOW", "meteora", 249.99, "2026-12-10T00:00:00Z", 1)
        old = pool("POOL_OLD", "raydium", 900, "2026-12-09T23:54:59Z", 1)
        future = pool("POOL_FUTURE", "orca", 900, "2026-12-10T00:00:10Z", 1)
        result = eligible_pools(
            [self.raydium, self.orca, low_tvl, old, future], INCLUDED, NOW
        )
        self.assertEqual({item.address for item in result}, {"POOL_R", "POOL_O"})

    def test_only_supported_dexes_are_kept(self):
        other = pool("POOL_OTHER", "unknown-dex", 900, "2026-12-10T00:00:00Z", 1)
        self.assertIsNone(parse_pool(other, INCLUDED, NOW))

    def test_spread_is_indicative_and_cross_dex(self):
        found = eligible_pools([self.raydium, self.orca], INCLUDED, NOW)
        signals = indicative_spreads(found)
        self.assertEqual(len(signals), 1)
        self.assertAlmostEqual(signals[0]["indicative_spread_pct"], 5.0)
        self.assertIn("not an executable quote", signals[0]["warning"].lower())


if __name__ == "__main__":
    unittest.main()
