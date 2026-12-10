import base64
import unittest

from protocol_pool_decoder import (
    PUMPSWAP_GLOBAL_CONFIG_DISCRIMINATOR,
    PUMPSWAP_GLOBAL_CONFIG_SIZE,
    PUMPSWAP_POOL_DISCRIMINATOR,
    PUMPSWAP_POOL_SIZE,
    PUMPSWAP_PROGRAM_ID,
    RAYDIUM_CPMM_CONFIG_DISCRIMINATOR,
    RAYDIUM_CPMM_CONFIG_SIZE,
    RAYDIUM_CPMM_POOL_DISCRIMINATOR,
    RAYDIUM_CPMM_POOL_SIZE,
    RAYDIUM_CPMM_PROGRAM_ID,
    decode_pumpswap_global_config_account,
    decode_pumpswap_pool_account,
    decode_raydium_cpmm_config_account,
    decode_raydium_cpmm_pool_account,
    validate_raydium_cpmm_bundle,
    _base58_encode,
)


def put(data, offset, value):
    data[offset:offset + len(value)] = value


def u8(data, offset, value):
    put(data, offset, bytes([value]))


def u16(data, offset, value):
    put(data, offset, value.to_bytes(2, "little"))


def u64(data, offset, value):
    put(data, offset, value.to_bytes(8, "little"))


def i128(data, offset, value):
    put(data, offset, value.to_bytes(16, "little", signed=True))


def key(byte):
    return bytes([byte]) * 32


def rpc_account(owner, raw):
    return {"owner": owner, "data": [base64.b64encode(raw).decode(), "base64"]}


