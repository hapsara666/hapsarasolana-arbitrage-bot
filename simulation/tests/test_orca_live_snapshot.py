import unittest

from orca_live_snapshot import (
    _base58_encode_32,
    derive_orca_oracle_address,
    derive_orca_tick_array_addresses,
    fetch_orca_whirlpool_snapshot,
)
from orca_whirlpool_snapshot import _base58_decode_32

WSOL_MINT = "So11111111111111111111111111111111111111112"


class OrcaLiveSnapshotTests(unittest.TestCase):
    def test_base58_encode_decode_round_trip(self):
        for address in (WSOL_MINT, "11111111111111111111111111111111"):
            self.assertEqual(_base58_encode_32(_base58_decode_32(address)), address)

    def test_derives_deterministic_oracle_address(self):
        first = derive_orca_oracle_address(WSOL_MINT)
        second = derive_orca_oracle_address(WSOL_MINT)
        self.assertEqual(first, second)
        self.assertEqual(len(_base58_decode_32(first)), 32)

    def test_derives_six_unique_contiguous_tick_array_pdas(self):
        addresses = derive_orca_tick_array_addresses(
            WSOL_MINT, tick_current_index=12345, tick_spacing=64,
        )
        self.assertEqual(len(addresses), 6)
        self.assertEqual(len(set(addresses)), 6)
        self.assertTrue(all(len(_base58_decode_32(address)) == 32 for address in addresses))

    def test_tick_array_derivation_rejects_invalid_parameters(self):
        for kwargs in (
            {"tick_current_index": True, "tick_spacing": 64},
            {"tick_current_index": 1, "tick_spacing": 0},
            {"tick_current_index": 1, "tick_spacing": 64, "array_count": 7},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                derive_orca_tick_array_addresses(WSOL_MINT, **kwargs)

    def test_live_snapshot_rejects_invalid_pool_before_rpc(self):
        with self.assertRaises(ValueError):
            fetch_orca_whirlpool_snapshot("not-a-solana-address")
        with self.assertRaises(ValueError):
            fetch_orca_whirlpool_snapshot(
                WSOL_MINT, expected_mints=("only-one-mint",),
            )


if __name__ == "__main__":
    unittest.main()
