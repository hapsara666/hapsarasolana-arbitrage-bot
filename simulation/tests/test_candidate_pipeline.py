import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
from candidate_pipeline import analyze_candidate, get_decoded_transaction, print_report, _verify_match_onchain
from types import SimpleNamespace

class CandidatePipelineTests(unittest.TestCase):
    @patch("candidate_pipeline._recent_pool_payload")
    @patch("candidate_pipeline.get_decoded_transaction")
    def test_requires_exact_pool_account_match(self, decoded, payload):
        decoded.return_value={"account_keys":["POOL1"],"token_mints":["MINT1"],"program_ids":[]}
        payload.return_value={"data":[{"id":"solana_POOL1","type":"pool","attributes":{"address":"POOL1","name":"A / USDC","reserve_in_usd":"250","pool_created_at":"2026-12-10T00:00:00Z","base_token_price_usd":"1"},"relationships":{"dex":{"data":{"id":"raydium"}},"base_token":{"data":{"id":"solana_A"}},"quote_token":{"data":{"id":"solana_USDC"}}}}],"included":[{"id":"raydium","type":"dex","attributes":{"name":"Raydium"}},{"id":"solana_A","type":"token","attributes":{"address":"A","symbol":"A"}},{"id":"solana_USDC","type":"token","attributes":{"address":"USDC","symbol":"USDC"}}]}
        with patch("candidate_pipeline.eligible_pools") as eligible:
            from new_pool_scanner import DiscoveredPool
            eligible.return_value=[DiscoveredPool("Raydium","raydium","POOL1","A / USDC","A","A","USDC",250,60,1)]
            with patch("candidate_pipeline.time") as mocked_time:
                mocked_time.monotonic.return_value=0
                result=analyze_candidate("sig")
        self.assertEqual(result["status"],"ONCHAIN_UNVERIFIED")
        self.assertTrue(result["matches"][0]["indexer_filters_pass"])
        self.assertEqual(result["onchain_verified_count"], 0)
    @patch("candidate_pipeline._verify_match_onchain")
    @patch("candidate_pipeline._recent_pool_payload")
    @patch("candidate_pipeline.get_decoded_transaction")
    def test_only_onchain_verified_candidate_can_pass(self, decoded, payload, verify):
        decoded.return_value = {"account_keys": ["POOL1"], "token_mints": [], "program_ids": [], "block_time": 1796860800}
        payload.return_value = {"data": [], "included": []}
        verify.return_value = {"status": "ONCHAIN_VAULTS_VERIFIED", "combined_filter_pass": True}
        with patch("candidate_pipeline.eligible_pools") as eligible:
            from new_pool_scanner import DiscoveredPool
            eligible.return_value = [DiscoveredPool("Raydium", "raydium", "POOL1", "A/USDC", "A", "A", "USDC", 500, 60, 1.0, "USDC", 1.0)]
            result = analyze_candidate("sig")
        self.assertEqual(result["status"], "ONCHAIN_FILTER_PASS")
        self.assertEqual(result["onchain_filter_pass_count"], 1)
    @patch("candidate_pipeline._recent_pool_payload",return_value={"data":[],"included":[]})
    @patch("candidate_pipeline.get_decoded_transaction",return_value={"account_keys":["SOME_ACCOUNT"],"token_mints":["MINT1"],"program_ids":[]})
    def test_does_not_match_by_token_mint_alone(self, decoded, payload):
        result=analyze_candidate("sig")
        self.assertEqual(result["status"],"DECODED_NOT_MATCHED")

    @patch("candidate_pipeline._rpc")
    def test_requests_transaction_version_one_support(self, rpc):
        rpc.return_value = {"result": None}
        with self.assertRaisesRegex(RuntimeError, "Transaction not available"):
            get_decoded_transaction("sig", attempts=1)
        params = rpc.call_args.args[1]
        self.assertEqual(params[1]["maxSupportedTransactionVersion"], 1)


    def test_report_displays_pumpswap_create_pool_candidate(self):
        report = {
            "status": "DECODED_NOT_MATCHED",
            "message": "No indexer match",
            "decoded": {
                "account_keys": ["POOL"],
                "token_mints": [],
                "program_ids": [],
                "pump_swap_pool_creations": [{
                    "status": "INSTRUCTION_CANDIDATE",
                    "pool_address": "POOL",
                    "creator": "CREATOR",
                    "base_mint": "BASE",
                    "quote_mint": "QUOTE",
                    "account_count": 18,
                    "expected_account_count": 18,
                }],
            },
        }
        output = StringIO()
        with redirect_stdout(output):
            print_report(report)
        self.assertIn("PUMPSWAP CREATE_POOL: INSTRUCTION_CANDIDATE", output.getvalue())
        self.assertIn("pool= POOL", output.getvalue())


    def test_report_displays_raydium_pool_candidates(self):
        report = {"status": "DECODED_NOT_MATCHED", "message": "No indexer match",
            "decoded": {"account_keys": [], "token_mints": [], "program_ids": [],
                "raydium_amm_v4_pool_creations": [{"status": "INSTRUCTION_CANDIDATE",
                    "pool_address": "AMM_POOL", "creator": "CREATOR", "base_mint": "M0",
                    "quote_mint": "M1", "account_count": 21, "expected_account_count": 21}],
                "raydium_cpmm_pool_creations": [{"status": "INSTRUCTION_CANDIDATE",
                    "pool_address": "CPMM_POOL", "creator": "CREATOR", "base_mint": "M0",
                    "quote_mint": "M1", "account_count": 20, "expected_account_count": 20}]}}
        output = StringIO()
        with redirect_stdout(output):
            print_report(report)
        self.assertIn("RAYDIUM AMM V4 INITIALIZE2: INSTRUCTION_CANDIDATE", output.getvalue())
        self.assertIn("RAYDIUM CPMM INITIALIZE: INSTRUCTION_CANDIDATE", output.getvalue())


    def test_report_displays_orca_pool_candidates(self):
        report = {"status": "DECODED_NOT_MATCHED", "message": "No indexer match",
            "decoded": {"account_keys": [], "token_mints": [], "program_ids": [],
                "orca_whirlpool_pool_creations": [{"status": "INSTRUCTION_CANDIDATE",
                    "pool_address": "ORCA_POOL", "creator": "FUNDER", "base_mint": "M0",
                    "quote_mint": "M1", "account_count": 14, "minimum_account_count": 14}]}}
        output = StringIO()
        with redirect_stdout(output):
            print_report(report)
        self.assertIn("ORCA WHIRLPOOLS INITIALIZE: INSTRUCTION_CANDIDATE", output.getvalue())


    def test_report_displays_meteora_dlmm_pool_candidate(self):
        report = {"status": "DECODED_NOT_MATCHED", "message": "No indexer match",
            "decoded": {"account_keys": [], "token_mints": [], "program_ids": [],
                "meteora_dlmm_pool_creations": [{"status": "INSTRUCTION_CANDIDATE",
                    "pool_address": "DLMM_POOL", "creator": "FUNDER", "base_mint": "M0",
                    "quote_mint": "M1", "account_count": 16, "expected_account_count": 16}]}}
        output = StringIO()
        with redirect_stdout(output):
            print_report(report)
        self.assertIn("METEORA DLMM INITIALIZE: INSTRUCTION_CANDIDATE", output.getvalue())
        self.assertIn("pool= DLMM_POOL", output.getvalue())


    def test_report_displays_phoenix_and_openbook_market_candidates(self):
        report = {"status": "DECODED_NOT_MATCHED", "message": "No indexer match",
            "decoded": {"account_keys": [], "token_mints": [], "program_ids": [],
                "phoenix_market_creations": [{"status": "INSTRUCTION_CANDIDATE",
                    "market_address": "PHOENIX_MARKET", "creator": "CREATOR",
                    "base_mint": "M0", "quote_mint": "M1", "account_count": 10}],
                "openbook_v2_market_creations": [{"status": "INSTRUCTION_CANDIDATE",
                    "market_address": "OPENBOOK_MARKET", "creator": "PAYER",
                    "base_mint": "M0", "quote_mint": "M1", "account_count": 21,
                    "expected_account_count": 21}]}}
        output = StringIO()
        with redirect_stdout(output):
            print_report(report)
        self.assertIn("PHOENIX INITIALIZE MARKET: INSTRUCTION_CANDIDATE", output.getvalue())
        self.assertIn("OPENBOOK V2 CREATE MARKET: INSTRUCTION_CANDIDATE", output.getvalue())
        self.assertIn("market= PHOENIX_MARKET", output.getvalue())


    @patch("candidate_pipeline._rpc")
    def test_pump_fun_bonding_curve_is_not_misverified_as_pumpswap(self, rpc):
        pool = SimpleNamespace(
            address="CURVE", dex="Pump.fun", base_mint="BASE_MINT",
            quote_mint="QUOTE_MINT", base_price_usd=1.0, quote_price_usd=1.0,
        )
        decoded = {"pump_swap_pool_creations": [{
            "pool_address": "CURVE", "account_count_valid": True,
            "vault_0": "NOT_A_CURVE_VAULT", "vault_1": "NOT_A_CURVE_VAULT_2",
        }]}
        result = _verify_match_onchain(decoded, pool, 200.0, 15.0)
        self.assertEqual(result["status"], "UNSUPPORTED_POOL_LAYOUT")
        self.assertEqual(result["venue"], "Pump.fun bonding curve")
        rpc.assert_not_called()

    @patch("candidate_pipeline._rpc")
    def test_pumpswap_candidate_reads_and_checks_both_vaults(self, rpc):
        def token_account(mint, amount, decimals):
            return {"data": {"program": "spl-token", "parsed": {"type": "account", "info": {
                "mint": mint,
                "tokenAmount": {"amount": str(amount), "decimals": decimals},
            }}}}
        rpc.return_value = {"result": {"value": [
            token_account("BASE_MINT", 2500000, 6),
            token_account("QUOTE_MINT", 125000000, 6),
        ]}}
        decoded = {"pump_swap_pool_creations": [{
            "pool_address": "PUMP_POOL", "account_count_valid": True,
            "vault_0": "PUMP_BASE_VAULT", "vault_1": "PUMP_QUOTE_VAULT",
        }]}
        pool = SimpleNamespace(
            address="PUMP_POOL", base_mint="BASE_MINT", quote_mint="QUOTE_MINT",
            base_price_usd=2.0, quote_price_usd=1.0,
        )
        result = _verify_match_onchain(decoded, pool, 200.0, 15.0)
        self.assertEqual(result["status"], "ONCHAIN_VAULTS_VERIFIED")
        self.assertEqual(rpc.call_args.args[1][0], ["PUMP_BASE_VAULT", "PUMP_QUOTE_VAULT"])

    @patch("candidate_pipeline._rpc")
    def test_meteora_dbc_candidate_reads_and_checks_both_vaults(self, rpc):
        def token_account(mint, amount, decimals):
            return {"data": {"program": "spl-token", "parsed": {"type": "account", "info": {
                "mint": mint,
                "tokenAmount": {"amount": str(amount), "decimals": decimals},
            }}}}
        rpc.return_value = {"result": {"value": [
            token_account("DBC_BASE", 2500000, 6),
            token_account("USDC", 125000000, 6),
        ]}}
        decoded = {"meteora_dbc_pool_creations": [{
            "pool_address": "DBC_POOL", "account_count_valid": True,
            "vault_0": "DBC_BASE_VAULT", "vault_1": "DBC_QUOTE_VAULT",
        }]}
        pool = SimpleNamespace(
            address="DBC_POOL", dex="Meteora DBC", base_mint="DBC_BASE",
            quote_mint="USDC", base_price_usd=2.0, quote_price_usd=1.0,
        )
        result = _verify_match_onchain(decoded, pool, 200.0, 15.0)
        self.assertEqual(result["status"], "ONCHAIN_VAULTS_VERIFIED")
        self.assertEqual(result["estimated_tvl_usd"], "130")
        self.assertEqual(rpc.call_args.args[1][0], ["DBC_BASE_VAULT", "DBC_QUOTE_VAULT"])

    @patch("candidate_pipeline._rpc")
    def test_candidate_pipeline_reads_and_checks_both_vaults(self, rpc):
        def token_account(mint, amount, decimals):
            return {"data": {"program": "spl-token", "parsed": {"type": "account", "info": {
                "mint": mint,
                "tokenAmount": {"amount": str(amount), "decimals": decimals},
            }}}}
        rpc.return_value = {"result": {"value": [
            token_account("MINT_A", 2500000, 6),
            token_account("USDC", 125000000, 6),
        ]}}
        decoded = {"raydium_cpmm_pool_creations": [{
            "pool_address": "POOL1", "account_count_valid": True,
            "vault_0": "VAULT_A", "vault_1": "VAULT_B",
        }]}
        pool = SimpleNamespace(
            address="POOL1", base_mint="MINT_A", quote_mint="USDC",
            base_price_usd=2.0, quote_price_usd=1.0,
        )
        result = _verify_match_onchain(decoded, pool, 200.0, 15.0)
        self.assertEqual(result["status"], "ONCHAIN_VAULTS_VERIFIED")
        self.assertEqual(result["estimated_tvl_usd"], "130")
        self.assertEqual(rpc.call_args.args[0], "getMultipleAccounts")
        self.assertEqual(rpc.call_args.args[1][0], ["VAULT_A", "VAULT_B"])

if __name__=="__main__": unittest.main()
