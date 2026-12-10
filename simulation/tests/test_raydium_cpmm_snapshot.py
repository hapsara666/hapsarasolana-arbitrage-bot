import base64
import unittest
from unittest.mock import patch

from raydium_cpmm_snapshot import (
    SPL_TOKEN_PROGRAM_ID,
    derive_raydium_cpmm_authority_pda,
    build_raydium_cpmm_snapshot,
    fetch_raydium_cpmm_snapshot,
    to_raydium_cpmm_quote_snapshot,
)
from local_quote_engine import quote_exact_in
from protocol_pool_decoder import (
    RAYDIUM_CPMM_CONFIG_DISCRIMINATOR,
    RAYDIUM_CPMM_CONFIG_SIZE,
    RAYDIUM_CPMM_POOL_DISCRIMINATOR,
    RAYDIUM_CPMM_POOL_SIZE,
    RAYDIUM_CPMM_PROGRAM_ID,
    _base58_encode,
)


def b58decode(value):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = 0
    for char in value:
        number = number * 58 + alphabet.index(char)
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    return b"\x00" * (len(value) - len(value.lstrip("1"))) + raw


def key(byte):
    return bytes([byte]) * 32


def put(data, offset, value):
    data[offset:offset + len(value)] = value


def u8(data, offset, value):
    put(data, offset, bytes([value]))


def u64(data, offset, value):
    put(data, offset, value.to_bytes(8, "little"))


def rpc_account(owner, raw):
    return {"owner": owner, "data": [base64.b64encode(raw).decode(), "base64"]}


def make_pool():
    data = bytearray(RAYDIUM_CPMM_POOL_SIZE)
    put(data, 0, RAYDIUM_CPMM_POOL_DISCRIMINATOR)
    put(data, 8, key(1))
    put(data, 40, key(2))
    put(data, 72, key(3))
    put(data, 104, key(4))
    put(data, 168, key(5))
    put(data, 200, b58decode("So11111111111111111111111111111111111111112"))
    token_program = b58decode(SPL_TOKEN_PROGRAM_ID)
    put(data, 232, token_program)
    put(data, 264, token_program)
    u8(data, 329, 0)
    u8(data, 331, 6)
    u8(data, 332, 9)
    u64(data, 341, 100)
    u64(data, 349, 200)
    u64(data, 357, 50)
    u64(data, 365, 25)
    u64(data, 373, 123)
    u8(data, 389, 0)
    u8(data, 390, 0)
    return data


def make_config():
    data = bytearray(RAYDIUM_CPMM_CONFIG_SIZE)
    put(data, 0, RAYDIUM_CPMM_CONFIG_DISCRIMINATOR)
    u64(data, 12, 2500)
    u64(data, 20, 120000)
    u64(data, 28, 30000)
    put(data, 44, key(9))
    put(data, 76, key(10))
    return data


def make_mint(mint_key, decimals):
    raw = bytearray(82)
    # The mint account's address is not embedded in its own data layout.
    u8(raw, 44, decimals)
    u8(raw, 45, 1)
    return rpc_account(SPL_TOKEN_PROGRAM_ID, raw)


def make_vault(mint_key, authority_key, amount):
    raw = bytearray(165)
    put(raw, 0, mint_key)
    put(raw, 32, authority_key)
    u64(raw, 64, amount)
    u8(raw, 108, 1)
    return rpc_account(SPL_TOKEN_PROGRAM_ID, raw)


class RaydiumCpmmSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.pool_address = "POOL"
        self.config_address = _base58_encode(key(1))
        self.vault_0 = _base58_encode(key(3))
        self.vault_1 = _base58_encode(key(4))
        self.mint_0 = _base58_encode(key(5))
        self.mint_1 = "So11111111111111111111111111111111111111112"
        authority = b58decode(derive_raydium_cpmm_authority_pda())
        self.accounts = {
            self.pool_address: rpc_account(RAYDIUM_CPMM_PROGRAM_ID, make_pool()),
            self.config_address: rpc_account(RAYDIUM_CPMM_PROGRAM_ID, make_config()),
            self.vault_0: make_vault(key(5), authority, 5000),
            self.vault_1: make_vault(b58decode(self.mint_1), authority, 9000),
            self.mint_0: make_mint(key(5), 6),
            self.mint_1: make_mint(b58decode(self.mint_1), 9),
        }

    def fake_fetch(self, addresses, rpc_url=None, commitment="confirmed"):
        return {
            "context_slot": 500,
            "commitment": commitment,
            "encoding": "base64",
            "transactions_sent": False,
            "accounts": [
                {"address": address, "exists": True, "account": self.accounts[address]}
                for address in addresses
            ],
        }

    def test_derives_canonical_raydium_cpmm_authority_pda(self):
        self.assertEqual(
            derive_raydium_cpmm_authority_pda(),
            "GpMZbSM2GgvTKHJirzeGfMFoaZ8UR2X7F4v8vHTvxFbL",
        )

    def test_builds_fee_adjusted_reserves_and_quote_snapshot(self):
        pool_data = make_pool()
        put(pool_data, 200, b58decode(self.mint_1))
        self.accounts[self.pool_address] = rpc_account(RAYDIUM_CPMM_PROGRAM_ID, pool_data)
        snapshot = self.fake_fetch(list(self.accounts))
        result = build_raydium_cpmm_snapshot(
            snapshot, self.pool_address, current_slot=501,
            expected_mints=(self.mint_0, self.mint_1),
            current_unix_timestamp=9999999999,
        )
        self.assertEqual(result["status"], "RAYDIUM_CPMM_ACCOUNTS_VERIFIED_AUTHORITY")
        self.assertEqual(result["context_slot"], 500)
        self.assertEqual(result["fee_bps_exact"], 25)
        self.assertEqual(result["vaults"][0]["raw_amount"], "5000")
        self.assertTrue(result["authority_pda"]["verified"])
        self.assertEqual(result["fee_adjusted_reserves_raw"]["mint_0"], "4850")
        self.assertEqual(result["fee_adjusted_reserves_raw"]["mint_1"], "8775")
        self.assertTrue(result["quote_eligible"])
        quote_pool = to_raydium_cpmm_quote_snapshot(result)
        self.assertEqual(quote_pool.reserve_a_raw, 4850)
        self.assertEqual(quote_pool.reserve_b_raw, 8775)
        self.assertEqual(quote_pool.fee_rate_numerator, 2500)
        self.assertEqual(quote_pool.fee_rate_denominator, 1_000_000)
        quote = quote_exact_in(
            quote_pool, self.mint_1, self.mint_0, 100, current_slot=501
        )
        self.assertEqual(quote["pool_fee_raw"], 1)
        self.assertEqual(quote["input_after_fee_raw"], 99)
        self.assertGreater(quote["output_amount_raw"], 0)

    def test_rejects_accrued_fee_counters_above_vault_balance(self):
        pool_data = make_pool()
        u64(pool_data, 341, 6000)
        self.accounts[self.pool_address] = rpc_account(RAYDIUM_CPMM_PROGRAM_ID, pool_data)
        with self.assertRaisesRegex(ValueError, "fee-adjusted reserves"):
            build_raydium_cpmm_snapshot(
                self.fake_fetch(list(self.accounts)), self.pool_address
            )

    def test_token_2022_pool_is_verified_but_not_quote_eligible(self):
        token_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
        pool_data = make_pool()
        put(pool_data, 232, b58decode(token_2022))
        self.accounts[self.pool_address] = rpc_account(RAYDIUM_CPMM_PROGRAM_ID, pool_data)
        self.accounts[self.mint_0]["owner"] = token_2022
        self.accounts[self.vault_0]["owner"] = token_2022
        result = build_raydium_cpmm_snapshot(
            self.fake_fetch(list(self.accounts)), self.pool_address
        )
        self.assertFalse(result["quote_eligible"])
        self.assertIn("Token-2022", result["quote_block_reason"])
        with self.assertRaisesRegex(ValueError, "Token-2022"):
            to_raydium_cpmm_quote_snapshot(result)

    def test_quote_requires_current_slot_for_freshness_validation(self):
        result = build_raydium_cpmm_snapshot(
            self.fake_fetch(list(self.accounts)), self.pool_address,
            current_unix_timestamp=9999999999,
        )
        self.assertFalse(result["quote_eligible"])
        self.assertIn("current_slot", result["quote_block_reason"])

    def test_pool_before_open_time_is_not_quote_eligible(self):
        result = build_raydium_cpmm_snapshot(
            self.fake_fetch(list(self.accounts)), self.pool_address,
            current_unix_timestamp=100,
        )
        self.assertFalse(result["quote_eligible"])
        self.assertIn("open_time", result["quote_block_reason"])

    def test_rejects_vault_authority_that_is_not_the_canonical_pda(self):
        self.accounts[self.vault_0] = make_vault(key(5), key(77), 5000)
        self.accounts[self.vault_1] = make_vault(b58decode(self.mint_1), key(77), 9000)
        snapshot = self.fake_fetch(list(self.accounts))
        with self.assertRaisesRegex(ValueError, "canonical authority PDA"):
            build_raydium_cpmm_snapshot(snapshot, self.pool_address)

    def test_fetches_pool_twice_and_final_dependencies_in_one_context(self):
        with patch("raydium_cpmm_snapshot.fetch_account_snapshot", side_effect=self.fake_fetch) as fetch:
            result = fetch_raydium_cpmm_snapshot(
                self.pool_address, (self.mint_0, self.mint_1), "https://rpc.invalid",
                current_slot=501,
            )
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(len(fetch.call_args_list[1].args[0]), 6)
        self.assertEqual(result["final_context_slot"], 500)

    def test_fetch_automatically_reads_current_slot_when_not_supplied(self):
        with patch("raydium_cpmm_snapshot.fetch_account_snapshot", side_effect=self.fake_fetch):
            with patch("raydium_cpmm_snapshot.fetch_current_slot", return_value=501) as current_slot:
                result = fetch_raydium_cpmm_snapshot(
                    self.pool_address, (self.mint_0, self.mint_1), "https://rpc.invalid"
                )
        current_slot.assert_called_once_with(
            rpc_url="https://rpc.invalid", commitment="confirmed"
        )
        self.assertTrue(result["quote_eligible"])
        self.assertEqual(result["current_slot"], 501)

    def test_rejects_expected_mint_mismatch(self):
        snapshot = self.fake_fetch(list(self.accounts))
        with self.assertRaisesRegex(ValueError, "expected indexed"):
            build_raydium_cpmm_snapshot(snapshot, self.pool_address, expected_mints=("WRONG", self.mint_1))

    def test_rejects_pool_owner_mismatch(self):
        self.accounts[self.pool_address] = rpc_account("NOT_RAYDIUM", make_pool())
        with patch("raydium_cpmm_snapshot.fetch_account_snapshot", side_effect=self.fake_fetch):
            with self.assertRaisesRegex(ValueError, "owner"):
                fetch_raydium_cpmm_snapshot(self.pool_address)

    def test_rejects_vault_mint_mismatch(self):
        self.accounts[self.vault_0] = make_vault(key(99), key(77), 5000)
        snapshot = self.fake_fetch(list(self.accounts))
        with self.assertRaisesRegex(ValueError, "Vault mint"):
            build_raydium_cpmm_snapshot(snapshot, self.pool_address)

    def test_rejects_mint_decimals_mismatch(self):
        self.accounts[self.mint_0] = make_mint(key(5), 7)
        snapshot = self.fake_fetch(list(self.accounts))
        with self.assertRaisesRegex(ValueError, "decimals"):
            build_raydium_cpmm_snapshot(snapshot, self.pool_address)

    def test_rejects_different_vault_authorities(self):
        self.accounts[self.vault_1] = make_vault(b58decode(self.mint_1), key(78), 9000)
        snapshot = self.fake_fetch(list(self.accounts))
        with self.assertRaisesRegex(ValueError, "authorities"):
            build_raydium_cpmm_snapshot(snapshot, self.pool_address)

    def test_rejects_stale_snapshot(self):
        snapshot = self.fake_fetch(list(self.accounts))
        with self.assertRaisesRegex(ValueError, "stale"):
            build_raydium_cpmm_snapshot(snapshot, self.pool_address, current_slot=1000, max_slot_lag=10)


if __name__ == "__main__":
    unittest.main()
