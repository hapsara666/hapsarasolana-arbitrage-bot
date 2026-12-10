import unittest
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from auto_cross_dex_scan import USDC_MINT, parse_dex_map, build_candidate_pairs, run_auto_scan


def pool(dex_id, base="MINT_A", quote="USDC", address=None, tvl=500, age=60):
    return SimpleNamespace(
        dex_id=dex_id, base_mint=base, quote_mint=quote,
        address=address or dex_id + "_POOL", tvl_usd=tvl, age_seconds=age,
        pair="AAA/USDC",
    )


class AutoCrossDexScanTests(unittest.TestCase):
    def test_parse_explicit_mapping(self):
        self.assertEqual(parse_dex_map("raydium=Raydium;orca=Orca V2"),
                         {"raydium": "Raydium", "orca": "Orca V2"})

    def test_rejects_ambiguous_or_duplicate_mapping(self):
        with self.assertRaises(ValueError):
            parse_dex_map("raydium")
        with self.assertRaises(ValueError):
            parse_dex_map("Raydium=Raydium;raydium=Orca V2")

    def test_candidates_require_same_base_and_quote_mints(self):
        pools = [pool("raydium"), pool("orca"),
                 pool("meteora", quote="OTHER"), pool("unknown", base="OTHER_BASE")]
        candidates, unmapped = build_candidate_pairs(
            pools, "USDC", {"raydium": "Raydium", "orca": "Orca V2"})
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["base_mint"], "MINT_A")
        self.assertEqual(unmapped, ["unknown"])

    def test_validates_jupiter_labels_and_sorts_reports(self):
        resources = []
        for address, dex_id, price, tvl in [
            ("P1", "raydium", "1", "500"), ("P2", "orca", "1.01", "600")
        ]:
            resources.append({
                "id": "solana_" + address, "type": "pool",
                "attributes": {"address": address, "name": "AAA/USDC",
                    "reserve_in_usd": tvl, "pool_created_at": datetime.now(timezone.utc).isoformat(),
                    "base_token_price_usd": price},
                "relationships": {
                    "dex": {"data": {"id": dex_id, "type": "dex"}},
                    "base_token": {"data": {"id": "solana_A", "type": "token"}},
                    "quote_token": {"data": {"id": "solana_USDC", "type": "token"}},
                }})
        included = [
            {"id": "raydium", "type": "dex", "attributes": {"name": "Raydium"}},
            {"id": "orca", "type": "dex", "attributes": {"name": "Orca"}},
            {"id": "solana_A", "type": "token", "attributes": {"address": "A", "symbol": "AAA"}},
            {"id": "solana_USDC", "type": "token", "attributes": {"address": USDC_MINT, "symbol": "USDC"}},
        ]
        calls = []
        def quote_scanner(*args, **kwargs):
            calls.append((args, kwargs))
            return [
                {"status": "NO_NET_EDGE", "net_profit_quote_raw": -1, "route": "negative"},
                {"status": "NET_POSITIVE_AFTER_ESTIMATED_COSTS", "net_profit_quote_raw": 2, "route": "positive"},
            ]
        result = run_auto_scan(
            amount=Decimal("100"), quote_mint=USDC_MINT, quote_decimals=6,
            dex_map={"raydium": "Raydium", "orca": "Orca V2"},
            pool_fetcher=lambda **kwargs: {"data": resources, "included": included},
            labels_fetcher=lambda: {"program1": "Raydium", "program2": "Orca V2"},
            quote_scanner=quote_scanner, request_interval=1.1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][1], "A")
        self.assertEqual(calls[0][0][2], 100_000_000)
        self.assertEqual(result["reports"][0]["status"], "NET_POSITIVE_AFTER_ESTIMATED_COSTS")
        self.assertEqual(result["pool_diagnostics"]["mapped_pools_with_requested_quote_mint"], 2)
        self.assertEqual(
            result["pool_diagnostics"]["shared_base_mints_across_mapped_dexes"][0]["base_mint"],
            "A",
        )
        self.assertFalse(result["transactions_sent"])

    def test_sol_quote_uses_decimals_and_usd_price_for_cost_conversion(self):
        wrapped_sol = "So11111111111111111111111111111111111111112"
        captured = []
        result = run_auto_scan(
            amount=Decimal("1"), quote_mint=wrapped_sol, quote_decimals=9,
            quote_token_price_usd=Decimal("150"),
            dex_map={"raydium": "Raydium", "orca": "Orca V2"},
            pool_fetcher=lambda **kwargs: {
                "pools": [pool("raydium", quote=wrapped_sol), pool("orca", quote=wrapped_sol)],
                "source_counts": {}, "source_errors": {},
            },
            labels_fetcher=lambda: {"p1": "Raydium", "p2": "Orca V2"},
            quote_scanner=lambda *args, **kwargs: captured.append((args, kwargs)) or [],
            request_interval=1.1,
        )
        self.assertEqual(captured[0][0][2], 1_000_000_000)
        self.assertEqual(captured[0][1]["cost_model"].total_quote_raw(), 333_334)
        self.assertEqual(result["quote_decimals"], 9)
        self.assertEqual(result["quote_token_price_usd"], "150")

    def test_non_usdc_quote_requires_usd_price(self):
        with self.assertRaises(ValueError):
            run_auto_scan(
                amount=Decimal("1"),
                quote_mint="So11111111111111111111111111111111111111112",
                quote_decimals=9, dex_map={"raydium": "Raydium"},
                pool_fetcher=lambda **kwargs: {"pools": []},
                labels_fetcher=lambda: {"p1": "Raydium"},
            )

    def test_rejects_label_not_in_current_jupiter_map(self):
        with self.assertRaises(ValueError):
            run_auto_scan(
                amount=Decimal("1"), quote_mint="USDC", quote_decimals=6,
                dex_map={"raydium": "Not a real label"},
                pool_fetcher=lambda **kwargs: {"data": [], "included": []},
                labels_fetcher=lambda: {"program1": "Raydium"})


if __name__ == "__main__":
    unittest.main()