class ProtocolPoolDecoderTests(unittest.TestCase):
    def make_raydium_pool(self, creator_fee_enabled=False, swap_disabled=False):
        data = bytearray(RAYDIUM_CPMM_POOL_SIZE)
        put(data, 0, RAYDIUM_CPMM_POOL_DISCRIMINATOR)
        put(data, 8, key(1))       # amm config
        put(data, 40, key(2))      # creator
        put(data, 72, key(3))      # vault 0
        put(data, 104, key(4))     # vault 1
        put(data, 168, key(5))     # mint 0
        put(data, 200, key(6))     # mint 1
        put(data, 232, key(7))     # token program 0
        put(data, 264, key(8))     # token program 1
        put(data, 296, key(9))     # observation
        u8(data, 329, 4 if swap_disabled else 0)
        u8(data, 331, 9)
        u8(data, 332, 6)
        u64(data, 341, 100)
        u64(data, 349, 200)
        u64(data, 357, 300)
        u64(data, 365, 400)
        u64(data, 373, 123456)
        u8(data, 389, 0)
        u8(data, 390, int(creator_fee_enabled))
        u64(data, 397, 500)
        u64(data, 405, 600)
        return data

    def make_raydium_config(self):
        data = bytearray(RAYDIUM_CPMM_CONFIG_SIZE)
        put(data, 0, RAYDIUM_CPMM_CONFIG_DISCRIMINATOR)
        u64(data, 12, 2500)
        u64(data, 20, 120000)
        u64(data, 28, 30000)
        put(data, 44, key(10))
        put(data, 76, key(11))
        u64(data, 108, 0)
        u64(data, 116, 0)
        return data

    def make_pumpswap_pool(self):
        data = bytearray(PUMPSWAP_POOL_SIZE)
        put(data, 0, PUMPSWAP_POOL_DISCRIMINATOR)
        u8(data, 8, 254)
        u16(data, 9, 3)
        put(data, 11, key(12))
        put(data, 43, key(13))
        put(data, 75, key(14))
        put(data, 107, key(15))
        put(data, 139, key(16))
        put(data, 171, key(17))
        u64(data, 203, 999)
        put(data, 211, key(18))
        u8(data, 243, 1)
        u8(data, 244, 0)
        i128(data, 245, 123456789)
        u64(data, 261, 125)
        u8(data, 269, 1)
        u8(data, 270, 0)
        u64(data, 271, 321)
        u64(data, 279, 654)
        return data

    def test_decodes_raydium_cpmm_pool_fields_and_swap_status(self):
        result = decode_raydium_cpmm_pool_account(
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, self.make_raydium_pool()), "POOL"
        )
        self.assertEqual(result["pool_address"], "POOL")
        self.assertEqual(result["vault_0"], _base58_encode(key(3)))
        self.assertEqual(result["vault_1"], _base58_encode(key(4)))
        self.assertEqual(result["mint_0_decimals"], 9)
        self.assertEqual(result["mint_1_decimals"], 6)
        self.assertTrue(result["swap_enabled"])
        self.assertFalse(result["creator_fee_enabled"])
        self.assertFalse(result["quote_eligible_from_state_alone"])

    def test_raydium_cpmm_pool_reports_disabled_swap(self):
        result = decode_raydium_cpmm_pool_account(
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, self.make_raydium_pool(swap_disabled=True))
        )
        self.assertFalse(result["swap_enabled"])

    def test_decodes_raydium_cpmm_config_fee_units(self):
        result = decode_raydium_cpmm_config_account(
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, self.make_raydium_config()), "CONFIG"
        )
        self.assertEqual(result["account_address"], "CONFIG")
        self.assertEqual(result["trade_fee_rate"], 2500)
        self.assertEqual(result["trade_fee_denominator"], 1_000_000)
        self.assertEqual(result["protocol_fee_rate"], 120000)
        self.assertEqual(result["fund_fee_rate"], 30000)

    def test_validates_raydium_pool_config_link_and_fee_gate(self):
        pool = decode_raydium_cpmm_pool_account(
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, self.make_raydium_pool())
        )
        config = decode_raydium_cpmm_config_account(
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, self.make_raydium_config()), pool["amm_config"]
        )
        result = validate_raydium_cpmm_bundle(pool, config)
        self.assertEqual(result["status"], "RAYDIUM_CPMM_STATE_AND_CONFIG_VERIFIED")
        self.assertTrue(result["fee_model_supported"])
        self.assertEqual(result["fee_model"]["trade_fee_rate"], 2500)

    def test_raydium_creator_fee_pool_is_not_quote_eligible(self):
        pool = decode_raydium_cpmm_pool_account(
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, self.make_raydium_pool(creator_fee_enabled=True))
        )
        config = decode_raydium_cpmm_config_account(
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, self.make_raydium_config()), pool["amm_config"]
        )
        result = validate_raydium_cpmm_bundle(pool, config)
        self.assertFalse(result["fee_model_supported"])
        self.assertIn("creator-fee", result["quote_block_reason"])

    def test_raydium_bundle_rejects_config_address_mismatch(self):
        pool = decode_raydium_cpmm_pool_account(
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, self.make_raydium_pool())
        )
        config = decode_raydium_cpmm_config_account(
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, self.make_raydium_config()), "WRONG_CONFIG"
        )
        with self.assertRaisesRegex(ValueError, "does not match"):
            validate_raydium_cpmm_bundle(pool, config)

    def test_raydium_decoder_rejects_wrong_owner_and_discriminator(self):
        raw = self.make_raydium_pool()
        with self.assertRaisesRegex(ValueError, "owner"):
            decode_raydium_cpmm_pool_account(rpc_account("WRONG_PROGRAM", raw))
        raw[0] ^= 1
        with self.assertRaisesRegex(ValueError, "discriminator"):
            decode_raydium_cpmm_pool_account(rpc_account(RAYDIUM_CPMM_PROGRAM_ID, raw))

    def test_raydium_decoder_rejects_wrong_account_size(self):
        with self.assertRaisesRegex(ValueError, "must be"):
            decode_raydium_cpmm_pool_account(
                rpc_account(RAYDIUM_CPMM_PROGRAM_ID, bytearray(100))
            )

    def test_decodes_pumpswap_pool_state_but_gates_fee_model(self):
        result = decode_pumpswap_pool_account(
            rpc_account(PUMPSWAP_PROGRAM_ID, self.make_pumpswap_pool()), "PUMP_POOL"
        )
        self.assertEqual(result["pool_address"], "PUMP_POOL")
        self.assertEqual(result["base_mint"], _base58_encode(key(13)))
        self.assertEqual(result["quote_mint"], _base58_encode(key(14)))
        self.assertEqual(result["vault_0"], _base58_encode(key(16)))
        self.assertEqual(result["vault_1"], _base58_encode(key(17)))
        self.assertEqual(result["creator_fee_bps"], 125)
        self.assertEqual(result["virtual_quote_reserves_raw"], 123456789)
        self.assertFalse(result["fee_model_supported"])
        self.assertIn("fee_config", result["quote_block_reason"])

    def test_decodes_pumpswap_global_config_informational_fee_fields(self):
        data = bytearray(PUMPSWAP_GLOBAL_CONFIG_SIZE)
        put(data, 0, PUMPSWAP_GLOBAL_CONFIG_DISCRIMINATOR)
        u64(data, 40, 20)
        u64(data, 48, 5)
        u8(data, 56, (1 << 3) | (1 << 4))
        u64(data, 313, 10)
        result = decode_pumpswap_global_config_account(
            rpc_account(PUMPSWAP_PROGRAM_ID, data), "GLOBAL_CONFIG"
        )
        self.assertEqual(result["lp_fee_basis_points"], 20)
        self.assertEqual(result["protocol_fee_basis_points"], 5)
        self.assertEqual(result["coin_creator_fee_basis_points"], 10)
        self.assertTrue(result["buy_disabled"])
        self.assertTrue(result["sell_disabled"])
        self.assertTrue(result["fee_config_required"])

    def test_pumpswap_decoder_rejects_wrong_owner_and_discriminator(self):
        raw = self.make_pumpswap_pool()
        with self.assertRaisesRegex(ValueError, "owner"):
            decode_pumpswap_pool_account(rpc_account("WRONG_PROGRAM", raw))
        raw[0] ^= 1
        with self.assertRaisesRegex(ValueError, "discriminator"):
            decode_pumpswap_pool_account(rpc_account(PUMPSWAP_PROGRAM_ID, raw))

    def test_pumpswap_decoder_rejects_wrong_account_size(self):
        with self.assertRaisesRegex(ValueError, "must be"):
            decode_pumpswap_pool_account(rpc_account(PUMPSWAP_PROGRAM_ID, bytearray(64)))


