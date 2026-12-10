import unittest
from transaction_decoder import decode_transaction

class TransactionDecoderTests(unittest.TestCase):
    def test_extracts_accounts_mints_and_programs(self):
        payload={"result":{"slot":42,"blockTime":123,"transaction":{"signatures":["sig"],"message":{"accountKeys":[{"pubkey":"ACCOUNT1"},{"pubkey":"PROGRAM1"}],"instructions":[{"programId":"PROGRAM1"}]}},"meta":{"err":None,"preTokenBalances":[{"mint":"MINT1"}],"postTokenBalances":[{"mint":"MINT2"}],"logMessages":["InitializePool"]}}}
        out=decode_transaction(payload)
        self.assertEqual(out["signature"],"sig")
        self.assertEqual(out["account_keys"],["ACCOUNT1","PROGRAM1"])
        self.assertEqual(out["program_ids"],["PROGRAM1"])
        self.assertEqual(out["token_mints"],["MINT1","MINT2"])
    def test_rejects_missing_or_failed_transaction(self):
        with self.assertRaises(ValueError): decode_transaction({"result":None})
        with self.assertRaises(ValueError):
            decode_transaction({"result":{"meta":{"err":{"InstructionError":[0,"failed"]}}}})
if __name__=="__main__": unittest.main()
