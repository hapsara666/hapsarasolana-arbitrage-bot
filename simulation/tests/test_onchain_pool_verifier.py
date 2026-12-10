import unittest

from onchain_pool_verifier import verify_vault_response


def account(mint, amount, decimals):
    return {
        "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "data": {"program": "spl-token", "parsed": {"type": "account", "info": {
            "mint": mint,
            "tokenAmount": {"amount": str(amount), "decimals": decimals,
                            "uiAmountString": str(int(amount) / (10 ** decimals))},
        }}},
    }


class OnchainPoolVerifierTests(unittest.TestCase):
    def test_verifies_two_vaults_and_estimates_usd_from_external_prices(self):
        response = {"result": {"value": [
            account("MINT_A", 2500000, 6),
            account("USDC", 125000000, 6),
        ]}}
        result = verify_vault_response(
            response, ("MINT_A", "USDC"), {"MINT_A": "2", "USDC": "1"}
        )
        self.assertEqual(result["status"], "ONCHAIN_VAULTS_VERIFIED")
        self.assertEqual(result["estimated_tvl_usd"], "130")
        self.assertEqual({v["mint"] for v in result["vaults"]}, {"MINT_A", "USDC"})

    def test_reports_missing_account(self):
        result = verify_vault_response(
            {"result": {"value": [account("MINT_A", 1, 0), None]}},
            ("MINT_A", "USDC"), {"MINT_A": 1, "USDC": 1}
        )
        self.assertEqual(result["status"], "VAULT_ACCOUNT_MISSING")

    def test_rejects_wrong_vault_mint(self):
        result = verify_vault_response(
            {"result": {"value": [account("MINT_A", 1, 0), account("OTHER", 1, 0)]}},
            ("MINT_A", "USDC"), {"MINT_A": 1, "USDC": 1}
        )
        self.assertEqual(result["status"], "VAULT_MINT_MISMATCH")

    def test_keeps_balance_verification_when_price_is_missing(self):
        result = verify_vault_response(
            {"result": {"value": [account("MINT_A", 1, 0), account("USDC", 1, 0)]}},
            ("MINT_A", "USDC"), {"MINT_A": 1}
        )
        self.assertEqual(result["status"], "ONCHAIN_VAULTS_VERIFIED_PRICE_UNAVAILABLE")
        self.assertIsNone(result["estimated_tvl_usd"])

    def test_rejects_unparsed_account(self):
        result = verify_vault_response(
            {"result": {"value": [{}, account("USDC", 1, 0)]}},
            ("MINT_A", "USDC"), {"MINT_A": 1, "USDC": 1}
        )
        self.assertEqual(result["status"], "VAULT_NOT_PARSED_TOKEN_ACCOUNT")


if __name__ == "__main__":
    unittest.main()
