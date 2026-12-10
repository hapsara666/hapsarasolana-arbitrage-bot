import base64
import unittest
from unittest.mock import patch

from protocol_pool_decoder import (
    RAYDIUM_AMM_V4_PROGRAM_ID,
    RAYDIUM_AMM_V4_POOL_SIZE,
    decode_raydium_amm_v4_pool_account,
    _base58_encode,
)
from raydium_amm_v4_snapshot import (
    SPL_TOKEN_PROGRAM_ID,
    build_raydium_amm_v4_snapshot,
    derive_raydium_amm_v4_authority_pda,
    fetch_raydium_amm_v4_snapshot,
    quote_raydium_amm_v4_exact_in,
)

WSOL = "So11111111111111111111111111111111111111112"


def b58decode(value):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = 0
    for char in value:
        number = number * 58 + alphabet.index(char)
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    return b"\x00" * (len(value) - len(value.lstrip("1"))) + raw


def put(data, offset, value):
    data[offset:offset + len(value)] = value


def u64(data, offset, value):
    put(data, offset, value.to_bytes(8, "little"))


def key(byte):
    return bytes([byte]) * 32


def rpc_account(owner, raw):
    return {"owner": owner, "data": [base64.b64encode(raw).decode(), "base64"]}


def make_pool(authority_bump, status=6):
    raw = bytearray(RAYDIUM_AMM_V4_POOL_SIZE)
    u64(raw, 0, status)
    u64(raw, 8, authority_bump)
    u64(raw, 32, 9)
    u64(raw, 40, 6)
    u64(raw, 128, 5)
    u64(raw, 136, 10_000)
    u64(raw, 144, 25)
    u64(raw, 152, 10_000)
    u64(raw, 160, 12)
    u64(raw, 168, 100)
    u64(raw, 176, 25)
    u64(raw, 184, 10_000)
    u64(raw, 192, 100)
    u64(raw, 200, 200)
    u64(raw, 224, 123)
    put(raw, 336, key(3))
    put(raw, 368, key(4))
    put(raw, 400, b58decode(WSOL))
    put(raw, 432, key(5))
    put(raw, 464, key(6))
    put(raw, 496, key(7))
    put(raw, 528, key(8))
    put(raw, 560, key(9))
    put(raw, 592, key(10))
    put(raw, 624, key(11))
    put(raw, 656, key(12))
    put(raw, 688, key(13))
    u64(raw, 720, 1000)
    return raw


def make_mint(decimals):
    raw = bytearray(82)
    raw[44] = decimals
    raw[45] = 1
    return rpc_account(SPL_TOKEN_PROGRAM_ID, raw)


def make_vault(mint, authority, amount):
    raw = bytearray(165)
    put(raw, 0, mint)
    put(raw, 32, authority)
    u64(raw, 64, amount)
    raw[108] = 1
    return rpc_account(SPL_TOKEN_PROGRAM_ID, raw)


