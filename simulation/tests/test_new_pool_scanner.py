import json
import unittest
from urllib.error import HTTPError
from unittest.mock import patch
from datetime import datetime, timezone

from new_pool_scanner import eligible_pools, indicative_spreads, parse_pool, fetch_new_pools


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
        low_tvl = pool("POOL_LOW", "meteora", 199.99, "2026-12-10T00:00:00Z", 1)
        old = pool("POOL_OLD", "raydium", 900, "2026-12-09T23:44:59Z", 1)
        future = pool("POOL_FUTURE", "orca", 900, "2026-12-10T00:00:10Z", 1)
        result = eligible_pools(
            [self.raydium, self.orca, low_tvl, old, future], INCLUDED, NOW
        )
        self.assertEqual({item.address for item in result}, {"POOL_R", "POOL_O"})

    def test_only_supported_dexes_are_kept(self):
        other = pool("POOL_OTHER", "unknown-dex", 900, "2026-12-10T00:00:00Z", 1)
        self.assertIsNone(parse_pool(other, INCLUDED, NOW))

    @patch("new_pool_scanner.time.sleep")
    @patch("new_pool_scanner.urlopen")
    def test_fetch_new_pools_paginates_and_deduplicates(self, mocked_urlopen, mocked_sleep):
        class Response:
            def __init__(self, payload):
                self.payload = payload
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps(self.payload).encode("utf-8")
        first = {"data": [{"id": "solana_POOL_A", "type": "pool", "attributes": {"address": "POOL_A"}}],
                 "included": [{"id": "raydium", "type": "dex", "attributes": {"name": "Raydium"}}]}
        second = {"data": [{"id": "solana_POOL_A", "type": "pool", "attributes": {"address": "POOL_A"}},
                           {"id": "solana_POOL_B", "type": "pool", "attributes": {"address": "POOL_B"}}],
                  "included": [{"id": "raydium", "type": "dex", "attributes": {"name": "Raydium"}}]}
        mocked_urlopen.side_effect = [Response(first), Response(second)]
        result = fetch_new_pools(max_pages=2)
        self.assertEqual([item["attributes"]["address"] for item in result["data"]], ["POOL_A", "POOL_B"])
        self.assertEqual(len(result["included"]), 1)
        self.assertEqual(result["pages_fetched"], 2)
        self.assertEqual(result["request_interval_seconds"], 6.1)
        mocked_sleep.assert_called_once_with(6.1)

    @patch("new_pool_scanner.time.sleep")
    @patch("new_pool_scanner.urlopen")
    def test_fetch_new_pools_keeps_completed_pages_after_rate_limit(self, mocked_urlopen, mocked_sleep):
        class Response:
            def __init__(self, payload):
                self.payload = payload
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps(self.payload).encode("utf-8")
        first = {"data": [{"id": "solana_POOL_A", "type": "pool",
                           "attributes": {"address": "POOL_A"}}], "included": []}
        mocked_urlopen.side_effect = [
            Response(first),
            HTTPError("https://api.geckoterminal.com", 429, "Too Many Requests", {}, None),
        ]
        result = fetch_new_pools(max_pages=2)
        self.assertEqual(len(result["data"]), 1)
        self.assertEqual(result["data"][0]["attributes"]["address"], "POOL_A")
        self.assertEqual(result["pages_fetched"], 1)
        self.assertIn("HTTP 429", result["pagination_warning"])
        mocked_sleep.assert_called_once_with(6.1)

    def test_fetch_new_pools_rejects_invalid_page_limit(self):
        with self.assertRaises(ValueError):
            fetch_new_pools(max_pages=0)

    def test_fetch_new_pools_rejects_too_fast_public_api_interval(self):
        with self.assertRaises(ValueError):
            fetch_new_pools(max_pages=1, request_interval=1.0)

    def test_default_gecko_page_budget_is_expanded(self):
        import new_pool_scanner
        self.assertEqual(new_pool_scanner.MAX_NEW_POOL_PAGES, 10)

    def test_spread_is_indicative_and_cross_dex(self):
        found = eligible_pools([self.raydium, self.orca], INCLUDED, NOW)
        signals = indicative_spreads(found)
        self.assertEqual(len(signals), 1)
        self.assertAlmostEqual(signals[0]["indicative_spread_pct"], 5.0)
        self.assertIn("not an executable quote", signals[0]["warning"].lower())


if __name__ == "__main__":
    unittest.main()
