import base64
import struct
import unittest

from orca_whirlpool_snapshot import (
    ORCA_WHIRLPOOL_PROGRAM_ID,
    WHIRLPOOL_DISCRIMINATOR,
    FIXED_TICK_ARRAY_DISCRIMINATOR,
    ORACLE_DISCRIMINATOR,
    decode_whirlpool_account,
    decode_fixed_tick_array_account,
    decode_oracle_account,
    decode_orca_snapshot,
)


def key32(value):
    return bytes([value]) * 32


def make_pool(tick_spacing=64, adaptive=False):
    b = bytearray(653)
    b[:8] = WHIRLPOOL_DISCRIMINATOR
    b[8:40] = key32(9)
    struct.pack_into("<H", b, 41, tick_spacing)
    struct.pack_into("<H", b, 43, tick_spacing + 1 if adaptive else tick_spacing)
    struct.pack_into("<H", b, 45, 300)
    struct.pack_into("<H", b, 47, 100)
    b[49:65] = (1 << 80).to_bytes(16, "little")
    b[65:81] = (1 << 64).to_bytes(16, "little")
    struct.pack_into("<i", b, 81, 0)
    b[101:133] = key32(1)
    b[133:165] = key32(2)
    b[181:213] = key32(3)
    b[213:245] = key32(4)
    return bytes(b)


def make_tick_array(pool_key=key32(7), start=0):
    b = bytearray(9988)
    b[:8] = FIXED_TICK_ARRAY_DISCRIMINATOR
    struct.pack_into("<i", b, 8, start)
    b[13:29] = (-123).to_bytes(16, "little", signed=True)
    b[29:45] = (456).to_bytes(16, "little")
    b[45:61] = (789).to_bytes(16, "little")
    b[61:77] = (987).to_bytes(16, "little")
    b[77:93] = (111).to_bytes(16, "little")
    b[93:109] = (222).to_bytes(16, "little")
    b[109:125] = (333).to_bytes(16, "little")
    b[12 + 88 * 113:12 + 88 * 113 + 32] = pool_key
    return bytes(b)


def make_oracle(pool_key=key32(7)):
    b = bytearray(254)
    b[:8] = ORACLE_DISCRIMINATOR
    b[8:40] = pool_key
    struct.pack_into("<Q", b, 40, 123456)
    struct.pack_into("<H", b, 48, 10)
    struct.pack_into("<H", b, 50, 20)
    struct.pack_into("<H", b, 52, 30)
    struct.pack_into("<I", b, 54, 400)
    struct.pack_into("<I", b, 58, 500)
    struct.pack_into("<H", b, 62, 60)
    struct.pack_into("<H", b, 64, 70)
    struct.pack_into("<Q", b, 82, 1111)
    struct.pack_into("<Q", b, 90, 2222)
    struct.pack_into("<I", b, 98, 333)
    struct.pack_into("<i", b, 102, -444)
    struct.pack_into("<I", b, 106, 555)
    return bytes(b)


def account(data):
    return {"owner": ORCA_WHIRLPOOL_PROGRAM_ID,
            "data": [base64.b64encode(data).decode(), "base64"]}


def addr(raw):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = int.from_bytes(raw, "big")
    chars = ""
    while n:
        n, rem = divmod(n, 58)
        chars = alphabet[rem] + chars
    return "1" * (len(raw) - len(raw.lstrip(b"\x00"))) + (chars or "1")


