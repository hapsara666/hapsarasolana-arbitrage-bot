import base64
import struct
import unittest

from orca_whirlpool_snapshot import (
    ORCA_WHIRLPOOL_PROGRAM_ID,
    WHIRLPOOL_DISCRIMINATOR,
    FIXED_TICK_ARRAY_DISCRIMINATOR,
    ORACLE_DISCRIMINATOR,
    SPL_TOKEN_PROGRAM_ID,
    TOKEN_2022_PROGRAM_ID,
    decode_classic_spl_mint_account,
    decode_classic_spl_token_account,
    decode_whirlpool_account,
    decode_fixed_tick_array_account,
    decode_oracle_account,
    decode_orca_snapshot,
    _create_program_address,
    _find_orca_pda,
    _base58_decode_32,
    _validate_whirlpool_pda,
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


def account(data, owner=ORCA_WHIRLPOOL_PROGRAM_ID):
    return {"owner": owner,
            "data": [base64.b64encode(data).decode(), "base64"]}


def make_mint(decimals=6, initialized=True):
    b = bytearray(82)
    struct.pack_into("<I", b, 0, 0)
    struct.pack_into("<Q", b, 36, 1_000_000)
    b[44] = decimals
    b[45] = 1 if initialized else 0
    struct.pack_into("<I", b, 46, 0)
    return bytes(b)


def make_token_account(mint, amount=123456, state=1, authority=key32(99)):
    b = bytearray(165)
    b[0:32] = mint
    b[32:64] = authority
    struct.pack_into("<Q", b, 64, amount)
    struct.pack_into("<I", b, 72, 0)
    b[108] = state
    struct.pack_into("<I", b, 109, 0)
    struct.pack_into("<Q", b, 121, 0)
    struct.pack_into("<I", b, 129, 0)
    return bytes(b)


def addr(raw):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = int.from_bytes(raw, "big")
    chars = ""
    while n:
        n, rem = divmod(n, 58)
        chars = alphabet[rem] + chars
    return "1" * (len(raw) - len(raw.lstrip(b"\x00"))) + (chars or "1")


def canonical_pool_fixture():
    raw = bytearray(make_pool())
    program_id = _base58_decode_32(ORCA_WHIRLPOOL_PROGRAM_ID)
    pool_data = decode_whirlpool_account(bytes(raw))
    seeds = (
        b"whirlpool",
        key32(9),
        key32(1),
        key32(3),
        (pool_data["fee_tier_index_seed"]).to_bytes(2, "little"),
    )
    for bump in range(255, -1, -1):
        try:
            derived = _create_program_address(
                seeds + (bytes((bump,)),), program_id
            )
            raw[40] = bump
            return addr(derived), bytes(raw), derived
        except ValueError:
            continue
    raise AssertionError("Could not derive test Whirlpool PDA")


class OrcaWhirlpoolSnapshotTests(unittest.TestCase):

    def test_validate_pdas_accepts_canonical_orca_addresses(self):
        pool, pool_raw, pool_key = canonical_pool_fixture()
        tick = addr(_find_orca_pda((
            b"tick_array", pool_key, b"0",
        )))
        oracle = addr(_find_orca_pda((
            b"oracle", pool_key,
        )))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(pool_raw)},
            {"address": tick, "exists": True,
             "account": account(make_tick_array(pool_key, start=0))},
            {"address": oracle, "exists": True,
             "account": account(make_oracle(pool_key))},
        ]}

        result = decode_orca_snapshot(
            snap, pool, [tick],
            oracle_address=oracle,
            tick_array_start_indexes=[0],
            validate_pdas=True,
        )
        self.assertEqual(result["pool_address"], pool)
        self.assertIsNotNone(result["oracle"])
        self.assertTrue(result["tick_arrays"][0]["account_exists"])

    def test_validate_pdas_rejects_forged_existing_tick_array(self):
        pool, pool_raw, pool_key = canonical_pool_fixture()
        forged_tick = addr(key32(88))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(pool_raw)},
            {"address": forged_tick, "exists": True,
             "account": account(make_tick_array(pool_key, start=0))},
        ]}

        with self.assertRaisesRegex(ValueError, "canonical PDA"):
            decode_orca_snapshot(
                snap, pool, [forged_tick],
                tick_array_start_indexes=[0],
                validate_pdas=True,
            )

    def test_validate_pdas_rejects_forged_oracle(self):
        pool, pool_raw, pool_key = canonical_pool_fixture()
        tick = addr(_find_orca_pda((
            b"tick_array", pool_key, b"0",
        )))
        forged_oracle = addr(key32(89))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(pool_raw)},
            {"address": tick, "exists": True,
             "account": account(make_tick_array(pool_key, start=0))},
            {"address": forged_oracle, "exists": True,
             "account": account(make_oracle(pool_key))},
        ]}

        with self.assertRaisesRegex(ValueError, "canonical PDA"):
            decode_orca_snapshot(
                snap, pool, [tick],
                oracle_address=forged_oracle,
                tick_array_start_indexes=[0],
                validate_pdas=True,
            )

    def test_validate_pdas_accepts_canonical_missing_noncurrent_array(self):
        pool, pool_raw, pool_key = canonical_pool_fixture()
        current = addr(_find_orca_pda((
            b"tick_array", pool_key, b"0",
        )))
        missing = addr(_find_orca_pda((
            b"tick_array", pool_key, b"5632",
        )))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(pool_raw)},
            {"address": current, "exists": True,
             "account": account(make_tick_array(pool_key, start=0))},
            {"address": missing, "exists": False, "account": None},
        ]}

        result = decode_orca_snapshot(
            snap, pool, [current, missing],
            tick_array_start_indexes=[0, 5632],
            validate_pdas=True,
        )
        self.assertTrue(result["tick_arrays"][0]["account_exists"])
        self.assertFalse(result["tick_arrays"][1]["account_exists"])
        self.assertFalse(any(
            tick["initialized"] for tick in result["tick_arrays"][1]["ticks"]
        ))

    def test_validate_pdas_rejects_forged_missing_noncurrent_array(self):
        pool, pool_raw, pool_key = canonical_pool_fixture()
        current = addr(_find_orca_pda((
            b"tick_array", pool_key, b"0",
        )))
        forged_missing = addr(key32(90))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(pool_raw)},
            {"address": current, "exists": True,
             "account": account(make_tick_array(pool_key, start=0))},
            {"address": forged_missing, "exists": False, "account": None},
        ]}

        with self.assertRaisesRegex(ValueError, "canonical PDA"):
            decode_orca_snapshot(
                snap, pool, [current, forged_missing],
                tick_array_start_indexes=[0, 5632],
                validate_pdas=True,
            )

    def test_decodes_classic_spl_mint(self):
        result = decode_classic_spl_mint_account(
            account(make_mint(decimals=9), SPL_TOKEN_PROGRAM_ID)
        )
        self.assertEqual(result["decimals"], 9)
        self.assertEqual(result["supply_raw"], 1_000_000)
        self.assertTrue(result["is_initialized"])

    def test_rejects_token_2022_mint_until_extensions_are_supported(self):
        with self.assertRaisesRegex(ValueError, "Token-2022"):
            decode_classic_spl_mint_account(
                account(make_mint(), TOKEN_2022_PROGRAM_ID)
            )

    def test_rejects_wrong_mint_owner(self):
        with self.assertRaisesRegex(ValueError, "classic SPL Token"):
            decode_classic_spl_mint_account(account(make_mint(), "WrongProgram"))

    def test_rejects_uninitialized_mint(self):
        with self.assertRaisesRegex(ValueError, "not initialized"):
            decode_classic_spl_mint_account(
                account(make_mint(initialized=False), SPL_TOKEN_PROGRAM_ID)
            )

    def test_rejects_invalid_mint_authority_option(self):
        raw = bytearray(make_mint())
        struct.pack_into("<I", raw, 0, 2)
        with self.assertRaisesRegex(ValueError, "COption"):
            decode_classic_spl_mint_account(
                account(bytes(raw), SPL_TOKEN_PROGRAM_ID)
            )

    def test_rejects_mint_with_unexpected_account_size(self):
        with self.assertRaisesRegex(ValueError, "exactly 82 bytes"):
            decode_classic_spl_mint_account(
                account(make_mint() + b"extension", SPL_TOKEN_PROGRAM_ID)
            )

    def test_snapshot_validates_both_classic_mints_in_pool_order(self):
        pool = addr(key32(7))
        tick = addr(key32(8))
        mint_a = addr(key32(1))
        mint_b = addr(key32(3))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": tick, "exists": True, "account": account(make_tick_array(key32(7)))},
            {"address": mint_a, "exists": True, "account": account(make_mint(6), SPL_TOKEN_PROGRAM_ID)},
            {"address": mint_b, "exists": True, "account": account(make_mint(9), SPL_TOKEN_PROGRAM_ID)},
        ]}
        result = decode_orca_snapshot(
            snap, pool, [tick], mint_a_address=mint_a, mint_b_address=mint_b
        )
        self.assertEqual(result["mint_a"]["decimals"], 6)
        self.assertEqual(result["mint_b"]["decimals"], 9)
        self.assertFalse(result["quote_eligible"])

    def test_snapshot_rejects_mint_address_order_mismatch(self):
        pool = addr(key32(7))
        tick = addr(key32(8))
        mint_a = addr(key32(1))
        mint_b = addr(key32(3))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": tick, "exists": True, "account": account(make_tick_array(key32(7)))},
            {"address": mint_a, "exists": True, "account": account(make_mint(), SPL_TOKEN_PROGRAM_ID)},
            {"address": mint_b, "exists": True, "account": account(make_mint(), SPL_TOKEN_PROGRAM_ID)},
        ]}
        with self.assertRaisesRegex(ValueError, "mint order"):
            decode_orca_snapshot(
                snap, pool, [tick], mint_a_address=mint_b, mint_b_address=mint_a
            )

    def test_snapshot_rejects_token_2022_mint(self):
        pool = addr(key32(7))
        tick = addr(key32(8))
        mint_a = addr(key32(1))
        mint_b = addr(key32(3))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": tick, "exists": True, "account": account(make_tick_array(key32(7)))},
            {"address": mint_a, "exists": True, "account": account(make_mint(), TOKEN_2022_PROGRAM_ID)},
            {"address": mint_b, "exists": True, "account": account(make_mint(), SPL_TOKEN_PROGRAM_ID)},
        ]}
        with self.assertRaisesRegex(ValueError, "Token-2022"):
            decode_orca_snapshot(
                snap, pool, [tick], mint_a_address=mint_a, mint_b_address=mint_b
            )

    def test_decodes_initialized_classic_vault_token_account(self):
        decoded = decode_classic_spl_token_account(
            account(make_token_account(key32(1), amount=987654), SPL_TOKEN_PROGRAM_ID)
        )
        self.assertEqual(decoded["mint_bytes_b64"], base64.b64encode(key32(1)).decode())
        self.assertEqual(decoded["amount_raw"], 987654)
        self.assertEqual(decoded["state"], 1)

    def test_rejects_token_2022_vault(self):
        with self.assertRaisesRegex(ValueError, "Token-2022"):
            decode_classic_spl_token_account(
                account(make_token_account(key32(1)), TOKEN_2022_PROGRAM_ID)
            )

    def test_rejects_wrong_vault_owner(self):
        with self.assertRaisesRegex(ValueError, "classic SPL Token"):
            decode_classic_spl_token_account(
                account(make_token_account(key32(1)), "WrongProgram")
            )

    def test_rejects_frozen_vault(self):
        with self.assertRaisesRegex(ValueError, "initialized or is frozen"):
            decode_classic_spl_token_account(
                account(make_token_account(key32(1), state=2), SPL_TOKEN_PROGRAM_ID)
            )

    def test_rejects_wrong_vault_account_size(self):
        with self.assertRaisesRegex(ValueError, "exactly 165 bytes"):
            decode_classic_spl_token_account(
                account(make_token_account(key32(1)) + b"x", SPL_TOKEN_PROGRAM_ID)
            )

    def test_rejects_invalid_vault_coption(self):
        raw = bytearray(make_token_account(key32(1)))
        struct.pack_into("<I", raw, 72, 2)
        with self.assertRaisesRegex(ValueError, "COption"):
            decode_classic_spl_token_account(
                account(bytes(raw), SPL_TOKEN_PROGRAM_ID)
            )

    def test_snapshot_validates_vault_mints_and_balances(self):
        pool, pool_raw, pool_key = canonical_pool_fixture()
        tick = addr(key32(8))
        mint_a = addr(key32(1))
        mint_b = addr(key32(3))
        vault_a = addr(key32(2))
        vault_b = addr(key32(4))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(pool_raw)},
            {"address": tick, "exists": True, "account": account(make_tick_array(pool_key))},
            {"address": mint_a, "exists": True, "account": account(make_mint(6), SPL_TOKEN_PROGRAM_ID)},
            {"address": mint_b, "exists": True, "account": account(make_mint(9), SPL_TOKEN_PROGRAM_ID)},
            {"address": vault_a, "exists": True, "account": account(make_token_account(key32(1), 111, authority=pool_key), SPL_TOKEN_PROGRAM_ID)},
            {"address": vault_b, "exists": True, "account": account(make_token_account(key32(3), 222, authority=pool_key), SPL_TOKEN_PROGRAM_ID)},
        ]}
        result = decode_orca_snapshot(
            snap, pool, [tick], mint_a_address=mint_a, mint_b_address=mint_b,
            validate_vaults=True,
        )
        self.assertEqual(result["vault_a"]["amount_raw"], 111)
        self.assertEqual(result["vault_b"]["amount_raw"], 222)
        self.assertFalse(result["quote_eligible"])

    def test_snapshot_rejects_vault_mint_mismatch(self):
        pool, pool_raw, pool_key = canonical_pool_fixture()
        tick = addr(key32(8))
        vault_a = addr(key32(2))
        vault_b = addr(key32(4))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(pool_raw)},
            {"address": tick, "exists": True, "account": account(make_tick_array(pool_key))},
            {"address": vault_a, "exists": True, "account": account(make_token_account(key32(3), authority=pool_key), SPL_TOKEN_PROGRAM_ID)},
            {"address": vault_b, "exists": True, "account": account(make_token_account(key32(3), authority=pool_key), SPL_TOKEN_PROGRAM_ID)},
        ]}
        with self.assertRaisesRegex(ValueError, "Vault A mint"):
            decode_orca_snapshot(snap, pool, [tick], validate_vaults=True)

    def test_rejects_noncanonical_whirlpool_pda(self):
        pool_data = decode_whirlpool_account(make_pool())
        with self.assertRaisesRegex(ValueError, "canonical PDA"):
            _validate_whirlpool_pda(addr(key32(7)), pool_data)

    def test_vault_authority_must_match_pool_pda(self):
        pool_data = decode_whirlpool_account(make_pool())
        program_id = _base58_decode_32(ORCA_WHIRLPOOL_PROGRAM_ID)
        seeds = (
            b"whirlpool",
            key32(9),
            key32(1),
            key32(3),
            (64).to_bytes(2, "little"),
        )
        bump = None
        expected = None
        for candidate in range(255, -1, -1):
            try:
                expected = _create_program_address(
                    seeds + (bytes((candidate,)),), program_id
                )
                bump = candidate
                break
            except ValueError:
                continue
        self.assertIsNotNone(expected)
        pool_data["whirlpool_bump"] = bump
        _validate_whirlpool_pda(addr(expected), pool_data)

    def test_snapshot_rejects_vault_authority_not_equal_to_pool_pda(self):
        pool, pool_raw, pool_key = canonical_pool_fixture()
        tick = addr(key32(8))
        vault_a = addr(key32(2))
        vault_b = addr(key32(4))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(pool_raw)},
            {"address": tick, "exists": True, "account": account(make_tick_array(pool_key))},
            {"address": vault_a, "exists": True, "account": account(make_token_account(key32(1), authority=key32(77)), SPL_TOKEN_PROGRAM_ID)},
            {"address": vault_b, "exists": True, "account": account(make_token_account(key32(3), authority=pool_key), SPL_TOKEN_PROGRAM_ID)},
        ]}
        with self.assertRaisesRegex(ValueError, "Vault A token authority"):
            decode_orca_snapshot(snap, pool, [tick], validate_vaults=True)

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

    def test_snapshot_accepts_missing_noncurrent_array_as_uninitialized(self):
        pool = addr(key32(7))
        current = addr(key32(8))
        missing = addr(key32(9))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": current, "exists": True, "account": account(make_tick_array(key32(7), start=0))},
            {"address": missing, "exists": False, "account": None},
        ]}
        result = decode_orca_snapshot(
            snap, pool, [current, missing],
            tick_array_start_indexes=[0, 5632],
        )
        self.assertEqual([x["start_tick_index"] for x in result["tick_arrays"]], [0, 5632])
        self.assertTrue(result["tick_arrays"][0]["account_exists"])
        self.assertFalse(result["tick_arrays"][1]["account_exists"])
        self.assertFalse(any(tick["initialized"] for tick in result["tick_arrays"][1]["ticks"]))

    def test_snapshot_rejects_missing_current_tick_array(self):
        pool = addr(key32(7))
        current = addr(key32(8))
        next_array = addr(key32(9))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": current, "exists": False, "account": None},
            {"address": next_array, "exists": True, "account": account(make_tick_array(key32(7), start=5632))},
        ]}
        with self.assertRaisesRegex(ValueError, "Current Whirlpool tick array"):
            decode_orca_snapshot(
                snap, pool, [current, next_array],
                tick_array_start_indexes=[0, 5632],
            )

    def test_snapshot_rejects_missing_array_without_exact_start_index(self):
        pool = addr(key32(7))
        current = addr(key32(8))
        missing = addr(key32(9))
        snap = {"context_slot": 500, "accounts": [
            {"address": pool, "exists": True, "account": account(make_pool())},
            {"address": current, "exists": True, "account": account(make_tick_array(key32(7), start=0))},
            {"address": missing, "exists": False, "account": None},
        ]}
        with self.assertRaisesRegex(ValueError, "exact derived start indexes"):
            decode_orca_snapshot(snap, pool, [current, missing])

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
