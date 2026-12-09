import unittest

from solana_rpc_websocket import (
    DEFAULT_PROGRAMS,
    handle_notification,
    is_pool_creation_candidate,
    selected_programs,
)


class SolanaRpcWebSocketTests(unittest.TestCase):
    def test_default_programs_cover_requested_dexes(self):
        names = " ".join(DEFAULT_PROGRAMS).lower()
        self.assertIn("raydium", names)
        self.assertIn("orca", names)
        self.assertIn("meteora", names)
        self.assertIn("raydium stable amm", names)
        self.assertIn("raydium launchlab", names)
        self.assertIn("meteora dbc", names)
        self.assertIn("meteora damm v2", names)
        self.assertIn("pumpswap", names)
        self.assertIn("phoenix", names)
        self.assertIn("openbook", names)

    def test_detects_pool_creation_log_hints(self):
        self.assertTrue(is_pool_creation_candidate(["Program log: Instruction: InitializePool"]))
        self.assertTrue(is_pool_creation_candidate(["initialize_lb_pair"]))

    def test_ignores_unrelated_logs(self):
        self.assertFalse(is_pool_creation_candidate(["Program log: Instruction: Swap"]))

    def test_program_override_parser(self):
        result = selected_programs("Test DEX=Program111,Other=Program222")
        self.assertEqual(result, {"Test DEX": "Program111", "Other": "Program222"})

    def test_notification_is_candidate_only_heuristic(self):
        message = {
            "params": {
                "result": {
                    "context": {"slot": 123},
                    "value": {
                        "signature": "sig123",
                        "logs": ["Program log: Instruction: InitializePool"],
                    },
                }
            }
        }
        result = handle_notification(message, "Test DEX")
        self.assertEqual(result["signature"], "sig123")
        self.assertTrue(result["candidate_pool_creation"])
        self.assertEqual(result["slot"], 123)

    def test_non_candidate_notification_is_hidden_by_default(self):
        message = {
            "params": {
                "result": {
                    "context": {"slot": 123},
                    "value": {"signature": "sig123", "logs": ["Instruction: Swap"]},
                }
            }
        }
        self.assertIsNone(handle_notification(message, "Test DEX"))


if __name__ == "__main__":
    unittest.main()
