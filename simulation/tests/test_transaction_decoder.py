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
        self.assertEqual(candidate["vault_0"], "KEY9")
        self.assertEqual(candidate["vault_1"], "KEY10")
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


    def test_decodes_raydium_amm_v4_initialize2(self):
        from transaction_decoder import RAYDIUM_AMM_V4_PROGRAM_ID
        accounts = [f"AMM{i}" for i in range(21)]
        payload = {"result": {"transaction": {"signatures": ["amm-v4"],
            "message": {"accountKeys": accounts + [RAYDIUM_AMM_V4_PROGRAM_ID],
                "instructions": [{"programIdIndex": 21, "accounts": list(range(21)),
                    "data": _base58_encode(bytes([1]) + bytes(24))}]}},
            "meta": {"err": None}}}
        candidate = decode_transaction(payload)["raydium_amm_v4_pool_creations"][0]
        self.assertEqual(candidate["pool_address"], "AMM4")
        self.assertEqual(candidate["creator"], "AMM17")
        self.assertEqual(candidate["base_mint"], "AMM8")
        self.assertEqual(candidate["quote_mint"], "AMM9")
        self.assertEqual(candidate["vault_0"], "AMM10")
        self.assertEqual(candidate["vault_1"], "AMM11")
        self.assertEqual(candidate["status"], "INSTRUCTION_CANDIDATE")

    def test_rejects_non_initialize2_raydium_amm_v4_instruction(self):
        from transaction_decoder import RAYDIUM_AMM_V4_PROGRAM_ID
        payload = {"result": {"transaction": {"signatures": ["amm-v4-swap"],
            "message": {"accountKeys": [RAYDIUM_AMM_V4_PROGRAM_ID, "POOL"],
                "instructions": [{"programIdIndex": 0, "accounts": [1],
                    "data": _base58_encode(bytes([9]) + bytes(24))}]}},
            "meta": {"err": None}}}
        self.assertEqual(decode_transaction(payload)["raydium_amm_v4_pool_creations"], [])

    def test_decodes_raydium_cpmm_initialize(self):
        from transaction_decoder import RAYDIUM_CPMM_PROGRAM_ID
        discriminator = bytes([175, 175, 109, 31, 13, 152, 155, 237])
        accounts = [f"CPMM{i}" for i in range(20)]
        payload = {"result": {"transaction": {"signatures": ["cpmm"],
            "message": {"accountKeys": accounts + [RAYDIUM_CPMM_PROGRAM_ID],
                "instructions": [{"programIdIndex": 20, "accounts": list(range(20)),
                    "data": _base58_encode(discriminator + bytes(24))}]}},
            "meta": {"err": None}}}
        candidate = decode_transaction(payload)["raydium_cpmm_pool_creations"][0]
        self.assertEqual(candidate["pool_address"], "CPMM3")
        self.assertEqual(candidate["creator"], "CPMM0")
        self.assertEqual(candidate["base_mint"], "CPMM4")
        self.assertEqual(candidate["quote_mint"], "CPMM5")
        self.assertEqual(candidate["vault_0"], "CPMM10")
        self.assertEqual(candidate["vault_1"], "CPMM11")
        self.assertEqual(candidate["status"], "INSTRUCTION_CANDIDATE")

    def test_does_not_classify_raydium_cpmm_swap_as_initialize(self):
        from transaction_decoder import RAYDIUM_CPMM_PROGRAM_ID
        not_initialize = bytes([1, 2, 3, 4, 5, 6, 7, 8])
        payload = {"result": {"transaction": {"signatures": ["cpmm-swap"],
            "message": {"accountKeys": [RAYDIUM_CPMM_PROGRAM_ID, "POOL"],
                "instructions": [{"programIdIndex": 0, "accounts": [1],
                    "data": _base58_encode(not_initialize + bytes(24))}]}},
            "meta": {"err": None}}}
        self.assertEqual(decode_transaction(payload)["raydium_cpmm_pool_creations"], [])

    def test_marks_raydium_wrong_account_counts(self):
        from transaction_decoder import RAYDIUM_AMM_V4_PROGRAM_ID, RAYDIUM_CPMM_PROGRAM_ID
        amm_accounts = [f"A{i}" for i in range(20)]
        cpmm_accounts = [f"C{i}" for i in range(19)]
        payload = {"result": {"transaction": {"signatures": ["wrong-counts"],
            "message": {"accountKeys": amm_accounts + cpmm_accounts +
                [RAYDIUM_AMM_V4_PROGRAM_ID, RAYDIUM_CPMM_PROGRAM_ID],
                "instructions": [
                    {"programIdIndex": 39, "accounts": list(range(20)),
                     "data": _base58_encode(bytes([1]) + bytes(24))},
                    {"programIdIndex": 40, "accounts": list(range(20, 39)),
                     "data": _base58_encode(bytes([175, 175, 109, 31, 13, 152, 155, 237]) + bytes(24))}
                ]}},
            "meta": {"err": None}}}
        out = decode_transaction(payload)
        self.assertEqual(out["raydium_amm_v4_pool_creations"][0]["status"], "ACCOUNT_COUNT_MISMATCH")
        self.assertEqual(out["raydium_cpmm_pool_creations"][0]["status"], "ACCOUNT_COUNT_MISMATCH")


    def test_decodes_orca_initialize_pool(self):
        from transaction_decoder import ORCA_WHIRLPOOLS_PROGRAM_ID, ORCA_INITIALIZE_POOL_DISCRIMINATOR
        accounts = [f"ORCA{i}" for i in range(11)]
        payload = {"result": {"transaction": {"signatures": ["orca-v1"],
            "message": {"accountKeys": accounts + [ORCA_WHIRLPOOLS_PROGRAM_ID],
                "instructions": [{"programIdIndex": 11, "accounts": list(range(11)),
                    "data": _base58_encode(ORCA_INITIALIZE_POOL_DISCRIMINATOR + bytes(19))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["orca_whirlpool_pool_creations"][0]
        self.assertEqual(item["pool_address"], "ORCA4")
        self.assertEqual(item["creator"], "ORCA3")
        self.assertEqual(item["base_mint"], "ORCA1")
        self.assertEqual(item["quote_mint"], "ORCA2")
        self.assertEqual(item["vault_0"], "ORCA5")
        self.assertEqual(item["vault_1"], "ORCA6")
        self.assertEqual(item["status"], "INSTRUCTION_CANDIDATE")

    def test_decodes_orca_initialize_pool_v2(self):
        from transaction_decoder import ORCA_WHIRLPOOLS_PROGRAM_ID, ORCA_INITIALIZE_POOL_V2_DISCRIMINATOR
        accounts = [f"ORCAV2{i}" for i in range(14)]
        payload = {"result": {"transaction": {"signatures": ["orca-v2"],
            "message": {"accountKeys": accounts + [ORCA_WHIRLPOOLS_PROGRAM_ID],
                "instructions": [{"programIdIndex": 14, "accounts": list(range(14)),
                    "data": _base58_encode(ORCA_INITIALIZE_POOL_V2_DISCRIMINATOR + bytes(18))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["orca_whirlpool_pool_creations"][0]
        self.assertEqual(item["pool_address"], "ORCAV26")
        self.assertEqual(item["creator"], "ORCAV25")
        self.assertEqual(item["base_mint"], "ORCAV21")
        self.assertEqual(item["quote_mint"], "ORCAV22")
        self.assertEqual(item["vault_0"], "ORCAV27")
        self.assertEqual(item["vault_1"], "ORCAV28")

    def test_decodes_orca_adaptive_fee_pool(self):
        from transaction_decoder import ORCA_WHIRLPOOLS_PROGRAM_ID, ORCA_INITIALIZE_POOL_ADAPTIVE_FEE_DISCRIMINATOR
        accounts = [f"ORCAAF{i}" for i in range(16)]
        payload = {"result": {"transaction": {"signatures": ["orca-adaptive"],
            "message": {"accountKeys": accounts + [ORCA_WHIRLPOOLS_PROGRAM_ID],
                "instructions": [{"programIdIndex": 16, "accounts": list(range(16)),
                    "data": _base58_encode(ORCA_INITIALIZE_POOL_ADAPTIVE_FEE_DISCRIMINATOR + bytes(17))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["orca_whirlpool_pool_creations"][0]
        self.assertEqual(item["pool_address"], "ORCAAF7")
        self.assertEqual(item["creator"], "ORCAAF5")
        self.assertEqual(item["base_mint"], "ORCAAF1")
        self.assertEqual(item["quote_mint"], "ORCAAF2")
        self.assertEqual(item["vault_0"], "ORCAAF9")
        self.assertEqual(item["vault_1"], "ORCAAF10")

    def test_rejects_orca_non_pool_instruction(self):
        from transaction_decoder import ORCA_WHIRLPOOLS_PROGRAM_ID
        accounts = [f"KEY{i}" for i in range(14)]
        payload = {"result": {"transaction": {"signatures": ["orca-swap"],
            "message": {"accountKeys": accounts + [ORCA_WHIRLPOOLS_PROGRAM_ID],
                "instructions": [{"programIdIndex": 14, "accounts": list(range(14)),
                    "data": _base58_encode(bytes([1,2,3,4,5,6,7,8]) + bytes(18))}]}},
            "meta": {"err": None}}}
        self.assertEqual(decode_transaction(payload)["orca_whirlpool_pool_creations"], [])

    def test_marks_orca_short_account_list_as_mismatch(self):
        from transaction_decoder import ORCA_WHIRLPOOLS_PROGRAM_ID, ORCA_INITIALIZE_POOL_V2_DISCRIMINATOR
        accounts = [f"KEY{i}" for i in range(13)]
        payload = {"result": {"transaction": {"signatures": ["orca-short"],
            "message": {"accountKeys": accounts + [ORCA_WHIRLPOOLS_PROGRAM_ID],
                "instructions": [{"programIdIndex": 13, "accounts": list(range(13)),
                    "data": _base58_encode(ORCA_INITIALIZE_POOL_V2_DISCRIMINATOR + bytes(18))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["orca_whirlpool_pool_creations"][0]
        self.assertEqual(item["status"], "ACCOUNT_COUNT_MISMATCH")
        self.assertIsNone(item["pool_address"])


    def test_decodes_meteora_dlmm_permissionless_initializers(self):
        from transaction_decoder import (
            METEORA_DLMM_PROGRAM_ID,
            METEORA_DLMM_INITIALIZE_PAIR_DISCRIMINATOR,
            METEORA_DLMM_INITIALIZE_PAIR2_DISCRIMINATOR,
            METEORA_DLMM_INITIALIZE_CUSTOMIZABLE_DISCRIMINATOR,
            METEORA_DLMM_INITIALIZE_CUSTOMIZABLE2_DISCRIMINATOR,
        )
        cases = [
            (METEORA_DLMM_INITIALIZE_PAIR_DISCRIMINATOR, 14, "initialize_lb_pair"),
            (METEORA_DLMM_INITIALIZE_PAIR2_DISCRIMINATOR, 16, "initialize_lb_pair2"),
            (METEORA_DLMM_INITIALIZE_CUSTOMIZABLE_DISCRIMINATOR, 14,
             "initialize_customizable_permissionless_lb_pair"),
            (METEORA_DLMM_INITIALIZE_CUSTOMIZABLE2_DISCRIMINATOR, 17,
             "initialize_customizable_permissionless_lb_pair2"),
        ]
        for discriminator, count, name in cases:
            with self.subTest(instruction=name):
                accounts = [f"METEORA{i}" for i in range(count)]
                payload = {"result": {"transaction": {"signatures": ["meteora"],
                    "message": {"accountKeys": accounts + [METEORA_DLMM_PROGRAM_ID],
                        "instructions": [{"programIdIndex": count, "accounts": list(range(count)),
                            "data": _base58_encode(discriminator + bytes(40))}]}},
                    "meta": {"err": None}}}
                item = decode_transaction(payload)["meteora_dlmm_pool_creations"][0]
                self.assertEqual(item["instruction"], name)
                self.assertEqual(item["pool_address"], "METEORA0")
                self.assertEqual(item["creator"], "METEORA8")
                self.assertEqual(item["base_mint"], "METEORA2")
                self.assertEqual(item["quote_mint"], "METEORA3")
                self.assertEqual(item["vault_0"], "METEORA4")
                self.assertEqual(item["vault_1"], "METEORA5")
                self.assertEqual(item["status"], "INSTRUCTION_CANDIDATE")
                self.assertFalse(item["pool_state_verified"])

    def test_rejects_meteora_dlmm_non_initialize_instruction(self):
        from transaction_decoder import METEORA_DLMM_PROGRAM_ID
        payload = {"result": {"transaction": {"signatures": ["meteora-swap"],
            "message": {"accountKeys": [METEORA_DLMM_PROGRAM_ID, "POOL"],
                "instructions": [{"programIdIndex": 0, "accounts": [1],
                    "data": _base58_encode(bytes([1,2,3,4,5,6,7,8]) + bytes(40))}]}},
            "meta": {"err": None}}}
        self.assertEqual(decode_transaction(payload)["meteora_dlmm_pool_creations"], [])

    def test_marks_meteora_dlmm_wrong_account_count_without_positional_fields(self):
        from transaction_decoder import (
            METEORA_DLMM_PROGRAM_ID, METEORA_DLMM_INITIALIZE_PAIR2_DISCRIMINATOR
        )
        accounts = [f"METEORA{i}" for i in range(15)]
        payload = {"result": {"transaction": {"signatures": ["meteora-short"],
            "message": {"accountKeys": accounts + [METEORA_DLMM_PROGRAM_ID],
                "instructions": [{"programIdIndex": 15, "accounts": list(range(15)),
                    "data": _base58_encode(METEORA_DLMM_INITIALIZE_PAIR2_DISCRIMINATOR + bytes(40))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["meteora_dlmm_pool_creations"][0]
        self.assertEqual(item["status"], "ACCOUNT_COUNT_MISMATCH")
        self.assertIsNone(item["pool_address"])
        self.assertIsNone(item["base_mint"])

    def test_decodes_meteora_dlmm_inner_instruction(self):
        from transaction_decoder import (
            METEORA_DLMM_PROGRAM_ID, METEORA_DLMM_INITIALIZE_PAIR_DISCRIMINATOR
        )
        accounts = [f"INNER{i}" for i in range(14)]
        payload = {"result": {"transaction": {"signatures": ["meteora-inner"],
            "message": {"accountKeys": accounts + [METEORA_DLMM_PROGRAM_ID],
                "instructions": []}},
            "meta": {"err": None, "innerInstructions": [{"index": 0, "instructions": [
                {"programIdIndex": 14, "accounts": list(range(14)),
                 "data": _base58_encode(METEORA_DLMM_INITIALIZE_PAIR_DISCRIMINATOR + bytes(40))}
            ]}]}}}
        item = decode_transaction(payload)["meteora_dlmm_pool_creations"][0]
        self.assertEqual(item["instruction_scope"], "inner")
        self.assertEqual(item["pool_address"], "INNER0")


    def test_decodes_phoenix_initialize_market(self):
        from transaction_decoder import PHOENIX_PROGRAM_ID
        accounts = [f"PHOENIX{i}" for i in range(10)]
        payload = {"result": {"transaction": {"signatures": ["phoenix-market"],
            "message": {"accountKeys": accounts + [PHOENIX_PROGRAM_ID],
                "instructions": [{"programIdIndex": 10, "accounts": list(range(10)),
                    "data": _base58_encode(bytes([100]) + bytes(48))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["phoenix_market_creations"][0]
        self.assertEqual(item["market_address"], "PHOENIX2")
        self.assertEqual(item["creator"], "PHOENIX3")
        self.assertEqual(item["base_mint"], "PHOENIX4")
        self.assertEqual(item["quote_mint"], "PHOENIX5")
        self.assertEqual(item["vault_0"], "PHOENIX6")
        self.assertEqual(item["vault_1"], "PHOENIX7")
        self.assertEqual(item["status"], "INSTRUCTION_CANDIDATE")

    def test_marks_phoenix_short_account_list_without_fields(self):
        from transaction_decoder import PHOENIX_PROGRAM_ID
        accounts = [f"PHOENIX{i}" for i in range(9)]
        payload = {"result": {"transaction": {"signatures": ["phoenix-short"],
            "message": {"accountKeys": accounts + [PHOENIX_PROGRAM_ID],
                "instructions": [{"programIdIndex": 9, "accounts": list(range(9)),
                    "data": _base58_encode(bytes([100]) + bytes(48))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["phoenix_market_creations"][0]
        self.assertEqual(item["status"], "ACCOUNT_COUNT_MISMATCH")
        self.assertIsNone(item["market_address"])

    def test_rejects_phoenix_non_initialize_instruction(self):
        from transaction_decoder import PHOENIX_PROGRAM_ID
        payload = {"result": {"transaction": {"signatures": ["phoenix-order"],
            "message": {"accountKeys": [PHOENIX_PROGRAM_ID, "MARKET"],
                "instructions": [{"programIdIndex": 0, "accounts": [1],
                    "data": _base58_encode(bytes([0]) + bytes(32))}]}},
            "meta": {"err": None}}}
        self.assertEqual(decode_transaction(payload)["phoenix_market_creations"], [])

    def test_decodes_openbook_v2_create_market(self):
        from transaction_decoder import OPENBOOK_V2_PROGRAM_ID, OPENBOOK_V2_CREATE_MARKET_DISCRIMINATOR
        accounts = [f"OPENBOOK{i}" for i in range(21)]
        payload = {"result": {"transaction": {"signatures": ["openbook-market"],
            "message": {"accountKeys": accounts + [OPENBOOK_V2_PROGRAM_ID],
                "instructions": [{"programIdIndex": 21, "accounts": list(range(21)),
                    "data": _base58_encode(OPENBOOK_V2_CREATE_MARKET_DISCRIMINATOR + bytes(80))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["openbook_v2_market_creations"][0]
        self.assertEqual(item["market_address"], "OPENBOOK0")
        self.assertEqual(item["creator"], "OPENBOOK5")
        self.assertEqual(item["base_mint"], "OPENBOOK8")
        self.assertEqual(item["quote_mint"], "OPENBOOK9")
        self.assertEqual(item["bids"], "OPENBOOK2")
        self.assertEqual(item["asks"], "OPENBOOK3")
        self.assertEqual(item["event_heap"], "OPENBOOK4")
        self.assertEqual(item["vault_0"], "OPENBOOK6")
        self.assertEqual(item["vault_1"], "OPENBOOK7")
        self.assertEqual(item["status"], "INSTRUCTION_CANDIDATE")

    def test_marks_openbook_v2_wrong_account_count_without_fields(self):
        from transaction_decoder import OPENBOOK_V2_PROGRAM_ID, OPENBOOK_V2_CREATE_MARKET_DISCRIMINATOR
        accounts = [f"OPENBOOK{i}" for i in range(20)]
        payload = {"result": {"transaction": {"signatures": ["openbook-short"],
            "message": {"accountKeys": accounts + [OPENBOOK_V2_PROGRAM_ID],
                "instructions": [{"programIdIndex": 20, "accounts": list(range(20)),
                    "data": _base58_encode(OPENBOOK_V2_CREATE_MARKET_DISCRIMINATOR + bytes(80))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["openbook_v2_market_creations"][0]
        self.assertEqual(item["status"], "ACCOUNT_COUNT_MISMATCH")
        self.assertIsNone(item["market_address"])
        self.assertIsNone(item["base_mint"])

    def test_rejects_openbook_v2_non_create_market_instruction(self):
        from transaction_decoder import OPENBOOK_V2_PROGRAM_ID
        payload = {"result": {"transaction": {"signatures": ["openbook-order"],
            "message": {"accountKeys": [OPENBOOK_V2_PROGRAM_ID, "MARKET"],
                "instructions": [{"programIdIndex": 0, "accounts": [1],
                    "data": _base58_encode(bytes([1,2,3,4,5,6,7,8]) + bytes(40))}]}},
            "meta": {"err": None}}}
        self.assertEqual(decode_transaction(payload)["openbook_v2_market_creations"], [])

    def test_decodes_phoenix_inner_market_initialization(self):
        from transaction_decoder import PHOENIX_PROGRAM_ID
        accounts = [f"PHOENIX_INNER{i}" for i in range(10)]
        payload = {"result": {"transaction": {"signatures": ["phoenix-inner"],
            "message": {"accountKeys": accounts + [PHOENIX_PROGRAM_ID], "instructions": []}},
            "meta": {"err": None, "innerInstructions": [{"index": 0, "instructions": [
                {"programIdIndex": 10, "accounts": list(range(10)),
                 "data": _base58_encode(bytes([100]) + bytes(48))}
            ]}]}}}
        item = decode_transaction(payload)["phoenix_market_creations"][0]
        self.assertEqual(item["instruction_scope"], "inner")
        self.assertEqual(item["market_address"], "PHOENIX_INNER2")

    def test_decodes_meteora_dbc_virtual_pool_initializers_from_idl(self):
        from transaction_decoder import (
            METEORA_DBC_PROGRAM_ID,
            METEORA_DBC_INITIALIZE_SPL_DISCRIMINATOR,
            METEORA_DBC_INITIALIZE_TOKEN2022_DISCRIMINATOR,
            METEORA_DBC_INITIALIZE_TRANSFER_HOOK_DISCRIMINATOR,
        )
        cases = [
            (METEORA_DBC_INITIALIZE_SPL_DISCRIMINATOR, 16,
             "initialize_virtual_pool_with_spl_token"),
            (METEORA_DBC_INITIALIZE_TOKEN2022_DISCRIMINATOR, 14,
             "initialize_virtual_pool_with_token2022"),
            (METEORA_DBC_INITIALIZE_TRANSFER_HOOK_DISCRIMINATOR, 15,
             "initialize_virtual_pool_with_token2022_transfer_hook"),
        ]
        for discriminator, count, name in cases:
            with self.subTest(instruction=name):
                accounts = [f"DBC{i}" for i in range(count)]
                payload = {"result": {"transaction": {"signatures": ["dbc-init"],
                    "message": {"accountKeys": accounts + [METEORA_DBC_PROGRAM_ID],
                        "instructions": [{"programIdIndex": count, "accounts": list(range(count)),
                            "data": _base58_encode(discriminator + bytes(64))}]}},
                    "meta": {"err": None}}}
                item = decode_transaction(payload)["meteora_dbc_pool_creations"][0]
                self.assertEqual(item["instruction"], name)
                self.assertEqual(item["pool_address"], "DBC5")
                self.assertEqual(item["creator"], "DBC2")
                self.assertEqual(item["base_mint"], "DBC3")
                self.assertEqual(item["quote_mint"], "DBC4")
                self.assertEqual(item["vault_0"], "DBC6")
                self.assertEqual(item["vault_1"], "DBC7")
                self.assertEqual(item["status"], "INSTRUCTION_CANDIDATE")
                self.assertFalse(item["pool_state_verified"])

    def test_marks_meteora_dbc_wrong_account_count_without_positional_fields(self):
        from transaction_decoder import (
            METEORA_DBC_PROGRAM_ID, METEORA_DBC_INITIALIZE_TOKEN2022_DISCRIMINATOR
        )
        accounts = [f"DBC{i}" for i in range(13)]
        payload = {"result": {"transaction": {"signatures": ["dbc-short"],
            "message": {"accountKeys": accounts + [METEORA_DBC_PROGRAM_ID],
                "instructions": [{"programIdIndex": 13, "accounts": list(range(13)),
                    "data": _base58_encode(METEORA_DBC_INITIALIZE_TOKEN2022_DISCRIMINATOR + bytes(64))}]}},
            "meta": {"err": None}}}
        item = decode_transaction(payload)["meteora_dbc_pool_creations"][0]
        self.assertEqual(item["status"], "ACCOUNT_COUNT_MISMATCH")
        self.assertIsNone(item["pool_address"])
        self.assertIsNone(item["vault_0"])

if __name__ == "__main__":
    unittest.main()
