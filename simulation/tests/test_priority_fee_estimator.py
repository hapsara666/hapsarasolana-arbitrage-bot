"""Unit tests for the read-only Solana priority-fee estimator."""
import unittest

from priority_fee_estimator import (
    build_fee_estimate,
    estimate_priority_fee_lamports,
    fetch_recent_prioritization_fees,
    parse_prioritization_fee_samples,
    percentile_nearest_rank,
)


class PriorityFeeEstimatorTests(unittest.TestCase):
    def test_parse_rpc_fee_samples_ignores_invalid_entries(self):
        payload = {"result": [
            {"slot": 1, "prioritizationFee": 10},
            {"slot": 2, "prioritizationFee": 20},
            {"slot": 3, "prioritizationFee": -1},
            {"slot": 4, "prioritizationFee": True},
            {"slot": 5, "prioritizationFee": "30"},
            None,
        ]}
        self.assertEqual(parse_prioritization_fee_samples(payload), [10, 20])

    def test_parse_rejects_rpc_error_or_missing_result(self):
        with self.assertRaises(ValueError):
            parse_prioritization_fee_samples({"error": {"message": "failed"}})
        with self.assertRaises(ValueError):
            parse_prioritization_fee_samples({})

    def test_nearest_rank_percentile(self):
        self.assertEqual(percentile_nearest_rank([40, 10, 30, 20], 75), 30)
        self.assertEqual(percentile_nearest_rank([9], 75), 9)

    def test_priority_fee_conversion_rounds_up(self):
        self.assertEqual(estimate_priority_fee_lamports(100, 200_000), 20)
        self.assertEqual(estimate_priority_fee_lamports(1, 1), 1)
        self.assertEqual(estimate_priority_fee_lamports(0, 200_000), 0)

    def test_estimate_reports_base_and_priority_fees_in_sol(self):
        result = build_fee_estimate(
            [10, 20, 30, 40], compute_unit_limit=200_000,
            signature_count=2, percentile=75,
        )
        self.assertEqual(result["status"], "ESTIMATE_AVAILABLE")
        self.assertEqual(result["selected_micro_lamports_per_cu"], 30)
        self.assertEqual(result["base_fee_lamports"], 10_000)
        self.assertEqual(result["priority_fee_lamports"], 6)
        self.assertEqual(result["estimated_total_fee_lamports"], 10_006)
        self.assertEqual(result["estimated_total_fee_sol"], "0.000010006000")
        self.assertTrue(result["fee_is_estimate"])

    def test_empty_samples_are_unavailable_not_zero_cost(self):
        result = build_fee_estimate([])
        self.assertEqual(result["status"], "UNAVAILABLE_NO_FEE_SAMPLES")
        self.assertIsNone(result["priority_fee_lamports"])
        self.assertIsNone(result["estimated_total_fee_lamports"])

    def test_invalid_compute_unit_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            estimate_priority_fee_lamports(1, 0)
        with self.assertRaises(ValueError):
            estimate_priority_fee_lamports(1, 1_400_001)

    def test_invalid_sample_values_are_rejected(self):
        with self.assertRaises(ValueError):
            build_fee_estimate([1, -1])
        with self.assertRaises(ValueError):
            build_fee_estimate([True])

    def test_rpc_endpoint_must_use_https(self):
        with self.assertRaises(ValueError):
            fetch_recent_prioritization_fees(rpc_url="http://localhost:8899")

    def test_invalid_percentile_is_rejected(self):
        with self.assertRaises(ValueError):
            percentile_nearest_rank([1, 2], 0)


if __name__ == "__main__":
    unittest.main()