class OrcaWhirlpoolSnapshotTests(unittest.TestCase):
    def test_decodes_whirlpool_layout_and_adaptive_flag(self):
        decoded = decode_whirlpool_account(make_pool(adaptive=True))
        self.assertEqual(decoded["tick_spacing"], 64)
        self.assertEqual(decoded["fee_rate"], 300)
        self.assertEqual(decoded["liquidity"], 1 << 80)
        self.assertTrue(decoded["adaptive_fee_enabled"])
        self.assertFalse(decoded["quote_eligible"])

    def test_rejects_wrong_pool_discriminator(self):
        with self.assertRaisesRegex(ValueError, "discriminator"):
            decode_whirlpool_account(b"\x00" * 653)

    def test_decodes_fixed_tick_array_and_pool_link(self):
        decoded = decode_fixed_tick_array_account(make_tick_array())
        self.assertEqual(decoded["start_tick_index"], 0)
        self.assertEqual(len(decoded["ticks"]), 88)
        self.assertEqual(decoded["ticks"][0]["liquidity_net"], -123)
        self.assertEqual(decoded["ticks"][0]["liquidity_gross"], 456)
        self.assertEqual(decoded["ticks"][0]["fee_growth_outside_a"], 789)
        self.assertEqual(decoded["ticks"][0]["fee_growth_outside_b"], 987)
        self.assertEqual(decoded["ticks"][0]["reward_growths_outside"], [111, 222, 333])

    def test_rejects_wrong_tick_array_discriminator(self):
        with self.assertRaisesRegex(ValueError, "discriminator"):
            decode_fixed_tick_array_account(b"\x00" * 9988)

    def test_decodes_oracle_identity_and_adaptive_fee_state(self):
        decoded = decode_oracle_account(make_oracle())
        self.assertEqual(decoded["trade_enable_timestamp"], 123456)
        self.assertEqual(decoded["adaptive_fee_constants"], {
            "filter_period": 10,
            "decay_period": 20,
            "reduction_factor": 30,
            "adaptive_fee_control_factor": 400,
            "max_volatility_accumulator": 500,
            "tick_group_size": 60,
            "major_swap_threshold_ticks": 70,
        })
        self.assertEqual(decoded["adaptive_fee_variables"], {
            "last_reference_update_timestamp": 1111,
            "last_major_swap_timestamp": 2222,
            "volatility_reference": 333,
            "tick_group_index_reference": -444,
            "volatility_accumulator": 555,
        })

    def test_snapshot_requires_current_tick_array_and_same_pool(self):
        pool = addr(key32(7))
        tick = addr(key32(8))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": tick, "exists": True, "account": account(make_tick_array(key32(6)))},
        ]}
        with self.assertRaisesRegex(ValueError, "different Whirlpool pool"):
            decode_orca_snapshot(snap, pool, [tick])

    def test_accepts_coherent_fixed_fee_pool_snapshot(self):
        pool = addr(key32(7))
        tick = addr(key32(8))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": tick, "exists": True, "account": account(make_tick_array(key32(7)))},
        ]}
        result = decode_orca_snapshot(snap, pool, [tick])
        self.assertEqual(result["status"], "ORCA_ACCOUNTS_DECODED_NOT_QUOTED")
        self.assertEqual(result["context_slot"], 500)
        self.assertFalse(result["quote_eligible"])

    def test_sorts_contiguous_tick_arrays_for_core_quote_sequence(self):
        pool = addr(key32(7))
        lower = addr(key32(8))
        current = addr(key32(9))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": lower, "exists": True, "account": account(make_tick_array(key32(7), start=0))},
            {"address": current, "exists": True, "account": account(make_tick_array(key32(7), start=5632))},
        ]}
        result = decode_orca_snapshot(snap, pool, [current, lower])
        self.assertEqual(
            [item["start_tick_index"] for item in result["tick_arrays"]],
            [0, 5632],
        )

    def test_rejects_gapped_tick_array_sequence(self):
        pool = addr(key32(7))
        current = addr(key32(8))
        distant = addr(key32(9))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": current, "exists": True, "account": account(make_tick_array(key32(7), start=0))},
            {"address": distant, "exists": True, "account": account(make_tick_array(key32(7), start=11264))},
        ]}
        with self.assertRaisesRegex(ValueError, "not contiguous"):
            decode_orca_snapshot(snap, pool, [current, distant])

    def test_rejects_unaligned_tick_array_start(self):
        pool = addr(key32(7))
        tick = addr(key32(8))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": tick, "exists": True, "account": account(make_tick_array(key32(7), start=1))},
        ]}
        with self.assertRaisesRegex(ValueError, "not aligned"):
            decode_orca_snapshot(snap, pool, [tick])

    def test_rejects_boolean_context_slot_and_more_than_six_arrays(self):
        pool = addr(key32(7))
        tick = addr(key32(8))
        snap = {"context_slot": True, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": tick, "exists": True, "account": account(make_tick_array(key32(7)))},
        ]}
        with self.assertRaisesRegex(ValueError, "context-bearing"):
            decode_orca_snapshot(snap, pool, [tick])
        with self.assertRaisesRegex(ValueError, "one and six"):
            decode_orca_snapshot({"context_slot": 500}, pool, [tick] * 7)

    def test_adaptive_pool_requires_oracle(self):
        pool = addr(key32(7))
        tick = addr(key32(8))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool(adaptive=True))},
            {"address": tick, "exists": True, "account": account(make_tick_array(key32(7)))},
        ]}
        with self.assertRaisesRegex(ValueError, "requires its Oracle"):
            decode_orca_snapshot(snap, pool, [tick])

    def test_rejects_wrong_program_owner(self):
        pool = addr(key32(7))
        tick = addr(key32(8))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": {**account(make_pool()), "owner": "Wrong"}},
            {"address": tick, "exists": True, "account": account(make_tick_array(key32(7)))},
        ]}
        with self.assertRaisesRegex(ValueError, "owner program"):
            decode_orca_snapshot(snap, pool, [tick])


if __name__ == "__main__":
    unittest.main()
