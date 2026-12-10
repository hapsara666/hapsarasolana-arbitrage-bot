import json
import unittest
from unittest.mock import patch

from solana_account_snapshot import account_from_snapshot, fetch_account_snapshot, fetch_current_slot


class _Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, limit=-1):
        return self.payload[:limit]


class SolanaAccountSnapshotTests(unittest.TestCase):
    def test_fetches_accounts_at_one_context_slot_and_preserves_missing(self):
        payload = {"result": {"context": {"slot": 123}, "value": [
            {"owner": "program", "data": ["AQID", "base64"]}, None
        ]}}
        with patch("solana_account_snapshot.urlopen", return_value=_Response(payload)) as mocked:
            result = fetch_account_snapshot(["pool", "vault"], "https://rpc.invalid")
        self.assertEqual(result["context_slot"], 123)
        self.assertTrue(result["accounts"][0]["exists"])
        self.assertFalse(result["accounts"][1]["exists"])
        sent = json.loads(mocked.call_args.args[0].data)
        self.assertEqual(sent["method"], "getMultipleAccounts")
        self.assertEqual(sent["params"][1]["encoding"], "base64")

    def test_fetches_current_slot_read_only(self):
        payload = {"result": 456}
        with patch("solana_account_snapshot.urlopen", return_value=_Response(payload)) as mocked:
            slot = fetch_current_slot("https://rpc.invalid")
        self.assertEqual(slot, 456)
        sent = json.loads(mocked.call_args.args[0].data)
        self.assertEqual(sent["method"], "getSlot")
        self.assertEqual(sent["params"][0]["commitment"], "confirmed")

    def test_rejects_invalid_current_slot_response(self):
        for result in (0, -1, True, "456", None):
            with self.subTest(result=result):
                with patch("solana_account_snapshot.urlopen", return_value=_Response({"result": result})):
                    with self.assertRaises(ValueError):
                        fetch_current_slot("https://rpc.invalid")

    def test_rejects_empty_duplicate_or_too_many_addresses(self):
        for addresses in ([], ["same", "same"], [str(i) for i in range(101)]):
            with self.subTest(addresses=len(addresses)), self.assertRaises(ValueError):
                fetch_account_snapshot(addresses, "https://rpc.invalid")

    def test_rejects_invalid_endpoint_and_commitment(self):
        with self.assertRaises(ValueError):
            fetch_account_snapshot(["pool"], "file:///tmp/rpc")
        with self.assertRaises(ValueError):
            fetch_account_snapshot(["pool"], "https://rpc.invalid", commitment="processed")


    def test_rejects_insecure_http_rpc_endpoint(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            fetch_account_snapshot(["pool"], "http://rpc.invalid")
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            fetch_current_slot("http://rpc.invalid")

    def test_rejects_non_finite_or_non_positive_rpc_timeouts(self):
        for timeout in (float("nan"), float("inf"), float("-inf"), 0, -1, True):
            with self.subTest(timeout=timeout):
                with self.assertRaisesRegex(ValueError, "finite positive"):
                    fetch_account_snapshot(["pool"], "https://rpc.invalid", timeout=timeout)
                with self.assertRaisesRegex(ValueError, "finite positive"):
                    fetch_current_slot("https://rpc.invalid", timeout=timeout)

    def test_rejects_response_count_mismatch(self):
        payload = {"result": {"context": {"slot": 123}, "value": []}}
        with patch("solana_account_snapshot.urlopen", return_value=_Response(payload)):
            with self.assertRaises(ValueError):
                fetch_account_snapshot(["pool"], "https://rpc.invalid")

    def test_rejects_invalid_context_slot(self):
        payload = {"result": {"context": {"slot": 0}, "value": [None]}}
        with patch("solana_account_snapshot.urlopen", return_value=_Response(payload)):
            with self.assertRaises(ValueError):
                fetch_account_snapshot(["pool"], "https://rpc.invalid")

    def test_rejects_non_base64_account_data(self):
        payload = {"result": {"context": {"slot": 123}, "value": [
            {"owner": "program", "data": ["{}", "jsonParsed"]}
        ]}}
        with patch("solana_account_snapshot.urlopen", return_value=_Response(payload)):
            with self.assertRaises(ValueError):
                fetch_account_snapshot(["pool"], "https://rpc.invalid")

    def test_rpc_errors_do_not_echo_endpoint(self):
        payload = {"error": {"code": -32000, "message": "failed"}}
        with patch("solana_account_snapshot.urlopen", return_value=_Response(payload)):
            with self.assertRaisesRegex(RuntimeError, "code=-32000"):
                fetch_account_snapshot(["pool"], "https://rpc.invalid/secret-key")

    def test_marks_result_read_only(self):
        payload = {"result": {"context": {"slot": 123}, "value": [None]}}
        with patch("solana_account_snapshot.urlopen", return_value=_Response(payload)):
            result = fetch_account_snapshot(["pool"], "https://rpc.invalid")
        self.assertTrue(result["read_only"])
        self.assertFalse(result["transactions_sent"])

    def test_extracts_only_exact_existing_account(self):
        snapshot = {"context_slot": 12, "accounts": [
            {"address": "pool", "exists": True, "account": {"owner": "program"}},
            {"address": "vault", "exists": False, "account": None},
        ]}
        self.assertEqual(account_from_snapshot(snapshot, "pool")["owner"], "program")
        with self.assertRaises(ValueError):
            account_from_snapshot(snapshot, "vault")
        with self.assertRaises(ValueError):
            account_from_snapshot(snapshot, "other")


if __name__ == "__main__":
    unittest.main()