class RaydiumAmmV4SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.pool_address = "AMMV4_POOL"
        self.authority, self.bump = derive_raydium_amm_v4_authority_pda()
        authority_bytes = b58decode(self.authority)
        self.base_mint = WSOL
        self.quote_mint = _base58_encode(key(5))
        self.base_vault = _base58_encode(key(3))
        self.quote_vault = _base58_encode(key(4))
        self.accounts = {
            self.pool_address: rpc_account(
                RAYDIUM_AMM_V4_PROGRAM_ID, make_pool(self.bump)
            ),
            self.base_vault: make_vault(b58decode(self.base_mint), authority_bytes, 5000),
            self.quote_vault: make_vault(key(5), authority_bytes, 9000),
            self.base_mint: make_mint(9),
            self.quote_mint: make_mint(6),
        }

    def snapshot(self, addresses, *args, **kwargs):
        return {
            "context_slot": 500,
            "commitment": "confirmed",
            "encoding": "base64",
            "transactions_sent": False,
            "accounts": [
                {"address": address, "exists": True, "account": self.accounts[address]}
                for address in addresses
            ],
        }

    def test_derives_canonical_shared_authority_and_bump(self):
        self.assertEqual(self.authority, "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1")
        self.assertEqual(self.bump, 254)

    def test_decodes_v4_layout_and_fee_fields(self):
        state = decode_raydium_amm_v4_pool_account(
            self.accounts[self.pool_address], self.pool_address
        )
        self.assertEqual(state["base_vault"], self.base_vault)
        self.assertEqual(state["quote_vault"], self.quote_vault)
        self.assertEqual(state["swap_fee_numerator"], 25)
        self.assertEqual(state["swap_fee_denominator"], 10_000)
        self.assertEqual(state["coin_need_take_pnl_raw"], 100)
        self.assertTrue(state["swap_enabled_by_status"])

    def test_builds_verified_pnl_adjusted_reserves_and_enables_exact_quotes(self):
        result = build_raydium_amm_v4_snapshot(
            self.snapshot(list(self.accounts)), self.pool_address,
            current_slot=501, expected_mints=(self.base_mint, self.quote_mint),
            current_unix_timestamp=9999999999,
        )
        self.assertEqual(result["status"], "RAYDIUM_AMM_V4_ACCOUNTS_VERIFIED")
        self.assertEqual(result["pnl_adjusted_reserves_raw"]["base"], "4900")
        self.assertEqual(result["pnl_adjusted_reserves_raw"]["quote"], "8800")
        self.assertTrue(result["reserves_verified"])
        self.assertTrue(result["quote_eligible"])
        self.assertIsNone(result["quote_block_reason"])
        self.assertFalse(result["transactions_sent"])

        base_to_quote = quote_raydium_amm_v4_exact_in(
            result, self.base_mint, self.quote_mint, 1000, current_slot=501,
        )
        self.assertEqual(base_to_quote["pool_fee_raw"], 3)
        self.assertEqual(base_to_quote["input_after_fee_raw"], 997)
        self.assertEqual(
            base_to_quote["output_amount_raw"],
            (8800 * 997) // (4900 + 997),
        )
        self.assertEqual(base_to_quote["quote_method"], "raydium_amm_v4_swap_base_in_integer_math")
        self.assertEqual(base_to_quote["reserve_basis"], "vault_balance_minus_need_take_pnl")
        self.assertFalse(base_to_quote["transactions_sent"])

        quote_to_base = quote_raydium_amm_v4_exact_in(
            result, self.quote_mint, self.base_mint, 1000, current_slot=501,
        )
        self.assertEqual(
            quote_to_base["output_amount_raw"],
            (4900 * 997) // (8800 + 997),
        )

        with self.assertRaisesRegex(ValueError, "too small after pool fee rounding"):
            quote_raydium_amm_v4_exact_in(
                result, self.base_mint, self.quote_mint, 1, current_slot=501,
            )
        with self.assertRaisesRegex(ValueError, "fit a positive u64"):
            quote_raydium_amm_v4_exact_in(
                result, self.base_mint, self.quote_mint, 2**64, current_slot=501,
            )

    def test_rejects_wrong_pool_owner(self):
        self.accounts[self.pool_address] = rpc_account("WRONG_PROGRAM", make_pool(self.bump))
        with self.assertRaisesRegex(ValueError, "owner"):
            build_raydium_amm_v4_snapshot(self.snapshot(list(self.accounts)), self.pool_address)

    def test_rejects_wrong_pool_size(self):
        self.accounts[self.pool_address] = rpc_account(
            RAYDIUM_AMM_V4_PROGRAM_ID, bytearray(RAYDIUM_AMM_V4_POOL_SIZE - 1)
        )
        with self.assertRaisesRegex(ValueError, "752 bytes"):
            decode_raydium_amm_v4_pool_account(self.accounts[self.pool_address])

    def test_rejects_invalid_status(self):
        with self.assertRaisesRegex(ValueError, "0..7"):
            decode_raydium_amm_v4_pool_account(
                rpc_account(RAYDIUM_AMM_V4_PROGRAM_ID, make_pool(self.bump, status=8))
            )

    def test_rejects_wrong_authority_bump(self):
        raw = make_pool((self.bump + 1) % 256)
        self.accounts[self.pool_address] = rpc_account(RAYDIUM_AMM_V4_PROGRAM_ID, raw)
        with self.assertRaisesRegex(ValueError, "nonce"):
            build_raydium_amm_v4_snapshot(self.snapshot(list(self.accounts)), self.pool_address)

    def test_rejects_wrong_vault_authority(self):
        self.accounts[self.base_vault] = make_vault(
            b58decode(self.base_mint), key(99), 5000
        )
        with self.assertRaisesRegex(ValueError, "canonical PDA"):
            build_raydium_amm_v4_snapshot(self.snapshot(list(self.accounts)), self.pool_address)

    def test_rejects_vault_mint_mismatch(self):
        self.accounts[self.base_vault] = make_vault(key(99), b58decode(self.authority), 5000)
        with self.assertRaisesRegex(ValueError, "mint"):
            build_raydium_amm_v4_snapshot(self.snapshot(list(self.accounts)), self.pool_address)

    def test_rejects_pnl_counters_above_vault_balance(self):
        raw = make_pool(self.bump)
        u64(raw, 192, 6000)
        self.accounts[self.pool_address] = rpc_account(RAYDIUM_AMM_V4_PROGRAM_ID, raw)
        with self.assertRaisesRegex(ValueError, "PnL-adjusted reserves"):
            build_raydium_amm_v4_snapshot(self.snapshot(list(self.accounts)), self.pool_address)

    def test_status_and_open_time_gate_quotes(self):
        raw = make_pool(self.bump, status=7)
        u64(raw, 224, 200)
        self.accounts[self.pool_address] = rpc_account(RAYDIUM_AMM_V4_PROGRAM_ID, raw)
        result = build_raydium_amm_v4_snapshot(
            self.snapshot(list(self.accounts)), self.pool_address,
            current_slot=501, current_unix_timestamp=100,
        )
        self.assertIn("waiting", result["quote_block_reason"])
        self.assertFalse(result["quote_eligible"])
        with self.assertRaisesRegex(ValueError, "waiting"):
            quote_raydium_amm_v4_exact_in(
                result, self.base_mint, self.quote_mint, 1000, current_slot=501,
            )

    def test_rejects_stale_snapshot(self):
        with self.assertRaisesRegex(ValueError, "stale"):
            build_raydium_amm_v4_snapshot(
                self.snapshot(list(self.accounts)), self.pool_address,
                current_slot=1000, max_slot_lag=10,
            )

    def test_fetch_reads_pool_then_dependencies_at_one_final_slot(self):
        with patch("raydium_amm_v4_snapshot.fetch_account_snapshot", side_effect=self.snapshot) as fetch:
            with patch("raydium_amm_v4_snapshot.fetch_current_slot", return_value=501):
                result = fetch_raydium_amm_v4_snapshot(
                    self.pool_address, (self.base_mint, self.quote_mint),
                    rpc_url="https://rpc.invalid",
                )
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(len(fetch.call_args_list[1].args[0]), 5)
        self.assertEqual(result["final_context_slot"], 500)
        self.assertEqual(result["current_slot"], 501)


if __name__ == "__main__":
    unittest.main()
