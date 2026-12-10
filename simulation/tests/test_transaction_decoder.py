import unittest

from transaction_decoder import PUMPSWAP_PROGRAM_ID, decode_transaction


def _base58_encode(raw):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    zeros = len(raw) - len(raw.lstrip(bytes([0])))
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = alphabet[remainder] + encoded
    return ("1" * zeros) + encoded


class TransactionDecoderTests(unittest.TestCase):
    def test_extracts_accounts_mints_and_programs(self):
        payload = {
            "result": {
                "slot": 42,
                "blockTime": 123,
                "transaction": {
                    "signatures": ["sig"],
                    "message": {
                        "accountKeys": [{"pubkey": "ACCOUNT1"}, {"pubkey": "PROGRAM1"}],
                        "instructions": [{"programId": "PROGRAM1"}],
                    },
                },
                "meta": {
                    "err": None,
                    "preTokenBalances": [{"mint": "MINT1"}],
                    "postTokenBalances": [{"mint": "MINT2"}],
                    "logMessages": ["InitializePool"],
                },
            }
        }
        out = decode_transaction(payload)
        self.assertEqual(out["signature"], "sig")
        self.assertEqual(out["account_keys"], ["ACCOUNT1", "PROGRAM1"])
        self.assertEqual(out["program_ids"], ["PROGRAM1"])
        self.assertEqual(out["token_mints"], ["MINT1", "MINT2"])
        self.assertEqual(out["pump_swap_pool_creations"], [])

    def test_rejects_missing_or_failed_transaction(self):
        with self.assertRaises(ValueError):
            decode_transaction({"result": None})
        with self.assertRaises(ValueError):
            decode_transaction({"result": {"meta": {"err": {"InstructionError": [0, "failed"]}}}})

    def test_decodes_pumpswap_create_pool_account_positions(self):
        discriminator = bytes([233, 146, 209, 142, 207, 104, 64, 188])
        accounts = [f"KEY{i}" for i in range(18)]
        payload = {
            "result": {
                "transaction": {
                    "signatures": ["create-sig"],
                    "message": {
                        "accountKeys": accounts + [PUMPSWAP_PROGRAM_ID],
                        "instructions": [{
                            "programIdIndex": 18,
                            "accounts": list(range(18)),
                            "data": _base58_encode(discriminator + bytes(64)),
                        }],
                    },
                },
                "meta": {"err": None},
            }
        }
        out = decode_transaction(payload)
        self.assertEqual(len(out["pump_swap_pool_creations"]), 1)
        candidate = out["pump_swap_pool_creations"][0]
        self.assertEqual(candidate["pool_address"], "KEY0")
        self.assertEqual(candidate["creator"], "KEY2")
        self.assertEqual(candidate["base_mint"], "KEY3")
        self.assertEqual(candidate["quote_mint"], "KEY4")
        self.assertEqual(candidate["account_count"], 18)
        self.assertTrue(candidate["account_count_valid"])
        self.assertEqual(candidate["status"], "INSTRUCTION_CANDIDATE")
        self.assertFalse(candidate["pool_state_verified"])

    def test_does_not_classify_buy_or_sell_as_pool_creation(self):
        buy_discriminator = bytes([102, 6, 61, 18, 1, 218, 235, 234])
        payload = {
            "result": {
                "transaction": {
                    "signatures": ["swap-sig"],
                    "message": {
                        "accountKeys": [PUMPSWAP_PROGRAM_ID, "POOL"],
                        "instructions": [{
                            "programIdIndex": 0,
                            "accounts": [1],
                            "data": _base58_encode(buy_discriminator + bytes(16)),
                        }],
                    },
                },
                "meta": {"err": None},
            }
        }
        out = decode_transaction(payload)
        self.assertEqual(out["pump_swap_pool_creations"], [])

    def test_recognizes_inner_create_pool_instruction(self):
        discriminator = bytes([233, 146, 209, 142, 207, 104, 64, 188])
        accounts = [f"KEY{i}" for i in range(18)]
        payload = {
            "result": {
                "transaction": {
                    "signatures": ["inner-sig"],
                    "message": {
                        "accountKeys": accounts + [PUMPSWAP_PROGRAM_ID],
                        "instructions": [],
                    },
                },
                "meta": {
                    "err": None,
                    "innerInstructions": [{
                        "index": 0,
                        "instructions": [{
                            "programIdIndex": 18,
                            "accounts": list(range(18)),
                            "data": _base58_encode(discriminator),
                        }],
                    }],
                },
            }
        }
        candidate = decode_transaction(payload)["pump_swap_pool_creations"][0]
        self.assertEqual(candidate["instruction_scope"], "inner")
        self.assertEqual(candidate["parent_instruction_index"], 0)
        self.assertEqual(candidate["pool_address"], "KEY0")


    def test_preserves_duplicate_account_key_positions(self):
        discriminator = bytes([233, 146, 209, 142, 207, 104, 64, 188])
        accounts = ["POOL", "POOL"] + [f"KEY{i}" for i in range(2, 18)]
        payload = {
            "result": {
                "transaction": {
                    "signatures": ["duplicate-key-sig"],
                    "message": {
                        "accountKeys": accounts + [PUMPSWAP_PROGRAM_ID],
                        "instructions": [{
                            "programIdIndex": 18,
                            "accounts": list(range(18)),
                            "data": _base58_encode(discriminator),
                        }],
                    },
                },
                "meta": {"err": None},
            }
        }
        candidate = decode_transaction(payload)["pump_swap_pool_creations"][0]
        self.assertEqual(candidate["pool_address"], "POOL")
        self.assertEqual(candidate["creator"], "KEY2")
        self.assertEqual(candidate["base_mint"], "KEY3")

    def test_marks_wrong_account_count_as_unverified(self):
        discriminator = bytes([233, 146, 209, 142, 207, 104, 64, 188])
        accounts = [f"KEY{i}" for i in range(17)]
        payload = {
            "result": {
                "transaction": {
                    "signatures": ["bad-layout-sig"],
                    "message": {
                        "accountKeys": accounts + [PUMPSWAP_PROGRAM_ID],
                        "instructions": [{
                            "programIdIndex": 17,
                            "accounts": list(range(17)),
                            "data": _base58_encode(discriminator),
                        }],
                    },
                },
                "meta": {"err": None},
            }
        }
        candidate = decode_transaction(payload)["pump_swap_pool_creations"][0]
        self.assertFalse(candidate["account_count_valid"])
        self.assertEqual(candidate["status"], "ACCOUNT_COUNT_MISMATCH")


if __name__ == "__main__":
    unittest.main()
