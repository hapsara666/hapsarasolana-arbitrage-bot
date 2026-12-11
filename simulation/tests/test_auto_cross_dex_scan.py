import unittest
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from auto_cross_dex_scan import WSOL_MINT, parse_dex_map, build_candidate_pairs, run_auto_scan


def pool(dex_id, base="MINT_A", quote=WSOL_MINT, address=None, tvl=500, age=60):
    return SimpleNamespace(
        dex_id=dex_id, base_mint=base, quote_mint=quote,
        address=address or dex_id + "_POOL", tvl_usd=tvl, age_seconds=age,
        pair="AAA/SOL",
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
            pools, WSOL_MINT, {"raydium": "Raydium", "orca": "Orca V2"})
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["base_mint"], "MINT_A")
        self.assertEqual(unmapped, ["unknown"])

    def test_distinct_source_ids_with_same_jupiter_label_are_not_quote_pairs(self):
        pools = [
            pool("meteora", address="M1"),
            pool("meteora-dbc", address="M2"),
        ]
        candidates, unmapped = build_candidate_pairs(
            pools, WSOL_MINT,
            {"meteora": "Meteora", "meteora-dbc": "Meteora"},
        )
        self.assertEqual(candidates, [])
        self.assertEqual(unmapped, [])

    def test_distinct_source_ids_with_distinct_jupiter_labels_form_pair(self):
        pools = [
            pool("meteora", address="M1"),
            pool("raydium", address="R1"),
        ]
        candidates, _ = build_candidate_pairs(
            pools, WSOL_MINT,
            {"meteora": "Meteora", "raydium": "Raydium"},
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["dex_id_a"], "meteora")
        self.assertEqual(candidates[0]["dex_id_b"], "raydium")

    def test_multi_hop_candidate_builder_constructs_wsol_cycle_from_pool_edges(self):
        from auto_cross_dex_scan import build_multi_hop_candidates
        pools = [
            pool("raydium", base="A", quote=WSOL_MINT, address="P1"),
            pool("orca", base="B", quote="A", address="P2"),
            pool("raydium", base="B", quote=WSOL_MINT, address="P3"),
        ]
        cycles, unmapped = build_multi_hop_candidates(
            pools, WSOL_MINT,
            {"raydium": "Raydium", "orca": "Orca V2"},
            {WSOL_MINT: 9, "A": 6, "B": 6},
            max_legs=4,
        )
        self.assertEqual(len(cycles), 2)  # Both directions are distinct quote candidates.
        self.assertEqual([leg["pool_address"] for leg in cycles[0]], ["P1", "P2", "P3"])
        self.assertEqual([leg["pool_address"] for leg in cycles[1]], ["P3", "P2", "P1"])
        self.assertEqual({leg["dex"] for leg in cycles[0]}, {"Raydium", "Orca V2"})
        self.assertEqual(unmapped, [])

    def test_multi_hop_candidate_builder_skips_unknown_decimals_and_unmapped_venues(self):
        from auto_cross_dex_scan import build_multi_hop_candidates
        pools = [
            pool("raydium", base="A", quote=WSOL_MINT, address="P1"),
            pool("orca", base="B", quote="A", address="P2"),
            pool("unknown", base="B", quote=WSOL_MINT, address="P3"),
        ]
        cycles, unmapped = build_multi_hop_candidates(
            pools, WSOL_MINT, {"raydium": "Raydium", "orca": "Orca V2"},
            {"A": 6}, max_legs=4,
        )
        self.assertEqual(cycles, [])
        self.assertEqual(unmapped, ["unknown"])

    def test_auto_scan_can_opt_in_to_multi_hop_quote_simulation(self):
        pools = [
            pool("raydium", base="A", quote=WSOL_MINT, address="P1"),
            pool("orca", base="B", quote="A", address="P2"),
            pool("raydium", base="B", quote=WSOL_MINT, address="P3"),
        ]
        captured = []
        def multi_hop_quote(*args, **kwargs):
            captured.append((args, kwargs))
            return {
                "status": "NO_NET_EDGE",
                "net_profit_quote_raw": -10,
                "net_profit_quote": "-0.00000001",
                "route": "WSOL -> A -> B -> WSOL",
                "transactions_sent": False,
                "simulation_only": True,
            }
        result = run_auto_scan(
            amount=Decimal("0.1"), quote_mint=WSOL_MINT, quote_decimals=9,
            dex_map={"raydium": "Raydium", "orca": "Orca V2"},
            pool_fetcher=lambda **kwargs: {
                "pools": pools, "source_counts": {}, "source_errors": {},
            },
            labels_fetcher=lambda: {"p1": "Raydium", "p2": "Orca V2"},
            token_decimals_fetcher=lambda mints: {"A": 6, "B": 6},
            quote_scanner=lambda *args, **kwargs: [],
            multi_hop_quote_scanner=multi_hop_quote,
            max_multi_hop_cycles=1,
            request_interval=1.1,
        )
        self.assertEqual(result["multi_hop_candidate_count"], 1)  # Discovery is capped by requested scan count.
        self.assertEqual(result["multi_hop_scanned_count"], 1)
        self.assertEqual(len(captured), 1)
        self.assertEqual(len(captured[0][0][2]), 3)
        self.assertEqual(result["multi_hop_reports"][0]["pool_addresses"], ["P1", "P2", "P3"])
        self.assertFalse(result["multi_hop_reports"][0]["transactions_sent"])
        self.assertFalse(result["multi_hop_reports"][0]["jupiter_quote_pool_specific"])

    def test_validates_jupiter_labels_and_sorts_reports(self):
        resources = []
        for address, dex_id, price, tvl in [
            ("P1", "raydium", "1", "500"), ("P2", "orca", "1.01", "600")
        ]:
            resources.append({
                "id": "solana_" + address, "type": "pool",
                "attributes": {"address": address, "name": "AAA/SOL",
                    "reserve_in_usd": tvl, "pool_created_at": datetime.now(timezone.utc).isoformat(),
                    "base_token_price_usd": price},
                "relationships": {
                    "dex": {"data": {"id": dex_id, "type": "dex"}},
                    "base_token": {"data": {"id": "solana_A", "type": "token"}},
                    "quote_token": {"data": {"id": "solana_WSOL", "type": "token"}},
                }})
        included = [
            {"id": "raydium", "type": "dex", "attributes": {"name": "Raydium"}},
            {"id": "orca", "type": "dex", "attributes": {"name": "Orca"}},
            {"id": "solana_A", "type": "token", "attributes": {"address": "A", "symbol": "AAA"}},
            {"id": "solana_WSOL", "type": "token", "attributes": {"address": WSOL_MINT, "symbol": "SOL"}},
        ]
        calls = []
        def quote_scanner(*args, **kwargs):
            calls.append((args, kwargs))
            return [
                {"status": "NO_NET_EDGE", "net_profit_quote_raw": -1, "route": "negative"},
                {"status": "NET_POSITIVE_AFTER_ESTIMATED_COSTS", "net_profit_quote_raw": 2, "route": "positive"},
            ]
        result = run_auto_scan(
            amount=Decimal("100"), quote_mint=WSOL_MINT, quote_decimals=9,
            dex_map={"raydium": "Raydium", "orca": "Orca V2"},
            pool_fetcher=lambda **kwargs: {"data": resources, "included": included},
            labels_fetcher=lambda: {"program1": "Raydium", "program2": "Orca V2"},
            quote_scanner=quote_scanner, request_interval=1.1,
            token_decimals_fetcher=lambda mints: {"A": 6})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][1], "A")
        self.assertEqual(calls[0][0][2], 100_000_000_000)
        self.assertEqual(result["reports"][0]["status"], "NET_POSITIVE_AFTER_ESTIMATED_COSTS")
        self.assertEqual(result["pool_diagnostics"]["mapped_pools_with_requested_quote_mint"], 2)
        self.assertEqual(
            result["pool_diagnostics"]["shared_base_mints_across_mapped_dexes"][0]["base_mint"],
            "A",
        )
        self.assertFalse(result["transactions_sent"])

    def test_sol_quote_uses_nine_decimals_and_sol_costs_without_price_conversion(self):
        wrapped_sol = "So11111111111111111111111111111111111111112"
        captured = []
        result = run_auto_scan(
            amount=Decimal("1"), quote_mint=wrapped_sol, quote_decimals=9,
            dex_map={"raydium": "Raydium", "orca": "Orca V2"},
            pool_fetcher=lambda **kwargs: {
                "pools": [pool("raydium", quote=wrapped_sol), pool("orca", quote=wrapped_sol)],
                "source_counts": {}, "source_errors": {},
            },
            labels_fetcher=lambda: {"p1": "Raydium", "p2": "Orca V2"},
            quote_scanner=lambda *args, **kwargs: captured.append((args, kwargs)) or [],
            request_interval=1.1,
            token_decimals_fetcher=lambda mints: {"MINT_A": 9},
        )
        self.assertEqual(captured[0][0][2], 1_000_000_000)
        self.assertEqual(captured[0][1]["cost_model"].total_quote_raw(), 50_000)
        self.assertEqual(result["quote_decimals"], 9)

    def test_selected_raydium_pool_gets_verified_local_exact_in_preview(self):
        from unittest.mock import patch
        captured = []
        def snapshot_fetcher(address, expected_mints):
            captured.append((address, expected_mints))
            return {
                "status": "RAYDIUM_CPMM_ACCOUNTS_VERIFIED_AUTHORITY",
                "quote_eligible": True,
                "pool_address": address,
                "context_slot": 500,
                "current_slot": 501,
            }
        with patch("auto_cross_dex_scan.to_raydium_cpmm_quote_snapshot", return_value=object()):
            with patch("auto_cross_dex_scan.quote_exact_in", return_value={
                "status": "LOCAL_QUOTE_OK", "output_amount_raw": 12345,
                "pool_fee_raw": 500, "input_amount_raw": 100_000_000,
            }) as quote:
                result = run_auto_scan(
                    amount=Decimal("0.1"), quote_mint=WSOL_MINT, quote_decimals=9,
                    dex_map={"raydium": "Raydium", "orca": "Orca V2"},
                    pool_fetcher=lambda **kwargs: {
                        "pools": [pool("raydium"), pool("orca")],
                        "source_counts": {}, "source_errors": {},
                    },
                    labels_fetcher=lambda: {"p1": "Raydium", "p2": "Orca V2"},
                    token_decimals_fetcher=lambda mints: {"MINT_A": 6},
                    quote_scanner=lambda *args, **kwargs: [{
                        "status": "NO_NET_EDGE", "route": "Raydium -> Orca",
                        "net_profit_quote_raw": -1, "net_profit_quote": "-0.001",
                        "net_margin_bps": -10, "quote_window_seconds": 1,
                    }],
                    raydium_snapshot_fetcher=snapshot_fetcher,
                )
        self.assertEqual(captured, [("raydium_POOL", ("MINT_A", WSOL_MINT))])
        quote.assert_called_once()
        self.assertEqual(quote.call_args.args[1:3], (WSOL_MINT, "MINT_A"))
        self.assertEqual(quote.call_args.kwargs["current_slot"], 501)
        self.assertEqual(result["raydium_cpmm_local_quote_count"], 1)
        self.assertEqual(
            result["reports"][0]["raydium_cpmm_local_quotes"]["raydium_POOL"]["status"],
            "RAYDIUM_CPMM_LOCAL_QUOTE_OK",
        )
        self.assertFalse(result["reports"][0]["jupiter_quote_pool_specific"])

    def test_raydium_amm_v4_fallback_gets_exact_pool_local_quote(self):
        from unittest.mock import patch
        calls = []
        def cpmm_fetcher(address, expected_mints):
            calls.append(("cpmm", address, expected_mints))
            raise ValueError("not a Raydium CPMM pool")
        def amm_v4_fetcher(address, expected_mints):
            calls.append(("amm-v4", address, expected_mints))
            return {
                "status": "RAYDIUM_AMM_V4_ACCOUNTS_VERIFIED",
                "quote_eligible": True,
                "pool_address": address,
                "context_slot": 700,
                "current_slot": 701,
            }
        with patch("auto_cross_dex_scan.quote_raydium_amm_v4_exact_in", return_value={
            "status": "LOCAL_QUOTE_OK", "output_amount_raw": 23456,
            "pool_fee_raw": 400, "input_amount_raw": 100_000_000,
        }) as quote:
            result = run_auto_scan(
                amount=Decimal("0.1"), quote_mint=WSOL_MINT, quote_decimals=9,
                dex_map={"raydium": "Raydium", "orca": "Orca V2"},
                pool_fetcher=lambda **kwargs: {
                    "pools": [pool("raydium"), pool("orca")],
                    "source_counts": {}, "source_errors": {},
                },
                labels_fetcher=lambda: {"p1": "Raydium", "p2": "Orca V2"},
                token_decimals_fetcher=lambda mints: {"MINT_A": 6},
                quote_scanner=lambda *args, **kwargs: [{
                    "status": "NO_NET_EDGE", "route": "Raydium -> Orca",
                    "net_profit_quote_raw": -1, "net_profit_quote": "-0.000000001",
                    "net_margin_bps": -1, "quote_window_seconds": 1,
                }],
                raydium_snapshot_fetcher=cpmm_fetcher,
                raydium_amm_v4_snapshot_fetcher=amm_v4_fetcher,
            )
        self.assertEqual(calls, [
            ("cpmm", "raydium_POOL", ("MINT_A", WSOL_MINT)),
            ("amm-v4", "raydium_POOL", ("MINT_A", WSOL_MINT)),
        ])
        quote.assert_called_once()
        self.assertEqual(quote.call_args.args[1:4], (WSOL_MINT, "MINT_A", 100_000_000))
        self.assertEqual(quote.call_args.kwargs["current_slot"], 701)
        self.assertEqual(result["raydium_amm_v4_local_quote_count"], 1)
        self.assertEqual(
            result["raydium_local_quotes"]["raydium_POOL"]["status"],
            "RAYDIUM_AMM_V4_LOCAL_QUOTE_OK",
        )
        self.assertFalse(result["reports"][0]["jupiter_quote_pool_specific"])

    def test_opt_in_priority_fee_estimate_is_advisory_not_applied_to_net_profit(self):
        fee_calls = []
        result = run_auto_scan(
            amount=Decimal("0.1"), quote_mint=WSOL_MINT, quote_decimals=9,
            dex_map={"raydium": "Raydium", "orca": "Orca V2"},
            pool_fetcher=lambda **kwargs: {
                "pools": [pool("raydium"), pool("orca")],
                "source_counts": {}, "source_errors": {},
            },
            labels_fetcher=lambda: {"p1": "Raydium", "p2": "Orca V2"},
            token_decimals_fetcher=lambda mints: {"MINT_A": 6},
            quote_scanner=lambda *args, **kwargs: [{
                "status": "NO_NET_EDGE", "net_profit_quote_raw": -1,
                "route": "Raydium -> Orca",
            }],
            priority_fee_fetcher=lambda accounts: (
                fee_calls.append(accounts) or [1000, 2000]
            ),
            estimate_priority_fees=True,
            priority_fee_compute_units=200_000,
            priority_fee_percentile=75,
        )
        self.assertEqual(fee_calls, [["orca_POOL", "raydium_POOL"]])
        estimate = result["reports"][0]["priority_fee_estimate"]
        self.assertEqual(estimate["status"], "ESTIMATE_AVAILABLE")
        self.assertEqual(estimate["priority_fee_lamports"], 400)
        self.assertEqual(estimate["estimated_total_fee_lamports"], 5400)
        self.assertFalse(estimate["cost_model_applied"])
        self.assertFalse(result["priority_fee_cost_model_applied"])
        self.assertTrue(result["priority_fee_estimation_enabled"])

    def test_base_token_decimal_filter_accepts_six_through_nine(self):
        pools = [pool("raydium", base="MINT6"), pool("orca", base="MINT9"),
                 pool("meteora", base="MINT5"), pool("pump", base="MINT10"),
                 pool("unknown", base="MINT_UNKNOWN")]
        result = run_auto_scan(
            amount=Decimal("0.1"), quote_mint=WSOL_MINT, quote_decimals=9,
            dex_map={"raydium": "Raydium", "orca": "Orca V2",
                     "meteora": "Meteora", "pump": "Pump.fun", "unknown": "Raydium"},
            pool_fetcher=lambda **kwargs: {"pools": pools, "source_counts": {}, "source_errors": {}},
            labels_fetcher=lambda: {"a": "Raydium", "b": "Orca V2", "c": "Meteora", "d": "Pump.fun"},
            token_decimals_fetcher=lambda mints: {"MINT6": 6, "MINT9": 9, "MINT5": 5, "MINT10": 10},
            quote_scanner=lambda *args, **kwargs: [], request_interval=1.1,
        )
        self.assertEqual(result["eligible_pool_count"], 2)
        self.assertEqual(result["pool_diagnostics"]["token_decimal_counts"], {5: 1, 6: 1, 9: 1, 10: 1})
        self.assertEqual(result["pool_diagnostics"]["excluded_unknown_token_decimals"], 1)
        self.assertEqual(result["pool_diagnostics"]["excluded_out_of_range_token_decimals"], 2)

    def test_non_wsol_quote_is_rejected(self):
        with self.assertRaises(ValueError):
            run_auto_scan(
                amount=Decimal("1"),
                quote_mint="NOT_WSOL",
                quote_decimals=9, dex_map={"raydium": "Raydium"},
                pool_fetcher=lambda **kwargs: {"pools": []},
                labels_fetcher=lambda: {"p1": "Raydium"},
            )

    def test_rejects_label_not_in_current_jupiter_map(self):
        with self.assertRaises(ValueError):
            run_auto_scan(
                amount=Decimal("1"), quote_mint=WSOL_MINT, quote_decimals=9,
                dex_map={"raydium": "Not a real label"},
                pool_fetcher=lambda **kwargs: {"data": [], "included": []},
                labels_fetcher=lambda: {"program1": "Raydium"})



    def test_selected_orca_pool_gets_official_core_local_preview_only(self):
        import base64
        from orca_whirlpool_snapshot import _base58_decode_32
        snapshot_calls = []
        quote_calls = []

        def snapshot_fetcher(address, expected_mints):
            snapshot_calls.append((address, expected_mints))
            return {
                "status": "ORCA_SAME_SLOT_SNAPSHOT_VALIDATED",
                "protocol": "orca_whirlpool",
                "context_slot": 900,
                "quote_eligible": False,
                "simulation_only": True,
                "transactions_sent": False,
                "pool": {
                    "token_mint_a_bytes_b64": base64.b64encode(_base58_decode_32(WSOL_MINT)).decode("ascii"),
                    "token_mint_b_bytes_b64": base64.b64encode(bytes(range(32))).decode("ascii"),
                },
            }

        def quote_runner(snapshot, amount, specified_token_a, slippage, timestamp, current_slot):
            quote_calls.append((snapshot, amount, specified_token_a, slippage, timestamp, current_slot))
            return {
                "status": "ORCA_CORE_EXACT_IN_QUOTE",
                "estimated_output_raw": 123456,
                "quote_eligible": False,
                "simulation_only": True,
                "transactions_sent": False,
            }

        result = run_auto_scan(
            amount=Decimal("0.1"), quote_mint=WSOL_MINT, quote_decimals=9,
            dex_map={"raydium": "Raydium", "orca": "Orca V2"},
            pool_fetcher=lambda **kwargs: {
                "pools": [pool("raydium"), pool("orca")],
                "source_counts": {}, "source_errors": {},
            },
            labels_fetcher=lambda: {"p1": "Raydium", "p2": "Orca V2"},
            token_decimals_fetcher=lambda mints: {"MINT_A": 6},
            quote_scanner=lambda *args, **kwargs: [{
                "status": "NO_NET_EDGE", "net_profit_quote_raw": -1,
                "route": "Raydium -> Orca",
            }],
            orca_snapshot_fetcher=snapshot_fetcher,
            orca_current_slot_fetcher=lambda: 901,
            orca_quote_runner=quote_runner,
        )

        self.assertEqual(snapshot_calls, [("orca_POOL", ("MINT_A", WSOL_MINT))])
        self.assertEqual(len(quote_calls), 1)
        self.assertEqual(quote_calls[0][1:3], (100_000_000, True))
        self.assertEqual(quote_calls[0][5], 901)
        self.assertEqual(result["orca_local_quote_count"], 1)
        preview = result["orca_local_quotes"]["orca_POOL"]
        self.assertEqual(preview["status"], "ORCA_CORE_LOCAL_QUOTE_PREVIEW")
        self.assertFalse(preview["quote_eligible"])
        self.assertFalse(preview["profitability_eligible"])
        self.assertFalse(result["reports"][0]["jupiter_quote_pool_specific"])
        self.assertEqual(
            result["reports"][0]["orca_local_quotes"]["orca_POOL"]["status"],
            "ORCA_CORE_LOCAL_QUOTE_PREVIEW",
        )
        self.assertFalse(result["transactions_sent"])

    def test_orca_local_quote_failure_is_reported_without_promoting_profitability(self):
        result = run_auto_scan(
            amount=Decimal("0.1"), quote_mint=WSOL_MINT, quote_decimals=9,
            dex_map={"raydium": "Raydium", "orca": "Orca V2"},
            pool_fetcher=lambda **kwargs: {
                "pools": [pool("raydium"), pool("orca")],
                "source_counts": {}, "source_errors": {},
            },
            labels_fetcher=lambda: {"p1": "Raydium", "p2": "Orca V2"},
            token_decimals_fetcher=lambda mints: {"MINT_A": 6},
            quote_scanner=lambda *args, **kwargs: [],
            orca_snapshot_fetcher=lambda *args, **kwargs: (_ for _ in ()).throw(
                ValueError("synthetic Orca snapshot failure")
            ),
            orca_current_slot_fetcher=lambda: 901,
            orca_quote_runner=lambda *args, **kwargs: {},
        )
        self.assertEqual(result["orca_local_quote_unavailable_count"], 1)
        self.assertEqual(
            result["orca_local_quotes"]["orca_POOL"]["status"],
            "ORCA_LOCAL_QUOTE_UNAVAILABLE",
        )
        self.assertFalse(result["orca_local_quotes"]["orca_POOL"]["profitability_eligible"])

if __name__ == "__main__":
    unittest.main()
