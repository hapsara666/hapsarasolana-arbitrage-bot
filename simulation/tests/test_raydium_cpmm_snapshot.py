import base64
import unittest
from unittest.mock import patch

from raydium_cpmm_snapshot import (
    SPL_TOKEN_PROGRAM_ID,
    derive_raydium_cpmm_authority_pda,
    build_raydium_cpmm_snapshot,
    fetch_raydium_cpmm_snapshot,
)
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
    put(data, 200, key(6))
    token_program = b58decode(SPL_TOKEN_PROGRAM_ID)
    put(data, 232, token_program)
    put(data, 264, token_program)
    u8(data, 329, 0)
    u8(data, 331, 6)
    u8(data, 332, 9)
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
        self.mint_1 = _base58_encode(key(6))
        authority = b58decode(derive_raydium_cpmm_authority_pda())
        self.accounts = {
            self.pool_address: rpc_account(RAYDIUM_CPMM_PROGRAM_ID, make_pool()),
            self.config_address: rpc_account(RAYDIUM_CPMM_PROGRAM_ID, make_config()),
            self.vault_0: make_vault(key(5), authority, 5000),
            self.vault_1: make_vault(key(6), authority, 9000),
            self.mint_0: make_mint(key(5), 6),
            self.mint_1: make_mint(key(6), 9),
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

    def test_verifies_authority_pda_but_keeps_quote_blocked_pending_full_fee_integration(self):
        snapshot = self.fake_fetch(list(self.accounts))
        result = build_raydium_cpmm_snapshot(
            snapshot, self.pool_address, current_slot=501,
            expected_mints=(self.mint_0, self.mint_1),
        )
        self.assertEqual(result["status"], "RAYDIUM_CPMM_ACCOUNTS_VERIFIED_AUTHORITY")
        self.assertEqual(result["context_slot"], 500)
        self.assertEqual(result["fee_bps_exact"], 25)
        self.assertEqual(result["vaults"][0]["raw_amount"], "5000")
        self.assertTrue(result["authority_pda"]["verified"])
        self.assertFalse(result["quote_eligible"])
        self.assertIn("not yet wired", result["quote_block_reason"])

    def test_rejects_vault_authority_that_is_not_the_canonical_pda(self):
        self.accounts[self.vault_0] = make_vault(key(5), key(77), 5000)
        self.accounts[self.vault_1] = make_vault(key(6), key(77), 9000)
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
        self.accounts[self.vault_1] = make_vault(key(6), key(78), 9000)
        snapshot = self.fake_fetch(list(self.accounts))
        with self.assertRaisesRegex(ValueError, "authorities"):
            build_raydium_cpmm_snapshot(snapshot, self.pool_address)

    def test_rejects_stale_snapshot(self):
        snapshot = self.fake_fetch(list(self.accounts))
        with self.assertRaisesRegex(ValueError, "stale"):
            build_raydium_cpmm_snapshot(snapshot, self.pool_address, current_slot=1000, max_slot_lag=10)


if __name__ == "__main__":
    unittest.main()
