import unittest

from local_quote_engine import (
    ConstantProductPoolSnapshot,
    WSOL_MINT,
    quote_exact_in,
    simulate_two_pool_cycle,
)


TOKEN = "TokenMint111111111111111111111111111111111111"
OTHER = "OtherMint11111111111111111111111111111111111"


def pool(address, dex, mint_a=WSOL_MINT, mint_b=TOKEN,
         reserve_a=1_000_000_000, reserve_b=2_000_000_000,
         fee_bps=30, slot=100):
    return ConstantProductPoolSnapshot(
        pool_address=address,
        dex_id=dex,
        mint_a=mint_a,
        mint_b=mint_b,
        reserve_a_raw=reserve_a,
        reserve_b_raw=reserve_b,
        decimals_a=9,
        decimals_b=6,
        fee_bps=fee_bps,
        context_slot=slot,
    )


class LocalQuoteEngineTests(unittest.TestCase):
    def test_exact_in_quote_uses_integer_fee_and_constant_product_math(self):
        snapshot = pool("PoolA", "raydium")
        result = quote_exact_in(snapshot, WSOL_MINT, TOKEN, 100_000_000, 101)
        fee = 100_000_000 * 30 // 10_000
        after_fee = 100_000_000 - fee
        expected = 2_000_000_000 * after_fee // (1_000_000_000 + after_fee)
        self.assertEqual(result["pool_fee_raw"], fee)
        self.assertEqual(result["input_after_fee_raw"], after_fee)
        self.assertEqual(result["output_amount_raw"], expected)
        self.assertEqual(result["status"], "LOCAL_QUOTE_OK")
        self.assertFalse(result["transactions_sent"])

    def test_exact_fraction_fee_uses_ceil_rounding(self):
        snapshot = ConstantProductPoolSnapshot(
            pool_address="PoolA", dex_id="raydium", mint_a=WSOL_MINT, mint_b=TOKEN,
            reserve_a_raw=1_000_000, reserve_b_raw=2_000_000,
            decimals_a=9, decimals_b=6, fee_bps=0, context_slot=100,
            fee_rate_numerator=1234, fee_rate_denominator=1_000_000,
        )
        result = quote_exact_in(snapshot, WSOL_MINT, TOKEN, 10_000, 101)
        self.assertEqual(result["pool_fee_raw"], 13)
        self.assertEqual(result["input_after_fee_raw"], 9_987)
        self.assertEqual(result["fee_rate_numerator"], 1234)
        self.assertEqual(result["fee_rate_denominator"], 1_000_000)

    def test_rejects_incomplete_or_invalid_exact_fee_fraction(self):
        snapshot = ConstantProductPoolSnapshot(
            pool_address="PoolA", dex_id="raydium", mint_a=WSOL_MINT, mint_b=TOKEN,
            reserve_a_raw=1_000, reserve_b_raw=2_000, decimals_a=9, decimals_b=6,
            fee_bps=0, context_slot=100, fee_rate_numerator=10,
        )
        with self.assertRaisesRegex(ValueError, "supplied together"):
            quote_exact_in(snapshot, WSOL_MINT, TOKEN, 100, 101)

    def test_reverse_direction_uses_reversed_reserves_and_decimals(self):
        snapshot = pool("PoolA", "raydium")
        result = quote_exact_in(snapshot, TOKEN, WSOL_MINT, 100_000_000, 101)
        self.assertEqual(result["input_decimals"], 6)
        self.assertEqual(result["output_decimals"], 9)
        self.assertGreater(result["output_amount_raw"], 0)

    def test_rejects_wrong_mint_pair(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            quote_exact_in(pool("PoolA", "raydium"), OTHER, WSOL_MINT, 100, 101)

    def test_rejects_stale_snapshot(self):
        with self.assertRaisesRegex(ValueError, "Stale pool snapshot"):
            quote_exact_in(pool("PoolA", "raydium", slot=10), WSOL_MINT, TOKEN, 100, 200)

    def test_rejects_future_snapshot(self):
        with self.assertRaisesRegex(ValueError, "ahead of current_slot"):
            quote_exact_in(pool("PoolA", "raydium", slot=102), WSOL_MINT, TOKEN, 100, 101)

    def test_rejects_unsupported_clmm_or_dlmm_curve(self):
        snapshot = ConstantProductPoolSnapshot(
            pool_address="PoolA", dex_id="orca", mint_a=WSOL_MINT, mint_b=TOKEN,
            reserve_a_raw=1_000, reserve_b_raw=2_000, decimals_a=9, decimals_b=6,
            fee_bps=30, context_slot=100, curve_type="clmm",
        )
        with self.assertRaisesRegex(ValueError, "dedicated quote engines"):
            quote_exact_in(snapshot, WSOL_MINT, TOKEN, 100, 101)

    def test_two_pool_cycle_quotes_both_directions_by_exact_pool_address(self):
        pool_a = pool("PoolA", "raydium")
        pool_b = pool(
            "PoolB", "meteora", reserve_a=1_100_000_000,
            reserve_b=2_000_000_000, fee_bps=25,
        )
        results = simulate_two_pool_cycle(
            pool_a, pool_b, 100_000_000, current_slot=101,
            network_cost_sol_raw=50_000,
        )
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["buy_pool"], "PoolA")
        self.assertEqual(results[0]["sell_pool"], "PoolB")
        self.assertEqual(results[1]["buy_pool"], "PoolB")
        self.assertEqual(results[1]["sell_pool"], "PoolA")
        for result in results:
            self.assertEqual(
                result["net_profit_sol_raw"],
                result["gross_profit_sol_raw"] - 50_000,
            )
            self.assertFalse(result["transactions_sent"])
            self.assertTrue(result["simulation_only"])

    def test_two_pool_cycle_rejects_same_dex(self):
        with self.assertRaisesRegex(ValueError, "distinct source DEX IDs"):
            simulate_two_pool_cycle(
                pool("PoolA", "raydium"), pool("PoolB", "RAYDIUM"),
                100, current_slot=101,
            )

    def test_two_pool_cycle_rejects_different_base_mints(self):
        pool_b = pool("PoolB", "meteora", mint_b=OTHER)
        with self.assertRaisesRegex(ValueError, "same non-WSOL mint"):
            simulate_two_pool_cycle(
                pool("PoolA", "raydium"), pool_b, 100, current_slot=101,
            )

    def test_two_pool_cycle_rejects_mismatched_shared_token_decimals(self):
        pool_b = ConstantProductPoolSnapshot(
            pool_address="PoolB", dex_id="meteora", mint_a=WSOL_MINT,
            mint_b=TOKEN, reserve_a_raw=1_100_000_000,
            reserve_b_raw=2_000_000_000, decimals_a=9, decimals_b=9,
            fee_bps=25, context_slot=100,
        )
        with self.assertRaisesRegex(ValueError, "shared token decimals"):
            simulate_two_pool_cycle(
                pool("PoolA", "raydium"), pool_b, 100, current_slot=101,
            )

    def test_two_pool_cycle_requires_wsol_lamport_decimals(self):
        pool_a = ConstantProductPoolSnapshot(
            pool_address="PoolA", dex_id="raydium", mint_a=WSOL_MINT,
            mint_b=TOKEN, reserve_a_raw=1_000_000_000,
            reserve_b_raw=2_000_000_000, decimals_a=8, decimals_b=6,
            fee_bps=30, context_slot=100,
        )
        with self.assertRaisesRegex(ValueError, "WSOL must use 9 decimals"):
            simulate_two_pool_cycle(
                pool_a, pool("PoolB", "meteora"), 100, current_slot=101,
            )

    def test_rejects_fee_at_or_above_100_percent(self):
        with self.assertRaisesRegex(ValueError, "below 10000"):
            quote_exact_in(
                pool("PoolA", "raydium", fee_bps=10_000),
                WSOL_MINT, TOKEN, 100, 101,
            )


    def test_snapshot_factory_accepts_verified_vaults_without_usd_prices(self):
        from local_quote_engine import snapshot_from_verified_vaults
        verified = {
            "status": "ONCHAIN_VAULTS_VERIFIED_PRICE_UNAVAILABLE",
            "vaults": [
                {"mint": TOKEN, "raw_amount": "2000000000", "decimals": 6},
                {"mint": WSOL_MINT, "raw_amount": "1000000000", "decimals": 9},
            ],
        }
        snapshot = snapshot_from_verified_vaults(
            "PoolA", "raydium", verified, WSOL_MINT, TOKEN, 30, 100,
        )
        self.assertEqual(snapshot.reserve_a_raw, 1_000_000_000)
        self.assertEqual(snapshot.reserve_b_raw, 2_000_000_000)
        self.assertEqual(snapshot.decimals_a, 9)
        self.assertEqual(snapshot.decimals_b, 6)

    def test_snapshot_factory_rejects_unverified_or_mismatched_vaults(self):
        from local_quote_engine import snapshot_from_verified_vaults
        with self.assertRaisesRegex(ValueError, "successfully verified"):
            snapshot_from_verified_vaults(
                "PoolA", "raydium", {"status": "VAULT_ACCOUNT_MISSING", "vaults": []},
                WSOL_MINT, TOKEN, 30, 100,
            )
        wrong_mints = {
            "status": "ONCHAIN_VAULTS_VERIFIED",
            "vaults": [
                {"mint": WSOL_MINT, "raw_amount": "1000", "decimals": 9},
                {"mint": OTHER, "raw_amount": "2000", "decimals": 6},
            ],
        }
        with self.assertRaisesRegex(ValueError, "do not match"):
            snapshot_from_verified_vaults(
                "PoolA", "raydium", wrong_mints, WSOL_MINT, TOKEN, 30, 100,
            )



    def test_fee_rounding_never_overstates_input_to_curve(self):
        snapshot = pool("PoolA", "raydium", fee_bps=1)
        with self.assertRaisesRegex(ValueError, "too small after pool fee rounding"):
            quote_exact_in(snapshot, WSOL_MINT, TOKEN, 1, 101)



if __name__ == "__main__":
    unittest.main()
