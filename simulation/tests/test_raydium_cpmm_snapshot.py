import base64
import unittest

from raydium_cpmm_snapshot import (
    SPL_TOKEN_PROGRAM_ID,
    build_raydium_cpmm_snapshot,
)
from protocol_pool_decoder import (
    RAYDIUM_CPMM_CONFIG_DISCRIMINATOR,
    RAYDIUM_CPMM_CONFIG_SIZE,
    RAYDIUM_CPMM_POOL_DISCRIMINATOR,
    RAYDIUM_CPMM_POOL_SIZE,
    RAYDIUM_CPMM_PROGRAM_ID,
    _base58_encode,
)


def key(byte):
    return bytes([byte]) * 32


def put(data, offset, value):
    data[offset:offset + len(value)] = value


def u8(data, offset, value):
    put(data, offset, bytes([value]))


def u64(data, offset, value):
    put(data, offset, value.to_bytes(8, "little"))



def decode_base58(value):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = 0
    for char in value:
        number = number * 58 + alphabet.index(char)
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    return b"\\x00" * (len(value) - len(value.lstrip("1"))) + raw


def rpc_account(owner, raw):
    return {"owner": owner, "data": [base64.b64encode(raw).decode(), "base64"]}


def mint_account(decimals):
    raw = bytearray(82)
    raw[44] = decimals
    raw[45] = 1
    return rpc_account(SPL_TOKEN_PROGRAM_ID, raw)


def token_account(mint, authority, amount):
    raw = bytearray(165)
    put(raw, 0, mint)
    put(raw, 32, authority)
    put(raw, 64, amount.to_bytes(8, "little"))
    u8(raw, 108, 1)
    return rpc_account(SPL_TOKEN_PROGRAM_ID, raw)


class RaydiumCpmmSnapshotTests(unittest.TestCase):
    def make_snapshot(self, creator_fee=False, swap_disabled=False, wrong_mint=False):
        config_key = key(1)
        vault0_key, vault1_key = key(3), key(4)
        mint0_key, mint1_key = key(5), key(6)
        pool = bytearray(RAYDIUM_CPMM_POOL_SIZE)
        put(pool, 0, RAYDIUM_CPMM_POOL_DISCRIMINATOR)
        put(pool, 8, config_key)
        put(pool, 72, vault0_key)
        put(pool, 104, vault1_key)
        put(pool, 168, mint0_key)
        put(pool, 200, mint1_key)
        put(pool, 232, bytes.fromhex("06ddf6e1d765a193d9cbe146ceeb79ac1f4a4f7f0f0b9e8f8f7f8f7f8f7f8f7f"))
        put(pool, 264, bytes.fromhex("06ddf6e1d765a193d9cbe146ceeb79ac1f4a4f7f0f0b9e8f8f7f8f7f8f7f8f7f"))
        u8(pool, 329, 4 if swap_disabled else 0)
        u8(pool, 331, 6)
        u8(pool, 332, 9)
        u8(pool, 389, 0)
        u8(pool, 390, int(creator_fee))
        config = bytearray(RAYDIUM_CPMM_CONFIG_SIZE)
        put(config, 0, RAYDIUM_CPMM_CONFIG_DISCRIMINATOR)
        u64(config, 12, 2500)  # exactly 25 BPS
        u64(config, 20, 1000)
        u64(config, 28, 1000)
        addresses = {
            "pool": _base58_encode(bytes(pool[0:0])) if False else "POOL",
            "config": _base58_encode(config_key),
            "vault0": _base58_encode(vault0_key),
            "vault1": _base58_encode(vault1_key),
            "mint0": _base58_encode(mint0_key),
            "mint1": _base58_encode(mint1_key),
        }
        if wrong_mint:
            vault0 = token_account(key(99), key(77), 5000)
        else:
            vault0 = token_account(mint0_key, key(77), 5000)
        values = [
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, pool),
            rpc_account(RAYDIUM_CPMM_PROGRAM_ID, config),
            vault0,
            token_account(mint1_key, key(78), 9000),
        ]
        return {
            "context_slot": 500,
            "commitment": "confirmed",
            "encoding": "base64",
            "accounts": [
                {"address": addresses["pool"], "exists": True, "account": values[0]},
                {"address": addresses["config"], "exists": True, "account": values[1]},
                {"address": addresses["vault0"], "exists": True, "account": values[2]},
                {"address": addresses["vault1"], "exists": True, "account": values[3]},
            ],
            "transactions_sent": False,
        }, addresses

    def test_builds_exact_reserve_snapshot_from_same_slot_accounts(self):
        snapshot, addresses = self.make_snapshot()
        result = build_raydium_cpmm_snapshot(snapshot, "POOL", 501)
        self.assertEqual(result["status"], "RAYDIUM_CPMM_SNAPSHOT_READY_FOR_LOCAL_SIMULATION")
        self.assertEqual(result["context_slot"], 500)
        self.assertEqual(result["fee_bps"], 25)
        self.assertEqual(result["pool_snapshot"].reserve_a_raw, 5000)
        self.assertEqual(result["pool_snapshot"].reserve_b_raw, 9000)
        self.assertEqual(result["vault_authority_pda_check"], "NOT_IMPLEMENTED_BLOCKING_FOR_PRODUCTION_USE")

    def test_rejects_vault_mint_mismatch(self):
        snapshot, _ = self.make_snapshot(wrong_mint=True)
        with self.assertRaisesRegex(ValueError, "Vault mint"):
            build_raydium_cpmm_snapshot(snapshot, "POOL", 501)

    def test_rejects_creator_fee_and_disabled_swap(self):
        for kwargs in ({"creator_fee": True}, {"swap_disabled": True}):
            snapshot, _ = self.make_snapshot(**kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                build_raydium_cpmm_snapshot(snapshot, "POOL", 501)

    def test_rejects_wrong_vault_owner(self):
        snapshot, _ = self.make_snapshot()
        snapshot["accounts"][2]["account"]["owner"] = "WRONG_PROGRAM"
        with self.assertRaisesRegex(ValueError, "owner"):
            build_raydium_cpmm_snapshot(snapshot, "POOL", 501)

    def test_rejects_stale_snapshot(self):
        snapshot, _ = self.make_snapshot()
        with self.assertRaisesRegex(ValueError, "Stale"):
            build_raydium_cpmm_snapshot(snapshot, "POOL", 1000, max_slot_lag=10)

    def test_rejects_non_exact_fee_bps(self):
        snapshot, _ = self.make_snapshot()
        config = bytearray(RAYDIUM_CPMM_CONFIG_SIZE)
        put(config, 0, RAYDIUM_CPMM_CONFIG_DISCRIMINATOR)
        u64(config, 12, 2501)
        u64(config, 20, 1000)
        u64(config, 28, 1000)
        snapshot["accounts"][1]["account"] = rpc_account(RAYDIUM_CPMM_PROGRAM_ID, config)
        with self.assertRaisesRegex(ValueError, "represented exactly"):
            build_raydium_cpmm_snapshot(snapshot, "POOL", 501)


if __name__ == "__main__":
    unittest.main()
