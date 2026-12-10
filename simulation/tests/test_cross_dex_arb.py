import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from cross_dex_arb import (
    CostModel,
    _validate_quote,
    fetch_dex_quote,
    scan_cross_dex_pair,
)


def quote(input_mint, output_mint, amount, out, minimum, dex):
    return {
        "inputMint": input_mint,
        "outputMint": output_mint,
        "inAmount": str(amount),
        "outAmount": str(out),
        "otherAmountThreshold": str(minimum),
        "priceImpactPct": "0.01",
        "routePlan": [{"swapInfo": {"label": dex}}],
    }


class CrossDexArbitrageTests(unittest.TestCase):
    def test_two_directions_use_conservative_minimum_outputs_and_costs(self):
        calls = []
        responses = [
            quote("USDC", "TOKEN", 100_000_000, 2_000_000_000, 1_990_000_000, "Raydium"),
            quote("TOKEN", "USDC", 1_990_000_000, 101_000_000, 100_500_000, "Orca V2"),
            quote("USDC", "TOKEN", 100_000_000, 1_900_000_000, 1_890_000_000, "Orca V2"),
            quote("TOKEN", "USDC", 1_890_000_000, 99_000_000, 98_500_000, "Raydium"),
        ]

        def fake_fetch(input_mint, output_mint, amount, dex_label, slippage_bps):
            calls.append((input_mint, output_mint, amount, dex_label, slippage_bps))
            return responses.pop(0)

        results = scan_cross_dex_pair(
            "USDC", "TOKEN", 100_000_000, "Raydium", "Orca V2",
            slippage_bps=50,
            cost_model=CostModel(
                network_fee_usd=__import__("decimal").Decimal("0.01"),
                priority_fee_usd=__import__("decimal").Decimal("0.02"),
                safety_buffer_usd=__import__("decimal").Decimal("0.02"),
                quote_decimals=6,
            ),
            quote_fetcher=fake_fetch,
            sleep_fn=lambda _: None,
            request_interval=0,
            quote_window_seconds=100,
        )

        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[1][2], 1_990_000_000)  # leg 2 uses leg 1 minimum output
        self.assertEqual(calls[1][3], "Orca V2")
        self.assertEqual(results[0]["status"], "NET_POSITIVE_AFTER_ESTIMATED_COSTS")
        self.assertEqual(results[0]["final_quote_min_raw"], 100_500_000)
        self.assertEqual(results[0]["estimated_cost_quote_raw"], 50_000)
        self.assertEqual(results[0]["net_profit_quote_raw"], 450_000)
        self.assertEqual(results[1]["status"], "NO_NET_EDGE")
        self.assertFalse(results[0]["transactions_sent"])

    def test_rejects_route_that_uses_another_dex(self):
        bad = quote("A", "B", 100, 200, 190, "Orca V2")
        with self.assertRaises(ValueError):
            _validate_quote(bad, "A", "B", 100, "Raydium")

    def test_rejects_wrong_input_amount(self):
        bad = quote("A", "B", 99, 200, 190, "Raydium")
        with self.assertRaises(ValueError):
            _validate_quote(bad, "A", "B", 100, "Raydium")

    def test_cost_model_converts_usd_costs_to_quote_raw_units(self):
        from decimal import Decimal
        model = CostModel(
            network_fee_usd=Decimal("0.01"),
            priority_fee_usd=Decimal("0.02"),
            safety_buffer_usd=Decimal("0.02"),
            quote_token_price_usd=Decimal("1"),
            quote_decimals=6,
        )
        self.assertEqual(model.total_quote_raw(), 50_000)

    def test_cost_rounding_never_understates_fractional_raw_fee(self):
        from decimal import Decimal
        model = CostModel(
            network_fee_usd=Decimal("0.0000001"),
            priority_fee_usd=Decimal("0"),
            safety_buffer_usd=Decimal("0"),
            quote_token_price_usd=Decimal("1"),
            quote_decimals=6,
        )
        self.assertEqual(model.total_quote_raw(), 1)

    def test_same_dex_is_not_cross_dex(self):
        with self.assertRaises(ValueError):
            scan_cross_dex_pair("A", "B", 100, "Raydium", "raydium")

    @patch("cross_dex_arb.urlopen")
    def test_quote_request_is_dex_restricted_and_has_no_taker(self, mocked_urlopen):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return b'{"ok": true}'

        mocked_urlopen.return_value = Response()
        result = fetch_dex_quote("A", "B", 123, "Raydium", 75)
        self.assertTrue(result["ok"])
        request = mocked_urlopen.call_args.args[0]
        params = parse_qs(urlparse(request.full_url).query)
        self.assertEqual(params["dexes"], ["Raydium"])
        self.assertEqual(params["swapMode"], ["ExactIn"])
        self.assertEqual(params["onlyDirectRoutes"], ["true"])
        self.assertNotIn("taker", params)


if __name__ == "__main__":
    unittest.main()
