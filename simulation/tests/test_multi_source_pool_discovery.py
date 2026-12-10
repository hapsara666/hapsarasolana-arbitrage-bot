import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import multi_source_pool_discovery as discovery


NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
USDC = discovery.DEFAULT_QUOTE_MINT
TOKEN = "TOKEN_MINT"


class MultiSourceDiscoveryTests(unittest.TestCase):
    def test_timestamp_supports_seconds_milliseconds_and_iso(self):
        expected = NOW.timestamp() - 60
        self.assertAlmostEqual(discovery._timestamp_seconds(expected), expected)
        self.assertAlmostEqual(discovery._timestamp_seconds(expected * 1000), expected)
        self.assertAlmostEqual(
            discovery._timestamp_seconds("2026-12-10T11:59:00Z"), expected
        )

    @patch("multi_source_pool_discovery._get_json")
    def test_raydium_pool_list_normalizes_quote_orientation(self, mocked_get):
        mocked_get.return_value = {
            "success": True,
            "data": {"data": [{
                "id": "RAY_POOL",
                "mintA": {"address": USDC, "symbol": "USDC"},
                "mintB": {"address": TOKEN, "symbol": "ABC"},
                "tvl": 900,
                "openTime": NOW.timestamp() - 120,
                "price": 1.25,
            }]},
        }
        stats = {}
        pools = discovery.fetch_raydium_pools(now=NOW, diagnostics=stats)
        self.assertEqual(len(pools), 1)
        self.assertEqual(pools[0].address, "RAY_POOL")
        self.assertEqual(pools[0].base_mint, TOKEN)
        self.assertEqual(pools[0].quote_mint, USDC)
        self.assertEqual(pools[0].dex_id, "raydium")
        self.assertEqual(pools[0].age_seconds, 120)
        self.assertEqual(stats["records_seen"], 1)
        self.assertEqual(stats["quote_pair_matched"], 1)
        self.assertEqual(stats["accepted"], 1)

    @patch("multi_source_pool_discovery._get_json")
    def test_raydium_queries_known_token_mint_pair(self, mocked_get):
        mocked_get.return_value = {"success": True, "data": {"data": []}}
        discovery.fetch_raydium_pools(
            seed_mints=[TOKEN], now=NOW, request_interval=0
        )
        # Empty seeded results intentionally trigger the liquidity-list fallback.
        # Inspect the first request, not call_args (which points at the fallback).
        requested_url = mocked_get.call_args_list[0].args[0]
        self.assertIn("/pools/info/mint?", requested_url)
        params = parse_qs(urlparse(requested_url).query)
        self.assertEqual(params["mint1"], [min(TOKEN, USDC)])
        self.assertEqual(params["mint2"], [max(TOKEN, USDC)])

    def test_seed_selection_round_robins_across_dexes(self):
        pools = [
            discovery.DiscoveredPool(
                dex="Pump.fun", dex_id="pump-fun", address="P1", pair="A/SOL",
                base_mint="PUMP_A", base_symbol="A", quote_symbol="SOL",
                tvl_usd=500, age_seconds=30, base_price_usd=None, quote_mint=USDC,
            ),
            discovery.DiscoveredPool(
                dex="Pump.fun", dex_id="pump-fun", address="P2", pair="B/SOL",
                base_mint="PUMP_B", base_symbol="B", quote_symbol="SOL",
                tvl_usd=500, age_seconds=40, base_price_usd=None, quote_mint=USDC,
            ),
            discovery.DiscoveredPool(
                dex="Orca", dex_id="orca", address="O1", pair="C/SOL",
                base_mint="ORCA_C", base_symbol="C", quote_symbol="SOL",
                tvl_usd=500, age_seconds=50, base_price_usd=None, quote_mint=USDC,
            ),
            discovery.DiscoveredPool(
                dex="Raydium", dex_id="raydium", address="R1", pair="D/SOL",
                base_mint="RAY_D", base_symbol="D", quote_symbol="SOL",
                tvl_usd=500, age_seconds=60, base_price_usd=None, quote_mint=USDC,
            ),
        ]
        selected = discovery._select_diverse_seed_mints(
            pools, quote_mint="WSOL", limit=3
        )
        self.assertEqual(selected, ["ORCA_C", "PUMP_A", "RAY_D"])

    def test_seed_selection_prefers_wsol_pools_within_each_dex(self):
        pools = [
            discovery.DiscoveredPool(
                dex="Pump.fun", dex_id="pump-fun", address="P_USDC",
                pair="A/USDC", base_mint="TOKEN_USDC", base_symbol="A",
                quote_symbol="USDC", tvl_usd=9000, age_seconds=5,
                base_price_usd=None, quote_mint="USDC",
            ),
            discovery.DiscoveredPool(
                dex="Pump.fun", dex_id="pump-fun", address="P_SOL",
                pair="B/SOL", base_mint="TOKEN_SOL", base_symbol="B",
                quote_symbol="SOL", tvl_usd=100, age_seconds=60,
                base_price_usd=None, quote_mint="WSOL",
            ),
        ]
        selected = discovery._select_diverse_seed_mints(
            pools, quote_mint="WSOL", limit=1
        )
        self.assertEqual(selected, ["TOKEN_SOL"])
        diag = discovery._seed_selection_diagnostics(pools, selected)
        self.assertEqual(diag["selected_mint_count"], 1)
        self.assertEqual(diag["selected_mints_by_dex"], {"pump-fun": 1})

    def test_base_mint_coverage_finds_overlaps_before_filters(self):
        def make_pool(dex_id, address, mint, quote="WSOL"):
            return discovery.DiscoveredPool(
                dex=dex_id, dex_id=dex_id, address=address, pair=f"{mint}/SOL",
                base_mint=mint, base_symbol=mint, quote_symbol="SOL",
                tvl_usd=50, age_seconds=999999, base_price_usd=None,
                quote_mint=quote,
            )
        coverage = discovery._base_mint_coverage([
            make_pool("raydium", "R1", "SHARED"),
            make_pool("orca", "O1", "SHARED"),
            make_pool("pump-fun", "P1", "PUMP_ONLY"),
            make_pool("meteora", "M1", "OTHER_QUOTE", quote="USDC"),
        ], "WSOL")
        self.assertEqual(coverage["by_dex_id"]["raydium"]["unique_base_mints"], 1)
        self.assertEqual(coverage["shared_base_mints_across_dex_ids"], [
            {"base_mint": "SHARED", "dex_ids": ["orca", "raydium"], "pool_count": 2}
        ])

    def test_seed_selection_prioritizes_explicit_mints_and_deduplicates(self):
        pools = [
            discovery.DiscoveredPool(
                dex="Raydium", dex_id="raydium", address="R1", pair="A/SOL",
                base_mint="A", base_symbol="A", quote_symbol="SOL",
                tvl_usd=500, age_seconds=60, base_price_usd=None, quote_mint=USDC,
            ),
        ]
        selected = discovery._select_diverse_seed_mints(
            pools, ["CUSTOM", "CUSTOM"], quote_mint="WSOL", limit=3
        )
        self.assertEqual(selected, ["CUSTOM", "A"])

    @patch("multi_source_pool_discovery._get_json")
    def test_raydium_falls_back_to_liquidity_list_when_seed_queries_are_empty(self, mocked_get):
        mocked_get.side_effect = [
            {"success": True, "data": {"data": []}},
            {"success": True, "data": {"data": [{
                "id": "RAY_FALLBACK",
                "mintA": {"address": TOKEN, "symbol": "ABC"},
                "mintB": {"address": USDC, "symbol": "USDC"},
                "tvl": 1200,
                "openTime": NOW.timestamp() - 90,
            }]}},
        ]
        stats = {}
        pools = discovery.fetch_raydium_pools(
            seed_mints=[TOKEN], now=NOW, request_interval=0, diagnostics=stats
        )
        self.assertEqual([pool.address for pool in pools], ["RAY_FALLBACK"])
        self.assertEqual(stats["queries_made"], 2)
        self.assertEqual(stats["fallback_used"], "liquidity_sorted_pool_list")
        self.assertEqual(stats["accepted"], 1)
        self.assertIn("/pools/info/list?", mocked_get.call_args.args[0])

    @patch("multi_source_pool_discovery._get_json")
    def test_raydium_skips_unknown_age_and_non_quote_pair(self, mocked_get):
        mocked_get.return_value = {
            "success": True,
            "data": {"data": [
                {"id": "NO_AGE", "mintA": {"address": TOKEN, "symbol": "ABC"},
                 "mintB": {"address": USDC, "symbol": "USDC"}, "tvl": 900},
                {"id": "OTHER_QUOTE", "mintA": {"address": TOKEN, "symbol": "ABC"},
                 "mintB": {"address": "OTHER", "symbol": "OTHER"}, "tvl": 900,
                 "openTime": NOW.timestamp() - 20},
            ]},
        }
        stats = {}
        self.assertEqual(discovery.fetch_raydium_pools(now=NOW, diagnostics=stats), [])
        self.assertEqual(stats["records_seen"], 2)
        self.assertEqual(stats["quote_pair_matched"], 1)
        self.assertEqual(stats["quote_pair_mismatch"], 1)
        self.assertEqual(stats["missing_open_time"], 1)

    @patch("multi_source_pool_discovery._get_json")
    def test_dexscreener_expands_token_pairs_and_deduplicates(self, mocked_get):
        pair = {
            "chainId": "solana", "dexId": "orca", "pairAddress": "ORCA_POOL",
            "baseToken": {"address": USDC, "symbol": "USDC"},
            "quoteToken": {"address": TOKEN, "symbol": "ABC"},
            "liquidity": {"usd": 700},
            "pairCreatedAt": int((NOW.timestamp() - 30) * 1000),
            "priceUsd": "2.5",
        }
        mocked_get.side_effect = [[pair], [pair]]
        pools = discovery.fetch_dexscreener_token_pools(
            [TOKEN, TOKEN], now=NOW, request_interval=0
        )
        self.assertEqual(len(pools), 1)
        self.assertEqual(pools[0].base_mint, TOKEN)
        self.assertEqual(pools[0].quote_mint, USDC)
        self.assertEqual(pools[0].dex_id, "orca")
        self.assertEqual(pools[0].age_seconds, 30)
        mocked_get.assert_called_once()

    @patch("multi_source_pool_discovery.fetch_dexscreener_token_pools")
    @patch("multi_source_pool_discovery.fetch_raydium_pools")
    @patch("multi_source_pool_discovery.fetch_new_pools")
    def test_source_failure_does_not_discard_other_sources(
        self, mocked_gecko, mocked_raydium, mocked_dex
    ):
        pool = discovery.DiscoveredPool(
            dex="Raydium", dex_id="raydium", address="R1", pair="ABC/USDC",
            base_mint=TOKEN, base_symbol="ABC", quote_symbol="USDC",
            tvl_usd=500, age_seconds=60, base_price_usd=1.0, quote_mint=USDC,
        )
        mocked_gecko.side_effect = RuntimeError("indexer unavailable")
        mocked_raydium.return_value = [pool]
        mocked_dex.return_value = []
        result = discovery.fetch_multi_source_pools(now=NOW)
        self.assertEqual([item.address for item in result["pools"]], ["R1"])
        self.assertIn("GeckoTerminal", result["source_errors"])
        self.assertEqual(result["source_counts"]["Raydium API"], 1)

    @patch("multi_source_pool_discovery.fetch_dexscreener_token_pools", return_value=[])
    @patch("multi_source_pool_discovery.fetch_raydium_pools")
    @patch("multi_source_pool_discovery.parse_pool")
    @patch("multi_source_pool_discovery.fetch_new_pools")
    def test_reports_pool_filter_diagnostics_by_dex(
        self, mocked_gecko_payload, mocked_parse, mocked_raydium, mocked_dex
    ):
        def make_pool(dex_id, address, tvl, age):
            return discovery.DiscoveredPool(
                dex=dex_id, dex_id=dex_id, address=address, pair=f"{address}/SOL",
                base_mint=f"MINT_{address}", base_symbol=address,
                quote_symbol="SOL", tvl_usd=tvl, age_seconds=age,
                base_price_usd=None, quote_mint=USDC,
            )

        gecko_pool = make_pool("orca", "ORCA_OK", 500, 30)
        mocked_gecko_payload.return_value = {"data": [{}], "included": []}
        mocked_parse.return_value = gecko_pool
        mocked_raydium.return_value = [
            make_pool("raydium", "RAY_OK", 500, 30),
            make_pool("raydium", "RAY_OLD", 500, 1200),
            make_pool("raydium", "RAY_LOW_TVL", 50, 30),
        ]

        result = discovery.fetch_multi_source_pools(
            quote_mint=USDC, min_tvl_usd=200, max_age_seconds=900, now=NOW
        )
        by_dex = result["filter_diagnostics"]["filter_diagnostics_by_dex"]
        self.assertEqual(by_dex["raydium"], {
            "unique_after_dedup": 3, "below_min_tvl": 1,
            "too_old": 1, "future_or_negative_age": 0, "eligible": 1,
        })
        self.assertEqual(by_dex["orca"]["eligible"], 1)
        self.assertEqual(
            result["filter_diagnostics"]["source_records_by_dex"],
            {"orca": 1, "raydium": 3},
        )

    def test_rejects_negative_dexscreener_interval(self):
        with self.assertRaises(ValueError):
            discovery.fetch_dexscreener_token_pools(
                [TOKEN], request_interval=-1, now=NOW
            )


if __name__ == "__main__":
    unittest.main()
