import unittest

from orca_quote_adapter import build_orca_core_quote_input, run_orca_core_quote


def fake_snapshot():
    tick = {
        "initialized": False, "liquidity_net": 0, "liquidity_gross": 0,
        "fee_growth_outside_a": 0, "fee_growth_outside_b": 0,
        "reward_growths_outside": [0, 0, 0],
    }
    return {
        "protocol": "orca_whirlpool", "context_slot": 123,
        "quote_eligible": False,
        "pool": {
            "fee_tier_index_seed": 64, "tick_spacing": 64, "fee_rate": 300,
            "protocol_fee_rate": 100, "liquidity": 1000, "sqrt_price": 1 << 64,
            "tick_current_index": 0, "fee_growth_global_a": 0,
            "fee_growth_global_b": 0, "reward_last_updated_timestamp": 100,
            "reward_infos": [
                {"emissions_per_second_x64": 0, "growth_global_x64": 0}
                for _ in range(3)
            ],
        },
        "tick_arrays": [
            {"start_tick_index": 0, "ticks": [dict(tick) for _ in range(88)]}
        ],
        "oracle": None,
        "vault_a": {"amount_raw": 100000},
        "vault_b": {"amount_raw": 200000},
        "mint_a": {"token_program": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                   "is_initialized": True, "decimals": 6},
        "mint_b": {"token_program": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                   "is_initialized": True, "decimals": 9},
    }


class OrcaQuoteAdapterTests(unittest.TestCase):
    def test_builds_official_core_input_from_decoded_snapshot(self):
        result = build_orca_core_quote_input(fake_snapshot(), 12345, True, 50, 1700000000, current_slot=124)
        self.assertTrue(result["simulation_only"])
        self.assertEqual(result["quote"]["token_in_raw"], 12345)
        self.assertEqual(result["pool"]["tick_spacing"], 64)
        self.assertEqual(len(result["tick_arrays"][0]["ticks"]), 88)
        self.assertEqual(len(result["pool"]["reward_infos"]), 3)
        self.assertIsNone(result["transfer_fee_a"])

    def test_rejects_missing_validated_mint_data(self):
        snapshot = fake_snapshot()
        snapshot["mint_b"] = None
        with self.assertRaisesRegex(ValueError, "classic SPL Token"):
            build_orca_core_quote_input(snapshot, 1, True, 50, 1, current_slot=124)

    def test_rejects_token_2022_mint(self):
        snapshot = fake_snapshot()
        snapshot["mint_a"]["token_program"] = "Token-2022"
        with self.assertRaisesRegex(ValueError, "classic SPL Token"):
            build_orca_core_quote_input(snapshot, 1, True, 50, 1, current_slot=124)

    def test_rejects_invalid_amount_slippage_and_timestamp(self):
        for args, message in [
            ((0, True, 50, 1), "positive"),
            ((1, True, 10001, 1), "slippage_tolerance_bps"),
            ((1, True, 50, 0), "timestamp_unix"),
        ]:
            with self.subTest(args=args):
                with self.assertRaisesRegex(ValueError, message):
                    build_orca_core_quote_input(fake_snapshot(), *args, current_slot=124)

    def test_rejects_malformed_tick_array(self):
        snapshot = fake_snapshot()
        snapshot["tick_arrays"][0]["ticks"].pop()
        with self.assertRaisesRegex(ValueError, "exactly 88"):
            build_orca_core_quote_input(snapshot, 1, True, 50, 1, current_slot=124)

    def test_rejects_snapshot_without_current_slot(self):
        with self.assertRaises(TypeError):
            build_orca_core_quote_input(fake_snapshot(), 1, True, 50, 1)

    def test_rejects_stale_or_future_snapshot_slot(self):
        with self.assertRaisesRegex(ValueError, "stale"):
            build_orca_core_quote_input(
                fake_snapshot(), 1, True, 50, 1, current_slot=127, max_slot_age=3
            )
        with self.assertRaisesRegex(ValueError, "behind"):
            build_orca_core_quote_input(
                fake_snapshot(), 1, True, 50, 1, current_slot=122
            )

    def test_accepts_snapshot_within_slot_age_limit(self):
        result = build_orca_core_quote_input(
            fake_snapshot(), 1, True, 50, 1, current_slot=126, max_slot_age=3
        )
        self.assertEqual(result["snapshot_freshness"]["slot_age"], 3)

    def test_rejects_invalid_vault_balance_types(self):
        for bad_amount in ("100", True, -1, 1 << 64):
            with self.subTest(amount=bad_amount):
                snapshot = fake_snapshot()
                snapshot["vault_a"]["amount_raw"] = bad_amount
                with self.assertRaises(ValueError):
                    build_orca_core_quote_input(
                        snapshot, 1, True, 50, 1, current_slot=124
                    )

    def test_rejects_non_finite_or_non_positive_timeout(self):
        for timeout in (float("nan"), float("inf"), float("-inf"), 0, -1, True):
            with self.subTest(timeout=timeout):
                with self.assertRaisesRegex(ValueError, "finite positive"):
                    run_orca_core_quote(
                        fake_snapshot(), 1, True, 50, 1,
                        current_slot=124, timeout_seconds=timeout,
                    )

    def test_rejects_adaptive_snapshot_without_oracle(self):
        snapshot = fake_snapshot()
        snapshot["pool"]["fee_tier_index_seed"] = 65
        snapshot["oracle"] = None
        # Bridge will reject missing adaptive oracle; adapter should stop sooner.
        with self.assertRaisesRegex(ValueError, "Oracle"):
            build_orca_core_quote_input(snapshot, 1, True, 50, 1, current_slot=124)


if __name__ == "__main__":
    unittest.main()