if __name__ == "__main__":
    unittest.main()


from protocol_pool_decoder import (
    RAYDIUM_AMM_V4_PROGRAM_ID,
    RAYDIUM_AMM_V4_POOL_SIZE,
    decode_raydium_amm_v4_pool_account,
)


class RaydiumAmmV4DecoderTests(unittest.TestCase):
    def make_pool(self):
        data = bytearray(RAYDIUM_AMM_V4_POOL_SIZE)
        u64(data, 0, 6)
        u64(data, 8, 254)
        u64(data, 32, 9)
        u64(data, 40, 6)
        u64(data, 128, 5)
        u64(data, 136, 10_000)
        u64(data, 144, 25)
        u64(data, 152, 10_000)
        u64(data, 160, 12)
        u64(data, 168, 100)
        u64(data, 176, 25)
        u64(data, 184, 10_000)
        u64(data, 192, 100)
        u64(data, 200, 200)
        u64(data, 224, 123456)
        put(data, 336, key(3))
        put(data, 368, key(4))
        put(data, 400, key(5))
        put(data, 432, key(6))
        return data

    def test_decodes_raydium_amm_v4_layout_and_fee_units(self):
        result = decode_raydium_amm_v4_pool_account(
            rpc_account(RAYDIUM_AMM_V4_PROGRAM_ID, self.make_pool()), "AMM_POOL"
        )
        self.assertEqual(result["pool_address"], "AMM_POOL")
        self.assertEqual(result["status"], 6)
        self.assertEqual(result["nonce"], 254)
        self.assertEqual(result["swap_fee_numerator"], 25)
        self.assertEqual(result["swap_fee_denominator"], 10_000)
        self.assertEqual(result["pnl_numerator"], 12)
        self.assertEqual(result["pnl_denominator"], 100)
        self.assertEqual(result["coin_need_take_pnl_raw"], 100)
        self.assertTrue(result["swap_enabled_by_status"])
        self.assertFalse(result["quote_eligible_from_state_alone"])

    def test_status_is_enum_not_bitmask(self):
        data = self.make_pool()
        u64(data, 0, 3)
        result = decode_raydium_amm_v4_pool_account(
            rpc_account(RAYDIUM_AMM_V4_PROGRAM_ID, data)
        )
        self.assertFalse(result["swap_enabled_by_status"])

    def test_rejects_unknown_status_and_invalid_fee(self):
        data = self.make_pool()
        u64(data, 0, 8)
        with self.assertRaisesRegex(ValueError, "0..7"):
            decode_raydium_amm_v4_pool_account(rpc_account(RAYDIUM_AMM_V4_PROGRAM_ID, data))
        data = self.make_pool()
        u64(data, 184, 0)
        with self.assertRaisesRegex(ValueError, "swap fee fraction"):
            decode_raydium_amm_v4_pool_account(rpc_account(RAYDIUM_AMM_V4_PROGRAM_ID, data))

    def test_rejects_wrong_program_and_state_size(self):
        with self.assertRaisesRegex(ValueError, "owner"):
            decode_raydium_amm_v4_pool_account(rpc_account("WRONG_PROGRAM", self.make_pool()))
        with self.assertRaisesRegex(ValueError, "752 bytes"):
            decode_raydium_amm_v4_pool_account(
                rpc_account(RAYDIUM_AMM_V4_PROGRAM_ID, bytearray(751))
            )
